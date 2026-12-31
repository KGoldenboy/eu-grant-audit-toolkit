#!/usr/bin/env python3
"""Contrôle v6 de forme, de cohérence MD/JSON et de légalité, sans aucune valeur attendue externe.
Usage: python3 check_format_only.py <TE-ID.md> <facts-ID.json> [--allow-suffixed-name]
Réutilise check_te.py en construisant l'attendu à partir du JSON du run lui-même.
Vérifie aussi les clés du contrat facts.json, la taille du JSON et les citations littérales.
"""
import argparse
import html
import json
import os
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from check_te import check_report  # noqa: E402
from compare import is_boilerplate, norm  # noqa: E402

MAX_JSON_BYTES = 12288
REQ_CORDIS = [
    "convention", "plafond_ue", "cout_total", "coordinateur", "pays_coordinateur",
    "debut", "fin", "statut", "project_csv_line", "org_csv_lines", "org_rows",
    "sum_net_ec_contribution", "gap",
]
REQ_FTS = [
    "years_checked", "files", "exact_project_id_hits", "acronym_hits",
    "lines", "references", "conflicts",
]
REQ_VERDICT = ["Constat", "Résultat du calcul", "Signalement associé", "Pertinence"]


def _parse_dec(value):
    if value is None:
        return None
    s = str(value).replace("\u00a0", "").replace(" ", "").replace(",", ".").replace("%", "").strip()
    if not s or s.lower() in ("indéterminé", "indetermine", "non calculable", "non disponible", "none"):
        return None
    try:
        return Decimal(s)
    except (InvalidOperation, ValueError):
        return None


def _num_eq(a, b):
    da, db = _parse_dec(a), _parse_dec(b)
    return da is not None and db is not None and da == db


def _line_range(v):
    if isinstance(v, list) and len(v) == 1:
        return [v[0], v[0]]
    return v


def _refs_of(obj):
    refs = obj.get("references")
    if refs is None:
        return None
    if refs and isinstance(refs[0], dict):
        return sorted(str(x.get("ref", "")) for x in refs)
    return sorted(str(x) for x in refs)


def _conflicts_of(obj):
    c = obj.get("conflicts")
    if c is None:
        return None
    return sorted(str(x.get("ref", x)) if isinstance(x, dict) else str(x) for x in c)


def _text_of(path):
    text = path.read_text(encoding="utf-8", errors="ignore")
    if path.suffix.lower() == ".html":
        text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", text, flags=re.S | re.I)
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return norm(text)


def _case_dir_for_md(md_path):
    p = Path(md_path).resolve()
    if p.parent.name not in ("runs", "ds", "hy", "bench"):
        return None
    return p.parent.parent


def _is_overlap_case(case_dir):
    if not case_dir:
        return False
    flag_path = case_dir / "audit_flag.json"
    if not flag_path.exists():
        return False
    try:
        flag = json.loads(flag_path.read_text(encoding="utf-8"))
        return flag.get("kind") == "overlap" and bool(flag.get("other"))
    except Exception:
        return False


def _source_ref_for_name(name, case_id, is_overlap=False):
    lower = name.lower()
    if "fts_help" in lower:
        return "[2]"
    if "_reporting" in lower:
        return None if is_overlap else "[3]"
    if case_id and f"cordis_{case_id.lower()}" in lower:
        return "[1]"
    if "_fr" in lower:
        return "[1]" if (case_id and case_id.lower() in lower) else "[3]"
    return None


def _raw_corpus(md_path, case_id):
    case_dir = _case_dir_for_md(md_path)
    if not case_dir:
        return None
    raw = case_dir / "raw"
    if not raw.is_dir():
        return None
    is_overlap = _is_overlap_case(case_dir)
    corpus = {}
    for f in sorted(list(raw.glob("*.txt")) + list(raw.glob("*.html"))):
        try:
            corpus[f.name] = (_source_ref_for_name(f.name, case_id, is_overlap), _text_of(f))
        except OSError:
            continue
    return corpus


def _check_against_facts_base(facts, base):
    errors = []
    bc = base.get("cordis") if isinstance(base.get("cordis"), dict) else {}
    fc = facts.get("cordis") if isinstance(facts.get("cordis"), dict) else {}
    for k in ("convention", "coordinateur", "pays_coordinateur", "debut", "fin", "statut"):
        if k in bc and str(fc.get(k)) != str(bc.get(k)):
            errors.append(f"facts-base mismatch cordis.{k}: {fc.get(k)!r} != {bc.get(k)!r}")
    for k in ("plafond_ue", "cout_total", "project_csv_line", "org_rows", "sum_net_ec_contribution", "gap"):
        if k in bc and not _num_eq(fc.get(k), bc.get(k)):
            errors.append(f"facts-base mismatch cordis.{k}: {fc.get(k)!r} != {bc.get(k)!r}")
    if "org_csv_lines" in bc and _line_range(fc.get("org_csv_lines")) != _line_range(bc.get("org_csv_lines")):
        errors.append(f"facts-base mismatch cordis.org_csv_lines: {fc.get('org_csv_lines')} != {bc.get('org_csv_lines')}")

    bf = base.get("fts") if isinstance(base.get("fts"), dict) else {}
    ff = facts.get("fts") if isinstance(facts.get("fts"), dict) else {}
    blines = bf.get("lines") if isinstance(bf.get("lines"), dict) else {}
    flines = ff.get("lines") if isinstance(ff.get("lines"), dict) else {}
    for label, exp in blines.items():
        got = flines.get(label)
        if exp == "Indéterminé":
            if got != "Indéterminé":
                errors.append(f"facts-base mismatch fts.lines.{label}: {got!r} != 'Indéterminé'")
        elif label == "Part payée":
            if str(got) != str(exp):
                errors.append(f"facts-base mismatch fts.lines.{label}: {got!r} != {exp!r}")
        else:
            if not _num_eq(got, exp):
                errors.append(f"facts-base mismatch fts.lines.{label}: {got!r} != {exp!r}")
    if "exact_project_id_hits" in bf and not _num_eq(ff.get("exact_project_id_hits"), bf.get("exact_project_id_hits")):
        errors.append(f"facts-base mismatch fts.exact_project_id_hits: {ff.get('exact_project_id_hits')!r} != {bf.get('exact_project_id_hits')!r}")
    req_years = {int(y) for y in (bf.get("years_checked") or []) if str(y).isdigit()}
    got_years = {int(y) for y in (ff.get("years_checked") or []) if str(y).isdigit()}
    if req_years and not req_years <= got_years:
        errors.append(f"facts-base mismatch fts.years_checked: {ff.get('years_checked')} ne couvre pas {sorted(req_years)}")
    req_files = {os.path.basename(str(x).replace("\\", "/")) for x in (bf.get("files") or [])}
    got_files = {os.path.basename(str(x).replace("\\", "/")) for x in (ff.get("files") or [])}
    if req_files and not req_files <= got_files:
        errors.append(f"facts-base mismatch fts.files: {ff.get('files')} ne couvre pas {sorted(req_files)}")
    if "references" in bf and _refs_of(ff) != _refs_of(bf):
        errors.append(f"facts-base mismatch fts.references: {_refs_of(ff)} != {_refs_of(bf)}")
    if "conflicts" in bf and _conflicts_of(ff) != _conflicts_of(bf):
        errors.append(f"facts-base mismatch fts.conflicts: {_conflicts_of(ff)} != {_conflicts_of(bf)}")
    return errors


def validate_contract(facts, md_path, raw_bytes):
    errors = []
    if len(raw_bytes) > MAX_JSON_BYTES:
        errors.append(f"JSON trop volumineux: {len(raw_bytes)} octets > {MAX_JSON_BYTES}")
    cordis = facts.get("cordis") if isinstance(facts.get("cordis"), dict) else {}
    fts = facts.get("fts") if isinstance(facts.get("fts"), dict) else {}
    verdict = facts.get("verdict") if isinstance(facts.get("verdict"), dict) else {}
    for k in REQ_CORDIS:
        if k not in cordis or cordis.get(k) is None:
            errors.append(f"facts JSON: clé manquante cordis.{k}")
    for k in REQ_FTS:
        if k not in fts or fts.get(k) is None:
            errors.append(f"facts JSON: clé manquante fts.{k}")
    for k in REQ_VERDICT:
        if not str(verdict.get(k, "")).strip():
            errors.append(f"facts JSON: clé manquante verdict.{k}")

    case_id = str(facts.get("id") or "")
    case_dir = _case_dir_for_md(md_path)
    if case_dir and (case_dir / "facts-base.json").exists():
        try:
            base = json.loads((case_dir / "facts-base.json").read_text(encoding="utf-8"))
            if isinstance(base, dict):
                errors.extend(_check_against_facts_base(facts, base))
        except Exception as exc:
            errors.append(f"facts-base.json illisible: {exc}")

    claims = facts.get("qualitative_claims")
    if not isinstance(claims, list) or not claims:
        errors.append("qualitative_claims: liste non vide d'objets {ref,quote} requise")
    else:
        md_norm = norm(Path(md_path).read_text(encoding="utf-8"))
        corpus = _raw_corpus(md_path, case_id)
        valid = 0
        for i, c in enumerate(claims):
            if not isinstance(c, dict):
                errors.append(f"qualitative_claims[{i}]: objet {{ref,quote}} requis")
                continue
            ref = str(c.get("ref", "")).strip()
            quote = c.get("quote")
            if ref not in ("[1]", "[3]"):
                errors.append(f"qualitative_claims[{i}]: ref doit être [1] ou [3]")
            if not isinstance(quote, str) or not quote.strip():
                errors.append(f"qualitative_claims[{i}]: quote vide")
                continue
            q = norm(quote)
            if not q or is_boilerplate(q):
                errors.append(f"qualitative_claims[{i}]: citation boilerplate interdite")
                continue
            if ref in ("[1]", "[3]") and q in md_norm:
                if corpus is None:
                    valid += 1
                else:
                    matching_refs = {sref for sref, txt in corpus.values() if q in txt}
                    if ref in matching_refs:
                        valid += 1
        if valid < 1:
            errors.append("qualitative_claims: aucune citation [1]/[3] non-boilerplate vérifiée littéralement dans le MD et la source correspondante")
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description="Contrôle de forme/cohérence Transparence Europe (sans valeur externe).")
    parser.add_argument("md")
    parser.add_argument("facts_path")
    parser.add_argument("--allow-suffixed-name", action="store_true", help="Accepter TE-<ID>__<slug>.md (benchmark).")
    args = parser.parse_args(argv)

    raw_bytes = Path(args.facts_path).read_bytes()
    facts = json.loads(raw_bytes.decode("utf-8"))
    errors = validate_contract(facts, args.md, raw_bytes)
    warns = []
    sources = {}
    for s in facts.get("sources_consulted", []) or []:
        if not isinstance(s, dict):
            continue
        ref, url = s.get("ref"), s.get("url")
        if ref in ("[1]", "[2]", "[3]") and url and ref not in sources:
            sources[ref] = url
    expected = {
        "modele": facts.get("model"),
        "constat": (facts.get("verdict") or {}).get("Constat"),
        "resultat": (facts.get("verdict") or {}).get("Résultat du calcul"),
        "signalement": (facts.get("verdict") or {}).get("Signalement associé"),
        "pertinence": (facts.get("verdict") or {}).get("Pertinence"),
        "fts": (facts.get("fts") or {}).get("lines", {}),
        "sources": sources,
    }
    payload = {"id": facts.get("id"), "cordis": facts.get("cordis", {}), "expected": expected}
    try:
        te_errors, te_warns, text = check_report(args.md, payload, allow_suffixed_name=args.allow_suffixed_name)
    except Exception as exc:
        te_errors, te_warns, text = [f"check_te erreur: {exc}"], [], ""
    errors.extend(te_errors)
    warns.extend(te_warns)
    if errors:
        print("FAIL")
        for e in errors:
            print(" -", e)
        for w in warns:
            print(" WARN", w)
        return 1
    print(f"OK: {args.md} ({len(text)} chars) — v6 structure, contrat JSON, CORDIS 8 lines, FTS 4 lines verified")
    for w in warns:
        print(" WARN", w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
