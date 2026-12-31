#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.export (build_queue)."""
import sys

from te_audit.export import build_all, build_queue as build, case_info, queue_main as main  # noqa: F401

if __name__ == "__main__":
    sys.exit(main())
