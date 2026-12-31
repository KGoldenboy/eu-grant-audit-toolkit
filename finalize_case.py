#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.check (finalize_case)."""
import sys

from te_audit.check import build_expected_audit, finalize_case, finalize_main as main  # noqa: F401

if __name__ == "__main__":
    sys.exit(main())
