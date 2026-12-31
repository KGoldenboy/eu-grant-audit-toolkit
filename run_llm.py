#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.llm (run_llm)."""
import sys

from te_audit import llm as _mod

if __name__ == "__main__":
    sys.exit(_mod.main())
else:
    sys.modules[__name__] = _mod
