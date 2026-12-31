#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.check (select_best)."""
import sys

from te_audit.check import (  # noqa: F401
    check_candidate_data, critical_disagreements, evaluate_citations,
    load_corpus, ranking_key, select_case, select_main as main,
    traceability, verdict_diff,
)

if __name__ == "__main__":
    sys.exit(main())
