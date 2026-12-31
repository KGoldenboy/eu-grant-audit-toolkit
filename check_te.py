#!/usr/bin/env python3
"""Minimal Transparence Europe v6 pilot checker (stdlib only).
Usage: python3 check_te.py TE-<ID>.md facts-<ID>.json [--allow-suffixed-name]
Checks deterministic blocks: structure, CORDIS/FTS lines, exact amounts, v6 guardrails, legal wording.
"""
import argparse
import json
import re
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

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
HONORIFIC_RE = re.compile(
    r"\b(?:M\.|Mme|Mr|Mrs|Ms|Dr|Pr)\s+(?!Sc\b|rer\b)[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]{2,}"
)
QUOTED_SPAN_RE = re.compile(r"«[^»]*»|\"[^\"]*\"")


def _strip_quoted_and_urls(text):
    s = re.sub(r"https?://\S+", " ", text)
    return QUOTED_SPAN_RE.sub(" ", s)


def _strip_legal_exempt(text, fid):
    out = []
    for i, line in enumerate(text.splitlines()):
        if i == 0 and line.startswith(f"# {fid} — "):
            continue
        if line.startswith("Coordinateur:"):
            continue
        out.append(line)
    return _strip_quoted_and_urls("\n".join(out))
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

    # 1. structure v6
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
    hdr = {}
    seen = []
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
    # cohérence Constat <-> Signalement associé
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

    # 1b. filtre légal FR + EN (titre officiel, coordinateur, URLs et citations verbatim exemptés)
    prose = _strip_legal_exempt(text, fid)
    found = sorted({m.group(0).lower() for m in BLOCKED_WORDS_RE.finditer(prose)})
    chk(not found, f"termes accusatoires interdits: {found}")

    # Conclusion <= 2 phrases (hors décimales et abréviations p./n°/art./M.)
    mconc = re.search(r"^## Conclusion\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if mconc:
        c = re.sub(r"\s+", " ", mconc.group(1)).strip()
        c = re.sub(r"(?<=\d)\.(?=\d)", "§", c)
        c = re.sub(r"\b(?:p|n°|art|M|Mme|Dr|Pr|etc|cf|ex)\.", lambda m: m.group(0).replace(".", "§"), c, flags=re.I)
        n_sent = len([s for s in re.split(r"[.!?](?:\s+|$)", c) if s.strip()])
        chk(n_sent <= 2, f"Conclusion has {n_sent} sentences (> 2)")

    # Sources: 3 lignes, URL ou "Non utilisée"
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
    date = hdr.get("Date de vérification", "")
    chk(re.search(r"consult[ée]e?s?", body, re.I) is not None, "body missing source consultation mention")
    chk(date and date in body, "body missing source consultation date")
    for ref in active_refs:
        chk(ref in body, f"body missing consultation info for {ref}")
    chk(any(x in body.lower() for x in ("version", "mise à jour", "mis à jour")), "body missing source version/update info")
    # RGPD : e-mails / mailto / téléphones bloquants ; honorifiques en WARN uniquement
    text_no_urls = re.sub(r"https?://\S+", " ", text)
    if EMAIL_RE.search(text_no_urls):
        chk(False, "donnée personnelle interdite: email/mailto détecté dans le texte")
    if PHONE_RE.search(text_no_urls):
        chk(False, "donnée personnelle interdite: numéro de téléphone détecté dans le texte")
    if HONORIFIC_RE.search(text_no_urls):
        warn(False, "honorifique suivi d'un nom propre détecté (vérifier absence de particulier nommé)")

    # 2. exact CORDIS 8 lines
    cordis = facts["cordis"]
    labels = {"Convention": cordis["convention"], "Plafond UE": cordis["plafond_ue"], "Coût total": cordis["cout_total"],
              "Coordinateur": cordis["coordinateur"], "Pays du coordinateur": cordis["pays_coordinateur"],
              "Début": cordis["debut"], "Fin": cordis["fin"], "Statut": cordis["statut"]}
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

    # 3. FTS 4 lines + Part payée recalc (ROUND_HALF_UP)
    fts = expected.get("fts", {})
    got_fts = {}
    for label in ["Engagement initial FTS", "Variation FTS", "Paiements FTS", "Part payée"]:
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


def main(argv=None):
    parser = argparse.ArgumentParser(description="Contrôle v6 Transparence Europe (stdlib).")
    parser.add_argument("report_path")
    parser.add_argument("facts_path")
    parser.add_argument("--allow-suffixed-name", action="store_true", help="Accepter TE-<ID>__<slug>.md (benchmark).")
    args = parser.parse_args(argv)

    facts = json.load(open(args.facts_path, encoding="utf-8"))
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


if __name__ == "__main__":
    sys.exit(main())
