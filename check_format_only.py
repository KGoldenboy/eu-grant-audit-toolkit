#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.check (check_format_only)."""
import sys

from te_audit.check import (  # noqa: F401
    MAX_JSON_BYTES, check_format_main as main, check_format_only, validate_contract,
)

if __name__ == "__main__":
    sys.exit(main())
