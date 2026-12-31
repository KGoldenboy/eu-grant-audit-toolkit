#!/usr/bin/env python3
"""Export scorecard JSON (pont vers le schéma open-eu-audit adapté, sans auto-merge).
Usage: python3 export_scorecard.py <ID> <ds|hy|kimi|hy41> [--validate-against-open-eu-audit]
Génère cases/<ID>/scorecard-<run>.json depuis registry.json + facts-*.json + TE-<ID>.md.
"""
import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from config_utils import brand_for_model, load_config  # noqa: E402

CASES_DIR = Path(os.environ.get("TE_CASES_DIR", str(ROOT / "cases")))
SCHEMA_PATH = ROOT / "schema" / "scorecard.schema.json"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
RUN_RE = re.compile(r"^(?!\.\.)[A-Za-z0-9._-]{1,80}$")
PLACEHOLDER_HANDLES = {"your-github-handle", "octocat-placeholder"}

try:
    from check_te import BLOCKED_WORDS_RE
except Exception:  # pragma: no cover
    BLOCKED_WORDS_RE = None

try:
    from compare import is_official_eu_url
except Exception:  # pragma: no cover
    def is_official_eu_url(url):
        return bool(re.match(r"^https://(?:[A-Za-z0-9-]+\.)*europa\.eu(?:/|$)", str(url)))


def validate_schema(data, schema, path="$"):
    """Validateur JSON Schema minimal (stdlib) pour le sous-ensemble utilisé."""
    errors = []

    def type_ok(val, t):
        if t == "object":
            return isinstance(val, dict)
        if t == "array":
            return isinstance(val, list)
        if t == "string":
            return isinstance(val, str)
        if t == "integer":
            return isinstance(val, int) and not isinstance(val, bool)
        if t == "number":
            return isinstance(val, (int, float)) and not isinstance(val, bool)
        if t == "boolean":
            return isinstance(val, bool)
        if t == "null":
            return val is None
        return True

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
    if isinstance(data, (int, float)) and not isinstance(data, bool):
        if "minimum" in schema and data < schema["minimum"]:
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


def extract_section(md_text, title):
    m = re.search(rf"^## {re.escape(title)}\s*\n(.*?)(?=^## |\Z)", md_text, re.M | re.S)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


def parse_decimal(value):
    if value is None:
        return None
    s = str(value).replace("\u00a0", " ").replace(" ", "").replace("%", "").strip()
    if not s or s.lower() in ("indéterminé", "indetermine", "non calculable", "non disponible", "none"):
        return None
    try:
        return Decimal(s.replace(",", "."))
    except InvalidOperation:
        return None


def to_float(value):
    d = parse_decimal(value)
    return float(d) if d is not None else None


ALIASES = {"kimi": "kimi-k32-flash", "hy41": "hy41-flash"}


def model_brand(model, cfg=None, model_id=""):
    return brand_for_model(model, cfg, model_id)


def load_facts(case_dir, case_id, run):
    slug = ALIASES.get(run, run)
    candidates = []
    runs = case_dir / "runs"
    if runs.is_dir():
        candidates += sorted(runs.glob(f"facts-{case_id}__{slug}__*.json"))
        candidates += sorted(runs.glob(f"facts-{case_id}__{slug}.json"))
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


def find_report(case_dir, case_id, run):
    slug = ALIASES.get(run, run)
    candidates = []
    runs = case_dir / "runs"
    if runs.is_dir():
        candidates += sorted(runs.glob(f"TE-{case_id}__{slug}__*.md"))
        candidates += sorted(runs.glob(f"TE-{case_id}__{slug}.md"))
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
    case_base = Path(os.environ.get("TE_CASES_DIR", str(ROOT / "cases")))
    case_dir = (case_base / case_id).resolve()
    if case_base.resolve() not in case_dir.parents:
        raise ValueError("path traversal interdit")
    if not case_dir.is_dir():
        raise FileNotFoundError(f"dossier introuvable: {case_dir}")
    reg = json.loads((case_dir / "registry.json").read_text(encoding="utf-8"))
    facts_path, facts = load_facts(case_dir, case_id, run)
    report_path = find_report(case_dir, case_id, run)
    md = report_path.read_text(encoding="utf-8")

    cordis_reg = reg.get("cordis", {})
    cordis_facts = facts.get("cordis", {})
    ceiling_raw = cordis_reg.get("plafond_ue", cordis_facts.get("plafond_ue"))
    sum_raw = cordis_reg.get("somme_net_ec_contribution", cordis_facts.get("sum_net_ec_contribution"))
    gap_raw = cordis_reg.get("ecart", cordis_facts.get("gap"))
    rows_raw = cordis_reg.get("org_rows", cordis_facts.get("org_rows", 0))
    ceiling = to_float(ceiling_raw)
    partner_sum = to_float(sum_raw)
    gap = to_float(gap_raw)
    math_verdict_raw = (facts.get("verdict") or {}).get("Résultat du calcul", "")
    if math_verdict_raw == "Calcul reproduit":
        math_verdict = "reproduced"
    elif math_verdict_raw == "Contesté":
        math_verdict = "disputed"
    else:
        math_verdict = "not_applicable"
    if ceiling is None or partner_sum is None or gap is None:
        math_verdict = "not_applicable"
    ceiling_v = ceiling if ceiling is not None else 0.0
    partner_sum_v = partner_sum if partner_sum is not None else 0.0
    gap_v = gap if gap is not None else 0.0
    try:
        partner_count = int(rows_raw)
    except (TypeError, ValueError):
        partner_count = 0

    verdict = facts.get("verdict") or {}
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

    conclusion = extract_section(md, "Conclusion")
    finance = extract_section(md, "Financement et calcul")
    summary = conclusion
    if len(summary) < 80 and finance:
        summary = (summary + " " + finance).strip()
    if len(summary) < 80:
        summary = (summary + " Rapport d'audit citoyen fondé sur les pièces officielles CORDIS et FTS consultées.").strip()
    summary = summary[:3500]

    conf_match = re.search(r"confiance\s+(élevée|moyenne|faible)", md, re.I)
    confidence = {"élevée": "high", "moyenne": "medium", "faible": "low"}.get(
        conf_match.group(1).lower() if conf_match else "", "medium"
    )

    limitations_list = facts.get("limitations") or []
    if isinstance(limitations_list, str):
        limitations = limitations_list
    else:
        limitations = " ".join(str(x) for x in limitations_list if x)
    limitations = re.sub(r"\s+", " ", limitations).strip() or "Limites non documentées dans le rapport."
    if len(limitations) < 20:
        limitations = (limitations + " Limites détaillées dans le rapport source.").strip()
    limitations = limitations[:1000]

    snapshot_date = str(reg.get("verified") or facts.get("verified") or date.today().isoformat())[:10]
    model = str(facts.get("model") or "")
    cfg = config if config is not None else load_config(os.environ.get("TE_CONFIG"))
    brand = model_brand(model, cfg)
    if len(model) < 2:
        model = "Non précisé"

    sources = []
    seen_urls = set()
    for s in facts.get("sources_consulted", []):
        ref = s.get("ref")
        url = str(s.get("url", "")).strip()
        if ref not in ("[1]", "[2]", "[3]"):
            continue
        if not url.startswith("https://") or any(ch.isspace() for ch in url):
            continue
        if url in seen_urls:
            continue
        seen_urls.add(url)
        title = str(s.get("nature") or "Source officielle").strip()
        if len(title) < 3:
            title = "Source"
        title = title[:200]
        stype = "official_eu" if is_official_eu_url(url) else "official_external_record"
        accessed = str(s.get("consulted") or s.get("date") or snapshot_date)[:10]
        sources.append({
            "url": url,
            "title": title,
            "source_type": stype,
            "accessed_date": accessed,
        })
    if not sources:
        raise ValueError("aucune source HTTPS [1]-[3] valide dans facts.sources_consulted")
    if not any(s["source_type"] == "official_eu" for s in sources):
        raise ValueError("au moins une source official_eu (.europa.eu) est requise")

    fts_facts = facts.get("fts") or {}
    fts_reg = reg.get("fts") or {}
    years = fts_facts.get("years_checked") or fts_reg.get("years_checked") or []
    refs_raw = fts_facts.get("references")
    if refs_raw is None:
        refs_raw = fts_reg.get("references") or []
    references = []
    for r in refs_raw:
        references.append(str(r.get("ref", "")) if isinstance(r, dict) else str(r))
    references = sorted({r for r in references if r})
    conflicts_raw = fts_facts.get("conflicts")
    if conflicts_raw is None:
        conflicts_raw = fts_reg.get("conflicts") or []
    conflicts = []
    for c in conflicts_raw:
        conflicts.append(str(c.get("ref", c)) if isinstance(c, dict) else str(c))
    conflicts = sorted(set(conflicts))
    lines = fts_facts.get("lines") or fts_reg.get("lines") or {}
    engagements = fts_reg.get("engagements") or {}
    a_val = to_float(engagements.get("A")) if engagements.get("A") is not None else to_float(lines.get("Engagement initial FTS"))
    b_val = to_float(engagements.get("B")) if engagements.get("B") is not None else to_float(lines.get("Variation FTS"))
    consumed_val = to_float(engagements.get("consumed")) if engagements.get("consumed") is not None else to_float(lines.get("Paiements FTS"))
    part_val = to_float(lines.get("Part payée"))
    if part_val is None and engagements.get("consumed") is not None and ceiling and ceiling > 0:
        part_val = round(100.0 * float(engagements["consumed"]) / float(ceiling), 2)
    fts_verification = {
        "years": sorted(int(y) for y in years),
        "references": references,
        "A": a_val,
        "B": b_val,
        "consumed": consumed_val,
        "part_payee_pct": part_val,
        "conflicts": conflicts,
    }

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
    for field_name, val in [("summary", summary), ("limitations", limitations)] + [
        (f"en_clair.{k}", v) for k, v in en_clair.items()
    ] + [(f"plain_english.{k}", v) for k, v in plain_english.items()]:
        if BLOCKED_WORDS_RE is not None:
            found = sorted({m.group(0).lower() for m in BLOCKED_WORDS_RE.finditer(val)})
            if found:
                raise ValueError(f"terme accusatoire interdit dans {field_name}: {found}")

    github_handle = str(((cfg or {}).get("contributor") or {}).get("github_handle") or "your-github-handle").strip()
    if github_handle in PLACEHOLDER_HANDLES and not allow_placeholder:
        raise ValueError(
            "contributor.github_handle vaut encore 'your-github-handle' : "
            "configurez config.json (ou utilisez --allow-placeholder pour un test)"
        )

    data = {
        "schema_version": "1.0",
        "grant_id": case_id,
        "programme": "HORIZON",
        "snapshot_date": snapshot_date,
        "submitted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "contributor": {
            "github_handle": github_handle,
            "submission_method": "manual_pr",
        },
        "ai": {
            "brand": brand,
            "model": model[:80],
            "prompt_version": "v6",
        },
        "math_check": {
            "eu_grant_ceiling_eur": ceiling_v,
            "sum_partner_allocations_eur": partner_sum_v,
            "allocation_gap_eur": gap_v,
            "partner_row_count": partner_count,
            "verdict": math_verdict,
        },
        "assessment": {
            "status": status,
            "category": category,
            "confidence": confidence,
            "summary": summary,
            "limitations": limitations,
        },
        "plain_english": plain_english,
        "en_clair": en_clair,
        "fts_verification": fts_verification,
        "sources": sources,
    }
    return data, facts_path, report_path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Export scorecard JSON Transparence Europe (sans auto-merge).")
    parser.add_argument("case_id")
    parser.add_argument("run", help="Slug du run présent dans cases/<ID>/runs/ (ou ds/hy legacy).")
    parser.add_argument("--config", default=None, help="Chemin config.json (défaut: config.json ou TE_CONFIG).")
    parser.add_argument("--allow-placeholder", action="store_true",
                        help="Autoriser contributor.github_handle='your-github-handle' (tests uniquement).")
    parser.add_argument("--validate-against-open-eu-audit", action="store_true",
                        help="Valider aussi contre le schéma open-eu-audit si le clone est présent.")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.config) if args.config else load_config(os.environ.get("TE_CONFIG"))
        data, facts_path, report_path = build_scorecard(
            args.case_id, args.run, cfg, allow_placeholder=args.allow_placeholder
        )
    except Exception as exc:
        print(f"FAIL: {exc}")
        return 1

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errors = validate_schema(data, schema)
    if args.validate_against_open_eu_audit:
        candidates = []
        env_path = os.environ.get("OPEN_EU_AUDIT_SCHEMA")
        if env_path:
            candidates.append(Path(env_path))
        candidates.append(ROOT.parent / "open-eu-audit" / "data" / "schema" / "scorecard.schema.json")
        open_schema_path = next((p for p in candidates if p.exists()), None)
        if open_schema_path is None:
            print("WARN: schéma open-eu-audit introuvable, validation externe ignorée")
        else:
            open_schema = json.loads(open_schema_path.read_text(encoding="utf-8"))
            errors.extend("open-eu-audit: " + e for e in validate_schema(data, open_schema))
    if errors:
        print("FAIL")
        for e in errors:
            print(" -", e)
        return 1

    case_base = Path(os.environ.get("TE_CASES_DIR", str(ROOT / "cases")))
    out_path = case_base / args.case_id / f"scorecard-{args.run}.json"
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"OK: {out_path} (depuis {facts_path.name} + {report_path.name}, validation schéma OK)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
