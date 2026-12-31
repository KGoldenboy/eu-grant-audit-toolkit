#!/usr/bin/env python3
"""Finalise un dossier : extract_facts -> registry.json + expected-audit.json -> select_best.
Usage: python3 finalize_case.py <ID> [--runs-dir cases/<ID>/runs]
Aucun POST /api, aucun dépôt automatique.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CASES_DIR = Path(os.environ.get("TE_CASES_DIR", str(ROOT / "cases")))
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def build_expected_audit(registry, audit_flag):
    src = registry.get("sources", {})
    sources = {
        "[1]": src.get("cordis_fiche") or f"https://cordis.europa.eu/project/id/{registry['id']}/fr",
        "[2]": src.get("fts_help") or "https://ec.europa.eu/budget/financial-transparency-system/help.html",
    }
    if audit_flag.get("kind") == "overlap" and audit_flag.get("other"):
        sources["[3]"] = f"https://cordis.europa.eu/project/id/{audit_flag['other']}/fr"
    else:
        sources["[3]"] = src.get("cordis_reporting") or f"https://cordis.europa.eu/project/id/{registry['id']}/reporting"
    return {
        "id": str(registry["id"]),
        "cordis": registry.get("cordis", {}),
        "expected": {"fts": registry.get("fts", {}).get("lines", {}), "sources": sources},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Finalise un dossier Transparence Europe (registry + expected + sélection).")
    parser.add_argument("case_id")
    parser.add_argument("--runs-dir", default=None, help="Dossier des runs (défaut: cases/<ID>/runs).")
    parser.add_argument("--config", default=None, help="Chemin config.json (défaut: config.json ou TE_CONFIG).")
    args = parser.parse_args(argv)
    case_id = args.case_id
    if not ID_RE.match(case_id):
        print(f"FAIL: ID invalide: {case_id!r}")
        return 1
    case_dir = CASES_DIR / case_id
    if not case_dir.is_dir():
        print(f"FAIL: dossier introuvable: {case_dir}")
        return 1

    reg_path = case_dir / "registry.json"
    r = subprocess.run(
        [sys.executable, str(ROOT / "extract_facts.py"), case_id, str(reg_path)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        print("FAIL: extract_facts.py: " + (r.stderr.strip() or r.stdout.strip())[:500])
        return 1
    registry = json.loads(reg_path.read_text(encoding="utf-8"))
    flag_path = case_dir / "audit_flag.json"
    audit_flag = json.loads(flag_path.read_text(encoding="utf-8")) if flag_path.exists() else {}
    expected_path = case_dir / "expected-audit.json"
    expected_path.write_text(json.dumps(build_expected_audit(registry, audit_flag), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"OK: {reg_path.name} + {expected_path.name} générés")

    runs_dir = Path(args.runs_dir) if args.runs_dir else case_dir / "runs"
    cmd = [sys.executable, str(ROOT / "select_best.py"), case_id, "--runs-dir", str(runs_dir)]
    if args.config:
        cmd += ["--config", args.config]
    env = dict(os.environ)
    env["TE_CASES_DIR"] = str(CASES_DIR)
    sel = subprocess.run(cmd, env=env)
    if sel.returncode != 0:
        return sel.returncode
    final_md = case_dir / "FINAL" / f"TE-{case_id}.md"
    print(f"Carte finale de dépôt : {final_md} ({final_md.stat().st_size} octets)")
    print("Aucun envoi effectué : revue humaine et dépôt manuel uniquement.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
