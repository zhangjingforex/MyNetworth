"""Crash-safe atomic file I/O utilities (stdlib-only Python 3)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile


def write_bytes_atomic(
    path: Path,
    data: bytes,
    *,
    mode: int = 0o600,
    fsync: bool = False,
) -> None:
  """Atomically write bytes to path via temp file in the same directory."""
  path.parent.mkdir(parents=True, exist_ok=True)
  fd, tmp_name = tempfile.mkstemp(
      prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
  )
  try:
    with os.fdopen(fd, "wb") as f:
      f.write(data)
      if fsync:
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp_name, mode)
    os.replace(tmp_name, path)
    tmp_name = ""
  finally:
    if tmp_name and os.path.exists(tmp_name):
      try:
        os.unlink(tmp_name)
      except OSError:
        pass


def write_text_atomic(
    path: Path,
    text: str,
    *,
    mode: int = 0o644,
    fsync: bool = False,
) -> None:
  write_bytes_atomic(path, text.encode("utf-8"), mode=mode, fsync=fsync)


def write_json_atomic(
    path: Path,
    payload: object,
    *,
    indent: int | None = 2,
    sort_keys: bool = True,
    mode: int = 0o600,
    fsync: bool = True,
) -> None:
  if indent is None:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=sort_keys, separators=(",", ":"))
  else:
    text = json.dumps(payload, indent=indent, ensure_ascii=False, sort_keys=sort_keys)
  data = (text + "\n").encode("utf-8")
  write_bytes_atomic(path, data, mode=mode, fsync=fsync)
