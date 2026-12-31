#!/usr/bin/env python3
"""Chargement de config.json et helpers multi-fournisseurs (stdlib uniquement)."""
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "config.json"
BRANDS = {"openai", "xai", "anthropic", "google", "deepseek", "mistral", "qwen", "other"}


def load_config(path=None):
    if path is None:
        path = os.environ.get("TE_CONFIG") or DEFAULT_CONFIG
    p = Path(path)
    if not p.exists():
        return None
    cfg = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise ValueError("config.json doit contenir un objet JSON")
    return cfg


def models_from_config(cfg):
    if not cfg or not isinstance(cfg.get("models"), list):
        return []
    models = []
    for i, m in enumerate(cfg["models"]):
        if not isinstance(m, dict):
            continue
        slug = str(m.get("slug") or "").strip()
        if not slug:
            continue
        out = dict(m)
        out["slug"] = slug
        out["label"] = str(m.get("label") or slug)
        out["provider"] = str(m.get("provider") or "openai_compatible")
        out["effort"] = str(m.get("effort") or "high")
        out["priority"] = int(m.get("priority", i))
        out["brand"] = str(m.get("brand") or "other").lower()
        if out["brand"] not in BRANDS:
            out["brand"] = "other"
        models.append(out)
    return sorted(models, key=lambda x: (x["priority"], x["slug"]))


def candidates_from_config(cfg):
    out = []
    for m in models_from_config(cfg):
        out.append({
            "slug": m["slug"], "effort": m["effort"], "label": m["label"],
            "priority": m["priority"], "brand": m["brand"],
        })
    return out


def discover_candidates(case_id, runs_dir):
    """Repli sans config.json : découvre TE-<ID>__<slug>__<effort>.md ou facts-*.json."""
    runs_dir = Path(runs_dir)
    found = {}
    if runs_dir.is_dir():
        for p in sorted(runs_dir.iterdir()):
            if not p.is_file():
                continue
            m = re.fullmatch(rf"TE-{re.escape(case_id)}__([A-Za-z0-9._-]+?)(?:__([A-Za-z0-9._-]+))?\.md", p.name)
            if not m:
                m2 = re.fullmatch(rf"facts-{re.escape(case_id)}__([A-Za-z0-9._-]+?)(?:__([A-Za-z0-9._-]+))?\.json", p.name)
                if not m2:
                    continue
                m = m2
            slug = m.group(1)
            effort = m.group(2) or "high"
            found.setdefault((slug, effort), {"slug": slug, "effort": effort, "label": slug, "priority": len(found), "brand": "other"})
    return sorted(found.values(), key=lambda x: (x["priority"], x["slug"]))


def allowed_model_pairs(cfg):
    return {(m["label"], m["effort"]) for m in models_from_config(cfg)}


def brand_for_model(model_label, cfg=None, model_id=""):
    text = f"{model_label or ''} {model_id or ''}".lower()
    if cfg:
        for m in models_from_config(cfg):
            label = m["label"].lower()
            mid = str(m.get("model_id") or "").lower()
            if (model_label and model_label.lower() == label) or (mid and mid == str(model_id).lower() and model_id):
                return m["brand"]
            if label and label in text:
                return m["brand"]
    if "deepseek" in text:
        return "deepseek"
    if "claude" in text or "anthropic" in text:
        return "anthropic"
    if "gemini" in text or "google" in text:
        return "google"
    if "grok" in text or "xai" in text:
        return "xai"
    if "qwen" in text:
        return "qwen"
    if "mistral" in text or "mixtral" in text:
        return "mistral"
    if "gpt" in text or "chatgpt" in text or "openai" in text:
        return "openai"
    return "other"
