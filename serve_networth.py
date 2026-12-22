#!/usr/bin/env python3
"""Local HTTP server for MyNetWorth with atomic vault sync and Fidelity auto-watcher."""

from __future__ import annotations

from py.server import (  # noqa: F401
    DEFAULT_ARCHIVE,
    DEFAULT_HOST,
    DEFAULT_HTML,
    DEFAULT_IMPORTS,
    DEFAULT_PORT,
    DEFAULT_VAULT,
    NetWorthHandler,
    NetWorthServer,
    VaultStore,
    create_server,
    main,
)

if __name__ == "__main__":
  raise SystemExit(main())
