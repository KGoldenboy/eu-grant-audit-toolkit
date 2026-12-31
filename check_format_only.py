#!/usr/bin/env python3
"""Contrôle v6 de forme, de cohérence MD/JSON et de légalité, sans aucune valeur attendue externe.
Usage: python3 check_format_only.py <TE-ID.md> <facts-ID.json> [--allow-suffixed-name]
Réutilise check_te.py en construisant l'attendu à partir du JSON du run lui-même.
Vérifie aussi les clés du contrat facts.json, la taille du JSON et les citations littérales.
"""
import argparse
import html
import json
import re
import sys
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


def _text_of(path):
    text = path.read_text(encoding="utf-8", errors="ignore")
    if path.suffix.lower() == ".html":
        text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", text, flags=re.S | re.I)
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return norm(text)


def _raw_corpus(md_path):
    p = Path(md_path).resolve()
    if p.parent.name not in ("runs", "ds", "hy", "bench"):
        return None
    raw = p.parent.parent / "raw"
    if not raw.is_dir():
        return None
    texts = []
    for f in list(raw.glob("*.txt")) + list(raw.glob("*.html")):
        try:
            texts.append(_text_of(f))
        except OSError:
            continue
    return texts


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

    claims = facts.get("qualitative_claims")
    if not isinstance(claims, list) or not claims:
        errors.append("qualitative_claims: liste non vide d'objets {ref,quote} requise")
    else:
        md_norm = norm(Path(md_path).read_text(encoding="utf-8"))
        corpus = _raw_corpus(md_path)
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
                if corpus is None or any(q in t for t in corpus):
                    valid += 1
        if valid < 1:
            errors.append("qualitative_claims: aucune citation [1]/[3] non-boilerplate vérifiée littéralement dans le MD et le corpus")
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
