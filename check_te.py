#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.check (check_te)."""
import sys

from te_audit.check import BLOCKED_WORDS_RE, check_report, check_te_main as main  # noqa: F401

if __name__ == "__main__":
    sys.exit(main())
