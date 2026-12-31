#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.data (build_index)."""
import sys

from te_audit.data import (  # noqa: F401
    TOKEN_RE, build_index as build, has_fts5, index_is_current, index_main as main, manifest_info,
)

if __name__ == "__main__":
    sys.exit(main())
