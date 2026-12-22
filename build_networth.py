#!/usr/bin/env python3
"""Build standalone networth_dashboard.html runnable directly via file://."""

from __future__ import annotations

from py.builder import (  # noqa: F401
    BASE_DIR,
    DEFAULT_OUTPUT,
    assemble_css,
    assemble_html_shell,
    assemble_js,
    build_html,
    main,
    parse_args,
)

if __name__ == "__main__":
  raise SystemExit(main())
