#!/usr/bin/env python3
"""Sélecteur déterministe du rapport final (Kimi K3.2 Flash #high vs Hy4.1 flash #high).
Usage: python3 select_best.py <ID> [--runs-dir cases/<ID>/runs]
Aucun modèle, aucun POST /api. Sort 0 si FINAL/TE-<ID>.md est produit, 2 si NEEDS-REVIEW.md.
"""
import argparse
import html
import json
import os
import re
import sqlite3
import subprocess
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from check_te import check_report  # noqa: E402
from compare import is_boilerplate, norm  # noqa: E402
from config_utils import candidates_from_config, discover_candidates, load_config  # noqa: E402

CASES_DIR = Path(os.environ.get("TE_CASES_DIR", str(ROOT / "cases")))
OPENCODE_DB = Path(os.environ.get("OPENCODE_DB", str(Path.home() / ".local" / "share" / "opencode" / "opencode.db")))
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")

CANDIDATES = []

CORDIS_LABELS = [
    ("Convention", "convention", False),
    ("Plafond UE", "plafond_ue", True),
    ("Coût total", "cout_total", True),
    ("Coordinateur", "coordinateur", False),
    ("Pays du coordinateur", "pays_coordinateur", False),
    ("Début", "debut", False),
    ("Fin", "fin", False),
    ("Statut", "statut", False),
]
FTS_LABELS = ["Engagement initial FTS", "Variation FTS", "Paiements FTS", "Part payée"]


def parse_dec(value):
    if value is None:
        return None
    s = str(value).replace("\u00a0", "").replace(" ", "").replace(",", ".").replace("%", "").strip()
    if not s or s.lower() in ("indéterminé", "indetermine", "non calculable", "non disponible", "none"):
        return None
    try:
        return Decimal(s)
    except (InvalidOperation, ValueError):
        return None


def num_eq(a, b):
    da, db = parse_dec(a), parse_dec(b)
    return da is not None and db is not None and da == db


def as_list(v):
    return v if isinstance(v, list) else []


def basenames(values):
    return {os.path.basename(str(v).replace("\\", "/")) for v in as_list(values)}


def year_set(values):
    out = set()
    for v in as_list(values):
        try:
            out.add(int(v))
        except (TypeError, ValueError):
            out.add(str(v))
    return out


def line_range(v):
    if isinstance(v, list) and len(v) == 1:
        return [v[0], v[0]]
    return v


def refs_of(obj):
    refs = obj.get("references")
    if refs is None:
        return None
    if refs and isinstance(refs[0], dict):
        return sorted(str(x.get("ref", "")) for x in refs)
    return sorted(str(x) for x in refs)


def conflicts_of(obj):
    c = obj.get("conflicts")
    if c is None:
        return None
    return sorted(str(x.get("ref", x)) if isinstance(x, dict) else str(x) for x in c)


def md_controlled_lines(md):
    vals = {}
    for label in [x[0] for x in CORDIS_LABELS] + FTS_LABELS:
        m = re.search(rf"^{re.escape(label)}:\s*(.+)$", md, re.M)
        vals[label] = m.group(1).strip() if m else None
    return vals


def check_candidate_data(facts, md, registry):
    """Retourne (erreurs bloquantes CORDIS/FTS, avertissements secondaires)."""
    errors, warns = [], []
    rc = registry.get("cordis", {})
    fc = facts.get("cordis", {}) if isinstance(facts.get("cordis"), dict) else {}
    for k in ["convention", "coordinateur", "pays_coordinateur", "debut", "fin", "statut"]:
        if str(fc.get(k)) != str(rc.get(k)):
            errors.append(f"cordis.{k}: {fc.get(k)!r} != {rc.get(k)!r}")
    for k, rk in [
        ("plafond_ue", "plafond_ue"),
        ("cout_total", "cout_total"),
        ("project_csv_line", "project_csv_line"),
        ("org_rows", "org_rows"),
    ]:
        if not num_eq(fc.get(k), rc.get(rk)):
            errors.append(f"cordis.{k}: {fc.get(k)!r} != {rc.get(rk)!r}")
    noncanonical = []
    for k, rk, legacy in [
        ("sum_net_ec_contribution", "somme_net_ec_contribution", "somme_net_ec_contribution"),
        ("gap", "ecart", "ecart"),
    ]:
        val = fc.get(k)
        if val is None and fc.get(legacy) is not None:
            val = fc.get(legacy)
            noncanonical.append(legacy)
        if not num_eq(val, rc.get(rk)):
            errors.append(f"cordis.{k}: {val!r} != {rc.get(rk)!r}")
    if noncanonical:
        warns.append("cordis: clé(s) non canonique(s) utilisée(s): " + ", ".join(sorted(set(noncanonical))))
    if line_range(fc.get("org_csv_lines")) != line_range(rc.get("org_csv_lines")):
        errors.append(f"cordis.org_csv_lines: {fc.get('org_csv_lines')} != {rc.get('org_csv_lines')}")

    ml = md_controlled_lines(md)
    for label, key, is_num in CORDIS_LABELS:
        got, exp = ml.get(label), rc.get(key)
        good = num_eq(got, exp) if is_num else (got == exp)
        if not good:
            errors.append(f"MD.{label}: {got!r} != {exp!r}")

    rf = registry.get("fts", {})
    ff = facts.get("fts", {}) if isinstance(facts.get("fts"), dict) else {}
    flines = ff.get("lines") if isinstance(ff.get("lines"), dict) else {}
    rf_lines = rf.get("lines", {})
    for label in FTS_LABELS:
        exp = rf_lines.get(label)
        got_facts = flines.get(label)
        got_md = ml.get(label)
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
            if not num_eq(got_facts, exp):
                errors.append(f"fts.{label}: {got_facts!r} != {exp!r}")
            if not num_eq(got_md, exp):
                errors.append(f"MD.{label}: {got_md!r} != {exp!r}")

    req_years = year_set(rf.get("years_checked", []))
    if not req_years <= year_set(ff.get("years_checked", [])):
        errors.append(f"fts.years_checked: {ff.get('years_checked')} ne couvre pas {sorted(req_years)}")
    req_files = basenames(rf.get("files", []))
    if req_files and not req_files <= basenames(ff.get("files", [])):
        errors.append(f"fts.files: {ff.get('files')} ne couvre pas {sorted(req_files)}")
    if not num_eq(ff.get("exact_project_id_hits"), rf.get("exact_project_id_hits")):
        errors.append(f"fts.exact_project_id_hits: {ff.get('exact_project_id_hits')!r} != {rf.get('exact_project_id_hits')!r}")
    if refs_of(ff) != refs_of(rf):
        errors.append(f"fts.references: {refs_of(ff)} != {refs_of(rf)}")
    if conflicts_of(ff) != conflicts_of(rf):
        errors.append(f"fts.conflicts: {conflicts_of(ff)} != {conflicts_of(rf)}")

    # Données secondaires : non bloquantes, départagent les deux candidats éligibles.
    if not num_eq(ff.get("acronym_hits"), rf.get("acronym_hits")):
        warns.append(f"fts.acronym_hits: {ff.get('acronym_hits')!r} != {rf.get('acronym_hits')!r}")
    claims = facts.get("qualitative_claims", [])
    if not isinstance(claims, list):
        warns.append("qualitative_claims n'est pas une liste")
        claims = []
    unstructured = 0
    for c in claims:
        if not isinstance(c, dict):
            unstructured += 1
        elif not str(c.get("ref", "")).strip() or not str(c.get("quote", "")).strip():
            unstructured += 1
    if unstructured:
        warns.append(f"qualitative_claims: {unstructured} citation(s) non structurée(s) (objet ref/quote requis)")
    return errors, warns


def text_of(p):
    t = p.read_text(encoding="utf-8", errors="ignore")
    if p.suffix == ".html":
        t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", t, flags=re.S | re.I)
        t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    return norm(t)


def corpus_ref_for_name(name, case_id):
    if "fts_help" in name:
        return "[2]"
    if "_reporting" in name:
        return "[3]"
    if "_fr" in name:
        return "[1]" if case_id in name else "[3]"
    return None


def load_corpus(case_dir, case_id):
    corpus = {}
    raw = case_dir / "raw"
    if raw.is_dir():
        for p in sorted(list(raw.glob("*.html")) + list(raw.glob("*.txt"))):
            corpus[p.name] = text_of(p)
    help_path = ROOT / "raw" / "fts_help.html"
    if help_path.exists():
        corpus["fts_help.html"] = text_of(help_path)
    return corpus


def evaluate_citations(facts, md, corpus, case_id):
    nmd = norm(md)
    claims = facts.get("qualitative_claims", [])
    if not isinstance(claims, list):
        claims = []
    stats = {
        "total_claims": len(claims),
        "non_boilerplate": 0,
        "valid_in_md": 0,
        "valid_in_corpus": 0,
        "probative_valid": 0,
        "structured_probative_valid": 0,
        "details": [],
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
        in_corpus = bool(hits)
        if in_md:
            stats["valid_in_md"] += 1
        if in_corpus:
            stats["valid_in_corpus"] += 1
        structured = isinstance(c, dict) and bool(str(ref or "").strip())
        if structured:
            probative = str(ref).strip() in ("[1]", "[3]")
        else:
            implied = {corpus_ref_for_name(name, case_id) for name in hits}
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


def traceability(facts, md, registry):
    rc = registry.get("cordis", {})
    rf = registry.get("fts", {})
    hits_lines = []
    for h in rf.get("hits_all", []) or []:
        if isinstance(h, dict) and h.get("line") is not None:
            hits_lines.append(str(h["line"]))
    checks = []
    proj_line = rc.get("project_csv_line")
    checks.append(bool(proj_line) and str(proj_line) in md)
    org_lines = line_range(rc.get("org_csv_lines")) or []
    checks.append(bool(org_lines) and all(str(x) in md for x in org_lines))
    if hits_lines:
        checks.append(min(hits_lines, key=int) in md and max(hits_lines, key=int) in md)
    else:
        checks.append("FTS" in md or "FTS" in md.upper())
    return sum(1 for x in checks if x), checks


def find_session_ids(meta, slug):
    found = []

    def walk(node):
        if isinstance(node, dict):
            sid = node.get("sessionID") or node.get("session_id") or node.get("sessionId")
            if sid:
                blob = json.dumps(node, ensure_ascii=False, default=str)
                if slug in blob:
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
    except sqlite3.Error:
        return False, []
    leaks = []
    try:
        rows = con.execute(
            "select data from session_part where session_id=? order by ordinal", (session_id,)
        ).fetchall()
    except sqlite3.Error:
        con.close()
        return False, []
    con.close()
    if not rows:
        return False, []
    cand_list = candidates if candidates is not None else CANDIDATES
    for (data,) in rows:
        try:
            d = json.loads(data)
        except Exception:
            continue
        if d.get("type") != "tool":
            continue
        state = d.get("state") if isinstance(d.get("state"), dict) else {}
        inp = state.get("input") if isinstance(state.get("input"), dict) else {}
        name = d.get("name", "?")
        # Scanner uniquement les chemins/commandes : le texte rédigé par edit/write
        # peut légitimement contenir le mot anglais « registry ».
        parts = []
        for key in ("command", "path", "filePath", "file_path", "pattern", "glob", "url"):
            val = inp.get(key)
            if isinstance(val, str):
                parts.append(val)
        blob = "\n".join(parts)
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
        for cand in cand_list:
            if cand["slug"] == own_slug and cand["effort"] == own_effort:
                continue
            if f"__{cand['slug']}__{cand['effort']}" in blob or f"__{cand['slug']}__" in blob:
                leaks.append(f"{name}: sortie concurrente {cand['slug']}")
    return bool(leaks), sorted(set(leaks))


def find_candidate_files(runs_dir, case_id, slug, effort):
    md = runs_dir / f"TE-{case_id}__{slug}__{effort}.md"
    facts = runs_dir / f"facts-{case_id}__{slug}__{effort}.json"
    if not md.exists():
        cands = sorted(runs_dir.glob(f"TE-{case_id}__{slug}*.md"))
        md = cands[0] if cands else md
    if not facts.exists():
        cands = sorted(runs_dir.glob(f"facts-{case_id}__{slug}*.json"))
        facts = cands[0] if cands else facts
    return md, facts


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

    # Verrou 1 : LEAK (strictement optionnel : seulement si sessionID et DB locale existent)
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

    # Verrou 2 : check_te (sans valeur externe du candidat, avec expected-audit)
    try:
        errors, check_warns, text = check_report(str(md_path), expected, allow_suffixed_name=True)
    except Exception as exc:
        errors, check_warns, text = [f"check_te erreur: {exc}"], [], md
    result["check_te_warnings"] = check_warns
    if errors:
        reasons.append("check_te FAIL: " + "; ".join(errors))
    checks["check_te"] = not errors

    # Verrou 3 : données CORDIS/FTS contre registry
    data_errors, secondary = check_candidate_data(facts, md, registry)
    warnings.extend(secondary)
    if data_errors:
        reasons.append("erreurs données: " + "; ".join(data_errors[:6]) + (f" (+{len(data_errors)-6})" if len(data_errors) > 6 else ""))
    checks["data"] = not data_errors

    # Verrou 4 : au moins 1 citation probante [1]/[3] littérale dans MD et corpus
    corpus = load_corpus(case_dir, case_id)
    citations = evaluate_citations(facts, md, corpus, case_id)
    result["citations"] = citations
    if citations["probative_valid"] < 1:
        reasons.append("aucune citation probante [1]/[3] non-boilerplate vérifiée dans le MD et le corpus")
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


def verdict_diff(c1, c2):
    keys = ["Constat", "Résultat du calcul", "Signalement associé", "Pertinence"]
    diffs = []
    for k in keys:
        a = c1.get("verdict", {}).get(k)
        b = c2.get("verdict", {}).get(k)
        if a != b:
            diffs.append(f"{k}: Kimi={a!r} / Hy={b!r}")
    return diffs


def score_line(r):
    if not r.get("checks"):
        return "éliminé (" + "; ".join(r["reasons"]) + ")"
    c = r.get("citations", {})
    return (
        f"avertissements={r.get('warning_count', 0)}, citations probantes={c.get('probative_valid', 0)}"
        f" (structurées={c.get('structured_probative_valid', 0)}), traçabilité={r.get('trace_count', 0)}/3,"
        f" marge≤3740={'oui' if r.get('margin_ok') else 'non'}, longueur={r.get('length', 0)}"
        + (f", statut=éligible" if r.get("eligible") else f", statut=éliminé ({'; '.join(r['reasons'])})")
    )


def write_needs_review(case_dir, case_id, results):
    lines = [f"# NEEDS-REVIEW — {case_id}", ""]
    lines.append("Aucun candidat n'a passé les verrous bloquants. Aucun `FINAL/TE-%s.md` n'a été créé." % case_id)
    lines.append("")
    for r in results:
        lines.append(f"## {r['label']} — {r['effort']}")
        if r["reasons"]:
            for reason in r["reasons"]:
                lines.append(f"- {reason}")
        else:
            lines.append("- éligible")
        lines.append("")
    path = case_dir / "NEEDS-REVIEW.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def write_selection(case_dir, case_id, results, winner, expected):
    lines = [f"# SELECTION — {case_id}", ""]
    lines.append(f"- Fichier prêt à uploader : cases/{case_id}/FINAL/TE-{case_id}.md")
    lines.append(f"- Modèle retenu : {winner['label']} (#{winner['effort']})")
    for r in results:
        lines.append(f"- Score {r['label']} : {score_line(r)}")
    lines.append(f"- Longueur finale : {winner.get('length', 0)} caractères")
    by_slug = {r["slug"]: r for r in results}
    with_verdict = [r for r in results if r.get("verdict")]
    if len(with_verdict) == 1:
        lines.append("- EDITO_DIFF : non applicable (1 seul candidat complet)")
    else:
        diffs = verdict_diff(results[0], results[1]) if len(results) >= 2 else []
        lines.append("- EDITO_DIFF : " + ("oui — " + " ; ".join(diffs) if diffs else "non (verdicts identiques)"))
    src = expected.get("expected", {}).get("sources", {})
    lines.append("- URLs : " + " · ".join(f"{k} {src.get(k, '—')}" for k in ["[1]", "[2]", "[3]"]))
    path = case_dir / "SELECTION.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def select_case(case_id, case_dir, runs_dir, db_path=None, config=None, candidates=None):
    db_path = Path(db_path) if db_path else OPENCODE_DB
    if candidates is None:
        cfg = config if config is not None else load_config(os.environ.get("TE_CONFIG"))
        candidates = candidates_from_config(cfg)
        if not candidates:
            candidates = discover_candidates(case_id, runs_dir)
    registry = json.loads((case_dir / "registry.json").read_text(encoding="utf-8"))
    expected_path = case_dir / "expected-audit.json"
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    meta = None
    meta_path = runs_dir / "run-meta.json"
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    results = [
        evaluate_candidate(c, case_id, case_dir, runs_dir, registry, expected, meta, db_path, candidates)
        for c in candidates
    ]
    eligible = [r for r in results if r["eligible"]]
    if not eligible:
        write_needs_review(case_dir, case_id, results)
        return 2, None, results
    winner = max(eligible, key=lambda r: r["score"])
    final_dir = case_dir / "FINAL"
    final_dir.mkdir(parents=True, exist_ok=True)
    final_md = final_dir / f"TE-{case_id}.md"
    final_md.write_bytes(Path(winner["md_path"]).read_bytes())
    r = subprocess.run(
        [sys.executable, str(ROOT / "check_te.py"), str(final_md), str(expected_path)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        winner["eligible"] = False
        winner["reasons"].append("vérification finale check_te FAIL: " + " | ".join(r.stdout.splitlines()))
        if final_md.exists():
            final_md.unlink()
        write_needs_review(case_dir, case_id, results)
        return 2, None, results
    write_selection(case_dir, case_id, results, winner, expected)
    return 0, final_md, results


def main(argv=None):
    parser = argparse.ArgumentParser(description="Sélecteur déterministe du rapport final Transparence Europe.")
    parser.add_argument("case_id")
    parser.add_argument("--runs-dir", default=None, help="Dossier des runs (défaut: cases/<ID>/runs).")
    parser.add_argument("--config", default=None, help="Chemin config.json (défaut: config.json ou TE_CONFIG).")
    args = parser.parse_args(argv)
    if not ID_RE.match(args.case_id):
        print(f"FAIL: ID invalide: {args.case_id!r}")
        return 1
    case_dir = CASES_DIR / args.case_id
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
    if rc == 0:
        print(f"OK: {final_md}")
    else:
        print(f"NEEDS-REVIEW: {case_dir / 'NEEDS-REVIEW.md'}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
