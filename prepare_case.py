#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.data (prepare_case)."""
import sys
import time  # noqa: F401

from te_audit import data as _data
from te_audit.data import build_facts_base, fetch  # noqa: F401


def check_api(case_id):
    return _data.check_api(case_id, fetch_fn=fetch, sleep_fn=time.sleep)


def main(argv=None):
    return _data.prepare_main(argv, fetch_fn=fetch, sleep_fn=time.sleep)


if __name__ == "__main__":
    sys.exit(main())
