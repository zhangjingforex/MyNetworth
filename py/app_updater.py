"""Zero-dependency GitHub Release APK update checker & verified downloader for Android.

Checks GitHub Releases (default: zhangjingforex/MyNetworth) for newer Android APK builds,
compares Android versionCode / semantic version against the installed APK, streams the APK
to private app storage (`<data_dir>/updates/`) with live download progress, verifies ZIP
magic bytes and SHA-256 integrity against `android-update.json`, and hands the verified
local file path to Android's FileProvider + system package installer (`MainActivity.kt`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import threading
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_GITHUB_REPO = "zhangjingforex/MyNetworth"
DEFAULT_GITHUB_API_BASE = "https://api.github.com"
_USER_AGENT = "MyNetWorth-Android-Updater/1.0"
_MAX_APK_BYTES = 250 * 1024 * 1024  # 250 MiB safety ceiling
_CHUNK_SIZE = 65536
_ZIP_MAGIC = b"PK\x03\x04"

_ALLOWED_DOWNLOAD_HOST_SUFFIXES = (
    "github.com",
    "githubusercontent.com",
    "api.github.com",
)

_VER_RE = re.compile(r"(\d+(?:\.\d+){1,3})")
_APK_VER_RE = re.compile(r"MyNetWorth-v(\d+(?:\.\d+){1,3})", re.IGNORECASE)
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class AppUpdateError(Exception):
  """Raised when checking or downloading an Android APK update fails."""


def _utc_now_iso() -> str:
  return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_version_tuple(version_str: str) -> tuple[int, ...]:
  """Extract a comparable numeric version tuple from strings like 'v1.0.53' or 'android-v1.0.53'."""
  s = str(version_str or "").strip()
  if not s:
    return ()
  m = _VER_RE.search(s)
  if not m:
    m_single = re.search(r"(\d+)", s)
    return (int(m_single.group(1)),) if m_single else ()
  parts = [int(p) for p in m.group(1).split(".") if p.isdigit()]
  while len(parts) < 3:
    parts.append(0)
  return tuple(parts)


def infer_version_code_from_name(version_name: str) -> int:
  """Infer CI build number from standard 1.0.<run_number> version names when manifest lacks code."""
  parts = parse_version_tuple(version_name)
  if len(parts) >= 3 and parts[0] == 1 and parts[1] == 0 and parts[2] > 0:
    return int(parts[2])
  return 0


def is_newer_version(
    current_code: int,
    current_name: str,
    latest_code: int,
    latest_name: str,
) -> bool:
  """Return True iff the remote release is strictly newer than the installed APK."""
  c_code = max(0, int(current_code or 0))
  l_code = max(0, int(latest_code or 0))
  if c_code > 0 and l_code > 0:
    if l_code != c_code:
      return l_code > c_code
    # Equal versionCode -> check if semver bumped
    c_tup = parse_version_tuple(current_name)
    l_tup = parse_version_tuple(latest_name)
    return bool(c_tup and l_tup and l_tup > c_tup)
  c_tup = parse_version_tuple(current_name)
  l_tup = parse_version_tuple(latest_name)
  if c_tup and l_tup:
    return l_tup > c_tup
  if l_code > 0 and c_code == 0 and not c_tup:
    return True
  return False


def _is_url_allowed(url: str, *, allow_local_http: bool = False) -> bool:
  try:
    p = urllib.parse.urlparse(str(url or "").strip())
  except ValueError:
    return False
  host = (p.hostname or "").lower()
  if not host:
    return False
  if allow_local_http and p.scheme in ("http", "https") and host in ("127.0.0.1", "localhost"):
    return True
  if p.scheme != "https":
    return False
  return any(host == suf or host.endswith("." + suf) for suf in _ALLOWED_DOWNLOAD_HOST_SUFFIXES)


def _sha256_file(path: Path) -> str:
  h = hashlib.sha256()
  with path.open("rb") as fh:
    while True:
      chunk = fh.read(_CHUNK_SIZE)
      if not chunk:
        break
      h.update(chunk)
  return h.hexdigest().lower()


def _has_zip_magic(path: Path) -> bool:
  try:
    with path.open("rb") as fh:
      return fh.read(4) == _ZIP_MAGIC
  except OSError:
    return False


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
  """Enforce allowed HTTPS GitHub hosts on every redirect hop."""

  def __init__(self, *, allow_local_http: bool = False) -> None:
    super().__init__()
    self._allow_local_http = allow_local_http

  def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
    target = urllib.parse.urljoin(req.full_url, str(newurl or ""))
    if not _is_url_allowed(target, allow_local_http=self._allow_local_http):
      raise AppUpdateError(f"Blocked redirect to untrusted update host: {target}")
    return super().redirect_request(req, fp, code, msg, headers, target)


class GitHubReleaseUpdaterClient:
  """Zero-dependency stdlib GitHub Releases client & verified APK downloader."""

  def __init__(
      self,
      *,
      api_base: str = DEFAULT_GITHUB_API_BASE,
      timeout: float = 20.0,
      download_timeout: float = 120.0,
  ) -> None:
    self.api_base = str(api_base or DEFAULT_GITHUB_API_BASE).rstrip("/")
    self.timeout = float(timeout)
    self.download_timeout = float(download_timeout)
    parsed = urllib.parse.urlparse(self.api_base)
    self._allow_local_http = (parsed.hostname or "").lower() in ("127.0.0.1", "localhost")
    self._opener = urllib.request.build_opener(
        _SafeRedirectHandler(allow_local_http=self._allow_local_http)
    )

  def _json_get(self, url: str) -> Any:
    if not _is_url_allowed(url, allow_local_http=self._allow_local_http):
      raise AppUpdateError(f"Blocked untrusted update URL: {url}")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="GET",
    )
    try:
      with self._opener.open(req, timeout=self.timeout) as resp:
        raw = resp.read(4 * 1024 * 1024)
        return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
      if exc.code == 403 and "rate limit" in str(exc.reason or "").lower():
        raise AppUpdateError("GitHub API rate limit reached — please try again in a few minutes.") from exc
      if exc.code == 404:
        return []
      raise AppUpdateError(f"GitHub API HTTP {exc.code}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
      raise AppUpdateError(f"Could not reach GitHub: {exc.reason}") from exc
    except (OSError, ValueError, json.JSONDecodeError) as exc:
      raise AppUpdateError(f"Invalid response from GitHub: {exc}") from exc

  def fetch_releases(self, repo: str) -> list[dict[str, Any]]:
    data = self._json_get(f"{self.api_base}/repos/{repo}/releases?per_page=10")
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

  def fetch_json_url(self, url: str) -> dict[str, Any]:
    data = self._json_get(url)
    return data if isinstance(data, dict) else {}

  def fetch_latest_workflow_run(self, repo: str) -> dict[str, Any] | None:
    try:
      data = self._json_get(
          f"{self.api_base}/repos/{repo}/actions/workflows/android-apk.yml/runs"
          "?branch=main&status=success&per_page=1"
      )
    except AppUpdateError:
      return None
    if not isinstance(data, dict):
      return None
    runs = data.get("workflow_runs")
    if isinstance(runs, list) and runs and isinstance(runs[0], dict):
      return runs[0]
    return None

  def download_apk_to_file(
      self,
      url: str,
      dest_tmp: Path,
      *,
      expected_size: int = 0,
      on_progress: Callable[[int, int], None] | None = None,
      cancel_event: threading.Event | None = None,
  ) -> tuple[int, str]:
    if not _is_url_allowed(url, allow_local_http=self._allow_local_http):
      raise AppUpdateError(f"Blocked untrusted APK download URL: {url}")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/octet-stream",
        },
        method="GET",
    )
    dest_tmp.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    written = 0
    first_bytes = b""
    try:
      with self._opener.open(req, timeout=self.download_timeout) as resp:
        cl_hdr = resp.headers.get("Content-Length") or ""
        total = int(cl_hdr) if cl_hdr.isdigit() else max(0, int(expected_size or 0))
        if total > _MAX_APK_BYTES:
          raise AppUpdateError(f"APK size ({total:,} bytes) exceeds safety limit.")
        with dest_tmp.open("wb") as fh:
          while True:
            if cancel_event is not None and cancel_event.is_set():
              raise AppUpdateError("Download cancelled.")
            chunk = resp.read(_CHUNK_SIZE)
            if not chunk:
              break
            if len(first_bytes) < 4:
              first_bytes += chunk[: 4 - len(first_bytes)]
              if len(first_bytes) >= 4 and first_bytes != _ZIP_MAGIC:
                raise AppUpdateError("Downloaded file is not a valid Android APK archive.")
            written += len(chunk)
            if written > _MAX_APK_BYTES:
              raise AppUpdateError("Downloaded APK exceeded maximum allowed size.")
            fh.write(chunk)
            h.update(chunk)
            if on_progress is not None:
              on_progress(written, total)
        if written < 1024 or first_bytes != _ZIP_MAGIC:
          raise AppUpdateError("Downloaded file is incomplete or not a valid APK.")
      return (written, h.hexdigest().lower())
    except AppUpdateError:
      try:
        dest_tmp.unlink(missing_ok=True)
      except OSError:
        pass
      raise
    except (urllib.error.URLError, OSError) as exc:
      try:
        dest_tmp.unlink(missing_ok=True)
      except OSError:
        pass
      raise AppUpdateError(f"APK download failed: {exc}") from exc


def _extract_release_candidate(
    release: dict[str, Any],
    client: GitHubReleaseUpdaterClient,
    repo: str,
) -> dict[str, Any] | None:
  """Parse a GitHub Release dict (+ optional android-update.json) into a structured candidate."""
  if release.get("draft"):
    return None
  assets = [a for a in (release.get("assets") or []) if isinstance(a, dict)]
  if not assets:
    return None

  manifest_asset = next(
      (a for a in assets if str(a.get("name") or "").lower() == "android-update.json"),
      None,
  )
  apk_assets = [a for a in assets if str(a.get("name") or "").lower().endswith(".apk")]
  if not apk_assets:
    return None

  # Prefer MyNetWorth.apk (stable name), else release APK, else first APK
  apk_asset = (
      next((a for a in apk_assets if str(a.get("name") or "").lower() == "mynetworth.apk"), None)
      or next((a for a in apk_assets if "release" in str(a.get("name") or "").lower()), None)
      or apk_assets[0]
  )
  versioned_apk = next(
      (a for a in apk_assets if _APK_VER_RE.search(str(a.get("name") or ""))),
      None,
  )

  manifest: dict[str, Any] = {}
  if manifest_asset and manifest_asset.get("browser_download_url"):
    try:
      manifest = client.fetch_json_url(str(manifest_asset["browser_download_url"]))
    except AppUpdateError:
      manifest = {}

  tag_name = str(release.get("tag_name") or "").strip()
  rel_name = str(release.get("name") or "").strip()
  rel_url = str(manifest.get("releaseUrl") or release.get("html_url") or f"https://github.com/{repo}/releases").strip()
  published_at = str(manifest.get("publishedAt") or release.get("published_at") or release.get("created_at") or "").strip()

  v_name = str(manifest.get("versionName") or "").strip()
  if not v_name and versioned_apk:
    m = _APK_VER_RE.search(str(versioned_apk.get("name") or ""))
    if m:
      v_name = m.group(1)
  if not v_name:
    for probe in (rel_name, tag_name):
      m = _VER_RE.search(probe)
      if m:
        v_name = m.group(1)
        break

  v_code = 0
  try:
    v_code = max(0, int(manifest.get("versionCode") or 0))
  except (TypeError, ValueError):
    v_code = 0
  if v_code <= 0 and v_name:
    v_code = infer_version_code_from_name(v_name)

  dl_url = str(manifest.get("downloadUrl") or apk_asset.get("browser_download_url") or "").strip()
  apk_size = 0
  try:
    apk_size = max(0, int(manifest.get("apkSize") or apk_asset.get("size") or 0))
  except (TypeError, ValueError):
    apk_size = 0

  sha256_hex = str(manifest.get("sha256") or "").strip().lower()
  if sha256_hex and not re.fullmatch(r"[0-9a-f]{64}", sha256_hex):
    sha256_hex = ""

  signed_rel: bool | None = None
  if "signedRelease" in manifest:
    signed_rel = bool(manifest.get("signedRelease"))
  elif versioned_apk:
    nm_low = str(versioned_apk.get("name") or "").lower()
    if "-release.apk" in nm_low:
      signed_rel = True
    elif "-debug.apk" in nm_low:
      signed_rel = False

  notes = str(manifest.get("commitMessage") or "").strip()
  body = str(release.get("body") or "").strip()
  if not notes and body:
    notes = body.splitlines()[0].strip()[:240]

  return {
      "latestVersionCode": v_code,
      "latestVersionName": v_name or tag_name or "latest",
      "latestTag": str(manifest.get("tag") or tag_name),
      "latestCommit": str(manifest.get("commit") or "")[:12],
      "latestCommitMessage": notes[:240],
      "releaseNotes": body[:800],
      "publishedAt": published_at,
      "signedRelease": signed_rel,
      "apkName": str(manifest.get("apkName") or apk_asset.get("name") or "MyNetWorth.apk"),
      "apkSize": apk_size,
      "apkSha256": sha256_hex,
      "downloadUrl": dl_url,
      "releaseUrl": rel_url,
      "source": "release",
  }


class AndroidAppUpdateManager:
  """Manages GitHub Release APK version checking & verified local APK downloads."""

  def __init__(
      self,
      *,
      updates_dir: Path,
      repo: str = DEFAULT_GITHUB_REPO,
      current_version_code: int = 0,
      current_version_name: str = "",
      android_mode: bool = False,
      client: GitHubReleaseUpdaterClient | None = None,
  ) -> None:
    self._updates_dir = Path(updates_dir).resolve()
    clean_repo = str(repo or DEFAULT_GITHUB_REPO).strip()
    self._repo = clean_repo if _REPO_RE.match(clean_repo) else DEFAULT_GITHUB_REPO
    self._android_mode = bool(android_mode)
    self._client = client or GitHubReleaseUpdaterClient()
    self._lock = threading.Lock()
    self._cancel_event = threading.Event()
    self._state: dict[str, Any] = {
        "supported": self._android_mode,
        "repo": self._repo,
        "currentVersionCode": max(0, int(current_version_code or 0)),
        "currentVersionName": str(current_version_name or "").strip(),
        "checking": False,
        "downloading": False,
        "downloadProgress": 0,
        "downloadedBytes": 0,
        "totalBytes": 0,
        "updateAvailable": False,
        "latestVersionCode": 0,
        "latestVersionName": "",
        "latestTag": "",
        "latestCommit": "",
        "latestCommitMessage": "",
        "releaseNotes": "",
        "publishedAt": "",
        "signedRelease": None,
        "apkName": "MyNetWorth.apk",
        "apkSize": 0,
        "apkSha256": "",
        "downloadUrl": "",
        "releaseUrl": f"https://github.com/{self._repo}/releases",
        "source": "",
        "downloadedApkPath": "",
        "downloadedVersionCode": 0,
        "downloadedVersionName": "",
        "lastCheckedAt": "",
        "lastError": "",
        "message": "",
    }

  def public_status(self) -> dict[str, Any]:
    with self._lock:
      return dict(self._state)

  def set_installed_version(self, version_code: int = 0, version_name: str = "") -> dict[str, Any]:
    with self._lock:
      if version_code and int(version_code) > 0:
        self._state["currentVersionCode"] = int(version_code)
      if str(version_name or "").strip():
        self._state["currentVersionName"] = str(version_name).strip()
      if self._state["latestVersionCode"] > 0 or self._state["latestVersionName"]:
        self._state["updateAvailable"] = is_newer_version(
            self._state["currentVersionCode"],
            self._state["currentVersionName"],
            self._state["latestVersionCode"],
            self._state["latestVersionName"],
        )
      return dict(self._state)

  def _find_cached_apk(self, version_name: str, expected_sha256: str) -> Path | None:
    safe_ver = re.sub(r"[^A-Za-z0-9._-]+", "_", str(version_name or "latest")).strip("_") or "latest"
    cand = (self._updates_dir / f"MyNetWorth-v{safe_ver}.apk").resolve()
    if not cand.is_relative_to(self._updates_dir) or not cand.is_file():
      return None
    if not _has_zip_magic(cand):
      return None
    if expected_sha256:
      try:
        if _sha256_file(cand) != expected_sha256.lower():
          return None
      except OSError:
        return None
    return cand

  def _prune_old_apks(self, keep: Path) -> None:
    if not self._updates_dir.is_dir():
      return
    for p in self._updates_dir.glob("*.apk*"):
      if p.resolve() == keep.resolve():
        continue
      try:
        p.unlink(missing_ok=True)
      except OSError:
        pass

  def check_for_update(
      self,
      *,
      version_code: int = 0,
      version_name: str = "",
  ) -> dict[str, Any]:
    with self._lock:
      if version_code and int(version_code) > 0:
        self._state["currentVersionCode"] = int(version_code)
      if str(version_name or "").strip():
        self._state["currentVersionName"] = str(version_name).strip()
      if self._state["checking"]:
        return dict(self._state)
      self._state["checking"] = True
      self._state["lastError"] = ""
      self._state["message"] = "Checking GitHub for newer Android APK…"
      cur_code = int(self._state["currentVersionCode"])
      cur_name = str(self._state["currentVersionName"])
      repo = self._repo

    try:
      releases = self._client.fetch_releases(repo)
      candidates: list[dict[str, Any]] = []
      for rel in releases:
        cand = _extract_release_candidate(rel, self._client, repo)
        if cand is not None:
          candidates.append(cand)

      if candidates:
        candidates.sort(
            key=lambda c: (
                int(c.get("latestVersionCode") or 0),
                parse_version_tuple(str(c.get("latestVersionName") or "")),
                str(c.get("publishedAt") or ""),
            ),
            reverse=True,
        )
        best = candidates[0]
        avail = is_newer_version(
            cur_code,
            cur_name,
            int(best["latestVersionCode"]),
            str(best["latestVersionName"]),
        )
        cached = self._find_cached_apk(str(best["latestVersionName"]), str(best["apkSha256"]))
        with self._lock:
          self._state.update(best)
          self._state["updateAvailable"] = bool(avail)
          self._state["checking"] = False
          self._state["lastCheckedAt"] = _utc_now_iso()
          self._state["lastError"] = ""
          if cached is not None:
            self._state["downloadedApkPath"] = str(cached)
            self._state["downloadedVersionCode"] = int(best["latestVersionCode"])
            self._state["downloadedVersionName"] = str(best["latestVersionName"])
            self._state["downloadProgress"] = 100
          else:
            self._state["downloadedApkPath"] = ""
            self._state["downloadedVersionCode"] = 0
            self._state["downloadedVersionName"] = ""
            if not self._state["downloading"]:
              self._state["downloadProgress"] = 0
          if avail:
            self._state["message"] = f"Update available: v{best['latestVersionName']}"
          else:
            self._state["message"] = f"Up to date (v{cur_name or best['latestVersionName']})"
          return dict(self._state)

      # Fallback: no GitHub Release exists yet -> inspect latest successful Android APK workflow run
      run = self._client.fetch_latest_workflow_run(repo)
      if run:
        run_num = int(run.get("run_number") or 0)
        run_ver = f"1.0.{run_num}" if run_num > 0 else ""
        avail = is_newer_version(cur_code, cur_name, run_num, run_ver)
        run_url = str(run.get("html_url") or f"https://github.com/{repo}/actions/workflows/android-apk.yml")
        commit_sha = str(run.get("head_sha") or "")[:7]
        commit_msg = str((run.get("head_commit") or {}).get("message") or "").splitlines()[0].strip()[:200] if isinstance(run.get("head_commit"), dict) else ""
        with self._lock:
          self._state.update({
              "checking": False,
              "updateAvailable": bool(avail),
              "latestVersionCode": run_num,
              "latestVersionName": run_ver,
              "latestTag": "",
              "latestCommit": commit_sha,
              "latestCommitMessage": commit_msg,
              "publishedAt": str(run.get("updated_at") or run.get("created_at") or ""),
              "downloadUrl": "",
              "releaseUrl": run_url,
              "source": "actions_only",
              "lastCheckedAt": _utc_now_iso(),
              "lastError": "",
              "message": (
                  f"New CI build v{run_ver} is on GitHub Actions (direct APK release pending)."
                  if avail else f"Up to date (v{cur_name or run_ver})"
              ),
          })
          return dict(self._state)

      with self._lock:
        self._state["checking"] = False
        self._state["updateAvailable"] = False
        self._state["lastCheckedAt"] = _utc_now_iso()
        self._state["lastError"] = ""
        self._state["message"] = "No Android APK releases published on GitHub yet."
        return dict(self._state)
    except Exception as exc:
      err = str(exc) or exc.__class__.__name__
      with self._lock:
        self._state["checking"] = False
        self._state["lastCheckedAt"] = _utc_now_iso()
        self._state["lastError"] = err
        self._state["message"] = f"Update check failed: {err}"
        return dict(self._state)

  def start_check_async(
      self,
      *,
      version_code: int = 0,
      version_name: str = "",
  ) -> dict[str, Any]:
    with self._lock:
      if version_code and int(version_code) > 0:
        self._state["currentVersionCode"] = int(version_code)
      if str(version_name or "").strip():
        self._state["currentVersionName"] = str(version_name).strip()
      if self._state["checking"]:
        return dict(self._state)

    threading.Thread(
        target=self.check_for_update,
        kwargs={"version_code": version_code, "version_name": version_name},
        name="android-app-update-check",
        daemon=True,
    ).start()
    return self.public_status()

  def _run_download(self) -> None:
    try:
      st = self.public_status()
      if not st.get("downloadUrl"):
        st = self.check_for_update()
      dl_url = str(st.get("downloadUrl") or "").strip()
      if not dl_url:
        raise AppUpdateError(
            "No direct APK download URL found on GitHub Releases yet. Open GitHub Actions to download manually."
        )
      v_name = str(st.get("latestVersionName") or "latest").strip()
      v_code = int(st.get("latestVersionCode") or 0)
      expected_sha = str(st.get("apkSha256") or "").strip().lower()
      expected_size = int(st.get("apkSize") or 0)

      cached = self._find_cached_apk(v_name, expected_sha)
      if cached is not None:
        sz = cached.stat().st_size
        with self._lock:
          self._state["downloading"] = False
          self._state["downloadProgress"] = 100
          self._state["downloadedBytes"] = sz
          self._state["totalBytes"] = sz
          self._state["downloadedApkPath"] = str(cached)
          self._state["downloadedVersionCode"] = v_code
          self._state["downloadedVersionName"] = v_name
          self._state["lastError"] = ""
          self._state["message"] = f"APK v{v_name} verified and ready to install."
        return

      safe_ver = re.sub(r"[^A-Za-z0-9._-]+", "_", v_name).strip("_") or "latest"
      self._updates_dir.mkdir(parents=True, exist_ok=True)
      dest_final = (self._updates_dir / f"MyNetWorth-v{safe_ver}.apk").resolve()
      dest_tmp = (self._updates_dir / f"MyNetWorth-v{safe_ver}.apk.tmp").resolve()
      if not dest_final.is_relative_to(self._updates_dir):
        raise AppUpdateError("Invalid target APK path.")

      def _on_prog(done: int, total: int) -> None:
        pct = int(min(99, round((done / total) * 100))) if total > 0 else 0
        with self._lock:
          self._state["downloadedBytes"] = done
          self._state["totalBytes"] = total
          self._state["downloadProgress"] = pct
          self._state["message"] = f"Downloading v{v_name}… {pct}%" if total > 0 else f"Downloading v{v_name}…"

      written, actual_sha = self._client.download_apk_to_file(
          dl_url,
          dest_tmp,
          expected_size=expected_size,
          on_progress=_on_prog,
          cancel_event=self._cancel_event,
      )
      if expected_sha and actual_sha != expected_sha:
        dest_tmp.unlink(missing_ok=True)
        raise AppUpdateError(
            f"Downloaded APK failed SHA-256 verification (expected {expected_sha[:12]}…, got {actual_sha[:12]}…)."
        )
      os.replace(dest_tmp, dest_final)
      try:
        os.chmod(dest_final, 0o600)
      except OSError:
        pass
      self._prune_old_apks(dest_final)

      with self._lock:
        self._state["downloading"] = False
        self._state["downloadProgress"] = 100
        self._state["downloadedBytes"] = written
        self._state["totalBytes"] = written
        self._state["downloadedApkPath"] = str(dest_final)
        self._state["downloadedVersionCode"] = v_code
        self._state["downloadedVersionName"] = v_name
        self._state["lastError"] = ""
        self._state["message"] = f"APK v{v_name} verified and ready to install."
    except Exception as exc:
      err = str(exc) or exc.__class__.__name__
      cancelled = self._cancel_event.is_set() or "cancelled" in err.lower()
      with self._lock:
        self._state["downloading"] = False
        self._state["downloadProgress"] = 0
        self._state["lastError"] = "" if cancelled else err
        self._state["message"] = "APK download cancelled." if cancelled else f"Download failed: {err}"

  def start_download_async(self) -> dict[str, Any]:
    with self._lock:
      if self._state["downloading"]:
        return dict(self._state)
      self._cancel_event.clear()
      self._state["downloading"] = True
      self._state["downloadProgress"] = 0
      self._state["downloadedBytes"] = 0
      self._state["totalBytes"] = int(self._state.get("apkSize") or 0)
      self._state["lastError"] = ""
      self._state["message"] = "Starting APK download from GitHub…"

    threading.Thread(
        target=self._run_download,
        name="android-app-update-download",
        daemon=True,
    ).start()
    return self.public_status()

  def cancel_download(self) -> dict[str, Any]:
    self._cancel_event.set()
    with self._lock:
      if not self._state["downloading"]:
        self._state["message"] = "No active download."
      else:
        self._state["message"] = "Cancelling download…"
      return dict(self._state)
