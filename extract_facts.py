#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.data (extract_facts)."""
import sys

from te_audit.common import dec_str, norm_col, parse_cordis_money as parse_money, parse_fts_amount as fts_amount  # noqa: F401
from te_audit.data import extract_facts, extract_main as main  # noqa: F401

if __name__ == "__main__":
    sys.exit(main())
