"""Zero-dependency End-to-End Encrypted GitHub Sync for MyNetWorth.

Syncs Desktop and Android devices through a user-owned PRIVATE GitHub repository
using pure Python stdlib (`urllib.request`) with:
  1. Zero-knowledge client-side encryption (reusing `MNWENC1`: PBKDF2-HMAC-SHA256
     310,000 iterations + SHA-256-CTR + Encrypt-then-MAC HMAC-SHA256 from
     `py/gdrive_sync.py`). GitHub only ever stores opaque encrypted ciphertext.
  2. Strict Private-Repository Enforcement: refuses to read/write public repos so
     financial ciphertext is never accidentally pushed to a public code repo.
  3. Structured conflict-free multi-device merge (`merge_vaults_for_sync` +
     optional encrypted `merge_provider_configs`) with rolling local pre-merge
     safety backups in `backups/pre_github_sync_*.json`.
  4. Atomic Compare-And-Swap (CAS) via GitHub Contents API `sha` checking
     (retries automatically on HTTP 409 Conflict) + Git Blobs API fallback for
     encrypted vaults larger than 1 MiB (up to 100 MiB).
"""

from __future__ import annotations

import base64
import copy
import datetime as dt
import json
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Callable
import urllib.error
from urllib.parse import quote, urlencode
import urllib.request

from py.gdrive_sync import (
    DEFAULT_KDF_ITERATIONS,
    GDriveCryptoError,
    _is_vault_effectively_empty,
    decrypt_sync_payload,
    encrypt_sync_payload,
    ensure_sync_meta,
    merge_provider_configs,
    merge_vaults_for_sync,
)
from py.io_utils import write_json_atomic

GITHUB_API_BASE = "https://api.github.com"
DEFAULT_GITHUB_BRANCH = "main"
DEFAULT_GITHUB_FILE_PATH = "mynetworth_vault.enc"
GITHUB_BUNDLE_FORMAT = "mynetworth_github_sync_v1"
MAX_PRE_MERGE_BACKUPS = 5

_REPO_PART_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9_./-]{1,120}$")


class GitHubSyncError(Exception):
  """Raised when GitHub API or GitHub sync validation fails."""

  def __init__(self, message: str, *, status: int = 0) -> None:
    super().__init__(message)
    self.status = int(status or 0)


def _now_iso() -> str:
  return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_github_repo(raw: str, *, default_owner: str = "") -> tuple[str, str]:
  """Parse `owner/repo`, `https://github.com/owner/repo(.git)`, or bare `repo` (with default_owner)."""
  s = str(raw or "").strip()
  if not s:
    raise ValueError("GitHub repository (owner/repo) is required.")
  s = re.sub(r"^https?://(?:www\.)?github\.com/", "", s, flags=re.IGNORECASE)
  s = s.strip("/")
  if s.endswith(".git"):
    s = s[:-4]
  if "/" in s:
    parts = [p.strip() for p in s.split("/") if p.strip()]
    if len(parts) != 2:
      raise ValueError("Repository must be in 'owner/repo' format (e.g. myuser/mynetworth-vault).")
    owner, repo = parts[0], parts[1]
  else:
    if not default_owner:
      raise ValueError("Repository must include owner (e.g. myuser/mynetworth-vault).")
    owner, repo = default_owner.strip(), s
  if not _REPO_PART_RE.match(owner) or not _REPO_PART_RE.match(repo):
    raise ValueError(f"Invalid GitHub repository name: {owner}/{repo}")
  return (owner, repo)


def sanitize_github_file_path(raw: str) -> str:
  s = str(raw or DEFAULT_GITHUB_FILE_PATH).strip().lstrip("/")
  if not s:
    return DEFAULT_GITHUB_FILE_PATH
  parts = [p for p in s.split("/") if p not in ("", ".")]
  if not parts or any(p == ".." for p in parts):
    raise ValueError("Invalid encrypted file path in GitHub repository.")
  return "/".join(parts)


def _default_http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, str], bytes]:
  req = urllib.request.Request(url, data=body, headers=headers or {}, method=method.upper())
  try:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
      resp_headers = {k.lower(): v for k, v in resp.headers.items()}
      return (int(resp.status), resp_headers, resp.read())
  except urllib.error.HTTPError as exc:
    raw = b""
    try:
      raw = exc.read()
    except Exception:
      pass
    resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
    return (int(exc.code), resp_headers, raw)
  except urllib.error.URLError as exc:
    raise GitHubSyncError(f"Network error contacting GitHub: {exc.reason}") from exc
  except Exception as exc:
    raise GitHubSyncError(f"GitHub request error: {exc}") from exc


class GitHubContentsClient:
  """Minimal stdlib-only GitHub REST API v3 client for encrypted vault sync."""

  def __init__(
      self,
      *,
      api_base: str = GITHUB_API_BASE,
      http_requester: Callable[..., tuple[int, dict[str, str], bytes]] | None = None,
  ) -> None:
    self.api_base = api_base.rstrip("/")
    self._request = http_requester or _default_http_request

  def _headers(self, token: str, *, accept: str = "application/vnd.github+json") -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "MyNetWorth-EncryptedSync/1.0",
    }

  def _parse_error(self, status: int, body: bytes, fallback: str) -> GitHubSyncError:
    msg = fallback
    try:
      data = json.loads(body.decode("utf-8", errors="replace"))
      if isinstance(data, dict) and data.get("message"):
        msg = str(data["message"])
        errs = data.get("errors")
        if isinstance(errs, list) and errs and isinstance(errs[0], dict) and errs[0].get("message"):
          msg = f"{msg}: {errs[0]['message']}"
    except Exception:
      pass
    return GitHubSyncError(f"{msg} (HTTP {status})" if status else msg, status=status)

  def get_authenticated_user(self, token: str) -> dict[str, Any]:
    status, _, body = self._request(
        "GET",
        f"{self.api_base}/user",
        headers=self._headers(token),
        timeout=20.0,
    )
    if status < 200 or status >= 300:
      raise self._parse_error(status, body, "GitHub token verification failed")
    data = json.loads(body.decode("utf-8"))
    return {
        "login": str(data.get("login") or ""),
        "name": str(data.get("name") or ""),
    }

  def get_repo(self, token: str, owner: str, repo: str) -> dict[str, Any]:
    url = f"{self.api_base}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
    status, _, body = self._request("GET", url, headers=self._headers(token), timeout=20.0)
    if status == 404:
      raise GitHubSyncError(f"Repository '{owner}/{repo}' not found (or token lacks access).", status=404)
    if status < 200 or status >= 300:
      raise self._parse_error(status, body, f"Failed to inspect GitHub repository '{owner}/{repo}'")
    return json.loads(body.decode("utf-8"))

  def create_private_repo(self, token: str, repo_name: str, *, description: str = "") -> dict[str, Any]:
    payload = json.dumps({
        "name": repo_name,
        "private": True,
        "auto_init": True,
        "description": description or "End-to-end encrypted MyNetWorth sync vault (MNWENC1)",
    }, separators=(",", ":")).encode("utf-8")
    headers = self._headers(token)
    headers["Content-Type"] = "application/json"
    status, _, body = self._request(
        "POST",
        f"{self.api_base}/user/repos",
        headers=headers,
        body=payload,
        timeout=25.0,
    )
    if status < 200 or status >= 300:
      raise self._parse_error(status, body, f"Failed to create private GitHub repository '{repo_name}'")
    return json.loads(body.decode("utf-8"))

  def get_file_entry(
      self,
      token: str,
      owner: str,
      repo: str,
      file_path: str,
      *,
      branch: str = DEFAULT_GITHUB_BRANCH,
  ) -> dict[str, Any] | None:
    """Fetch file metadata (and inline base64 content if <= 1 MiB); returns None on HTTP 404."""
    enc_path = "/".join(quote(seg, safe="") for seg in file_path.split("/"))
    qs = urlencode({"ref": branch}) if branch else ""
    url = f"{self.api_base}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/contents/{enc_path}"
    if qs:
      url = f"{url}?{qs}"
    status, _, body = self._request("GET", url, headers=self._headers(token), timeout=30.0)
    if status == 404:
      return None
    if status < 200 or status >= 300:
      raise self._parse_error(status, body, f"Failed to read '{file_path}' from GitHub")
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, dict) or data.get("type") not in (None, "file"):
      raise GitHubSyncError(f"Path '{file_path}' in '{owner}/{repo}' is not a file.")
    return data

  def download_file_bytes(
      self,
      token: str,
      owner: str,
      repo: str,
      entry: dict[str, Any],
  ) -> bytes:
    """Decode inline base64 content or fetch via Git Blobs API for files > 1 MiB (up to 100 MiB)."""
    b64 = str(entry.get("content") or "").strip()
    enc = str(entry.get("encoding") or "").lower()
    if b64 and (enc in ("", "base64")):
      try:
        return base64.b64decode(b64)
      except Exception:
        pass
    sha = str(entry.get("sha") or "").strip()
    if not sha:
      raise GitHubSyncError("GitHub file entry missing both content and blob sha.")
    url = f"{self.api_base}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/git/blobs/{quote(sha, safe='')}"
    status, _, body = self._request("GET", url, headers=self._headers(token), timeout=60.0)
    if status < 200 or status >= 300:
      raise self._parse_error(status, body, "Failed to download encrypted vault blob from GitHub")
    blob_obj = json.loads(body.decode("utf-8"))
    blob_b64 = str(blob_obj.get("content") or "").strip()
    if not blob_b64:
      raise GitHubSyncError("GitHub blob response contained no content.")
    return base64.b64decode(blob_b64)

  def put_file_bytes(
      self,
      token: str,
      owner: str,
      repo: str,
      file_path: str,
      data: bytes,
      *,
      branch: str = DEFAULT_GITHUB_BRANCH,
      sha: str | None = None,
      message: str = "Update encrypted MyNetWorth vault",
  ) -> dict[str, Any]:
    enc_path = "/".join(quote(seg, safe="") for seg in file_path.split("/"))
    url = f"{self.api_base}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/contents/{enc_path}"
    body_obj: dict[str, Any] = {
        "message": message,
        "content": base64.b64encode(data).decode("ascii"),
        "branch": branch or DEFAULT_GITHUB_BRANCH,
    }
    if sha:
      body_obj["sha"] = sha
    headers = self._headers(token)
    headers["Content-Type"] = "application/json"
    status, _, resp_body = self._request(
        "PUT",
        url,
        headers=headers,
        body=json.dumps(body_obj, separators=(",", ":")).encode("utf-8"),
        timeout=60.0,
    )
    if status < 200 or status >= 300:
      raise self._parse_error(status, resp_body, "Failed to upload encrypted vault to GitHub")
    return json.loads(resp_body.decode("utf-8"))

  def delete_file(
      self,
      token: str,
      owner: str,
      repo: str,
      file_path: str,
      *,
      sha: str,
      branch: str = DEFAULT_GITHUB_BRANCH,
      message: str = "Delete encrypted MyNetWorth sync file",
  ) -> None:
    enc_path = "/".join(quote(seg, safe="") for seg in file_path.split("/"))
    url = f"{self.api_base}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/contents/{enc_path}"
    body_obj = {
        "message": message,
        "sha": sha,
        "branch": branch or DEFAULT_GITHUB_BRANCH,
    }
    headers = self._headers(token)
    headers["Content-Type"] = "application/json"
    status, _, resp_body = self._request(
        "DELETE",
        url,
        headers=headers,
        body=json.dumps(body_obj, separators=(",", ":")).encode("utf-8"),
        timeout=25.0,
    )
    if status not in (200, 204, 404):
      raise self._parse_error(status, resp_body, "Failed to delete remote sync file on GitHub")


# ---------------------------------------------------------------------------
# GitHubSyncManager
# ---------------------------------------------------------------------------

class GitHubSyncManager:
  """Manages local 0600 GitHub sync credentials, private-repo guard, CAS merge loop & scheduler."""

  def __init__(
      self,
      *,
      config_path: Path,
      vault_store: Any,
      backup_dir: Path | None = None,
      client: GitHubContentsClient | None = None,
      config_providers: dict[str, Any] | None = None,
      kdf_iterations: int = DEFAULT_KDF_ITERATIONS,
      debounce_sec: float = 8.0,
      android_mode: bool = False,
  ) -> None:
    self.config_path = config_path.resolve()
    self._store = vault_store
    self._backup_dir = (backup_dir or (self.config_path.parent / "backups")).resolve()
    self._client = client or GitHubContentsClient()
    self._config_providers = config_providers or {}
    self._kdf_iterations = int(kdf_iterations)
    self._debounce_sec = max(0.05, float(debounce_sec))
    self._android_mode = bool(android_mode)

    self._lock = threading.RLock()
    self._cfg: dict[str, Any] = self._default_cfg()
    self._load_locked()

    self._syncing = False
    self._sync_progress: dict[str, Any] | None = None
    self._last_error: str | None = None
    self._last_summary: dict[str, Any] | None = None
    self._last_trigger: str = ""
    self._consecutive_errors = 0
    self._next_auto_sync_at: str | None = None
    self._next_auto_ts: float | None = None

    self._auto_stop = threading.Event()
    self._auto_wake = threading.Event()
    self._auto_thread: threading.Thread | None = None
    self._debounce_timer: threading.Timer | None = None
    self._suppress_local_notify = False
    self._on_vault_merged: Callable[[], None] | None = None

  def set_on_vault_merged(self, cb: Callable[[], None] | None) -> None:
    self._on_vault_merged = cb

  def _default_cfg(self) -> dict[str, Any]:
    return {
        "deviceId": f"mnw_gh_{secrets.token_hex(6)}",
        "owner": "",
        "repo": "",
        "branch": DEFAULT_GITHUB_BRANCH,
        "filePath": DEFAULT_GITHUB_FILE_PATH,
        "token": "",
        "passphrase": "",
        "userLogin": "",
        "repoPrivate": False,
        "remoteSha": "",
        "remoteCommitSha": "",
        "remoteSize": 0,
        "remoteFileExists": False,
        "lastSyncedLocalRev": 0,
        "lastSyncAt": None,
        "autoSyncMinutes": 15,
        "syncOnEdit": True,
        "syncConfigs": False,
        "updatedAt": None,
    }

  def _load_locked(self) -> None:
    if not self.config_path.is_file():
      self._cfg = self._default_cfg()
      return
    try:
      raw = json.loads(self.config_path.read_text(encoding="utf-8"))
      if isinstance(raw, dict):
        base = self._default_cfg()
        base.update(raw)
        if not base.get("deviceId"):
          base["deviceId"] = f"mnw_gh_{secrets.token_hex(6)}"
        self._cfg = base
    except Exception:
      self._cfg = self._default_cfg()

  def _save_locked(self) -> None:
    self._cfg["updatedAt"] = _now_iso()
    write_json_atomic(self.config_path, self._cfg, mode=0o600, fsync=True)

  def public_status(self) -> dict[str, Any]:
    """Return UI-safe status with PAT token & encryption passphrase strictly redacted."""
    with self._lock:
      c = self._cfg
      owner = str(c.get("owner") or "").strip()
      repo = str(c.get("repo") or "").strip()
      has_repo = bool(owner and repo)
      has_token = bool(str(c.get("token") or "").strip())
      has_pass = bool(str(c.get("passphrase") or ""))
      repo_priv = bool(c.get("repoPrivate"))
      ready = bool(has_repo and has_token and has_pass and repo_priv)
      local_empty = True
      try:
        _, cur_v = self._store.snapshot()
        local_empty = _is_vault_effectively_empty(cur_v)
      except Exception:
        local_empty = True
      return {
          "deviceId": str(c.get("deviceId") or ""),
          "configured": bool(has_repo and has_token),
          "owner": owner,
          "repo": repo,
          "fullRepo": f"{owner}/{repo}" if has_repo else "",
          "branch": str(c.get("branch") or DEFAULT_GITHUB_BRANCH),
          "filePath": str(c.get("filePath") or DEFAULT_GITHUB_FILE_PATH),
          "hasToken": has_token,
          "hasPassphrase": has_pass,
          "repoPrivate": repo_priv,
          "ready": ready,
          "userLogin": str(c.get("userLogin") or ""),
          "remoteSha": str(c.get("remoteSha") or ""),
          "remoteCommitSha": str(c.get("remoteCommitSha") or ""),
          "remoteSize": int(c.get("remoteSize") or 0),
          "remoteExists": bool(c.get("remoteFileExists") or c.get("remoteSha")),
          "localIsEmptyOrDemo": bool(local_empty),
          "autoSyncMinutes": int(c.get("autoSyncMinutes") or 0),
          "syncOnEdit": bool(c.get("syncOnEdit", True)),
          "syncConfigs": bool(c.get("syncConfigs", False)),
          "lastSyncAt": c.get("lastSyncAt"),
          "nextAutoSyncAt": self._next_auto_sync_at if ready else None,
          "syncing": bool(self._syncing),
          "syncProgress": copy.deepcopy(self._sync_progress),
          "lastError": self._last_error,
          "lastSummary": copy.deepcopy(self._last_summary),
          "lastTrigger": self._last_trigger,
          "consecutiveErrors": self._consecutive_errors,
      }

  def configure(
      self,
      *,
      repo: Any = None,
      branch: Any = None,
      file_path: Any = None,
      token: Any = None,
      passphrase: Any = None,
      auto_sync_minutes: Any = None,
      sync_on_edit: Any = None,
      sync_configs: Any = None,
      create_if_missing: bool = False,
  ) -> dict[str, Any]:
    """Validate & save GitHub sync settings (verifying token + private repo against GitHub API)."""
    with self._lock:
      eff_token = str(token).strip() if (token is not None and str(token).strip()) else str(self._cfg.get("token") or "").strip()
      prev_owner = str(self._cfg.get("owner") or "").strip()
      prev_repo = str(self._cfg.get("repo") or "").strip()
      prev_login = str(self._cfg.get("userLogin") or "").strip()
      eff_branch = str(branch).strip() if (branch is not None and str(branch).strip()) else str(self._cfg.get("branch") or DEFAULT_GITHUB_BRANCH)
      eff_path = sanitize_github_file_path(file_path if file_path is not None else str(self._cfg.get("filePath") or DEFAULT_GITHUB_FILE_PATH))

    if not _BRANCH_RE.match(eff_branch):
      raise ValueError(f"Invalid GitHub branch name: {eff_branch}")

    if passphrase is not None and str(passphrase):
      if len(str(passphrase)) < 6:
        raise ValueError("Encryption passphrase must be at least 6 characters.")

    verify_remote = any(x is not None for x in (repo, token)) or create_if_missing
    user_login = prev_login
    owner, repo_name = prev_owner, prev_repo
    repo_private = bool(self._cfg.get("repoPrivate"))
    created_repo = False

    if verify_remote:
      if not eff_token:
        raise ValueError("GitHub Personal Access Token (PAT) is required.")
      u_info = self._client.get_authenticated_user(eff_token)
      user_login = str(u_info.get("login") or prev_login or "").strip()

      raw_repo = str(repo).strip() if (repo is not None and str(repo).strip()) else (f"{prev_owner}/{prev_repo}" if prev_owner and prev_repo else "")
      owner, repo_name = parse_github_repo(raw_repo, default_owner=user_login)

      try:
        r_info = self._client.get_repo(eff_token, owner, repo_name)
      except GitHubSyncError as exc:
        if exc.status == 404 and create_if_missing:
          if user_login and owner.lower() != user_login.lower():
            raise GitHubSyncError(
                f"Auto-creating a private repo only supports your own account ({user_login}/{repo_name})."
            ) from exc
          r_info = self._client.create_private_repo(eff_token, repo_name)
          created_repo = True
          if r_info.get("default_branch") and branch is None:
            eff_branch = str(r_info["default_branch"])
        else:
          raise

      if not bool(r_info.get("private")):
        raise GitHubSyncError(
            f"Refusing to sync to PUBLIC repository '{owner}/{repo_name}'! Please use a PRIVATE GitHub repository (or click 'Create Private Repo').",
            status=400,
        )
      repo_private = True
      if r_info.get("default_branch") and not branch and not prev_repo:
        eff_branch = str(r_info["default_branch"])

    # Read-only probe to check if an encrypted vault already exists on GitHub
    remote_exists_probe: bool | None = None
    remote_size_probe: int | None = None
    if verify_remote or file_path is not None or branch is not None:
      if owner and repo_name and eff_token and repo_private:
        try:
          probe_entry = self._client.get_file_entry(
              eff_token, owner, repo_name, eff_path, branch=eff_branch
          )
          remote_exists_probe = probe_entry is not None
          remote_size_probe = int(probe_entry.get("size") or 0) if probe_entry else 0
        except Exception:
          remote_exists_probe = None

    with self._lock:
      if verify_remote:
        switched = (owner != self._cfg.get("owner")) or (repo_name != self._cfg.get("repo"))
        self._cfg["owner"] = owner
        self._cfg["repo"] = repo_name
        self._cfg["token"] = eff_token
        self._cfg["userLogin"] = user_login
        self._cfg["repoPrivate"] = repo_private
        if switched:
          self._cfg["remoteSha"] = ""
          self._cfg["remoteCommitSha"] = ""
          self._cfg["remoteSize"] = 0
          self._cfg["remoteFileExists"] = False
          self._cfg["lastSyncedLocalRev"] = 0
          self._cfg["lastSyncAt"] = None
      if remote_exists_probe is not None:
        self._cfg["remoteFileExists"] = bool(remote_exists_probe)
        if remote_size_probe is not None and not self._cfg.get("remoteSha"):
          self._cfg["remoteSize"] = int(remote_size_probe)
      self._cfg["branch"] = eff_branch
      self._cfg["filePath"] = eff_path
      if passphrase is not None and str(passphrase):
        self._cfg["passphrase"] = str(passphrase)
        self._last_error = None
      if auto_sync_minutes is not None:
        self._cfg["autoSyncMinutes"] = max(0, min(1440, int(auto_sync_minutes)))
      if sync_on_edit is not None:
        self._cfg["syncOnEdit"] = bool(sync_on_edit)
      if sync_configs is not None:
        self._cfg["syncConfigs"] = bool(sync_configs)
      self._last_error = None
      self._consecutive_errors = 0
      self._save_locked()
      self._schedule_next_auto_locked(failed=False)
      self._auto_wake.set()
      st = self.public_status()
      st["createdRepo"] = created_repo
      return st

  def _set_progress(self, phase: str, message: str, percent: int) -> None:
    with self._lock:
      self._sync_progress = {
          "phase": phase,
          "message": message,
          "percent": max(0, min(100, int(percent))),
          "updatedAt": _now_iso(),
      }

  def _write_pre_merge_backup(self, vault_snap: dict[str, Any]) -> None:
    try:
      if _is_vault_effectively_empty(vault_snap):
        return
      self._backup_dir.mkdir(parents=True, exist_ok=True)
      stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
      dst = self._backup_dir / f"pre_github_sync_{stamp}.json"
      write_json_atomic(dst, vault_snap, indent=None, sort_keys=False, mode=0o600, fsync=False)
      existing = sorted(
          self._backup_dir.glob("pre_github_sync_*.json"),
          key=lambda p: p.stat().st_mtime,
          reverse=True,
      )
      for old_p in existing[MAX_PRE_MERGE_BACKUPS:]:
        try:
          old_p.unlink()
        except OSError:
          pass
    except Exception:
      pass

  def _collect_local_provider_configs(self) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("snaptrade", "plaid", "ai"):
      mgr = self._config_providers.get(key)
      if mgr is not None and hasattr(mgr, "export_raw_config"):
        try:
          cfg = mgr.export_raw_config()
          if isinstance(cfg, dict) and cfg:
            out[key] = cfg
        except Exception:
          pass
    return out

  def _apply_merged_provider_configs(self, merged_cfgs: dict[str, Any], keys: list[str]) -> None:
    for key in keys:
      mgr = self._config_providers.get(key)
      cfg = merged_cfgs.get(key)
      if mgr is not None and isinstance(cfg, dict) and hasattr(mgr, "import_raw_config"):
        try:
          mgr.import_raw_config(cfg)
        except Exception:
          pass

  def sync_now(
      self,
      *,
      force: bool = False,
      mode: str = "merge",
      trigger: str = "manual",
  ) -> tuple[dict[str, Any], int]:
    """Execute atomic Pull -> Decrypt -> Merge (or Pull-Override) -> Encrypt -> SHA-guarded PUT cycle.

    `mode="merge"` (default): conflict-free two-way merge; if local is empty/demo and remote exists,
    adopts remote verbatim without writing anything back to GitHub.
    `mode="pull_override"`: read-only pull from GitHub that unconditionally overrides ALL local vault
    data, settings (and synced provider configs if enabled) from GitHub without modifying GitHub.
    `trigger`: `"manual"` | `"local_change"` | `"auto"` (controls silent background UX).
    """
    eff_mode = str(mode or "merge").strip().lower()
    if eff_mode not in ("merge", "pull_override"):
      raise ValueError(f"Unsupported GitHub sync mode: {mode}")
    is_pull_override = eff_mode == "pull_override"
    eff_trigger = str(trigger or "manual").strip().lower()
    if eff_trigger not in ("manual", "local_change", "auto"):
      eff_trigger = "manual"

    with self._lock:
      if self._syncing:
        raise ValueError("GitHub sync is already in progress.")
      owner = str(self._cfg.get("owner") or "").strip()
      repo = str(self._cfg.get("repo") or "").strip()
      branch = str(self._cfg.get("branch") or DEFAULT_GITHUB_BRANCH).strip()
      file_path = sanitize_github_file_path(str(self._cfg.get("filePath") or DEFAULT_GITHUB_FILE_PATH))
      token = str(self._cfg.get("token") or "").strip()
      passphrase = str(self._cfg.get("passphrase") or "")
      repo_priv = bool(self._cfg.get("repoPrivate"))
      device_id = str(self._cfg.get("deviceId") or "")
      sync_configs = bool(self._cfg.get("syncConfigs", False))
      prev_sha = str(self._cfg.get("remoteSha") or "")
      prev_local_rev = int(self._cfg.get("lastSyncedLocalRev") or 0)
      if not owner or not repo or not token:
        raise ValueError("Configure your private GitHub repository and Personal Access Token first.")
      if not repo_priv:
        raise GitHubSyncError("GitHub repository must be verified as PRIVATE before syncing.")
      if not passphrase:
        raise ValueError("Set your Encryption Passphrase before syncing with GitHub.")
      self._syncing = True
      self._last_trigger = eff_trigger
      self._last_error = None
      self._sync_progress = {
          "phase": "check",
          "message": (
              f"Fetching GitHub vault from {owner}/{repo} to override local…"
              if is_pull_override
              else f"Checking {owner}/{repo} on GitHub…"
          ),
          "percent": 15,
          "updatedAt": _now_iso(),
      }

    try:
      max_attempts = 3
      final_summary: dict[str, Any] = {}
      final_rev = int(self._store.rev())

      for attempt in range(1, max_attempts + 1):
        self._set_progress("check", f"Checking encrypted vault in {owner}/{repo}…", 20)
        entry = self._client.get_file_entry(token, owner, repo, file_path, branch=branch)
        remote_sha = str(entry.get("sha") or "") if entry else ""
        local_rev_before, local_vault = self._store.snapshot()
        ensure_sync_meta(local_vault, device_id=device_id)

        if is_pull_override and entry is None:
          raise GitHubSyncError(
              f"No encrypted vault file '{file_path}' exists in {owner}/{repo} ({branch}) yet — nothing to pull.",
              status=404,
          )

        if not is_pull_override and entry is None and bool(local_vault.get("isDemo")):
          raise GitHubSyncError(
              "Local vault only contains sample demo data — refusing to upload sample data to GitHub. Check your repo/branch/file path or import real accounts first.",
              status=400,
          )

        # Fast path: neither remote SHA nor local rev changed since last sync
        if (
            not force
            and not is_pull_override
            and attempt == 1
            and entry is not None
            and remote_sha
            and prev_sha
            and remote_sha == prev_sha
            and prev_local_rev > 0
            and local_rev_before == prev_local_rev
        ):
          final_summary = {
              "mode": "up_to_date",
              "action": "up_to_date",
              "fullRepo": f"{owner}/{repo}",
              "accountsCount": len(local_vault.get("accounts") or {}),
              "positionsCount": len(local_vault.get("positions") or []),
              "transactionsCount": len(local_vault.get("transactions") or []),
              "fixedAssetsCount": len(local_vault.get("fixedAssets") or []),
              "localChanged": False,
              "remoteChanged": False,
              "uploaded": False,
              "trigger": eff_trigger,
              "attempts": attempt,
          }
          final_rev = local_rev_before
          with self._lock:
            self._cfg["lastSyncAt"] = _now_iso()
            self._last_summary = copy.deepcopy(final_summary)
            self._last_error = None
            self._save_locked()
          break

        remote_vault: dict[str, Any] | None = None
        remote_cfgs: dict[str, Any] = {}
        if entry is not None:
          self._set_progress("download", "Downloading & decrypting GitHub vault…", 42)
          cipher_bytes = self._client.download_file_bytes(token, owner, repo, entry)
          remote_bundle = decrypt_sync_payload(cipher_bytes, passphrase)
          remote_vault = remote_bundle.get("vault") if isinstance(remote_bundle.get("vault"), dict) else remote_bundle
          if isinstance(remote_bundle.get("configs"), dict):
            remote_cfgs = remote_bundle["configs"]

        self._set_progress(
            "merge",
            "Replacing local data & settings from GitHub…" if is_pull_override else "Merging multi-device changes conflict-free…",
            62,
        )
        if remote_vault is not None:
          if is_pull_override and _is_vault_effectively_empty(remote_vault):
            raise GitHubSyncError(
                "GitHub vault file is empty or contains sample data — refusing to wipe local data.",
                status=400,
            )
          merged_vault, merge_summary = merge_vaults_for_sync(
              local_vault, remote_vault, device_id=device_id, mode=eff_mode
          )
        else:
          merged_vault = copy.deepcopy(local_vault)
          ensure_sync_meta(merged_vault, device_id=device_id)
          merge_summary = {
              "mode": "initial_upload",
              "accountsCount": len(merged_vault.get("accounts") or {}),
              "positionsCount": len(merged_vault.get("positions") or []),
              "transactionsCount": len(merged_vault.get("transactions") or []),
              "fixedAssetsCount": len(merged_vault.get("fixedAssets") or []),
              "overridesMerged": 0,
              "localChanged": False,
              "remoteChanged": True,
          }

        merged_cfgs: dict[str, Any] = {}
        updated_cfg_keys: list[str] = []
        configs_remote_changed = False
        if sync_configs:
          local_cfgs = self._collect_local_provider_configs()
          merged_cfgs, updated_cfg_keys = merge_provider_configs(
              local_cfgs, remote_cfgs, override_local=is_pull_override
          )
          if is_pull_override:
            configs_remote_changed = False
          elif merge_summary.get("mode") == "adopted_remote" and not local_cfgs:
            configs_remote_changed = False
          else:
            configs_remote_changed = merged_cfgs != remote_cfgs

        # If local vault changed concurrently while downloading, restart loop cleanly
        if self._store.rev() != local_rev_before and attempt < max_attempts:
          continue

        final_rev = local_rev_before
        if merge_summary.get("localChanged"):
          self._write_pre_merge_backup(local_vault)
          self._suppress_local_notify = True
          try:
            final_rev = int(self._store.apply_cloud_merged_vault(merged_vault))
          finally:
            self._suppress_local_notify = False
          if callable(self._on_vault_merged):
            try:
              self._on_vault_merged()
            except Exception:
              pass

        if updated_cfg_keys:
          self._apply_merged_provider_configs(merged_cfgs, updated_cfg_keys)

        need_upload = (
            False
            if is_pull_override
            else (
                entry is None
                or bool(merge_summary.get("remoteChanged"))
                or configs_remote_changed
            )
        )

        new_sha = remote_sha
        new_commit_sha = str(self._cfg.get("remoteCommitSha") or "")
        new_size = int(entry.get("size") or 0) if entry else 0

        if need_upload:
          self._set_progress("upload", f"Encrypting & pushing commit to {owner}/{repo}…", 82)
          out_bundle: dict[str, Any] = {
              "format": GITHUB_BUNDLE_FORMAT,
              "deviceId": device_id,
              "syncedAt": _now_iso(),
              "vault": merged_vault,
          }
          if sync_configs and merged_cfgs:
            out_bundle["configs"] = merged_cfgs
          encrypted_bytes = encrypt_sync_payload(
              out_bundle, passphrase, kdf_iterations=self._kdf_iterations
          )
          dev_tag = "android" if self._android_mode else "desktop"
          try:
            put_res = self._client.put_file_bytes(
                token,
                owner,
                repo,
                file_path,
                encrypted_bytes,
                branch=branch,
                sha=remote_sha or None,
                message=f"Encrypted vault sync ({dev_tag}, {_now_iso()})",
            )
          except GitHubSyncError as exc:
            # HTTP 409 Conflict (or 422 sha mismatch): another device pushed concurrently -> re-pull & re-merge!
            if exc.status in (409, 422) and attempt < max_attempts:
              self._set_progress("retry", "Concurrent push detected on GitHub — re-merging…", 50)
              continue
            raise
          content_obj = put_res.get("content") if isinstance(put_res.get("content"), dict) else {}
          commit_obj = put_res.get("commit") if isinstance(put_res.get("commit"), dict) else {}
          new_sha = str(content_obj.get("sha") or new_sha)
          new_commit_sha = str(commit_obj.get("sha") or new_commit_sha)
          new_size = int(content_obj.get("size") or len(encrypted_bytes))

        action = (
            "pulled_override"
            if is_pull_override
            else (
                "initial_upload"
                if entry is None
                else (
                    "merged_both"
                    if (merge_summary.get("localChanged") and need_upload)
                    else ("pulled" if merge_summary.get("localChanged") else ("pushed" if need_upload else "up_to_date"))
                )
            )
        )
        final_summary = dict(merge_summary)
        final_summary.update({
            "action": action,
            "fullRepo": f"{owner}/{repo}",
            "uploaded": bool(need_upload),
            "configsUpdated": updated_cfg_keys,
            "trigger": eff_trigger,
            "attempts": attempt,
        })

        with self._lock:
          self._cfg["remoteSha"] = new_sha
          self._cfg["remoteCommitSha"] = new_commit_sha
          self._cfg["remoteSize"] = new_size
          self._cfg["remoteFileExists"] = bool(new_sha)
          self._cfg["lastSyncedLocalRev"] = int(final_rev)
          self._cfg["lastSyncAt"] = _now_iso()
          self._last_summary = copy.deepcopy(final_summary)
          self._last_error = None
          self._consecutive_errors = 0
          self._save_locked()
          self._schedule_next_auto_locked(failed=False)
        break

      self._set_progress(
          "done",
          "Replaced local data & settings from GitHub." if is_pull_override else "GitHub encrypted sync complete.",
          100,
      )
      return (final_summary, final_rev)
    except Exception as exc:
      with self._lock:
        self._consecutive_errors += 1
        self._last_error = str(exc) or exc.__class__.__name__
        self._schedule_next_auto_locked(failed=True)
      raise
    finally:
      with self._lock:
        self._syncing = False

  def start_sync_async(
      self,
      *,
      force: bool = False,
      mode: str = "merge",
      trigger: str = "manual",
  ) -> tuple[bool, dict[str, Any]]:
    eff_mode = str(mode or "merge").strip().lower()
    if eff_mode not in ("merge", "pull_override"):
      raise ValueError(f"Unsupported GitHub sync mode: {mode}")
    eff_trigger = str(trigger or "manual").strip().lower()
    if eff_trigger not in ("manual", "local_change", "auto"):
      eff_trigger = "manual"
    with self._lock:
      if self._syncing:
        return (False, self.public_status())
      if not (self._cfg.get("owner") and self._cfg.get("repo") and self._cfg.get("token") and self._cfg.get("repoPrivate")):
        raise ValueError("Configure and verify your private GitHub repository first.")
      if not str(self._cfg.get("passphrase") or ""):
        raise ValueError("Set your Encryption Passphrase before syncing with GitHub.")

    def _runner() -> None:
      try:
        self.sync_now(force=force, mode=eff_mode, trigger=eff_trigger)
      except Exception:
        pass

    t = threading.Thread(target=_runner, name="mynetworth-github-sync", daemon=True)
    t.start()
    time.sleep(0.02)
    return (True, self.public_status())

  def notify_local_change(self) -> None:
    if self._suppress_local_notify:
      return
    with self._lock:
      c = self._cfg
      # Never trigger an automatic edit-debounced push before the user completes
      # their initial sync choice (Use GitHub Data vs Two-Way Sync).
      ready = bool(
          c.get("owner") and c.get("repo") and c.get("token") and c.get("repoPrivate")
          and str(c.get("passphrase") or "")
          and bool(c.get("syncOnEdit", True))
          and bool(c.get("lastSyncAt"))
      )
      if not ready or self._auto_stop.is_set():
        return
      if self._debounce_timer is not None:
        self._debounce_timer.cancel()

      def _fire() -> None:
        try:
          with self._lock:
            self._debounce_timer = None
          if not self._auto_stop.is_set():
            self.start_sync_async(force=False, trigger="local_change")
        except Exception:
          pass

      timer = threading.Timer(self._debounce_sec, _fire)
      timer.daemon = True
      timer.name = "mynetworth-github-debounce"
      self._debounce_timer = timer
      timer.start()

  def disconnect(self, *, delete_remote: bool = False) -> dict[str, Any]:
    if delete_remote:
      try:
        with self._lock:
          owner = str(self._cfg.get("owner") or "")
          repo = str(self._cfg.get("repo") or "")
          branch = str(self._cfg.get("branch") or DEFAULT_GITHUB_BRANCH)
          fpath = sanitize_github_file_path(str(self._cfg.get("filePath") or DEFAULT_GITHUB_FILE_PATH))
          tok = str(self._cfg.get("token") or "")
        if owner and repo and tok:
          entry = self._client.get_file_entry(tok, owner, repo, fpath, branch=branch)
          if entry and entry.get("sha"):
            self._client.delete_file(tok, owner, repo, fpath, sha=str(entry["sha"]), branch=branch)
      except Exception:
        pass

    with self._lock:
      if self._debounce_timer is not None:
        self._debounce_timer.cancel()
        self._debounce_timer = None
      self._last_error = None
      self._last_summary = None
      self._last_trigger = ""
      self._sync_progress = None
      self._consecutive_errors = 0
      self._next_auto_sync_at = None
      self._next_auto_ts = None
      dev_id = str(self._cfg.get("deviceId") or "")
      self._cfg = self._default_cfg()
      if dev_id:
        self._cfg["deviceId"] = dev_id
      if self.config_path.is_file():
        try:
          self.config_path.unlink()
        except OSError:
          pass
      return self.public_status()

  def export_raw_config(self) -> dict[str, Any] | None:
    with self._lock:
      if not (self._cfg.get("owner") and self._cfg.get("repo") and self._cfg.get("token")):
        return None
      return copy.deepcopy(self._cfg)

  def import_raw_config(self, raw_cfg: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw_cfg, dict):
      raise ValueError("Invalid githubSyncConfig object.")
    with self._lock:
      base = self._default_cfg()
      base.update(raw_cfg)
      if self._cfg.get("deviceId"):
        base["deviceId"] = self._cfg["deviceId"]
      self._cfg = base
      self._last_error = None
      self._save_locked()
      self._schedule_next_auto_locked(failed=False)
      self._auto_wake.set()
      return self.public_status()

  def _schedule_next_auto_locked(self, *, failed: bool = False) -> None:
    c = self._cfg
    mins = int(c.get("autoSyncMinutes") or 0)
    # Wait until the user completes their first explicit sync (Use GitHub Data vs Two-Way Sync)
    # before arming periodic background auto-sync on a freshly configured device.
    ready = bool(
        c.get("owner") and c.get("repo") and c.get("token") and c.get("repoPrivate")
        and str(c.get("passphrase") or "")
        and bool(c.get("lastSyncAt"))
    )
    if not ready or mins <= 0:
      self._next_auto_ts = None
      self._next_auto_sync_at = None
      return
    now = time.time()
    if failed:
      delay = min(float(mins * 60), max(30.0, 30.0 * (2 ** min(4, max(0, self._consecutive_errors - 1)))))
    else:
      delay = float(mins * 60)
    self._next_auto_ts = now + delay
    self._next_auto_sync_at = dt.datetime.fromtimestamp(
        self._next_auto_ts, dt.timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")

  def start_auto_sync(self, *, initial_pull: bool = True) -> None:
    with self._lock:
      if self._auto_thread and self._auto_thread.is_alive():
        return
      self._auto_stop.clear()
      self._auto_wake.clear()
      self._schedule_next_auto_locked(failed=False)
      c = self._cfg
      ready = bool(
          c.get("owner") and c.get("repo") and c.get("token") and c.get("repoPrivate")
          and str(c.get("passphrase") or "")
          and bool(c.get("lastSyncAt"))
      )
      if initial_pull and ready:
        self._next_auto_ts = time.time() + 3.0
        self._next_auto_sync_at = dt.datetime.fromtimestamp(
            self._next_auto_ts, dt.timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
      t = threading.Thread(
          target=self._auto_sync_loop,
          name="mynetworth-github-autosync",
          daemon=True,
      )
      self._auto_thread = t
      t.start()

  def stop_auto_sync(self) -> None:
    self._auto_stop.set()
    self._auto_wake.set()
    with self._lock:
      if self._debounce_timer is not None:
        self._debounce_timer.cancel()
        self._debounce_timer = None
      t = self._auto_thread
      self._auto_thread = None
    if t and t.is_alive():
      t.join(timeout=2.0)

  def _auto_sync_loop(self) -> None:
    while not self._auto_stop.is_set():
      with self._lock:
        nxt = self._next_auto_ts
        mins = int(self._cfg.get("autoSyncMinutes") or 0)
        c = self._cfg
        ready = bool(
            c.get("owner") and c.get("repo") and c.get("token") and c.get("repoPrivate")
            and str(c.get("passphrase") or "")
            and bool(c.get("lastSyncAt"))
        )
      if not ready or mins <= 0 or nxt is None:
        self._auto_wake.wait(timeout=10.0)
        self._auto_wake.clear()
        continue
      now = time.time()
      if now >= nxt:
        try:
          self.sync_now(force=False, trigger="auto")
        except Exception:
          pass
        continue
      self._auto_wake.wait(timeout=max(0.5, min(10.0, nxt - now)))
      self._auto_wake.clear()
