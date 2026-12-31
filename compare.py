#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.check (compare)."""
import sys

from te_audit.check import (  # noqa: F401
    _SafeRedirectHandler, check_url_live, compare_main as main, evaluate_url,
    is_canonical_waf_waiver, is_waf_or_rate_limit_error, record_source_incident,
)
from te_audit.common import is_boilerplate, is_official_eu_url, norm  # noqa: F401

if __name__ == "__main__":
    sys.exit(main())
