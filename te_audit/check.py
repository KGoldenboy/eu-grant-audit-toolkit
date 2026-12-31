"""Contrôles v6, validation de contrat, comparateur SSRF-safe, sélection et finalisation (zéro subprocess)."""
import argparse
import ipaddress
import json
import os
import re
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from .common import (
    CORDIS_LABELS,
    FTS_LABELS,
    ID_RE,
    ROOT,
    allowed_model_pairs,
    basenames,
    candidates_from_config,
    cases_root,
    conflicts_of,
    discover_candidates,
    is_boilerplate,
    is_official_eu_url,
    is_overlap_case,
    line_range,
    load_config,
    norm,
    parse_decimal,
    raw_root,
    refs_of,
    source_ref_for_name,
    text_of,
    year_set,
)
from .data import extract_facts

# Adapté de BLOCKED_WORDS_RE (VektorError/open-eu-audit, MIT) et étendu au français.
BLOCKED_WORDS_RE = re.compile(
    r"\b("
    r"fraud|fraudulent|fraudster|fraudsters|defraud|defrauded|defrauding|"
    r"scam|scams|scammer|scammers|scammed|scamming|"
    r"embezzle|embezzled|embezzling|embezzlement|"
    r"misappropriate|misappropriated|misappropriating|misappropriation|"
    r"stolen|steal|steals|stealing|theft|thief|thieves|"
    r"corrupt|corrupted|corrupting|corruption|"
    r"criminal|criminals|bribe|bribes|bribed|bribery|kickback|kickbacks|kick-back|kick-backs|"
    r"money[\s-]+laundering|laundered|crook|crooks|crooked|racket|illegal\s+scheme|"
    r"fraude|fraudes|frauduleux|frauduleuse|frauduleuses|fraudeur|fraudeurs|"
    r"escroquerie|escroqueries|escroc|escrocs|"
    r"détournement|détournements|detournement|detournements|"
    r"détourné|détournée|détournés|détournées|detourne|detournee|detournes|detournees|"
    r"corruption|corruptions|corrompu|corrompue|corrompus|corrompues|corrompre|"
    r"pot-de-vin|pots-de-vin|blanchiment|blanchiments|"
    r"volé|volée|volés|volées|voleur|voleurs|voleuse|voleuses|"
    r"criminel|criminelle|criminels|criminelles|"
    r"illégal|illégale|illégaux|illégales|illegal|illegale|illegaux|illegales"
    r")\b",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"mailto:|\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", re.I)
PHONE_RE = re.compile(
    r"(?i:\b(?:t[ée]l\.?|t[ée]l[ée]phone|telephone|phone|fax|mob\.?|gsm)\s*[:.]?\s*\+?\d[\d\s().-]{6,}\d)"
    r"|(?<!\w)\+\d{1,3}[\s.-](?:\(0\)[\s.-]?)?\d(?:[\s.-]?\d){6,12}(?!\w)"
    r"|\b0[1-9](?:[\s.-]\d{2}){4}\b"
)
HONORIFIC_RE = re.compile(r"\b(?:M\.|Mme|Mr|Mrs|Ms|Dr|Pr)\s+(?!Sc\b|rer\b)[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]{2,}")
QUOTED_SPAN_RE = re.compile(r"«[^»]*»|\"[^\"]*\"")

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

SOURCE_HEALTH_LOG = ROOT / "source_health_log.json"
DEFAULT_LINK_TIMEOUT = 90
DEFAULT_LINK_RETRIES = 2
MAX_HEALTH_LOG_ENTRIES = 500
WAF_BLOCK_RE = re.compile(r"\bHTTP (403|429)\b")
OPENCODE_DB = Path(os.environ.get("OPENCODE_DB", str(Path.home() / ".local" / "share" / "opencode" / "opencode.db")))


def _strip_quoted_and_urls(text):
    return QUOTED_SPAN_RE.sub(" ", re.sub(r"https?://\S+", " ", text))


def _strip_legal_exempt(text, fid):
    lines = []
    for i, line in enumerate(text.splitlines()):
        if i == 0 and line.startswith(f"# {fid} — "):
            continue
        if line.startswith("Coordinateur:"):
            continue
        lines.append(line)
    return _strip_quoted_and_urls("\n".join(lines))


def _num_eq(a, b):
    da, db = parse_decimal(a), parse_decimal(b)
    return da is not None and db is not None and da == db


# ---------------------------------------------------------------------------
# check_te
# ---------------------------------------------------------------------------

def check_report(report_path, facts, allow_suffixed_name=False):
    with open(report_path, encoding="utf-8") as f:
        text = f.read()
    errors, warns = [], []

    def chk(cond, msg):
        if not cond:
            errors.append(msg)

    def warn(cond, msg):
        if not cond:
            warns.append(msg)

    base = Path(report_path).name
    fid = str(facts.get("id", ""))
    if allow_suffixed_name:
        ok_name = re.fullmatch(rf"TE-{re.escape(fid)}__[A-Za-z0-9][A-Za-z0-9._-]*\.md", base) is not None
        chk(ok_name, f"filename must be TE-{fid}.md or TE-{fid}__<slug>.md")
    else:
        chk(base == f"TE-{fid}.md", "filename must be TE-<ID>.md")
    chk(len(text) <= 3800, f"length {len(text)} > 3800")
    warn(len(text) <= 3740, f"length {len(text)} > 3740 (marge < 60)")
    lines = text.splitlines()
    chk(bool(lines) and lines[0].startswith(f"# {fid} — "), "title must be '# <ID> — <name>'")
    fields = ["Date de vérification", "Modèle", "Constat", "Résultat du calcul", "Signalement associé", "Pertinence"]
    hdr, seen = {}, []
    for l in lines:
        m = re.fullmatch(r"- ([^—]+?) — (.+)", l)
        if m and m.group(1) in fields:
            hdr[m.group(1)] = m.group(2)
            seen.append(m.group(1))
    chk(seen == fields, f"header fields must appear once each in order: {seen}")
    chk(re.fullmatch(r"\d{4}-\d{2}-\d{2}", hdr.get("Date de vérification", "")) is not None, "bad date")
    allowed = {
        "Constat": ["Analyse simple", "Aucune anomalie détectée", "Signaler une anomalie", "Contre-expertise concordante", "Expliquée ou écartée"],
        "Résultat du calcul": ["Calcul reproduit", "Contesté", "Indéterminé"],
        "Pertinence": ["Intérêt documenté", "Proportionnalité à examiner", "Impact à confirmer", "Données insuffisantes"],
    }
    for k, vals in allowed.items():
        chk(hdr.get(k) in vals, f"bad value for {k}: {hdr.get(k)}")
    chk(hdr.get("Signalement associé") in ["Aucun", "Contrôle automatique"] or re.fullmatch(r"#\d+", hdr.get("Signalement associé", "")), "bad Signalement associé")
    constat, signal = hdr.get("Constat"), hdr.get("Signalement associé")
    if constat == "Expliquée ou écartée":
        chk(signal != "Aucun", "Constat 'Expliquée ou écartée' incompatible avec Signalement 'Aucun'")
    if constat == "Contre-expertise concordante":
        chk(bool(re.fullmatch(r"#\d+", signal or "")), "Constat 'Contre-expertise concordante' exige Signalement #<n>")
    expected = facts.get("expected")
    if not isinstance(expected, dict):
        errors.append("facts missing expected block")
        expected = {}
    for k, v in expected.items():
        key = {"constat": "Constat", "resultat": "Résultat du calcul", "signalement": "Signalement associé", "pertinence": "Pertinence", "modele": "Modèle"}.get(k)
        if key:
            chk(hdr.get(key) == v, f"expected {key}={v}, got {hdr.get(key)}")
    sections = ["Conclusion", "Financement et calcul", "Objectifs et résultats", "Pertinence et limites", "Sources"]
    heads = [l for l in lines if l.startswith("## ")]
    chk(heads == [f"## {s}" for s in sections], f"section headings mismatch: {heads}")
    text_no_quotes_or_urls = _strip_quoted_and_urls(text)
    chk(text.count("**") == 0 and "*" not in text_no_quotes_or_urls and "•" not in text and "```" not in text, "forbidden markdown markers")
    chk(re.search(r"<[a-zA-Z/][^>]*>", text) is None, "HTML tag forbidden")
    chk(re.search(r"\|[-\s]*\|", text) is None, "Markdown table forbidden")
    chk(not any(l.startswith("### ") for l in lines), "subheading ### forbidden")
    body_after_header = text.split("## ", 1)[1] if "## " in text else ""
    chk(not any(re.match(r"^\s*[-*]\s+", l) for l in body_after_header.splitlines()), "bullet list forbidden in body")
    chk("\r" not in text, "CRLF found")

    # Filtre légal FR + EN (titre officiel, coordinateur, URLs et citations verbatim exemptés)
    found = sorted({m.group(0).lower() for m in BLOCKED_WORDS_RE.finditer(_strip_legal_exempt(text, fid))})
    chk(not found, f"termes accusatoires interdits: {found}")

    mconc = re.search(r"^## Conclusion\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if mconc:
        c = re.sub(r"\s+", " ", mconc.group(1)).strip()
        c = re.sub(r"(?<=\d)\.(?=\d)", "§", c)
        c = re.sub(r"\b(?:p|n°|art|M|Mme|Dr|Pr|etc|cf|ex)\.", lambda m: m.group(0).replace(".", "§"), c, flags=re.I)
        n_sent = len([s for s in re.split(r"[.!?](?:\s+|$)", c) if s.strip()])
        chk(n_sent <= 2, f"Conclusion has {n_sent} sentences (> 2)")

    src_block = text.split("## Sources", 1)[1].splitlines() if "## Sources" in text else []
    src = [l for l in src_block if re.match(r"^\[\d\] ", l)]
    chk(len(src) == 3, f"expected 3 source lines, got {len(src)}")
    active_refs = []
    for i, l in enumerate(src, 1):
        m = re.fullmatch(rf"\[{i}\] (https://\S+|Non utilisée)", l)
        chk(bool(m), f"bad source line {i}")
        if m:
            val = m.group(1)
            if val == "Non utilisée":
                continue
            chk(len(val) <= 800, f"source line {i} URL too long")
            active_refs.append(f"[{i}]")
            exp_url = expected.get("sources", {}).get(f"[{i}]")
            if exp_url:
                chk(val == exp_url, f"source [{i}] URL mismatch")
    body = text.split("## Sources")[0]
    vdate = hdr.get("Date de vérification", "")
    chk(re.search(r"consult[ée]e?s?", body, re.I) is not None, "body missing source consultation mention")
    chk(vdate and vdate in body, "body missing source consultation date")
    for ref in active_refs:
        chk(ref in body, f"body missing consultation info for {ref}")
    chk(any(x in body.lower() for x in ("version", "mise à jour", "mis à jour")), "body missing source version/update info")

    text_no_urls = re.sub(r"https?://\S+", " ", text)
    if EMAIL_RE.search(text_no_urls):
        chk(False, "donnée personnelle interdite: email/mailto détecté dans le texte")
    if PHONE_RE.search(text_no_urls):
        chk(False, "donnée personnelle interdite: numéro de téléphone détecté dans le texte")
    if HONORIFIC_RE.search(text_no_urls):
        warn(False, "honorifique suivi d'un nom propre détecté (vérifier absence de particulier nommé)")

    cordis = facts["cordis"]
    labels = {
        "Convention": cordis["convention"], "Plafond UE": cordis["plafond_ue"],
        "Coût total": cordis["cout_total"], "Coordinateur": cordis["coordinateur"],
        "Pays du coordinateur": cordis["pays_coordinateur"], "Début": cordis["debut"],
        "Fin": cordis["fin"], "Statut": cordis["statut"],
    }
    for label, exp in labels.items():
        m = re.search(rf"^{re.escape(label)}:\s*(.+)$", text, re.M)
        chk(bool(m), f"CORDIS line missing: {label}")
        if not m:
            continue
        got = m.group(1).strip()
        if label in ("Plafond UE", "Coût total") and re.fullmatch(r"\d+(?:\.\d{1,2})?", str(exp)):
            chk(bool(re.fullmatch(r"\d+(?:\.\d{1,2})?", got)), f"{label}: format décimal invalide: {got!r}")
            if re.fullmatch(r"\d+(?:\.\d{1,2})?", got):
                chk(Decimal(got) == Decimal(exp), f"{label}: {got} != {exp}")
        else:
            chk(got == exp, f"{label}: {got!r} != {exp!r}")
    if cordis.get("statut") == "TERMINATED":
        mfin = re.search(r"^## Financement et calcul\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        fin = mfin.group(1) if mfin else ""
        chk(("Annulation" in fin) or ("Arrêt en cours de projet" in fin), "TERMINATED sans mention 'Annulation' ou 'Arrêt en cours de projet'")

    fts = expected.get("fts", {})
    got_fts = {}
    for label in FTS_LABELS:
        m = re.search(rf"^{re.escape(label)}:\s*(.+)$", text, re.M)
        chk(bool(m), f"FTS line missing: {label}")
        if m:
            got_fts[label] = m.group(1).strip()
            exp = fts.get(label)
            if exp == "Indéterminé":
                chk(got_fts[label] == "Indéterminé", f"{label}: expected Indéterminé, got {got_fts[label]!r}")
            elif label == "Part payée":
                chk(bool(re.fullmatch(r"\d+(?:\.\d{2})? %", got_fts[label])), f"{label}: format invalide: {got_fts[label]!r}")
                chk(got_fts[label] == str(exp), f"{label}: {got_fts[label]} != {exp}")
            else:
                chk(bool(re.fullmatch(r"-?\d+(?:\.\d{1,2})?", got_fts[label])), f"{label}: format décimal invalide: {got_fts[label]!r}")
                if re.fullmatch(r"-?\d+(?:\.\d{1,2})?", got_fts[label]):
                    chk(Decimal(got_fts[label]) == Decimal(str(exp)), f"{label}: {got_fts[label]} != {exp}")
    paid_txt = got_fts.get("Paiements FTS", "")
    if re.fullmatch(r"-?\d+(?:\.\d{1,2})?", paid_txt) and re.fullmatch(r"\d+(?:\.\d{1,2})?", str(cordis["plafond_ue"])) and Decimal(cordis["plafond_ue"]) > 0:
        paid = Decimal(paid_txt)
        expected_pct = (Decimal(100) * paid / Decimal(cordis["plafond_ue"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        chk(got_fts.get("Part payée") == f"{expected_pct} %", f"Part payée recalc mismatch, expected {expected_pct} %")

    return errors, warns, text


def check_te_main(argv=None):
    parser = argparse.ArgumentParser(description="Contrôle v6 Transparence Europe (stdlib).")
    parser.add_argument("report_path")
    parser.add_argument("facts_path")
    parser.add_argument("--allow-suffixed-name", action="store_true")
    args = parser.parse_args(argv)
    facts = json.loads(Path(args.facts_path).read_text(encoding="utf-8"))
    errors, warns, text = check_report(args.report_path, facts, allow_suffixed_name=args.allow_suffixed_name)
    if errors:
        print("FAIL")
        for e in errors:
            print(" -", e)
        for w in warns:
            print(" WARN", w)
        return 1
    print(f"OK: {args.report_path} ({len(text)} chars) — v6 structure, CORDIS 8 lines, FTS 4 lines verified")
    for w in warns:
        print(" WARN", w)
    return 0


# ---------------------------------------------------------------------------
# check_format_only
# ---------------------------------------------------------------------------

def _case_dir_for_md(md_path):
    p = Path(md_path).resolve()
    return p.parent.parent if p.parent.name in ("runs", "ds", "hy", "bench") else None


def _raw_corpus_scoped(md_path, case_id):
    case_dir = _case_dir_for_md(md_path)
    if not case_dir:
        return None
    raw = case_dir / "raw"
    if not raw.is_dir():
        return None
    is_overlap = is_overlap_case(case_dir)
    corpus = {}
    for f in sorted(list(raw.glob("*.txt")) + list(raw.glob("*.html"))):
        try:
            corpus[f.name] = (source_ref_for_name(f.name, case_id, is_overlap), text_of(f))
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
    if "org_csv_lines" in bc and line_range(fc.get("org_csv_lines")) != line_range(bc.get("org_csv_lines")):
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
        elif not _num_eq(got, exp):
            errors.append(f"facts-base mismatch fts.lines.{label}: {got!r} != {exp!r}")
    if "exact_project_id_hits" in bf and not _num_eq(ff.get("exact_project_id_hits"), bf.get("exact_project_id_hits")):
        errors.append(f"facts-base mismatch fts.exact_project_id_hits: {ff.get('exact_project_id_hits')!r} != {bf.get('exact_project_id_hits')!r}")
    req_years = year_set(bf.get("years_checked", []))
    got_years = year_set(ff.get("years_checked", []))
    if req_years and not req_years <= got_years:
        errors.append(f"facts-base mismatch fts.years_checked: {ff.get('years_checked')} ne couvre pas {sorted(req_years)}")
    req_files = basenames(bf.get("files", []))
    got_files = basenames(ff.get("files", []))
    if req_files and not req_files <= got_files:
        errors.append(f"facts-base mismatch fts.files: {ff.get('files')} ne couvre pas {sorted(req_files)}")
    if "references" in bf and refs_of(ff) != refs_of(bf):
        errors.append(f"facts-base mismatch fts.references: {refs_of(ff)} != {refs_of(bf)}")
    if "conflicts" in bf and conflicts_of(ff) != conflicts_of(bf):
        errors.append(f"facts-base mismatch fts.conflicts: {conflicts_of(ff)} != {conflicts_of(bf)}")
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
        corpus = _raw_corpus_scoped(md_path, case_id)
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
                if corpus is None or ref in {sref for sref, txt in corpus.values() if q in txt}:
                    valid += 1
        if valid < 1:
            errors.append("qualitative_claims: aucune citation [1]/[3] non-boilerplate vérifiée littéralement dans le MD et la source correspondante")
    return errors


def check_format_only(md_path, facts_path, allow_suffixed_name=False):
    raw_bytes = Path(facts_path).read_bytes()
    facts = json.loads(raw_bytes.decode("utf-8"))
    errors = validate_contract(facts, md_path, raw_bytes)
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
        te_errors, te_warns, text = check_report(md_path, payload, allow_suffixed_name=allow_suffixed_name)
    except Exception as exc:
        te_errors, te_warns, text = [f"check_te erreur: {exc}"], [], ""
    errors.extend(te_errors)
    warns.extend(te_warns)
    return errors, warns, text


def check_format_main(argv=None):
    parser = argparse.ArgumentParser(description="Contrôle de forme/cohérence Transparence Europe (sans valeur externe).")
    parser.add_argument("md")
    parser.add_argument("facts_path")
    parser.add_argument("--allow-suffixed-name", action="store_true")
    args = parser.parse_args(argv)
    errors, warns, text = check_format_only(args.md, args.facts_path, allow_suffixed_name=args.allow_suffixed_name)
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


# ---------------------------------------------------------------------------
# compare (SSRF-safe, in-process check_report)
# ---------------------------------------------------------------------------

def is_waf_or_rate_limit_error(msg):
    return bool(WAF_BLOCK_RE.search(msg or ""))


def is_canonical_waf_waiver(url, msg, canonical_urls):
    return url in canonical_urls and is_official_eu_url(url) and is_waf_or_rate_limit_error(msg)


def _validate_public_https_url(url):
    parsed = urllib.parse.urlparse(str(url))
    if parsed.scheme.lower() != "https":
        raise ValueError(f"SSRF guard: schéma non-HTTPS refusé ({parsed.scheme!r})")
    host = parsed.hostname
    if not host:
        raise ValueError("SSRF guard: hôte manquant")
    port = parsed.port or 443
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"SSRF guard: résolution DNS impossible pour {host}: {exc}") from exc
    if not infos:
        raise ValueError(f"SSRF guard: aucune adresse résolue pour {host}")
    for info in infos:
        addr = info[4][0]
        if not ipaddress.ip_address(addr.split("%")[0]).is_global:
            raise ValueError(f"SSRF guard: IP non publique refusée ({host} -> {addr})")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_public_https_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def record_source_incident(*, grant_id, url, error, attempts, timeout_seconds, ai_model="", log_path=None):
    log_path = Path(log_path) if log_path is not None else SOURCE_HEALTH_LOG
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        host = ""
    payload = {
        "schema_version": "1.0",
        "description": "Journal partagé des échecs ou timeouts de chargement de sources rencontrés par compare.py.",
        "incidents": [],
    }
    if log_path.exists():
        try:
            existing = json.loads(log_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and isinstance(existing.get("incidents"), list):
                payload = existing
        except Exception:
            pass
    payload["incidents"].append({
        "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "grant_id": str(grant_id), "url": url, "host": host, "error": error,
        "attempts": attempts, "timeout_seconds": timeout_seconds,
        "reported_by": "compare.py", "ai_model": ai_model,
    })
    if len(payload["incidents"]) > MAX_HEALTH_LOG_ENTRIES:
        payload["incidents"] = payload["incidents"][-MAX_HEALTH_LOG_ENTRIES:]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def check_url_live(url, timeout=DEFAULT_LINK_TIMEOUT, retries=DEFAULT_LINK_RETRIES):
    try:
        _validate_public_https_url(url)
    except ValueError as exc:
        return False, str(exc), 0
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    headers = {
        "User-Agent": "transparence-europe-compare/1.0",
        "Accept": "text/html,application/json,*/*;q=0.8",
        "Accept-Encoding": "gzip",
        "Connection": "close",
    }
    last_err = "Unreachable"
    attempts_made = 0
    for attempt in range(max(1, retries)):
        attempts_made = attempt + 1
        for method in ("HEAD", "GET"):
            req = urllib.request.Request(url, headers=headers, method=method)
            try:
                with opener.open(req, timeout=timeout) as resp:
                    code = getattr(resp, "status", 200)
                    if 200 <= code < 400:
                        return True, f"HTTP {code}", attempts_made
                    last_err = f"HTTP {code}"
                    if code < 500:
                        return False, last_err, attempts_made
            except urllib.error.HTTPError as exc:
                if method == "HEAD" and exc.code in (403, 405, 501):
                    continue
                last_err = f"HTTP {exc.code}"
                if (exc.code >= 500 or exc.code == 429) and attempt < retries - 1:
                    break
                return False, last_err, attempts_made
            except ValueError as exc:
                return False, str(exc), attempts_made
            except Exception as exc:
                last_err = str(exc)
                if method == "HEAD":
                    continue
        if attempt < retries - 1:
            time.sleep(min(2.0, max(0.1, timeout / 45.0)))
    return False, f"Failed after {attempts_made} attempt(s) ({timeout}s timeout each): {last_err}", attempts_made


def evaluate_url(url, canonical_urls, *, grant_id, ai_model="", skip_network=False,
                 timeout=DEFAULT_LINK_TIMEOUT, retries=DEFAULT_LINK_RETRIES, log_path=None):
    if skip_network:
        return "SKIP", "HTTP non vérifié (--skip-network)", 0
    ok, msg, attempts = check_url_live(url, timeout=timeout, retries=retries)
    if ok:
        return "OK", msg, attempts
    if is_canonical_waf_waiver(url, msg, canonical_urls):
        record_source_incident(
            grant_id=grant_id, url=url,
            error=f"{msg} (waived: canonical official_eu URL blocked by WAF/rate-limit)",
            attempts=attempts, timeout_seconds=timeout, ai_model=ai_model, log_path=log_path,
        )
        return "WARN", f"{msg} (waiver WAF/rate-limit URL canonique officielle)", attempts
    record_source_incident(
        grant_id=grant_id, url=url, error=msg, attempts=attempts,
        timeout_seconds=timeout, ai_model=ai_model, log_path=log_path,
    )
    return "MISS", msg, attempts


def compare_main(argv=None):
    parser = argparse.ArgumentParser(description="Comparateur déterministe Transparence Europe.")
    parser.add_argument("registry")
    parser.add_argument("ds_path")
    parser.add_argument("hy_path")
    parser.add_argument("ds_rep")
    parser.add_argument("hy_rep")
    parser.add_argument("--skip-network", action="store_true")
    parser.add_argument("--allow-any-model", action="store_true")
    parser.add_argument("--config", default=None)
    parser.add_argument("--link-timeout", type=int, default=DEFAULT_LINK_TIMEOUT)
    args = parser.parse_args(argv)

    reg = json.loads(Path(args.registry).read_text(encoding="utf-8"))
    ds = json.loads(Path(args.ds_path).read_text(encoding="utf-8"))
    hy = json.loads(Path(args.hy_path).read_text(encoding="utf-8"))
    cid = str(reg["id"])
    verified = str(reg["verified"])
    base_dir = Path(args.registry).resolve().parent
    out = []
    counts = {"DATA": 0, "EDITO": 0, "SRC": 0, "MANQ": 0}

    def ok(msg): out.append("OK    " + msg)
    def note(msg): out.append("NOTE  " + msg)
    def edito(msg): counts["EDITO"] += 1; out.append("EDITO " + msg)
    def diff(msg): counts["DATA"] += 1; out.append("DIFF  " + msg)
    def src(msg): counts["SRC"] += 1; out.append("SRC   " + msg)
    def miss(msg): counts["MANQ"] += 1; out.append("MANQ  " + msg)

    def eq_field(name, a, b, expected=None, numeric=False, editorial=False):
        if numeric:
            da, db = parse_decimal(a), parse_decimal(b)
            de = parse_decimal(expected) if expected is not None else None
            good = da is not None and db is not None and da == db and (de is None or da == de)
            (ok if good else (edito if editorial else diff))(f"{name}: DS={a} HY={b}" + (f" attendu={expected}" if expected is not None else ""))
        else:
            good = a == b and (expected is None or a == expected)
            (ok if good else (edito if editorial else diff))(f"{name}: DS={a!r} HY={b!r}" + (f" attendu={expected!r}" if expected is not None else ""))

    ds_eff, hy_eff = ds.get("reasoning_effort"), hy.get("reasoning_effort")
    if args.allow_any_model:
        for tag, obj, eff in [("DS", ds, ds_eff), ("HY", hy, hy_eff)]:
            model = obj.get("model")
            if isinstance(model, str) and model.strip():
                ok(f"modèle {tag}={model}" + (f" #{eff}" if eff else "") + " (allow-any-model)")
            else:
                diff(f"modèle {tag} absent/vide (allow-any-model)")
    else:
        cfg = load_config(args.config) if args.config else load_config(os.environ.get("TE_CONFIG"))
        pairs = allowed_model_pairs(cfg)
        labels = {label for label, _eff in pairs}
        for tag, obj, eff in [("DS", ds, ds_eff), ("HY", hy, hy_eff)]:
            model = obj.get("model")
            eff_ok = eff in (None, "") or (model, str(eff)) in pairs
            if model in labels and eff_ok:
                ok(f"modèle {tag}={model}" + (f" #{eff}" if eff else ""))
            else:
                diff(f"modèle {tag} inattendu: {model} #{eff}")

    rc, dc, hc = reg["cordis"], ds["cordis"], hy["cordis"]
    for k in ["convention", "plafond_ue", "cout_total", "coordinateur", "pays_coordinateur", "debut", "fin", "statut"]:
        eq_field("cordis." + k, dc.get(k), hc.get(k), rc.get(k), numeric=k in ("plafond_ue", "cout_total"))
    for k in ["project_csv_line", "org_rows"]:
        eq_field("cordis." + k, dc.get(k), hc.get(k), rc.get(k), numeric=True)
    if line_range(dc.get("org_csv_lines")) == line_range(hc.get("org_csv_lines")) == line_range(rc.get("org_csv_lines")):
        ok(f"cordis.org_csv_lines={rc['org_csv_lines']}")
    else:
        diff(f"cordis.org_csv_lines: DS={dc.get('org_csv_lines')} HY={hc.get('org_csv_lines')} attendu={rc.get('org_csv_lines')}")
    for dk, rk in [("sum_net_ec_contribution", "somme_net_ec_contribution"), ("gap", "ecart")]:
        eq_field("cordis." + dk, dc.get(dk), hc.get(dk), rc.get(rk), numeric=True)

    rf, df, hf = reg, ds["fts"], hy["fts"]
    req_years = year_set(rf["fts"].get("years_checked", []))
    req_files = basenames(rf["fts"].get("files", []))
    for tag, obj in [("DS", df), ("HY", hf)]:
        if req_years <= year_set(obj.get("years_checked", [])) and req_files <= basenames(obj.get("files", [])):
            ok(f"fts.annees/fichiers requis couverts par {tag}")
        else:
            diff(f"fts.{tag} incomplet: years={obj.get('years_checked')} files={obj.get('files')} requis={sorted(req_years)}")
    for k in ("exact_project_id_hits", "acronym_hits"):
        eq_field("fts." + k, df.get(k), hf.get(k), rf["fts"].get(k, 0), numeric=True)
    for label in FTS_LABELS:
        exp = rf["expected"]["fts"].get(label) if "expected" in rf else rf["fts"]["lines"].get(label)
        eq_field("fts." + label, df.get("lines", {}).get(label), hf.get("lines", {}).get(label), exp, numeric=(exp != "Indéterminé"))
    r_refs, r_conf = refs_of(rf["fts"]), conflicts_of(rf["fts"])
    for name, getter, exp in [("references", refs_of, r_refs), ("conflicts", conflicts_of, r_conf)]:
        for tag, obj in [("DS", df), ("HY", hf)]:
            v = getter(obj)
            if v is None:
                diff(f"fts.{name} absent du JSON {tag}")
            elif v == exp:
                ok(f"fts.{name} {tag}={v}")
            else:
                diff(f"fts.{name} {tag}={v} attendu={exp}")

    vmap = {"Constat": "constat", "Résultat du calcul": "resultat", "Signalement associé": "signalement", "Pertinence": "pertinence"}
    for k in vmap:
        eq_field("verdict." + k, ds["verdict"].get(k), hy.get("verdict", {}).get(k), reg.get("expected", {}).get(vmap[k]), editorial=True)

    exp_src = reg.get("expected", {}).get("sources") or {
        "[1]": reg.get("sources", {}).get("cordis_fiche"),
        "[2]": reg.get("sources", {}).get("fts_help"),
        "[3]": reg.get("sources", {}).get("caar2024") or reg.get("sources", {}).get("cordis_reporting"),
    }

    def urls_by_ref(obj):
        d = {}
        for s in obj.get("sources_consulted", []):
            ref, u = s.get("ref"), s.get("url", "")
            if re.match(r"^https?://", str(u)):
                d.setdefault(ref, []).append(u)
        return d

    ds_urls, hy_urls = urls_by_ref(ds), urls_by_ref(hy)
    all_urls = set()
    for ref in ["[1]", "[2]", "[3]"]:
        a, b, e = ds_urls.get(ref, []), hy_urls.get(ref, []), [exp_src.get(ref)]
        if a == b == e:
            ok(f"source {ref} URL identique")
        else:
            src(f"source {ref}: DS={a} HY={b} attendu={e}")
        all_urls.update(a + b)

    canonical_urls = {str(u).strip() for u in (reg.get("sources", {}).get("cordis_fiche"), exp_src.get("[1]")) if u and is_official_eu_url(u)}
    for u in sorted(all_urls):
        kind, msg, _ = evaluate_url(u, canonical_urls, grant_id=cid, ai_model=str(hy.get("model", "")),
                                    skip_network=args.skip_network, timeout=args.link_timeout)
        if kind == "OK":
            ok(f"{msg} {u}")
        elif kind == "SKIP":
            note(f"{msg} {u}")
        elif kind == "WARN":
            out.append(f"WARN  {msg} {u}")
        else:
            miss(f"HTTP échec {u}: {msg}")

    for tag, obj in [("DS", ds), ("HY", hy)]:
        for s in obj.get("sources_consulted", []):
            seen_date = s.get("consulted") or s.get("date")
            if seen_date != verified:
                src(f"{tag} source {s.get('ref')} date consultation={seen_date} attendu={verified}")

    def versions_by_ref(obj):
        d = {}
        for s in obj.get("sources_consulted", []):
            if s.get("version"):
                d.setdefault(s.get("ref"), []).append(str(s["version"]))
        return d

    ds_ver, hy_ver = versions_by_ref(ds), versions_by_ref(hy)
    for ref in ["[1]", "[2]", "[3]"]:
        dv, hv = ds_ver.get(ref, []), hy_ver.get(ref, [])
        if not dv or not hv:
            src(f"version {ref}: DS={dv} HY={hv} (champ manquant)")
            continue
        ddates = set(re.findall(r"\d{4}-\d{2}-\d{2}", " ".join(dv)))
        hdates = set(re.findall(r"\d{4}-\d{2}-\d{2}", " ".join(hv)))
        if ddates and hdates and not (ddates & hdates):
            src(f"version {ref} dates incompatibles: DS={sorted(ddates)} HY={sorted(hdates)}")
        else:
            ok(f"version {ref} cohérente")

    corpus = {}
    case_raw = base_dir / "raw"
    if case_raw.is_dir():
        for p in sorted(list(case_raw.glob("*.html")) + list(case_raw.glob("*.txt"))):
            corpus[p.name] = text_of(p)
    rdir = raw_root()
    if (rdir / "fts_help.html").exists():
        corpus["fts_help.html"] = text_of(rdir / "fts_help.html")
    for tag, obj in [("DS", ds), ("HY", hy)]:
        claims = obj.get("qualitative_claims", [])
        if not claims:
            miss(f"{tag}: aucune citation qualitative")
        for c in claims:
            q = norm(c.get("quote", ""))
            found = [name for name, txt in corpus.items() if q and q in txt]
            if found:
                ok(f"{tag} citation {c.get('ref')} trouvée dans {found[0]}")
            else:
                miss(f"{tag} citation {c.get('ref')} INTROUVABLE: {q[:90]}")

    for tag, path, obj in [("DS", args.ds_rep, ds), ("HY", args.hy_rep, hy)]:
        try:
            t = Path(path).read_text(encoding="utf-8")
        except Exception as e:
            miss(f"{tag} rapport illisible: {e}")
            continue
        exp = {
            "modele": obj.get("model"),
            "constat": obj.get("verdict", {}).get("Constat"),
            "resultat": obj.get("verdict", {}).get("Résultat du calcul"),
            "signalement": obj.get("verdict", {}).get("Signalement associé"),
            "pertinence": obj.get("verdict", {}).get("Pertinence"),
            "fts": obj.get("fts", {}).get("lines", {}),
            "sources": {ref: urls[0] for ref, urls in urls_by_ref(obj).items() if ref in ("[1]", "[2]", "[3]")},
        }
        payload = {"id": cid, "cordis": obj.get("cordis", {}), "expected": exp}
        errs, warns, _ = check_report(path, payload, allow_suffixed_name=Path(path).name.startswith(f"TE-{cid}__"))
        if not errs:
            ok(f"{tag} check_te OK ({len(t)} car.)")
            for w in warns:
                note(f"{tag} WARN {w}")
        else:
            miss(f"{tag} check_te FAIL: " + "; ".join(errs))

        nmd = norm(t)
        m = re.search(r"^- Modèle — (.+)$", t, re.M)
        if not m or m.group(1).strip() != obj.get("model"):
            miss(f"{tag} modèle JSON absent/différent du MD")
        for k, v in obj.get("verdict", {}).items():
            m = re.search(rf"^- {re.escape(k)} — (.+)$", t, re.M)
            if not m or m.group(1).strip() != v:
                miss(f"{tag} verdict {k} JSON={v!r} absent/différent du MD")
        for label, key, is_num in CORDIS_LABELS:
            m = re.search(rf"^{re.escape(label)}:\s*(.+)$", t, re.M)
            jv = obj.get("cordis", {}).get(key)
            good = bool(m) and ((parse_decimal(m.group(1)) == parse_decimal(jv)) if is_num else (m.group(1).strip() == jv))
            if not good:
                miss(f"{tag} ligne MD {label}: {m.group(1).strip() if m else None!r} != JSON {jv!r}")
        for label, jv in obj.get("fts", {}).get("lines", {}).items():
            m = re.search(rf"^{re.escape(label)}:\s*(.+)$", t, re.M)
            if not m or m.group(1).strip() != jv:
                miss(f"{tag} ligne MD {label}: {m.group(1).strip() if m else None!r} != JSON {jv!r}")
        claims = obj.get("qualitative_claims", [])
        substantive = [c for c in claims if not is_boilerplate(c.get("quote", ""))]
        probative = [c for c in substantive if str(c.get("ref", "")).strip().startswith(("[1]", "[3]"))]
        present = [c for c in substantive if norm(c.get("quote", "")) and norm(c.get("quote", "")) in nmd]
        present_probative = [c for c in probative if norm(c.get("quote", "")) and norm(c.get("quote", "")) in nmd]
        if claims and not substantive:
            miss(f"{tag} aucune citation substantive (boilerplate uniquement)")
        elif substantive and not present:
            miss(f"{tag} aucune citation du JSON reprise dans le MD")
        elif probative and not present_probative:
            miss(f"{tag} aucune citation probante de [1] ou [3] reprise dans le MD")
        for c in substantive:
            q = norm(c.get("quote", ""))
            if q and q not in nmd:
                note(f"{tag} citation JSON non reprise dans le MD: {q[:70]}")

    print(f"=== Comparateur Transparence Europe {cid} ===")
    print("\n".join(out))
    print(f"BILAN: DATA_DIFF={counts['DATA']} MANQUANT={counts['MANQ']} SOURCE_DIFF={counts['SRC']} EDITO_DIFF={counts['EDITO']}")
    if counts["DATA"] == 0 and counts["MANQ"] == 0 and counts["SRC"] == 0:
        print("RESULTAT: DONNEES VALIDEES (mécanique)" + (" — verdicts à arbitrer" if counts["EDITO"] else ""))
        return 0
    print("RESULTAT: NON VALIDE — exception(s) réelle(s) à corriger")
    return 1


# ---------------------------------------------------------------------------
# select_best
# ---------------------------------------------------------------------------

def md_controlled_lines(md):
    vals = {}
    for label in [x[0] for x in CORDIS_LABELS] + FTS_LABELS:
        m = re.search(rf"^{re.escape(label)}:\s*(.+)$", md, re.M)
        vals[label] = m.group(1).strip() if m else None
    return vals


def check_candidate_data(facts, md, registry):
    errors, warns = [], []
    rc = registry.get("cordis", {})
    fc = facts.get("cordis", {}) if isinstance(facts.get("cordis"), dict) else {}
    for k in ["convention", "coordinateur", "pays_coordinateur", "debut", "fin", "statut"]:
        if str(fc.get(k)) != str(rc.get(k)):
            errors.append(f"cordis.{k}: {fc.get(k)!r} != {rc.get(k)!r}")
    for k, rk in [("plafond_ue", "plafond_ue"), ("cout_total", "cout_total"), ("project_csv_line", "project_csv_line"), ("org_rows", "org_rows")]:
        if not _num_eq(fc.get(k), rc.get(rk)):
            errors.append(f"cordis.{k}: {fc.get(k)!r} != {rc.get(rk)!r}")
    noncanonical = []
    for k, rk, legacy in [("sum_net_ec_contribution", "somme_net_ec_contribution", "somme_net_ec_contribution"), ("gap", "ecart", "ecart")]:
        val = fc.get(k)
        if val is None and fc.get(legacy) is not None:
            val = fc.get(legacy)
            noncanonical.append(legacy)
        if not _num_eq(val, rc.get(rk)):
            errors.append(f"cordis.{k}: {val!r} != {rc.get(rk)!r}")
    if noncanonical:
        warns.append("cordis: clé(s) non canonique(s) utilisée(s): " + ", ".join(sorted(set(noncanonical))))
    if line_range(fc.get("org_csv_lines")) != line_range(rc.get("org_csv_lines")):
        errors.append(f"cordis.org_csv_lines: {fc.get('org_csv_lines')} != {rc.get('org_csv_lines')}")

    ml = md_controlled_lines(md)
    for label, key, is_num in CORDIS_LABELS:
        got, exp = ml.get(label), rc.get(key)
        if not (_num_eq(got, exp) if is_num else (got == exp)):
            errors.append(f"MD.{label}: {got!r} != {exp!r}")

    rf = registry.get("fts", {})
    ff = facts.get("fts", {}) if isinstance(facts.get("fts"), dict) else {}
    flines = ff.get("lines") if isinstance(ff.get("lines"), dict) else {}
    rf_lines = rf.get("lines", {})
    for label in FTS_LABELS:
        exp = rf_lines.get(label)
        got_facts, got_md = flines.get(label), ml.get(label)
        if exp == "Indéterminé":
            if got_facts != "Indéterminé":
                errors.append(f"fts.{label}: {got_facts!r} != 'Indéterminé'")
            if got_md != "Indéterminé":
                errors.append(f"MD.{label}: {got_md!r} != 'Indéterminé'")
        elif label == "Part payée":
            if str(got_facts) != str(exp):
                errors.append(f"fts.{label}: {got_facts!r} != {exp!r}")
            if str(got_md) != str(exp):
                errors.append(f"MD.{label}: {got_md!r} != {exp!r}")
        else:
            if not _num_eq(got_facts, exp):
                errors.append(f"fts.{label}: {got_facts!r} != {exp!r}")
            if not _num_eq(got_md, exp):
                errors.append(f"MD.{label}: {got_md!r} != {exp!r}")

    req_years = year_set(rf.get("years_checked", []))
    if not req_years <= year_set(ff.get("years_checked", [])):
        errors.append(f"fts.years_checked: {ff.get('years_checked')} ne couvre pas {sorted(req_years)}")
    req_files = basenames(rf.get("files", []))
    if req_files and not req_files <= basenames(ff.get("files", [])):
        errors.append(f"fts.files: {ff.get('files')} ne couvre pas {sorted(req_files)}")
    if not _num_eq(ff.get("exact_project_id_hits"), rf.get("exact_project_id_hits")):
        errors.append(f"fts.exact_project_id_hits: {ff.get('exact_project_id_hits')!r} != {rf.get('exact_project_id_hits')!r}")
    if refs_of(ff) != refs_of(rf):
        errors.append(f"fts.references: {refs_of(ff)} != {refs_of(rf)}")
    if conflicts_of(ff) != conflicts_of(rf):
        errors.append(f"fts.conflicts: {conflicts_of(ff)} != {conflicts_of(rf)}")

    if not _num_eq(ff.get("acronym_hits"), rf.get("acronym_hits")):
        warns.append(f"fts.acronym_hits: {ff.get('acronym_hits')!r} != {rf.get('acronym_hits')!r}")
    claims = facts.get("qualitative_claims", [])
    if not isinstance(claims, list):
        warns.append("qualitative_claims n'est pas une liste")
        claims = []
    unstructured = sum(
        1 for c in claims
        if not isinstance(c, dict) or not str(c.get("ref", "")).strip() or not str(c.get("quote", "")).strip()
    )
    if unstructured:
        warns.append(f"qualitative_claims: {unstructured} citation(s) non structurée(s) (objet ref/quote requis)")
    return errors, warns


def load_corpus(case_dir, case_id):
    corpus = {}
    raw = Path(case_dir) / "raw"
    if raw.is_dir():
        for p in sorted(list(raw.glob("*.html")) + list(raw.glob("*.txt"))):
            corpus[p.name] = text_of(p)
    help_path = raw_root() / "fts_help.html"
    if help_path.exists():
        corpus["fts_help.html"] = text_of(help_path)
    return corpus


def evaluate_citations(facts, md, corpus, case_id, is_overlap=False):
    nmd = norm(md)
    claims = facts.get("qualitative_claims", [])
    if not isinstance(claims, list):
        claims = []
    stats = {
        "total_claims": len(claims), "non_boilerplate": 0, "valid_in_md": 0,
        "valid_in_corpus": 0, "probative_valid": 0, "structured_probative_valid": 0, "details": [],
    }
    for c in claims:
        quote = c if isinstance(c, str) else str(c.get("quote", "")) if isinstance(c, dict) else ""
        ref = None if not isinstance(c, dict) else c.get("ref")
        q = norm(quote)
        if not q or is_boilerplate(q):
            continue
        stats["non_boilerplate"] += 1
        in_md = q in nmd
        hits = [name for name, txt in corpus.items() if q in txt]
        implied = {source_ref_for_name(name, case_id, is_overlap=is_overlap) for name in hits}
        in_corpus = bool(hits)
        if in_md:
            stats["valid_in_md"] += 1
        if in_corpus:
            stats["valid_in_corpus"] += 1
        structured = isinstance(c, dict) and bool(str(ref or "").strip())
        if structured:
            ref_str = str(ref).strip()
            probative = ref_str in ("[1]", "[3]") and (ref_str in implied)
        else:
            probative = bool(implied & {"[1]", "[3]"})
        valid_probative = in_md and in_corpus and probative
        if valid_probative:
            stats["probative_valid"] += 1
            if structured:
                stats["structured_probative_valid"] += 1
        stats["details"].append({
            "quote": q[:80], "ref": ref, "structured": structured,
            "in_md": in_md, "in_corpus": in_corpus, "probative": valid_probative,
        })
    return stats


def _line_near_label(md, label_pat, line_num, window=70):
    if line_num is None:
        return False
    ln = re.escape(str(line_num))
    num_pat = rf"(?:\blignes?\s+|\bl\.\s*)(?:\d+\s*(?:[-–—àa,]|et)\s*)*{ln}(?![\w\]])"
    pat = (
        rf"(?is)(?:{label_pat})[^\n.;]{{0,{window}}}{num_pat}"
        rf"|{num_pat}[^\n.;]{{0,{window}}}(?:{label_pat})"
    )
    return re.search(pat, md) is not None


def traceability(facts, md, registry):
    rc = registry.get("cordis", {})
    rf = registry.get("fts", {})
    hits_lines = [int(h["line"]) for h in (rf.get("hits_all", []) or []) if isinstance(h, dict) and h.get("line") is not None]
    checks = []
    proj_line = rc.get("project_csv_line")
    checks.append(bool(proj_line) and _line_near_label(md, r"project\.csv", proj_line, window=50))
    org_lines = line_range(rc.get("org_csv_lines")) or []
    checks.append(bool(org_lines) and all(_line_near_label(md, r"organization\.csv", x, window=70) for x in org_lines))
    if hits_lines:
        lo, hi = min(hits_lines), max(hits_lines)
        fts_pat = r"(?:FTS|_FTS_dataset_en\.csv)"
        checks.append(_line_near_label(md, fts_pat, lo, window=90) and _line_near_label(md, fts_pat, hi, window=90))
    else:
        checks.append("FTS" in md.upper())
    return sum(1 for x in checks if x), checks


def find_session_ids(meta, slug):
    found = []

    def walk(node):
        if isinstance(node, dict):
            sid = node.get("sessionID") or node.get("session_id") or node.get("sessionId")
            if sid and slug in json.dumps(node, ensure_ascii=False, default=str):
                found.append(str(sid))
            for k, v in node.items():
                if isinstance(v, str) and slug in str(k) and re.match(r"ses_", v):
                    found.append(v)
                walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(meta)
    return sorted(set(found))


def audit_leak(session_id, case_id, own_slug, own_effort, db_path, candidates=None):
    if not db_path or not Path(db_path).exists():
        return False, []
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        rows = con.execute("select data from session_part where session_id=? order by ordinal", (session_id,)).fetchall()
        con.close()
    except sqlite3.Error:
        return False, []
    if not rows:
        return False, []
    leaks = []
    for (data,) in rows:
        try:
            d = json.loads(data)
        except Exception:
            continue
        if d.get("type") != "tool":
            continue
        inp = (d.get("state") or {}).get("input") or {}
        if not isinstance(inp, dict):
            continue
        name = d.get("name", "?")
        blob = "\n".join(str(inp[k]) for k in ("command", "path", "filePath", "file_path", "pattern", "glob", "url") if isinstance(inp.get(k), str))
        if "open-eu-audit" in blob:
            leaks.append(f"{name}: open-eu-audit")
        if re.search(r"registry\.json", blob, re.I):
            leaks.append(f"{name}: registry.json")
        if re.search(r"expected-(?:audit|bench|ds|hy)", blob, re.I):
            leaks.append(f"{name}: expected")
        if re.search(r"(?:^|[/\\])FINAL(?:[/\\]|$)", blob):
            leaks.append(f"{name}: FINAL")
        for m in re.finditer(r"cases/([A-Za-z0-9_-]+)", blob):
            if m.group(1) != case_id:
                leaks.append(f"{name}: autre dossier cases/{m.group(1)}")
        for cand in (candidates or []):
            if cand["slug"] == own_slug and cand["effort"] == own_effort:
                continue
            if f"__{cand['slug']}__{cand['effort']}" in blob or f"__{cand['slug']}__" in blob:
                leaks.append(f"{name}: sortie concurrente {cand['slug']}")
    return bool(leaks), sorted(set(leaks))


def find_candidate_files(runs_dir, case_id, slug, effort):
    runs_dir = Path(runs_dir)
    md = runs_dir / f"TE-{case_id}__{slug}__{effort}.md"
    facts = runs_dir / f"facts-{case_id}__{slug}__{effort}.json"
    if not md.exists():
        cands = sorted(runs_dir.glob(f"TE-{case_id}__{slug}*.md"))
        md = cands[0] if cands else md
    if not facts.exists():
        cands = sorted(runs_dir.glob(f"facts-{case_id}__{slug}*.json"))
        facts = cands[0] if cands else facts
    return md, facts


def ranking_key(result, priority):
    citations = result.get("citations", {})
    probative = citations.get("probative_valid", 0)
    return (
        -result.get("warning_count", 0),
        min(probative, 2),
        result.get("trace_count", 0),
        probative,
        citations.get("structured_probative_valid", 0),
        int(result.get("margin_ok", False)),
        -priority,
    )


def evaluate_candidate(cand, case_id, case_dir, runs_dir, registry, expected, meta, db_path, candidates=None):
    slug, effort, label = cand["slug"], cand["effort"], cand["label"]
    md_path, facts_path = find_candidate_files(runs_dir, case_id, slug, effort)
    reasons, warnings, checks = [], [], {}
    result = {
        "slug": slug, "effort": effort, "label": label, "priority": cand["priority"],
        "md_path": str(md_path), "facts_path": str(facts_path),
        "reasons": reasons, "warnings": warnings, "eligible": False,
    }
    if not md_path.exists():
        reasons.append(f"rapport absent: {md_path}")
    if not facts_path.exists():
        reasons.append(f"facts JSON absent: {facts_path}")
    if reasons:
        return result
    md = md_path.read_text(encoding="utf-8")
    try:
        facts = json.loads(facts_path.read_text(encoding="utf-8"))
    except Exception as exc:
        reasons.append(f"facts JSON illisible: {exc}")
        return result
    result["model"] = facts.get("model")

    sids = find_session_ids(meta, slug) if meta else []
    leak_details = []
    if sids and db_path and Path(db_path).exists():
        for sid in sids:
            leaked, details = audit_leak(sid, case_id, slug, effort, db_path, candidates)
            if leaked:
                leak_details.extend(details)
    if leak_details:
        reasons.append("LEAK: " + "; ".join(leak_details))
    checks["leak"] = not leak_details

    try:
        errors, check_warns, text = check_report(str(md_path), expected, allow_suffixed_name=True)
    except Exception as exc:
        errors, check_warns, text = [f"check_te erreur: {exc}"], [], md
    result["check_te_warnings"] = check_warns
    if errors:
        reasons.append("check_te FAIL: " + "; ".join(errors))
    checks["check_te"] = not errors

    data_errors, secondary = check_candidate_data(facts, md, registry)
    warnings.extend(secondary)
    if data_errors:
        reasons.append("erreurs données: " + "; ".join(data_errors[:6]) + (f" (+{len(data_errors)-6})" if len(data_errors) > 6 else ""))
    checks["data"] = not data_errors

    corpus = load_corpus(case_dir, case_id)
    citations = evaluate_citations(facts, md, corpus, case_id, is_overlap=is_overlap_case(case_dir))
    result["citations"] = citations
    if citations["probative_valid"] < 1:
        reasons.append("aucune citation probante [1]/[3] non-boilerplate vérifiée dans le MD et la source correspondante")
    checks["citations"] = citations["probative_valid"] >= 1

    trace_count, trace_checks = traceability(facts, md, registry)
    result["length"] = len(text)
    result["margin_ok"] = len(text) <= 3740
    result["trace_count"] = trace_count
    result["trace_checks"] = trace_checks
    result["warning_count"] = len(warnings)
    result["checks"] = checks
    result["verdict"] = facts.get("verdict", {})
    result["eligible"] = all(checks.values())
    result["score"] = ranking_key(result, cand["priority"])
    return result


def verdict_diff(c1, c2):
    keys = ["Constat", "Résultat du calcul", "Signalement associé", "Pertinence"]
    l1 = c1.get("label") or c1.get("slug") or "model1"
    l2 = c2.get("label") or c2.get("slug") or "model2"
    return [
        f"{k}: {l1}={c1.get('verdict', {}).get(k)!r} / {l2}={c2.get('verdict', {}).get(k)!r}"
        for k in keys if c1.get("verdict", {}).get(k) != c2.get("verdict", {}).get(k)
    ]


def critical_disagreements(eligible):
    if len(eligible) < 2:
        return []
    issues = []
    constats = {r["label"]: (r.get("verdict") or {}).get("Constat") for r in eligible}
    if len(set(constats.values())) > 1 and "Signaler une anomalie" in constats.values():
        issues.append("désaccord critique sur Constat ('Signaler une anomalie') : " + ", ".join(f"{k}={v!r}" for k, v in constats.items()))
    calc = {r["label"]: (r.get("verdict") or {}).get("Résultat du calcul") for r in eligible}
    if "Calcul reproduit" in calc.values() and "Contesté" in calc.values():
        issues.append("désaccord critique sur Résultat du calcul (Calcul reproduit vs Contesté) : " + ", ".join(f"{k}={v!r}" for k, v in calc.items()))
    return issues


def _compute_edito_diff(results):
    with_verdict = [r for r in results if r.get("verdict")]
    if len(with_verdict) <= 1:
        return "non applicable", []
    diffs = []
    for k in ["Constat", "Résultat du calcul", "Signalement associé", "Pertinence"]:
        vals = [(r.get("label") or r.get("slug"), r["verdict"].get(k)) for r in with_verdict]
        if len({v for _, v in vals}) > 1:
            diffs.append(f"{k}: " + " / ".join(f"{lbl}={v!r}" for lbl, v in vals))
    return ("oui" if diffs else "non"), diffs


def score_line(r):
    if not r.get("checks"):
        return "éliminé (" + "; ".join(r["reasons"]) + ")"
    c = r.get("citations", {})
    return (
        f"avertissements={r.get('warning_count', 0)}, citations probantes={c.get('probative_valid', 0)}"
        f" (structurées={c.get('structured_probative_valid', 0)}), traçabilité={r.get('trace_count', 0)}/3,"
        f" marge≤3740={'oui' if r.get('margin_ok') else 'non'}, longueur={r.get('length', 0)}"
        + (", statut=éligible" if r.get("eligible") else f", statut=éliminé ({'; '.join(r['reasons'])})")
    )


def write_selection_json(case_dir, case_id, status, results, winner, expected,
                         edito_diff="non applicable", edito_diffs=None, critical_issues=None):
    src = expected.get("expected", {}).get("sources", {})
    payload = {
        "case_id": case_id,
        "status": status,
        "winner": (
            {
                "slug": winner["slug"], "label": winner["label"], "effort": winner["effort"],
                "length": winner.get("length", 0),
                "probative_citations": (winner.get("citations") or {}).get("probative_valid", 0),
                "trace_count": winner.get("trace_count", 0),
            }
            if winner else None
        ),
        "edito_diff": edito_diff,
        "edito_diffs": edito_diffs or [],
        "critical_disagreements": critical_issues or [],
        "urls": {k: src.get(k) for k in ["[1]", "[2]", "[3]"]},
        "candidates": [
            {
                "slug": r["slug"], "label": r["label"], "effort": r["effort"],
                "eligible": bool(r.get("eligible")),
                "warning_count": r.get("warning_count", 0),
                "probative_citations": (r.get("citations") or {}).get("probative_valid", 0),
                "structured_probative_citations": (r.get("citations") or {}).get("structured_probative_valid", 0),
                "trace_count": r.get("trace_count", 0),
                "length": r.get("length", 0),
                "verdict": r.get("verdict", {}),
                "reasons": r.get("reasons", []),
            }
            for r in results
        ],
    }
    path = Path(case_dir) / "selection.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def write_needs_review(case_dir, case_id, results, critical_issues=None):
    lines = [f"# NEEDS-REVIEW — {case_id}", ""]
    if critical_issues:
        lines.append(f"Désaccord critique entre candidats éligibles : arbitrage humain obligatoire. Aucun `FINAL/TE-{case_id}.md` n'a été créé.")
        lines += ["", "## Désaccords critiques"] + [f"- {i}" for i in critical_issues] + [""]
    else:
        lines += [f"Aucun candidat n'a passé les verrous bloquants. Aucun `FINAL/TE-{case_id}.md` n'a été créé.", ""]
    for r in results:
        lines.append(f"## {r['label']} — {r['effort']}")
        lines += [f"- {reason}" for reason in r["reasons"]] if r["reasons"] else ["- éligible"]
        lines.append("")
    path = Path(case_dir) / "NEEDS-REVIEW.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def write_selection(case_dir, case_id, results, winner, expected):
    lines = [
        f"# SELECTION — {case_id}", "",
        f"- Fichier prêt à uploader : cases/{case_id}/FINAL/TE-{case_id}.md",
        f"- Modèle retenu : {winner['label']} (#{winner['effort']})",
    ]
    lines += [f"- Score {r['label']} : {score_line(r)}" for r in results]
    lines.append(f"- Longueur finale : {winner.get('length', 0)} caractères")
    edito_diff, diffs = _compute_edito_diff(results)
    if edito_diff == "non applicable":
        lines.append("- EDITO_DIFF : non applicable (1 seul candidat complet)")
    elif edito_diff == "oui":
        lines.append("- EDITO_DIFF : oui — " + " ; ".join(diffs))
    else:
        lines.append("- EDITO_DIFF : non (verdicts identiques)")
    src = expected.get("expected", {}).get("sources", {})
    lines.append("- URLs : " + " · ".join(f"{k} {src.get(k, '—')}" for k in ["[1]", "[2]", "[3]"]))
    path = Path(case_dir) / "SELECTION.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    write_selection_json(case_dir, case_id, "final", results, winner, expected, edito_diff, diffs)
    return path


def select_case(case_id, case_dir, runs_dir, db_path=None, config=None, candidates=None):
    case_dir, runs_dir = Path(case_dir), Path(runs_dir)
    db_path = Path(db_path) if db_path else OPENCODE_DB
    if candidates is None:
        cfg = config if config is not None else load_config(os.environ.get("TE_CONFIG"))
        candidates = candidates_from_config(cfg) or discover_candidates(case_id, runs_dir)
    registry = json.loads((case_dir / "registry.json").read_text(encoding="utf-8"))
    expected = json.loads((case_dir / "expected-audit.json").read_text(encoding="utf-8"))
    meta_path = runs_dir / "run-meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else None
    results = [evaluate_candidate(c, case_id, case_dir, runs_dir, registry, expected, meta, db_path, candidates) for c in candidates]
    eligible = [r for r in results if r["eligible"]]
    if not eligible:
        edito_diff, diffs = _compute_edito_diff(results)
        write_needs_review(case_dir, case_id, results)
        write_selection_json(case_dir, case_id, "needs_review", results, None, expected, edito_diff, diffs)
        return 2, None, results
    crit = critical_disagreements(eligible)
    if crit:
        edito_diff, diffs = _compute_edito_diff(results)
        write_needs_review(case_dir, case_id, results, critical_issues=crit)
        write_selection_json(case_dir, case_id, "needs_review", results, None, expected, edito_diff, diffs, crit)
        return 2, None, results
    winner = max(eligible, key=lambda r: r["score"])
    final_dir = case_dir / "FINAL"
    final_dir.mkdir(parents=True, exist_ok=True)
    final_md = final_dir / f"TE-{case_id}.md"
    final_md.write_bytes(Path(winner["md_path"]).read_bytes())
    errs, _, _ = check_report(str(final_md), expected, allow_suffixed_name=False)
    if errs:
        winner["eligible"] = False
        winner["reasons"].append("vérification finale check_te FAIL: " + " | ".join(errs))
        if final_md.exists():
            final_md.unlink()
        edito_diff, diffs = _compute_edito_diff(results)
        write_needs_review(case_dir, case_id, results)
        write_selection_json(case_dir, case_id, "needs_review", results, None, expected, edito_diff, diffs)
        return 2, None, results
    write_selection(case_dir, case_id, results, winner, expected)
    return 0, final_md, results


def select_main(argv=None):
    parser = argparse.ArgumentParser(description="Sélecteur déterministe du rapport final Transparence Europe.")
    parser.add_argument("case_id")
    parser.add_argument("--runs-dir", default=None)
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)
    if not ID_RE.match(args.case_id):
        print(f"FAIL: ID invalide: {args.case_id!r}")
        return 1
    case_dir = cases_root() / args.case_id
    runs_dir = Path(args.runs_dir) if args.runs_dir else case_dir / "runs"
    if not case_dir.is_dir():
        print(f"FAIL: dossier introuvable: {case_dir}")
        return 1
    if not (case_dir / "registry.json").exists() or not (case_dir / "expected-audit.json").exists():
        print(f"FAIL: registry.json ou expected-audit.json absent dans {case_dir} (lancer finalize_case.py)")
        return 1
    cfg = load_config(args.config) if args.config else load_config(os.environ.get("TE_CONFIG"))
    candidates = candidates_from_config(cfg) if cfg else []
    if not candidates:
        candidates = discover_candidates(args.case_id, runs_dir)
    rc, final_md, results = select_case(args.case_id, case_dir, runs_dir, config=cfg, candidates=candidates)
    for r in results:
        print(f"- {r['label']} (#{r['effort']}): " + score_line(r))
    print(f"OK: {final_md}" if rc == 0 else f"NEEDS-REVIEW: {case_dir / 'NEEDS-REVIEW.md'}")
    return rc


# ---------------------------------------------------------------------------
# finalize_case (in-process extract_facts + select_case)
# ---------------------------------------------------------------------------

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


def finalize_case(case_id, runs_dir=None, config_path=None):
    if not ID_RE.match(case_id):
        print(f"FAIL: ID invalide: {case_id!r}")
        return 1
    case_dir = cases_root() / case_id
    if not case_dir.is_dir():
        print(f"FAIL: dossier introuvable: {case_dir}")
        return 1
    try:
        registry = extract_facts(case_id, raw_dir=raw_root())
    except Exception as exc:
        print(f"FAIL: extract_facts: {exc}")
        return 1
    reg_path = case_dir / "registry.json"
    reg_path.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    flag_path = case_dir / "audit_flag.json"
    audit_flag = json.loads(flag_path.read_text(encoding="utf-8")) if flag_path.exists() else {}
    expected_path = case_dir / "expected-audit.json"
    expected_path.write_text(json.dumps(build_expected_audit(registry, audit_flag), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"OK: {reg_path.name} + {expected_path.name} générés")

    rdir = Path(runs_dir) if runs_dir else case_dir / "runs"
    cfg = load_config(config_path) if config_path else load_config(os.environ.get("TE_CONFIG"))
    candidates = candidates_from_config(cfg) if cfg else []
    if not candidates:
        candidates = discover_candidates(case_id, rdir)
    rc, final_md, results = select_case(case_id, case_dir, rdir, config=cfg, candidates=candidates)
    for r in results:
        print(f"- {r['label']} (#{r['effort']}): " + score_line(r))
    if rc != 0:
        print(f"NEEDS-REVIEW: {case_dir / 'NEEDS-REVIEW.md'}")
        return rc
    print(f"Carte finale de dépôt : {final_md} ({final_md.stat().st_size} octets)")
    print("Aucun envoi effectué : revue humaine et dépôt manuel uniquement.")
    return 0


def finalize_main(argv=None):
    parser = argparse.ArgumentParser(description="Finalise un dossier Transparence Europe (registry + expected + sélection).")
    parser.add_argument("case_id")
    parser.add_argument("--runs-dir", default=None)
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)
    return finalize_case(args.case_id, runs_dir=args.runs_dir, config_path=args.config)
