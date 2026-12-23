"""Local folder auto-ingest watcher for Fidelity CSV & PDF exports (stdlib-only).

Watches `<project>/imports/` by default and optionally `~/Downloads` when
explicitly enabled by the user. Matches only Fidelity-shaped filenames in
`~/Downloads` so unrelated downloads are never touched.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable

from py.fidelity_parser import parse_fidelity_file

# Strict filename patterns for ~/Downloads scanning so we never read unrelated files
DOWNLOADS_FIDELITY_RE = re.compile(
    r"^(?:"
    r"Portfolio_Positions.*\.csv"
    r"|Accounts_History.*\.csv"
    r"|History_for_Account_.*\.csv"
    r"|Account_Balances.*\.csv"
    r"|Fidelity.*(?:Positions|History|Activity|Balances|Account).*\.csv"
    r"|(?:Schwab|Citi|BofA|BankOfAmerica).*(?:Positions|History|Transactions|Balances|Account|Statement).*\.csv"
    r"|(?:stmt|currentTransaction).*(?:\d{4})?.*\.csv"
    r"|.*(?:Empower|Personal.?Capital).*\.csv"
    r"|\d{4}-\d{2}-\d{2}\s+thru\s+\d{4}-\d{2}-\d{2}\s+transactions.*\.csv"
    r"|Statement\d{6,8}.*\.pdf"
    r"|Statement[_-].*\.pdf"
    r"|Fidelity.*Statement.*\.pdf"
    r"|\d{4}-\d{2}-.*Fidelity.*\.pdf"
    r")$",
    re.IGNORECASE,
)

MAX_WATCH_FILE_BYTES = 25 * 1024 * 1024  # 25 MiB


def _now_iso() -> str:
  return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_candidate_file(path: Path, *, strict_downloads_filter: bool) -> bool:
  if not path.is_file():
    return False
  name = path.name
  if name.startswith(".") or name.endswith(".crdownload") or name.endswith(".part") or name.endswith(".tmp"):
    return False
  ext = path.suffix.lower()
  if ext not in (".csv", ".pdf"):
    return False
  try:
    st = path.stat()
  except OSError:
    return False
  if st.st_size <= 0 or st.st_size > MAX_WATCH_FILE_BYTES:
    return False
  if strict_downloads_filter:
    return bool(DOWNLOADS_FIDELITY_RE.match(name))
  return True


def _safe_home_dir(fallback: Path) -> Path:
  try:
    return Path.home()
  except (RuntimeError, OSError):
    return fallback


class FidelityFolderWatcher:
  """Background polling watcher that auto-ingests new Fidelity exports."""

  def __init__(
      self,
      imports_dir: Path,
      archive_dir: Path,
      on_parsed: Callable[[dict[str, Any]], dict[str, Any]],
      *,
      watch_downloads: bool = False,
      extra_dirs: list[Path] | None = None,
      interval_sec: float = 5.0,
  ) -> None:
    self.imports_dir = imports_dir.resolve()
    self.archive_dir = archive_dir.resolve()
    self.downloads_dir = (_safe_home_dir(self.imports_dir.parent) / "Downloads").resolve()
    self._on_parsed = on_parsed
    self._interval = max(1.0, float(interval_sec))
    self._lock = threading.Lock()
    self._watch_downloads = bool(watch_downloads)
    self._extra_dirs: list[Path] = [p.resolve() for p in (extra_dirs or [])]
    self._seen_signatures: dict[str, tuple[int, int]] = {}  # resolved_path -> (mtime_ns, size)
    self._events: list[dict[str, Any]] = []
    self._last_scan_at: str | None = None
    self._stop = threading.Event()
    self._thread: threading.Thread | None = None
    self.imports_dir.mkdir(parents=True, exist_ok=True)
    self.archive_dir.mkdir(parents=True, exist_ok=True)

  def configure(self, *, watch_downloads: bool | None = None, extra_dirs: list[str] | None = None) -> dict[str, Any]:
    with self._lock:
      if watch_downloads is not None:
        self._watch_downloads = bool(watch_downloads)
      if extra_dirs is not None:
        cleaned: list[Path] = []
        for raw in extra_dirs:
          s = str(raw or "").strip()
          if not s:
            continue
          try:
            p = Path(s).expanduser().resolve()
          except (RuntimeError, OSError):
            continue
          if p.is_dir():
            cleaned.append(p)
        self._extra_dirs = cleaned
    return self.status()

  def status(self) -> dict[str, Any]:
    with self._lock:
      dirs = [{"path": str(self.imports_dir), "mode": "all_csv_pdf", "exists": self.imports_dir.is_dir()}]
      if self._watch_downloads:
        dirs.append({
            "path": str(self.downloads_dir),
            "mode": "fidelity_filename_filter",
            "exists": self.downloads_dir.is_dir(),
        })
      for p in self._extra_dirs:
        dirs.append({"path": str(p), "mode": "all_csv_pdf", "exists": p.is_dir()})
      return {
          "running": bool(self._thread and self._thread.is_alive()),
          "importsDir": str(self.imports_dir),
          "downloadsDir": str(self.downloads_dir),
          "watchDownloads": self._watch_downloads,
          "watchedDirs": dirs,
          "lastScanAt": self._last_scan_at,
          "trackedFiles": len(self._seen_signatures),
          "events": list(self._events[:30]),
      }

  def _record_event(self, event: dict[str, Any]) -> None:
    with self._lock:
      self._events.insert(0, event)
      if len(self._events) > 50:
        self._events = self._events[:50]

  def scan_now(self, *, force: bool = False) -> dict[str, Any]:
    """Scan all active watched directories and ingest any new or modified files."""
    with self._lock:
      targets: list[tuple[Path, bool]] = [(self.imports_dir, False)]
      if self._watch_downloads and self.downloads_dir.is_dir():
        targets.append((self.downloads_dir, True))
      for p in self._extra_dirs:
        if p.is_dir():
          targets.append((p, False))
      if force:
        self._seen_signatures.clear()

    ingested: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    scanned = 0

    for folder, strict in targets:
      if not folder.is_dir():
        continue
      try:
        entries = sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0.0)
      except OSError:
        continue

      for fpath in entries:
        if not is_candidate_file(fpath, strict_downloads_filter=strict):
          continue
        scanned += 1
        key = str(fpath.resolve())
        try:
          st = fpath.stat()
          sig = (st.st_mtime_ns, st.st_size)
        except OSError:
          continue
        with self._lock:
          if self._seen_signatures.get(key) == sig:
            continue
          self._seen_signatures[key] = sig

        try:
          raw = fpath.read_bytes()
          parsed = parse_fidelity_file(fpath.name, raw, archive_dir=self.archive_dir)
          summary = self._on_parsed(parsed)
          ev = {
              "time": _now_iso(),
              "status": "ok",
              "filename": fpath.name,
              "folder": str(folder),
              "kind": summary["kind"],
              "added": summary["added"],
              "skippedDup": summary["skippedDup"],
          }
          self._record_event(ev)
          ingested.append(ev)
        except Exception as exc:
          ev = {
              "time": _now_iso(),
              "status": "error",
              "filename": fpath.name,
              "folder": str(folder),
              "error": str(exc),
          }
          self._record_event(ev)
          errors.append(ev)

    with self._lock:
      self._last_scan_at = _now_iso()

    return {
        "scanned": scanned,
        "ingested": ingested,
        "errors": errors,
        "lastScanAt": self._last_scan_at,
    }

  def start(self) -> None:
    if self._thread and self._thread.is_alive():
      return
    self._stop.clear()

    def _loop() -> None:
      self.scan_now()
      while not self._stop.wait(self._interval):
        self.scan_now()

    self._thread = threading.Thread(target=_loop, name="fidelity-watcher", daemon=True)
    self._thread.start()

  def stop(self) -> None:
    self._stop.set()
    if self._thread and self._thread.is_alive():
      self._thread.join(timeout=2.0)
