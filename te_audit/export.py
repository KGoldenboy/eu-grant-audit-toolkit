"""Export de file de dépôt (QUEUE-TO-SUBMIT.md) et scorecard JSON validée."""
import argparse
import json
import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from .check import BLOCKED_WORDS_RE
from .common import (
    ID_RE,
    ROOT,
    RUN_RE,
    brand_for_model,
    cases_root,
    is_official_eu_url,
    load_config,
    parse_decimal,
)

SCHEMA_PATH = ROOT / "schema" / "scorecard.schema.json"
PLACEHOLDER_HANDLES = {"your-github-handle", "octocat-placeholder"}
ALIASES = {"kimi": "kimi-k32-flash", "hy41": "hy41-flash"}

HDR = "| [ ] | ID | Catégorie | Plafond UE | FTS | Statut | Retenu | Car. | Citations | EDITO_DIFF | Coût ($) | Durée (s) | Fichier / URLs |"
SEP = "|---|---|---|---:|---|---|---|---:|---:|---|---:|---:|---|"
REMINDER = (
    "> **Avant chaque dépôt manuel après la maintenance, revérifier les consignes du site, "
    "l'état du dossier (`GET /api?case=<ID> == []`), et relire le `FINAL/TE-<ID>.md` + les 3 URLs.**"
)


# ---------------------------------------------------------------------------
# build_queue
# ---------------------------------------------------------------------------

def _metrics_from_summary(cdir):
    summary = json.loads((cdir / "runs" / "run-summary.json").read_text(encoding="utf-8"))
    runs = summary.get("runs", [])
    costs, durs = [], []
    for r in runs:
        c = r.get("cost") if r.get("cost") is not None else r.get("total_list_cost")
        if c is not None:
            costs.append(float(c))
        if r.get("duration_s") is not None:
            durs.append(float(r["duration_s"]))
    cost_val = sum(costs) if costs else None
    return {
        "cost": f"{cost_val:.4f}" if cost_val is not None else "n/d",
        "cost_val": cost_val,
        "dur": f"{max(durs):.0f}" if durs else "n/d",
    }


def _metrics_from_meta(cdir):
    meta_path = cdir / "runs" / "run-meta.json"
    if not meta_path.exists() and (cdir / "bench" / "run-meta.json").exists():
        meta_path = cdir / "bench" / "run-meta.json"
    if not meta_path.exists():
        return {"cost": "n/d", "cost_val": None, "dur": "n/d"}
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    runs = meta.get("runs", []) if isinstance(meta, dict) else []
    costs = [float(r["cost"]) for r in runs if r.get("cost") is not None]
    durs = [float(r["duration_s"]) for r in runs if r.get("duration_s") is not None]
    cost_val = sum(costs) if costs else None
    return {
        "cost": f"{cost_val:.4f}" if cost_val is not None else "n/d",
        "cost_val": cost_val,
        "dur": f"{max(durs):.0f}" if durs else "n/d",
    }


def _read_selection_meta(cdir):
    sj = cdir / "selection.json"
    if sj.exists():
        try:
            data = json.loads(sj.read_text(encoding="utf-8"))
            w = data.get("winner") or {}
            urls_d = data.get("urls") or {}
            urls = " · ".join(f"{k} {urls_d.get(k) or '—'}" for k in ["[1]", "[2]", "[3]"]) if urls_d else ""
            return {
                "retenu": str(w.get("label") or w.get("slug") or "n/d"),
                "ed": str(data.get("edito_diff") or "non applicable"),
                "ln": str(w.get("length", "0")),
                "cit": str(w.get("probative_citations", "n/d")),
                "urls": urls,
            }
        except Exception:
            pass
    sel = (cdir / "SELECTION.md").read_text(encoding="utf-8")
    retenu_full = re.search(r"Modèle retenu : (.+)", sel).group(1).strip()
    retenu = re.sub(r"\s*\(#[^)]+\)\s*$", "", retenu_full)
    m_ed = re.search(r"EDITO_DIFF : (.+)", sel)
    ed_raw = m_ed.group(1).strip().lower() if m_ed else ""
    if ed_raw.startswith("non applicable"):
        ed = "non applicable"
    elif ed_raw.startswith("oui"):
        ed = "oui"
    elif ed_raw.startswith("non"):
        ed = "non"
    else:
        ed = ed_raw or "non applicable"
    ln = re.search(r"Longueur finale : (\d+)", sel).group(1)
    cit = "n/d"
    m = re.search(rf"Score {re.escape(retenu)} : .*?citations probantes=(\d+)", sel)
    if m:
        cit = m.group(1)
    url_line = re.search(r"URLs : (.+)", sel)
    return {"retenu": retenu, "ed": ed, "ln": ln, "cit": cit, "urls": url_line.group(1).strip() if url_line else ""}


def case_info(case_id, cases_dir=None):
    cdir = Path(cases_dir if cases_dir is not None else cases_root()) / case_id
    flag = json.loads((cdir / "audit_flag.json").read_text(encoding="utf-8"))
    meta = _read_selection_meta(cdir)
    reg = json.loads((cdir / "registry.json").read_text(encoding="utf-8"))
    lines = reg.get("fts", {}).get("lines", {})
    if lines and all(v == "Indéterminé" for v in lines.values()):
        fts = "Indéterminé"
    else:
        fts = f"A={lines.get('Engagement initial FTS')} · B={lines.get('Variation FTS')} · P={lines.get('Paiements FTS')} · {lines.get('Part payée')}"
    metrics = _metrics_from_summary(cdir) if (cdir / "runs" / "run-summary.json").exists() else _metrics_from_meta(cdir)
    cap_val = flag.get("cap")
    if cap_val is None:
        try:
            cap_val = float(str(reg.get("cordis", {}).get("plafond_ue", "0")).replace(",", "."))
        except (TypeError, ValueError):
            cap_val = 0.0
    cat = flag.get("kind") or "unknown"
    if cat == "unknown":
        cat = "non signalé"
    if flag.get("other"):
        cat += f" ({flag['other']})"
    return {
        "id": case_id, "cat": cat, "cap": f"{float(cap_val):.2f}", "cap_val": float(cap_val),
        "fts": fts, "statut": "FINAL", "retenu": meta["retenu"], "car": meta["ln"], "cit": meta["cit"],
        "ed": meta["ed"], "cost": metrics["cost"], "cost_val": metrics["cost_val"], "dur": metrics["dur"],
        "fichier": f"cases/{case_id}/FINAL/TE-{case_id}.md", "urls": meta["urls"],
    }


def _fmt_row(r):
    return (
        f"| [ ] | {r['id']} | {r['cat']} | {r['cap']} | {r['fts']} | {r['statut']} | {r['retenu']} | "
        f"{r['car']} | {r['cit']} | {r['ed']} | {r['cost']} | {r['dur']} | "
        f"`{r['fichier']}` · {r['urls']} |"
    )


def build_all(out_path=None, cases_dir=None):
    out_path = Path(out_path) if out_path else ROOT / "QUEUE-TO-SUBMIT.md"
    cases_dir = Path(cases_dir) if cases_dir is not None else cases_root()
    ids = sorted(p.parent.parent.name for p in cases_dir.glob("*/FINAL/TE-*.md"))
    rows = [case_info(i, cases_dir) for i in ids]
    ed_non = sorted([r for r in rows if r["ed"] == "non"], key=lambda r: -r["cap_val"])
    ed_oui = sorted([r for r in rows if r["ed"] != "non"], key=lambda r: -r["cap_val"])
    total_cost = sum((r["cost_val"] or 0.0) for r in rows)
    all_dirs = [d for d in cases_dir.iterdir() if d.is_dir()] if cases_dir.is_dir() else []
    no_final = [d.name for d in all_dirs if not (d / "FINAL").exists() or not list((d / "FINAL").glob("TE-*.md"))]
    lines = [
        "# QUEUE-TO-SUBMIT", "", REMINDER, "",
        "Aucun `POST /api`, aucun upload, aucun dépôt automatique, aucun commit des dossiers `cases/`. File prête à dépiler manuellement.", "",
        f"## 1. EDITO_DIFF = non — {len(ed_non)} dossiers (à déposer en premier, triés par plafond UE décroissant)", "",
        HDR, SEP,
    ] + [_fmt_row(r) for r in ed_non] + [
        "", f"## 2. EDITO_DIFF = oui ou mono-modèle — {len(ed_oui)} dossiers (relecture humaine prioritaire, triés par plafond UE décroissant)", "",
        HDR, SEP,
    ] + [_fmt_row(r) for r in ed_oui] + [
        "", "## Note finale",
        f"- Total `FINAL/` : **{len(rows)}** dossiers.",
        f"- Coût estimé cumulé : **≈ {total_cost:.4f} $** (quand disponible).",
        f"- Dossiers `cases/` sans `FINAL/` : **{len(no_final)}**.",
        "- Colonne `Citations` = score du modèle retenu ; `Durée (s)` = durée murale (`max` des runs).", "",
    ]
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"OK: {out_path} ({len(rows)} FINAL, EDITO_DIFF non={len(ed_non)}, oui={len(ed_oui)}, sans FINAL={len(no_final)})")
    return out_path


def build_queue(ids=None, out_path=None, cases_dir=None):
    if not ids:
        return build_all(out_path, cases_dir)
    out_path = Path(out_path) if out_path else ROOT / "QUEUE-TO-SUBMIT.md"
    cases_dir = Path(cases_dir) if cases_dir is not None else cases_root()
    rows = [case_info(i, cases_dir) for i in ids]
    lines = [
        "# QUEUE-TO-SUBMIT", "", REMINDER, "",
        "Aucun `POST /api`, aucun upload, aucun dépôt automatique, aucun commit des dossiers `cases/`.", "",
        "## Dossiers demandés", "", HDR, SEP,
    ] + [_fmt_row(r) for r in rows] + [""]
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"OK: {out_path} ({len(rows)} dossiers)")
    return out_path


def queue_main(argv=None):
    ap = argparse.ArgumentParser(description="Génère QUEUE-TO-SUBMIT.md.")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--ids", nargs="+", default=None)
    ap.add_argument("--out", default=str(ROOT / "QUEUE-TO-SUBMIT.md"))
    ap.add_argument("--cases-dir", default=None)
    args = ap.parse_args(argv)
    cdir = Path(args.cases_dir) if args.cases_dir else cases_root()
    if args.ids and not args.all:
        build_queue(args.ids, Path(args.out), cdir)
    else:
        build_all(Path(args.out), cdir)
    return 0


# ---------------------------------------------------------------------------
# export_scorecard
# ---------------------------------------------------------------------------

def validate_schema(data, schema, path="$"):
    errors = []

    def type_ok(val, t):
        return {
            "object": isinstance(val, dict),
            "array": isinstance(val, list),
            "string": isinstance(val, str),
            "integer": isinstance(val, int) and not isinstance(val, bool),
            "number": isinstance(val, (int, float)) and not isinstance(val, bool),
            "boolean": isinstance(val, bool),
            "null": val is None,
        }.get(t, True)

    if not isinstance(schema, dict):
        return errors
    if "const" in schema and data != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}")
    if "enum" in schema and data not in schema["enum"]:
        errors.append(f"{path}: value {data!r} not in enum")
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(type_ok(data, t) for t in types):
            errors.append(f"{path}: expected type {schema['type']}, got {type(data).__name__}")
            return errors
    if isinstance(data, str):
        if "minLength" in schema and len(data) < schema["minLength"]:
            errors.append(f"{path}: length {len(data)} < {schema['minLength']}")
        if "maxLength" in schema and len(data) > schema["maxLength"]:
            errors.append(f"{path}: length {len(data)} > {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], data):
            errors.append(f"{path}: does not match pattern {schema['pattern']}")
    if isinstance(data, (int, float)) and not isinstance(data, bool) and "minimum" in schema and data < schema["minimum"]:
        errors.append(f"{path}: value {data} < minimum {schema['minimum']}")
    if isinstance(data, list):
        if "minItems" in schema and len(data) < schema["minItems"]:
            errors.append(f"{path}: {len(data)} items < minItems {schema['minItems']}")
        if "maxItems" in schema and len(data) > schema["maxItems"]:
            errors.append(f"{path}: {len(data)} items > maxItems {schema['maxItems']}")
        if isinstance(schema.get("items"), dict):
            for i, item in enumerate(data):
                errors.extend(validate_schema(item, schema["items"], f"{path}[{i}]"))
    if isinstance(data, dict):
        for req in schema.get("required", []):
            if req not in data:
                errors.append(f"{path}: missing required field '{req}'")
        for key, sub in schema.get("properties", {}).items():
            if key in data:
                errors.extend(validate_schema(data[key], sub, f"{path}.{key}"))
    return errors


def _extract_section(md_text, title):
    m = re.search(rf"^## {re.escape(title)}\s*\n(.*?)(?=^## |\Z)", md_text, re.M | re.S)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


def _to_float(value):
    d = parse_decimal(value)
    return float(d) if d is not None else None


def _load_facts(case_dir, case_id, run):
    slug = ALIASES.get(run, run)
    candidates = []
    runs = case_dir / "runs"
    if runs.is_dir():
        candidates += sorted(runs.glob(f"facts-{case_id}__{slug}__*.json")) + sorted(runs.glob(f"facts-{case_id}__{slug}.json"))
    legacy = case_dir / run
    if legacy.is_dir():
        candidates += sorted(legacy.glob(f"facts-{case_id}*.json"))
    if not candidates:
        raise FileNotFoundError(f"facts JSON introuvable pour le run {run!r}")
    for p in candidates:
        data = json.loads(p.read_text(encoding="utf-8"))
        if "verdict" in data:
            return p, data
    p = candidates[0]
    return p, json.loads(p.read_text(encoding="utf-8"))


def _find_report(case_dir, case_id, run):
    slug = ALIASES.get(run, run)
    candidates = []
    runs = case_dir / "runs"
    if runs.is_dir():
        candidates += sorted(runs.glob(f"TE-{case_id}__{slug}__*.md")) + sorted(runs.glob(f"TE-{case_id}__{slug}.md"))
    legacy = case_dir / run
    if legacy.is_dir():
        candidates += sorted(legacy.glob(f"TE-{case_id}*.md"))
    if candidates:
        return candidates[0]
    raise FileNotFoundError(f"rapport TE-{case_id}.md introuvable pour le run {run!r}")


def build_scorecard(case_id, run, config=None, allow_placeholder=False):
    if not ID_RE.match(case_id):
        raise ValueError(f"ID invalide: {case_id!r}")
    if not RUN_RE.match(run or "") or ".." in (run or ""):
        raise ValueError(f"slug de run invalide: {run!r}")
    case_base = cases_root().resolve()
    case_dir = (case_base / case_id).resolve()
    if case_base not in case_dir.parents:
        raise ValueError("path traversal interdit")
    if not case_dir.is_dir():
        raise FileNotFoundError(f"dossier introuvable: {case_dir}")
    reg = json.loads((case_dir / "registry.json").read_text(encoding="utf-8"))
    facts_path, facts = _load_facts(case_dir, case_id, run)
    report_path = _find_report(case_dir, case_id, run)
    md = report_path.read_text(encoding="utf-8")

    cordis_reg = reg.get("cordis", {})
    cordis_facts = facts.get("cordis", {})
    ceiling_raw = cordis_reg.get("plafond_ue", cordis_facts.get("plafond_ue"))
    sum_raw = cordis_reg.get("somme_net_ec_contribution", cordis_facts.get("sum_net_ec_contribution"))
    gap_raw = cordis_reg.get("ecart", cordis_facts.get("gap"))
    ceiling = _to_float(ceiling_raw)
    partner_sum = _to_float(sum_raw)
    gap = _to_float(gap_raw)
    verdict = facts.get("verdict") or {}
    mv_raw = verdict.get("Résultat du calcul", "")
    math_verdict = {"Calcul reproduit": "reproduced", "Contesté": "disputed"}.get(mv_raw, "not_applicable")
    if ceiling is None or partner_sum is None or gap is None:
        math_verdict = "not_applicable"
    try:
        partner_count = int(cordis_reg.get("org_rows", cordis_facts.get("org_rows", 0)))
    except (TypeError, ValueError):
        partner_count = 0

    constat = verdict.get("Constat", "")
    resultat = verdict.get("Résultat du calcul", "")
    pertinence = verdict.get("Pertinence", "")
    statut = cordis_reg.get("statut") or cordis_facts.get("statut", "")
    if resultat == "Indéterminé" or pertinence == "Données insuffisantes" or math_verdict == "not_applicable":
        status = "insufficient_evidence"
    elif constat == "Signaler une anomalie":
        status = "unexplained_anomaly"
    else:
        status = "explained"
    if status == "insufficient_evidence":
        category = "missing_or_incomplete_data"
    elif status == "unexplained_anomaly":
        category = "unexplained_termination" if statut == "TERMINATED" else "unexplained_allocation_gap"
    elif statut == "TERMINATED":
        category = "terminated_with_public_reason"
    elif (gap_dec := parse_decimal(gap_raw)) is not None and abs(gap_dec) >= Decimal("0.01"):
        category = "grant_amendment_or_unused_ceiling"
    else:
        category = "clean_match"

    conclusion = _extract_section(md, "Conclusion")
    finance = _extract_section(md, "Financement et calcul")
    summary = conclusion
    if len(summary) < 80 and finance:
        summary = (summary + " " + finance).strip()
    if len(summary) < 80:
        summary = (summary + " Rapport d'audit citoyen fondé sur les pièces officielles CORDIS et FTS consultées.").strip()
    summary = summary[:3500]
    conf_match = re.search(r"confiance\s+(élevée|moyenne|faible)", md, re.I)
    confidence = {"élevée": "high", "moyenne": "medium", "faible": "low"}.get(conf_match.group(1).lower() if conf_match else "", "medium")

    limitations_list = facts.get("limitations") or []
    limitations = limitations_list if isinstance(limitations_list, str) else " ".join(str(x) for x in limitations_list if x)
    limitations = re.sub(r"\s+", " ", limitations).strip() or "Limites non documentées dans le rapport."
    if len(limitations) < 20:
        limitations = (limitations + " Limites détaillées dans le rapport source.").strip()
    limitations = limitations[:1000]

    snapshot_date = str(reg.get("verified") or facts.get("verified") or date.today().isoformat())[:10]
    model = str(facts.get("model") or "")
    cfg = config if config is not None else load_config(os.environ.get("TE_CONFIG"))
    brand = brand_for_model(model, cfg)
    if len(model) < 2:
        model = "Non précisé"

    sources, seen_urls = [], set()
    for s in facts.get("sources_consulted", []):
        url = str(s.get("url", "")).strip()
        if s.get("ref") not in ("[1]", "[2]", "[3]") or not url.startswith("https://") or any(ch.isspace() for ch in url) or url in seen_urls:
            continue
        seen_urls.add(url)
        title = str(s.get("nature") or "Source officielle").strip()
        sources.append({
            "url": url,
            "title": (title if len(title) >= 3 else "Source")[:200],
            "source_type": "official_eu" if is_official_eu_url(url) else "official_external_record",
            "accessed_date": str(s.get("consulted") or s.get("date") or snapshot_date)[:10],
        })
    if not sources:
        raise ValueError("aucune source HTTPS [1]-[3] valide dans facts.sources_consulted")
    if not any(s["source_type"] == "official_eu" for s in sources):
        raise ValueError("au moins une source official_eu (.europa.eu) est requise")

    fts_facts = facts.get("fts") or {}
    fts_reg = reg.get("fts") or {}
    years = fts_facts.get("years_checked") or fts_reg.get("years_checked") or []
    refs_raw = fts_facts.get("references") if fts_facts.get("references") is not None else (fts_reg.get("references") or [])
    references = sorted({str(r.get("ref", "")) if isinstance(r, dict) else str(r) for r in refs_raw if r})
    conflicts_raw = fts_facts.get("conflicts") if fts_facts.get("conflicts") is not None else (fts_reg.get("conflicts") or [])
    conflicts = sorted({str(c.get("ref", c)) if isinstance(c, dict) else str(c) for c in conflicts_raw})
    lines = fts_facts.get("lines") or fts_reg.get("lines") or {}
    engagements = fts_reg.get("engagements") or {}
    a_val = _to_float(engagements.get("A")) if engagements.get("A") is not None else _to_float(lines.get("Engagement initial FTS"))
    b_val = _to_float(engagements.get("B")) if engagements.get("B") is not None else _to_float(lines.get("Variation FTS"))
    consumed_val = _to_float(engagements.get("consumed")) if engagements.get("consumed") is not None else _to_float(lines.get("Paiements FTS"))
    part_val = _to_float(lines.get("Part payée"))
    if part_val is None and engagements.get("consumed") is not None and ceiling and ceiling > 0:
        part_val = round(100.0 * float(engagements["consumed"]) / float(ceiling), 2)

    ceiling_txt = str(ceiling_raw) if ceiling_raw is not None else "Non calculable"
    sum_txt = str(sum_raw) if sum_raw is not None else "Non calculable"
    gap_txt = str(gap_raw) if gap_raw is not None else "Non calculable"
    en_clair = {
        "what_is_this": f"Fiche d'audit citoyen du dossier {case_id} fondée sur les données officielles CORDIS et FTS.",
        "whats_the_issue": f"Plafond UE {ceiling_txt} EUR, somme des contributions nettes {sum_txt} EUR, écart {gap_txt} EUR ; constat : {constat}, calcul : {resultat}.",
        "why_might_that_happen": "Un écart ou une résiliation anticipée peut s'expliquer par un avenant, un retrait de partenaire, un plafond non utilisé ou une pièce manquante ; ces faits ne prouvent ni faute ni perte.",
    }
    plain_english = {
        "what_is_this": f"This scorecard checks the arithmetic consistency of EU grant {case_id} using official CORDIS and FTS public records.",
        "whats_the_issue": f"The EU grant ceiling is {ceiling_txt} EUR and the listed partner allocations sum to {sum_txt} EUR, a gap of {gap_txt} EUR.",
        "why_might_that_happen": "Gaps or early terminations may reflect amendments, partner withdrawals, unused ceilings or missing public records; they do not by themselves prove any irregularity.",
    }
    for fname, val in [("summary", summary), ("limitations", limitations)] + [(f"en_clair.{k}", v) for k, v in en_clair.items()] + [(f"plain_english.{k}", v) for k, v in plain_english.items()]:
        found = sorted({m.group(0).lower() for m in BLOCKED_WORDS_RE.finditer(val)})
        if found:
            raise ValueError(f"terme accusatoire interdit dans {fname}: {found}")

    github_handle = str(((cfg or {}).get("contributor") or {}).get("github_handle") or "your-github-handle").strip()
    if github_handle in PLACEHOLDER_HANDLES and not allow_placeholder:
        raise ValueError("contributor.github_handle vaut encore 'your-github-handle' : configurez config.json (ou utilisez --allow-placeholder pour un test)")

    prog_raw = str(cordis_reg.get("programme") or cordis_facts.get("programme") or "HORIZON").upper()
    programme = prog_raw if prog_raw in ("HORIZON", "H2020", "FP7", "FP6", "FP5", "FTS", "KOHESIO", "ECA_TRANSPORT") else "HORIZON"

    data = {
        "schema_version": "1.0",
        "grant_id": case_id,
        "programme": programme,
        "snapshot_date": snapshot_date,
        "submitted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "contributor": {"github_handle": github_handle, "submission_method": "manual_pr"},
        "ai": {"brand": brand, "model": model[:80], "prompt_version": "v6"},
        "math_check": {
            "eu_grant_ceiling_eur": ceiling if ceiling is not None else 0.0,
            "sum_partner_allocations_eur": partner_sum if partner_sum is not None else 0.0,
            "allocation_gap_eur": gap if gap is not None else 0.0,
            "partner_row_count": partner_count,
            "verdict": math_verdict,
        },
        "assessment": {
            "status": status, "category": category, "confidence": confidence,
            "summary": summary, "limitations": limitations,
        },
        "plain_english": plain_english,
        "en_clair": en_clair,
        "fts_verification": {
            "years": sorted(int(y) for y in years), "references": references,
            "A": a_val, "B": b_val, "consumed": consumed_val,
            "part_payee_pct": part_val, "conflicts": conflicts,
        },
        "sources": sources,
    }
    return data, facts_path, report_path


def scorecard_main(argv=None):
    parser = argparse.ArgumentParser(description="Export scorecard JSON Transparence Europe (sans auto-merge).")
    parser.add_argument("case_id")
    parser.add_argument("run")
    parser.add_argument("--config", default=None)
    parser.add_argument("--allow-placeholder", action="store_true")
    parser.add_argument("--validate-against-open-eu-audit", action="store_true")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config) if args.config else load_config(os.environ.get("TE_CONFIG"))
        data, facts_path, report_path = build_scorecard(args.case_id, args.run, cfg, allow_placeholder=args.allow_placeholder)
    except Exception as exc:
        print(f"FAIL: {exc}")
        return 1
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errors = validate_schema(data, schema)
    if args.validate_against_open_eu_audit:
        candidates = []
        if os.environ.get("OPEN_EU_AUDIT_SCHEMA"):
            candidates.append(Path(os.environ["OPEN_EU_AUDIT_SCHEMA"]))
        candidates.append(ROOT.parent / "open-eu-audit" / "data" / "schema" / "scorecard.schema.json")
        open_schema_path = next((p for p in candidates if p.exists()), None)
        if open_schema_path is None:
            print("WARN: schéma open-eu-audit introuvable, validation externe ignorée")
        else:
            errors.extend("open-eu-audit: " + e for e in validate_schema(data, json.loads(open_schema_path.read_text(encoding="utf-8"))))
    if errors:
        print("FAIL")
        for e in errors:
            print(" -", e)
        return 1
    out_path = cases_root() / args.case_id / f"scorecard-{args.run}.json"
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"OK: {out_path} (depuis {facts_path.name} + {report_path.name}, validation schéma OK)")
    return 0
