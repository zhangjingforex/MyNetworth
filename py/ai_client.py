"""Zero-dependency pluggable AI client & background job manager for MyNetWorth.

Supports ANY AI provider the user configures locally (0600 ai_config.json):
  - gemini            : Google Gemini REST API (generativelanguage.googleapis.com)
  - openai            : OpenAI / ChatGPT Chat Completions API
  - anthropic         : Anthropic Claude Messages API
  - ollama            : Local Ollama REST API (100% offline/private)
  - openai_compatible : Any OpenAI-compatible gateway (DeepSeek, OpenRouter, Groq, xAI, vLLM, LM Studio)
  - cli               : Any local AI CLI agent on Desktop (jetski, gemini, claude, codex, or custom command)

API keys are stored strictly locally in 0600 ai_config.json (gitignored) and NEVER
returned by public status endpoints.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import inspect
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import ssl
import subprocess
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from py.io_utils import write_json_atomic
from py.trading_analysis import (
    build_ai_report_translation_prompt,
    build_ai_trading_prompt,
    compute_trading_analysis_metrics,
)

SUPPORTED_AI_PROVIDERS = (
    "gemini",
    "openai",
    "anthropic",
    "ollama",
    "openai_compatible",
    "cli",
)

DEFAULT_MODELS: dict[str, str] = {
    "gemini": "gemini-2.5-pro",
    "openai": "gpt-4.1",
    "anthropic": "claude-sonnet-4-20250514",
    "ollama": "qwen2.5:14b",
    "openai_compatible": "deepseek-reasoner",
    "cli": "",
}

DEFAULT_BASE_URLS: dict[str, str] = {
    "gemini": "https://generativelanguage.googleapis.com",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "ollama": "http://127.0.0.1:11434",
    "openai_compatible": "https://api.deepseek.com/v1",
    "cli": "",
}

# Known local AI CLIs that accept prompt via stdin or flag (auto-detected on Desktop)
KNOWN_CLI_PRESETS: tuple[tuple[str, str, str], ...] = (
    ("jetski", "Jetski CLI", "jetski"),
    ("gemini", "Gemini CLI", "gemini"),
    ("claude", "Claude Code CLI", "claude -p -"),
    ("codex", "Codex CLI", "codex exec -"),
    ("ollama", "Ollama CLI", "ollama run qwen2.5:14b"),
)

DEFAULT_AI_TIMEOUT_SEC: float | None = None


def _now_iso() -> str:
  return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class AIApiError(RuntimeError):
  def __init__(self, message: str, status: int = 500) -> None:
    super().__init__(message)
    self.status = status


class AICancelledError(AIApiError):
  def __init__(self, message: str = "AI trading analysis stopped by user.") -> None:
    super().__init__(message, status=499)


def detect_installed_ai_clis() -> list[dict[str, str]]:
  """Detect known local AI CLI binaries available in PATH on desktop hosts."""
  found: list[dict[str, str]] = []
  for bin_name, label, default_cmd in KNOWN_CLI_PRESETS:
    path = shutil.which(bin_name)
    if path:
      found.append({
          "binary": bin_name,
          "label": label,
          "path": path,
          "command": default_cmd,
      })
  return found


def _http_post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: float | None = DEFAULT_AI_TIMEOUT_SEC,
    cancel_event: threading.Event | None = None,
    register_abort: Callable[[Callable[[], None]], None] | None = None,
) -> dict[str, Any]:
  if cancel_event is not None and cancel_event.is_set():
    raise AICancelledError()

  body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
  req_headers = {
      "Content-Type": "application/json",
      "Accept": "application/json",
      "User-Agent": "MyNetWorth/1.0 (local-dashboard)",
  }
  if headers:
    req_headers.update(headers)

  parsed_url = urllib.parse.urlsplit(url)
  scheme = (parsed_url.scheme or "https").lower()
  host = parsed_url.hostname or ""
  if not host:
    raise AIApiError(f"Invalid AI URL: {url!r}", status=400)
  port = parsed_url.port or (443 if scheme == "https" else 80)
  path_q = parsed_url.path or "/"
  if parsed_url.query:
    path_q = f"{path_q}?{parsed_url.query}"

  if scheme == "https":
    conn: http.client.HTTPConnection = http.client.HTTPSConnection(
        host,
        port,
        timeout=timeout,
        context=ssl.create_default_context(),
    )
  else:
    conn = http.client.HTTPConnection(host, port, timeout=timeout)

  def _abort_conn() -> None:
    sock = getattr(conn, "sock", None)
    if sock is not None:
      try:
        sock.shutdown(socket.SHUT_RDWR)
      except OSError:
        pass
    try:
      conn.close()
    except Exception:
      pass

  if register_abort is not None:
    register_abort(_abort_conn)
  if cancel_event is not None and cancel_event.is_set():
    _abort_conn()
    raise AICancelledError()

  try:
    conn.request("POST", path_q, body=body, headers=req_headers)
    resp = conn.getresponse()
    raw_bytes = resp.read()
    status = int(resp.status)
    raw = raw_bytes.decode("utf-8", errors="replace")
    if status >= 400:
      msg = f"AI HTTP {status}"
      try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
          err_obj = parsed.get("error")
          if isinstance(err_obj, dict) and err_obj.get("message"):
            msg = f"{msg}: {err_obj['message']}"
          elif parsed.get("message") or parsed.get("detail"):
            msg = f"{msg}: {parsed.get('message') or parsed.get('detail')}"
      except Exception:
        if raw.strip():
          msg = f"{msg}: {raw.strip()[:220]}"
      raise AIApiError(msg, status=status)
    return json.loads(raw) if raw.strip() else {}
  except AICancelledError:
    raise
  except AIApiError:
    raise
  except (TimeoutError, socket.timeout) as exc:
    if cancel_event is not None and cancel_event.is_set():
      raise AICancelledError() from exc
    t_str = f" after {int(timeout)}s" if timeout is not None else ""
    raise AIApiError(f"AI request timed out{t_str}: {exc}", status=504) from exc
  except (http.client.HTTPException, urllib.error.URLError, OSError) as exc:
    if cancel_event is not None and cancel_event.is_set():
      raise AICancelledError() from exc
    reason = getattr(exc, "reason", None) or str(exc)
    raise AIApiError(f"AI connection error: {reason}", status=503) from exc
  finally:
    try:
      conn.close()
    except Exception:
      pass


def invoke_ai_provider(
    cfg: dict[str, Any],
    system_prompt: str,
    user_prompt: str,
    *,
    timeout: float | None = DEFAULT_AI_TIMEOUT_SEC,
    http_post: Callable[..., dict[str, Any]] = _http_post_json,
    cli_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    cancel_event: threading.Event | None = None,
    register_abort: Callable[[Callable[[], None]], None] | None = None,
) -> dict[str, str]:
  """Invoke the configured AI provider and return `{text, provider, model}`."""
  if cancel_event is not None and cancel_event.is_set():
    raise AICancelledError()

  provider = str(cfg.get("provider") or "gemini").strip().lower()
  if provider not in SUPPORTED_AI_PROVIDERS:
    raise AIApiError(f"Unsupported AI provider: {provider!r}", status=400)

  model = str(cfg.get("model") or DEFAULT_MODELS.get(provider) or "").strip()
  api_key = str(cfg.get("apiKey") or "").strip()
  base_url = str(cfg.get("baseUrl") or DEFAULT_BASE_URLS.get(provider) or "").strip().rstrip("/")

  def _call_http(u: str, p: dict[str, Any], *, hdrs: dict[str, str] | None = None) -> dict[str, Any]:
    kw: dict[str, Any] = {"timeout": timeout}
    if hdrs is not None:
      kw["headers"] = hdrs
    if http_post is _http_post_json:
      kw["cancel_event"] = cancel_event
      kw["register_abort"] = register_abort
    return http_post(u, p, **kw)

  if provider == "gemini":
    if not api_key:
      raise AIApiError("Gemini API key is required. Configure it in AI Provider Settings.", status=400)
    if not model:
      model = DEFAULT_MODELS["gemini"]
    q_key = urllib.parse.urlencode({"key": api_key})
    url = f"{base_url}/v1beta/models/{urllib.parse.quote(model, safe='.-_:')}:generateContent?{q_key}"
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": 0.25},
    }
    res = _call_http(url, payload)
    cands = res.get("candidates") or []
    parts = ((cands[0].get("content") or {}).get("parts") or []) if (cands and isinstance(cands[0], dict)) else []
    text = "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("text")).strip()
    if not text:
      raise AIApiError("Gemini returned an empty response.", status=502)
    return {"text": text, "provider": "gemini", "model": model}

  if provider in ("openai", "openai_compatible"):
    if provider == "openai" and not api_key:
      raise AIApiError("OpenAI API key is required. Configure it in AI Provider Settings.", status=400)
    if not base_url:
      raise AIApiError("Custom OpenAI-compatible Base URL is required.", status=400)
    if not model:
      model = DEFAULT_MODELS[provider]
    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    payload = {
        "model": model,
        "temperature": 0.25,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    res = _call_http(url, payload, hdrs=headers)
    choices = res.get("choices") or []
    msg = (choices[0].get("message") or {}) if (choices and isinstance(choices[0], dict)) else {}
    content = msg.get("content")
    if isinstance(content, list):
      text = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict)).strip()
    else:
      text = str(content or "").strip()
    if not text:
      raise AIApiError(f"{provider} returned an empty response.", status=502)
    return {"text": text, "provider": provider, "model": model}

  if provider == "anthropic":
    if not api_key:
      raise AIApiError("Anthropic API key is required. Configure it in AI Provider Settings.", status=400)
    if not model:
      model = DEFAULT_MODELS["anthropic"]
    url = base_url if base_url.endswith("/v1/messages") else f"{base_url}/v1/messages"
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    payload = {
        "model": model,
        "max_tokens": 4096,
        "temperature": 0.25,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    res = _call_http(url, payload, hdrs=headers)
    blocks = res.get("content") or []
    text = "\n".join(
        str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
    ).strip()
    if not text:
      raise AIApiError("Anthropic Claude returned an empty response.", status=502)
    return {"text": text, "provider": "anthropic", "model": model}

  if provider == "ollama":
    if not model:
      model = DEFAULT_MODELS["ollama"]
    url = base_url if base_url.endswith("/api/chat") else f"{base_url}/api/chat"
    payload = {
        "model": model,
        "stream": False,
        "options": {"temperature": 0.25},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    res = _call_http(url, payload)
    msg = res.get("message") if isinstance(res.get("message"), dict) else {}
    text = str(msg.get("content") or res.get("response") or "").strip()
    if not text:
      raise AIApiError("Ollama returned an empty response.", status=502)
    return {"text": text, "provider": "ollama", "model": model}

  # provider == "cli" (local desktop CLI agent: jetski / gemini / claude / codex / custom)
  raw_cmd = str(cfg.get("cliCommand") or "").strip()
  if not raw_cmd:
    raise AIApiError("Specify a local AI CLI command (e.g. 'jetski', 'gemini', 'claude -p -', or 'codex exec -').", status=400)
  argv = shlex.split(raw_cmd)
  if not argv:
    raise AIApiError("Invalid AI CLI command.", status=400)
  if cli_runner is None and not shutil.which(argv[0]) and not os.path.isfile(argv[0]):
    raise AIApiError(f"AI CLI executable not found in PATH: {argv[0]!r}", status=400)
  combined_prompt = f"{system_prompt}\n\n{user_prompt}\n"

  if cli_runner is not None:
    try:
      proc_res = cli_runner(
          argv,
          input=combined_prompt,
          capture_output=True,
          text=True,
          timeout=timeout,
      )
    except subprocess.TimeoutExpired as exc:
      raise AIApiError(f"AI CLI timed out after {int(timeout or 0)}s.", status=504) from exc
    except OSError as exc:
      raise AIApiError(f"Failed to execute AI CLI {argv[0]!r}: {exc}", status=500) from exc
    if cancel_event is not None and cancel_event.is_set():
      raise AICancelledError()
    rc = proc_res.returncode
    stdout_s = proc_res.stdout or ""
    stderr_s = proc_res.stderr or ""
  else:
    try:
      popen = subprocess.Popen(
          argv,
          stdin=subprocess.PIPE,
          stdout=subprocess.PIPE,
          stderr=subprocess.PIPE,
          text=True,
      )
    except OSError as exc:
      raise AIApiError(f"Failed to execute AI CLI {argv[0]!r}: {exc}", status=500) from exc

    def _abort_proc() -> None:
      if popen.poll() is None:
        try:
          popen.terminate()
        except OSError:
          pass
        try:
          popen.wait(timeout=1.5)
        except Exception:
          try:
            popen.kill()
          except OSError:
            pass

    if register_abort is not None:
      register_abort(_abort_proc)
    if cancel_event is not None and cancel_event.is_set():
      _abort_proc()
      raise AICancelledError()
    try:
      stdout_s, stderr_s = popen.communicate(input=combined_prompt, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
      _abort_proc()
      raise AIApiError(f"AI CLI timed out after {int(timeout or 0)}s.", status=504) from exc
    except OSError as exc:
      if cancel_event is not None and cancel_event.is_set():
        raise AICancelledError() from exc
      raise AIApiError(f"AI CLI I/O error: {exc}", status=500) from exc
    if cancel_event is not None and cancel_event.is_set():
      raise AICancelledError()
    rc = int(popen.returncode or 0)

  if rc != 0:
    err_snip = (stderr_s or stdout_s or "").strip()[:300]
    raise AIApiError(f"AI CLI exited with code {rc}: {err_snip}", status=502)
  text = stdout_s.strip()
  if not text:
    raise AIApiError("AI CLI produced empty output.", status=502)
  return {"text": text, "provider": "cli", "model": raw_cmd}


class AIConfigManager:
  """Manages local 0600 ai_config.json & background AI trading analysis jobs."""

  def __init__(
      self,
      config_path: Path,
      *,
      on_report_saved: Callable[[dict[str, Any]], int] | None = None,
      on_translation_saved: Callable[[str, str, str], tuple[dict[str, Any] | None, int]] | None = None,
      ai_invoker: Callable[..., dict[str, str]] | None = None,
      android_mode: bool = False,
  ) -> None:
    self.config_path = config_path.resolve()
    self._on_report_saved = on_report_saved
    self._on_translation_saved = on_translation_saved
    self._ai_invoker = ai_invoker or invoke_ai_provider
    self._android_mode = bool(android_mode)
    self._lock = threading.RLock()
    self._cfg: dict[str, Any] = self._default_cfg()
    self._analyzing = False
    self._progress_msg = ""
    self._started_at: str | None = None
    self._started_mono: float | None = None
    self._last_elapsed_sec: float | None = None
    self._stopped_by_user: bool = False
    self._job_id: int = 0
    self._cancel_event: threading.Event | None = None
    self._abort_fns: list[Callable[[], None]] = []
    self._last_error: str | None = None
    self._last_report: dict[str, Any] | None = None
    self._worker: threading.Thread | None = None
    self._load_locked()

  @staticmethod
  def _default_cfg() -> dict[str, Any]:
    return {
        "provider": "gemini",
        "model": DEFAULT_MODELS["gemini"],
        "baseUrl": DEFAULT_BASE_URLS["gemini"],
        "apiKey": "",
        "cliCommand": "",
        "anonymizeDollars": False,
        "customInstructions": "",
    }

  def _load_locked(self) -> None:
    base = self._default_cfg()
    if self.config_path.is_file():
      try:
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
          base.update(raw)
      except Exception:
        pass
    if base.get("provider") not in SUPPORTED_AI_PROVIDERS:
      base["provider"] = "gemini"
    self._cfg = base

  def _save_locked(self) -> None:
    write_json_atomic(self.config_path, self._cfg, mode=0o600, fsync=True)

  def _is_ready_locked(self) -> bool:
    p = str(self._cfg.get("provider") or "")
    if p in ("gemini", "openai", "anthropic"):
      return bool(str(self._cfg.get("apiKey") or "").strip())
    if p == "ollama":
      return bool(str(self._cfg.get("baseUrl") or "").strip() and str(self._cfg.get("model") or "").strip())
    if p == "openai_compatible":
      return bool(str(self._cfg.get("baseUrl") or "").strip() and str(self._cfg.get("model") or "").strip())
    if p == "cli":
      return bool(str(self._cfg.get("cliCommand") or "").strip())
    return False

  def public_status(self) -> dict[str, Any]:
    """Return sanitized AI config & active job status (NEVER exposes apiKey)."""
    clis = [] if self._android_mode else detect_installed_ai_clis()
    with self._lock:
      p = str(self._cfg.get("provider") or "gemini")
      elapsed_sec = (
          round(max(0.0, time.monotonic() - self._started_mono), 1)
          if (self._analyzing and self._started_mono is not None)
          else self._last_elapsed_sec
      )
      return {
          "provider": p,
          "model": str(self._cfg.get("model") or DEFAULT_MODELS.get(p) or ""),
          "baseUrl": str(self._cfg.get("baseUrl") or DEFAULT_BASE_URLS.get(p) or ""),
          "hasApiKey": bool(str(self._cfg.get("apiKey") or "").strip()),
          "cliCommand": str(self._cfg.get("cliCommand") or ""),
          "anonymizeDollars": bool(self._cfg.get("anonymizeDollars", False)),
          "customInstructions": str(self._cfg.get("customInstructions") or ""),
          "configured": self._is_ready_locked(),
          "analyzing": bool(self._analyzing),
          "progressMessage": self._progress_msg,
          "startedAt": self._started_at,
          "elapsedSec": elapsed_sec,
          "stoppedByUser": bool(self._stopped_by_user),
          "lastError": self._last_error,
          "lastReportId": (self._last_report or {}).get("id"),
          "installedClis": clis,
          "androidMode": self._android_mode,
          "defaultModels": dict(DEFAULT_MODELS),
          "defaultBaseUrls": dict(DEFAULT_BASE_URLS),
      }

  def configure(
      self,
      *,
      provider: str | None = None,
      model: str | None = None,
      base_url: str | None = None,
      api_key: str | None = None,
      clear_api_key: bool = False,
      cli_command: str | None = None,
      anonymize_dollars: bool | None = None,
      custom_instructions: str | None = None,
  ) -> dict[str, Any]:
    with self._lock:
      if provider is not None:
        p = str(provider).strip().lower()
        if p not in SUPPORTED_AI_PROVIDERS:
          raise ValueError(f"Unsupported AI provider: {p!r}")
        old_p = self._cfg.get("provider")
        self._cfg["provider"] = p
        if p != old_p:
          if model is None:
            self._cfg["model"] = DEFAULT_MODELS.get(p, "")
          if base_url is None:
            self._cfg["baseUrl"] = DEFAULT_BASE_URLS.get(p, "")
      if model is not None:
        self._cfg["model"] = str(model).strip()
      if base_url is not None:
        self._cfg["baseUrl"] = str(base_url).strip()
      if clear_api_key:
        self._cfg["apiKey"] = ""
      elif api_key is not None and str(api_key).strip():
        self._cfg["apiKey"] = str(api_key).strip()
      if cli_command is not None:
        self._cfg["cliCommand"] = str(cli_command).strip()
      if anonymize_dollars is not None:
        self._cfg["anonymizeDollars"] = bool(anonymize_dollars)
      if custom_instructions is not None:
        self._cfg["customInstructions"] = str(custom_instructions).strip()[:1500]
      self._last_error = None
      self._save_locked()
    return self.public_status()

  def disconnect(self) -> dict[str, Any]:
    with self._lock:
      self._cfg = self._default_cfg()
      self._last_error = None
      if self.config_path.is_file():
        try:
          self.config_path.unlink()
        except OSError:
          pass
    return self.public_status()

  def export_raw_config(self) -> dict[str, Any] | None:
    with self._lock:
      if not self._is_ready_locked() and not self.config_path.is_file():
        return None
      return json.loads(json.dumps(self._cfg))

  def import_raw_config(self, raw_cfg: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw_cfg, dict):
      raise ValueError("Invalid aiConfig object.")
    with self._lock:
      base = self._default_cfg()
      base.update(raw_cfg)
      if base.get("provider") not in SUPPORTED_AI_PROVIDERS:
        base["provider"] = "gemini"
      self._cfg = base
      self._last_error = None
      self._save_locked()
    return self.public_status()

  def stop_analysis(self) -> tuple[bool, dict[str, Any]]:
    """Immediately stop any in-flight AI trading analysis job (aborts HTTP socket or CLI process)."""
    with self._lock:
      if not self._analyzing:
        return (False, self.public_status())
      cancel_ev = self._cancel_event
      if cancel_ev is not None:
        cancel_ev.set()
      abort_fns = list(self._abort_fns)
      self._abort_fns = []
      if self._started_mono is not None:
        self._last_elapsed_sec = round(max(0.0, time.monotonic() - self._started_mono), 1)
      self._job_id += 1
      self._analyzing = False
      self._started_mono = None
      self._progress_msg = ""
      self._last_error = None
      self._stopped_by_user = True
      st = self.public_status()

    for fn in abort_fns:
      try:
        fn()
      except Exception:
        pass
    return (True, st)

  def _invoke_with_cancel(
      self,
      cfg_copy: dict[str, Any],
      sys_prompt: str,
      usr_prompt: str,
      *,
      job_id: int,
      cancel_event: threading.Event,
  ) -> dict[str, str]:
    def _register_abort(fn: Callable[[], None]) -> None:
      call_now = False
      with self._lock:
        if job_id != self._job_id or cancel_event.is_set():
          call_now = True
        else:
          self._abort_fns.append(fn)
      if call_now:
        try:
          fn()
        except Exception:
          pass

    inv = self._ai_invoker
    if inv is invoke_ai_provider:
      return inv(
          cfg_copy,
          sys_prompt,
          usr_prompt,
          timeout=None,
          cancel_event=cancel_event,
          register_abort=_register_abort,
      )
    # Support custom test/injected invokers that optionally accept cancel_event / register_abort
    try:
      sig = inspect.signature(inv)
      extra_kw: dict[str, Any] = {}
      if "cancel_event" in sig.parameters:
        extra_kw["cancel_event"] = cancel_event
      if "register_abort" in sig.parameters:
        extra_kw["register_abort"] = _register_abort
      return inv(cfg_copy, sys_prompt, usr_prompt, **extra_kw)
    except (TypeError, ValueError):
      return inv(cfg_copy, sys_prompt, usr_prompt)

  def _execute_analysis(
      self,
      vault_snap: dict[str, Any],
      *,
      job_id: int,
      cancel_event: threading.Event,
      started_mono: float,
      preset: str,
      start_date: str | None,
      end_date: str | None,
      scope: dict[str, Any] | None,
      language: str,
      custom_instructions: str,
      anonymize_dollars: bool | None,
      aggregate_trades: bool = False,
  ) -> tuple[dict[str, Any], int | None]:
    with self._lock:
      if job_id != self._job_id or cancel_event.is_set():
        raise AICancelledError()
      cfg_copy = dict(self._cfg)
      self._progress_msg = "Computing quantitative trading & net-worth risk metrics..."

    eff_anon = bool(cfg_copy.get("anonymizeDollars", False)) if anonymize_dollars is None else bool(anonymize_dollars)
    eff_extra = custom_instructions.strip() or str(cfg_copy.get("customInstructions") or "").strip()
    metrics = compute_trading_analysis_metrics(
        vault_snap,
        preset=preset,
        start_date=start_date,
        end_date=end_date,
        scope=scope,
        aggregate_trades=bool(aggregate_trades),
    )
    if cancel_event.is_set():
      raise AICancelledError()
    sys_prompt, usr_prompt = build_ai_trading_prompt(
        metrics,
        language=language,
        anonymize_dollars=eff_anon,
        custom_instructions=eff_extra,
    )

    prov_lbl = str(cfg_copy.get("provider") or "AI")
    model_lbl = str(cfg_copy.get("model") or cfg_copy.get("cliCommand") or "")
    with self._lock:
      if job_id != self._job_id or cancel_event.is_set():
        raise AICancelledError()
      self._progress_msg = f"Generating AI trading analysis via {prov_lbl}{f' ({model_lbl})' if model_lbl else ''}..."

    ai_res = self._invoke_with_cancel(
        cfg_copy,
        sys_prompt,
        usr_prompt,
        job_id=job_id,
        cancel_event=cancel_event,
    )
    with self._lock:
      if job_id != self._job_id or cancel_event.is_set():
        raise AICancelledError()

    elapsed_sec = round(max(0.0, time.monotonic() - started_mono), 1)
    created_at = _now_iso()
    rep_lang = "zh" if str(language).lower().startswith("zh") else "en"
    rid_seed = (
        f"{created_at}|{time.time_ns()}|{rep_lang}|{metrics['period']['startDate']}|"
        f"{metrics['period']['endDate']}|{ai_res['provider']}"
    )
    report = {
        "id": "air_" + hashlib.sha1(rid_seed.encode("utf-8")).hexdigest()[:12],
        "createdAt": created_at,
        "elapsedSec": elapsed_sec,
        "provider": ai_res["provider"],
        "model": ai_res["model"],
        "language": rep_lang,
        "anonymized": eff_anon,
        "aggregatedTrades": bool(aggregate_trades),
        "ignoreAccountTypes": bool(aggregate_trades),
        "period": metrics["period"],
        "summary": {
            "totalRealizedPnl": metrics["performance"]["totalRealizedPnl"],
            "closedTrades": metrics["performance"]["closedTrades"],
            "winRatePct": metrics["performance"]["winRatePct"],
            "riskLevel": metrics["riskMetrics"]["riskLevel"],
            "riskScore": metrics["riskMetrics"]["riskScore"],
            "primaryStyle": metrics["styleAndBehavior"]["primaryStyle"],
            "totalNetWorth": metrics["netWorthContext"]["totalNetWorth"],
            "rawOrderCount": (metrics.get("aggregation") or {}).get("rawOrderCount", 0),
            "aggregatedTradeCount": (metrics.get("aggregation") or {}).get("aggregatedTradeCount", 0),
        },
        "markdown": ai_res["text"],
        "translations": {rep_lang: ai_res["text"]},
    }
    rev: int | None = None
    if self._on_report_saved:
      rev = self._on_report_saved(report)
    with self._lock:
      if job_id == self._job_id:
        self._last_report = report
        self._last_error = None
        self._last_elapsed_sec = elapsed_sec
        self._stopped_by_user = False
    return (report, rev)

  def analyze_sync(
      self,
      vault_snap: dict[str, Any],
      *,
      preset: str = "1M",
      start_date: str | None = None,
      end_date: str | None = None,
      scope: dict[str, Any] | None = None,
      language: str = "en",
      custom_instructions: str = "",
      anonymize_dollars: bool | None = None,
      aggregate_trades: bool = False,
  ) -> tuple[dict[str, Any], int | None]:
    with self._lock:
      if not self._is_ready_locked():
        raise ValueError("AI provider is not configured yet. Click 'AI Settings' to select Gemini, OpenAI, Claude, Ollama, or a local CLI.")
      self._job_id += 1
      job_id = self._job_id
      cancel_ev = threading.Event()
      started_mono = time.monotonic()
      self._cancel_event = cancel_ev
      self._abort_fns = []
      self._analyzing = True
      self._started_at = _now_iso()
      self._started_mono = started_mono
      self._last_elapsed_sec = 0.0
      self._stopped_by_user = False
      self._last_error = None
      self._progress_msg = "Starting trading analysis..."
    try:
      return self._execute_analysis(
          vault_snap,
          job_id=job_id,
          cancel_event=cancel_ev,
          started_mono=started_mono,
          preset=preset,
          start_date=start_date,
          end_date=end_date,
          scope=scope,
          language=language,
          custom_instructions=custom_instructions,
          anonymize_dollars=anonymize_dollars,
          aggregate_trades=bool(aggregate_trades),
      )
    except AICancelledError:
      raise
    except Exception as exc:
      with self._lock:
        if job_id == self._job_id:
          self._last_error = str(exc)
      raise
    finally:
      with self._lock:
        if job_id == self._job_id:
          self._analyzing = False
          self._started_mono = None
          self._progress_msg = ""
          self._abort_fns = []

  def start_analyze_async(
      self,
      vault_snap: dict[str, Any],
      *,
      preset: str = "1M",
      start_date: str | None = None,
      end_date: str | None = None,
      scope: dict[str, Any] | None = None,
      language: str = "en",
      custom_instructions: str = "",
      anonymize_dollars: bool | None = None,
      aggregate_trades: bool = False,
  ) -> tuple[bool, dict[str, Any]]:
    with self._lock:
      if not self._is_ready_locked():
        raise ValueError("AI provider is not configured yet. Click 'AI Settings' to select Gemini, OpenAI, Claude, Ollama, or a local CLI.")
      if self._analyzing:
        return (False, self.public_status())
      self._job_id += 1
      job_id = self._job_id
      cancel_ev = threading.Event()
      started_mono = time.monotonic()
      self._cancel_event = cancel_ev
      self._abort_fns = []
      self._analyzing = True
      self._started_at = _now_iso()
      self._started_mono = started_mono
      self._last_elapsed_sec = 0.0
      self._stopped_by_user = False
      self._last_error = None
      self._progress_msg = "Starting background AI trading analysis..."
      st = self.public_status()

    def _worker() -> None:
      try:
        self._execute_analysis(
            vault_snap,
            job_id=job_id,
            cancel_event=cancel_ev,
            started_mono=started_mono,
            preset=preset,
            start_date=start_date,
            end_date=end_date,
            scope=scope,
            language=language,
            custom_instructions=custom_instructions,
            anonymize_dollars=anonymize_dollars,
            aggregate_trades=bool(aggregate_trades),
        )
      except AICancelledError:
        pass
      except Exception as exc:
        with self._lock:
          if job_id == self._job_id and not cancel_ev.is_set():
            self._last_error = str(exc)
      finally:
        with self._lock:
          if job_id == self._job_id:
            self._analyzing = False
            self._started_mono = None
            self._progress_msg = ""
            self._abort_fns = []

    t = threading.Thread(target=_worker, name="mynetworth-ai-analysis", daemon=True)
    with self._lock:
      self._worker = t
    t.start()
    return (True, st)

  def _execute_translation(
      self,
      report: dict[str, Any],
      *,
      target_language: str,
      job_id: int,
      cancel_event: threading.Event,
      started_mono: float,
  ) -> tuple[dict[str, Any], int | None]:
    tgt = "zh" if str(target_language or "zh").strip().lower().startswith("zh") else "en"
    src_md = str(report.get("markdown") or "").strip()
    if not src_md:
      raise ValueError("Selected report has no text to translate.")
    rid = str(report.get("id") or "")
    with self._lock:
      if job_id != self._job_id or cancel_event.is_set():
        raise AICancelledError()
      cfg_copy = dict(self._cfg)
      prov_lbl = str(cfg_copy.get("provider") or "AI")
      model_lbl = str(cfg_copy.get("model") or cfg_copy.get("cliCommand") or "")
      self._progress_msg = (
          f"Translating report into {'Simplified Chinese' if tgt == 'zh' else 'English'} via {prov_lbl}"
          f"{f' ({model_lbl})' if model_lbl else ''}..."
      )

    sys_p, usr_p = build_ai_report_translation_prompt(src_md, target_language=tgt)
    ai_res = self._invoke_with_cancel(
        cfg_copy,
        sys_p,
        usr_p,
        job_id=job_id,
        cancel_event=cancel_event,
    )
    with self._lock:
      if job_id != self._job_id or cancel_event.is_set():
        raise AICancelledError()

    translated_md = ai_res["text"]
    elapsed_sec = round(max(0.0, time.monotonic() - started_mono), 1)
    updated_report = dict(report)
    tr_map = dict(updated_report.get("translations") or {}) if isinstance(updated_report.get("translations"), dict) else {}
    orig_lang = "zh" if str(updated_report.get("language") or "en").lower().startswith("zh") else "en"
    tr_map.setdefault(orig_lang, src_md)
    tr_map[tgt] = translated_md
    updated_report["translations"] = tr_map

    rev: int | None = None
    if self._on_translation_saved and rid:
      saved_rep, rev = self._on_translation_saved(rid, tgt, translated_md)
      if isinstance(saved_rep, dict):
        updated_report = saved_rep
    with self._lock:
      if job_id == self._job_id:
        self._last_report = updated_report
        self._last_error = None
        self._last_elapsed_sec = elapsed_sec
        self._stopped_by_user = False
    return (updated_report, rev)

  def translate_sync(
      self,
      report: dict[str, Any],
      *,
      target_language: str = "zh",
  ) -> tuple[dict[str, Any], int | None]:
    with self._lock:
      if not self._is_ready_locked():
        raise ValueError("AI provider is not configured yet. Click 'AI Settings' to select an AI provider.")
      self._job_id += 1
      job_id = self._job_id
      cancel_ev = threading.Event()
      started_mono = time.monotonic()
      self._cancel_event = cancel_ev
      self._abort_fns = []
      self._analyzing = True
      self._started_at = _now_iso()
      self._started_mono = started_mono
      self._last_elapsed_sec = 0.0
      self._stopped_by_user = False
      self._last_error = None
      self._progress_msg = "Starting report translation..."
    try:
      return self._execute_translation(
          report,
          target_language=target_language,
          job_id=job_id,
          cancel_event=cancel_ev,
          started_mono=started_mono,
      )
    except AICancelledError:
      raise
    except Exception as exc:
      with self._lock:
        if job_id == self._job_id:
          self._last_error = str(exc)
      raise
    finally:
      with self._lock:
        if job_id == self._job_id:
          self._analyzing = False
          self._started_mono = None
          self._progress_msg = ""
          self._abort_fns = []

  def start_translate_async(
      self,
      report: dict[str, Any],
      *,
      target_language: str = "zh",
  ) -> tuple[bool, dict[str, Any]]:
    with self._lock:
      if not self._is_ready_locked():
        raise ValueError("AI provider is not configured yet. Click 'AI Settings' to select an AI provider.")
      if self._analyzing:
        return (False, self.public_status())
      self._job_id += 1
      job_id = self._job_id
      cancel_ev = threading.Event()
      started_mono = time.monotonic()
      self._cancel_event = cancel_ev
      self._abort_fns = []
      self._analyzing = True
      self._started_at = _now_iso()
      self._started_mono = started_mono
      self._last_elapsed_sec = 0.0
      self._stopped_by_user = False
      self._last_error = None
      self._progress_msg = "Starting background report translation..."
      st = self.public_status()

    def _worker() -> None:
      try:
        self._execute_translation(
            report,
            target_language=target_language,
            job_id=job_id,
            cancel_event=cancel_ev,
            started_mono=started_mono,
        )
      except AICancelledError:
        pass
      except Exception as exc:
        with self._lock:
          if job_id == self._job_id and not cancel_ev.is_set():
            self._last_error = str(exc)
      finally:
        with self._lock:
          if job_id == self._job_id:
            self._analyzing = False
            self._started_mono = None
            self._progress_msg = ""
            self._abort_fns = []

    t = threading.Thread(target=_worker, name="mynetworth-ai-translate", daemon=True)
    with self._lock:
      self._worker = t
    t.start()
    return (True, st)
