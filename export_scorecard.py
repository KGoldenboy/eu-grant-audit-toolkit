#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.export (export_scorecard)."""
import sys

from te_audit.export import build_scorecard, scorecard_main as main, validate_schema  # noqa: F401

if __name__ == "__main__":
    sys.exit(main())
