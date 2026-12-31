#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.common."""
from te_audit.common import (  # noqa: F401
    BRANDS, DEFAULT_CONFIG, ROOT, allowed_model_pairs, brand_for_model,
    candidates_from_config, discover_candidates, load_config, models_from_config,
)
