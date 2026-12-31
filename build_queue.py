#!/usr/bin/env python3
"""Génère QUEUE-TO-SUBMIT.md à partir des dossiers finalisés (citations du modèle retenu, durée murale).
Usage: python3 build_queue.py [--all | --ids ID1 ID2 ...] [--out QUEUE-TO-SUBMIT.md]
Aucun réseau, aucun POST.
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

HDR = "| [ ] | ID | Catégorie | Plafond UE | FTS | Statut | Retenu | Car. | Citations | EDITO_DIFF | Coût ($) | Durée (s) | Fichier / URLs |"
SEP = "|---|---|---|---:|---|---|---|---:|---:|---|---:|---:|---|"
REMINDER = ("> **Avant chaque dépôt manuel après la maintenance, revérifier les consignes du site, "
            "l'état du dossier (`GET /api?case=<ID> == []`), et relire le `FINAL/TE-<ID>.md` + les 3 URLs.**")


def _metrics_from_summary(cdir):
    summary = json.loads((cdir / "runs" / "run-summary.json").read_text(encoding="utf-8"))
    runs = summary.get("runs", [])
    costs, durs = [], []
    for r in runs:
        c = r.get("cost")
        if c is None:
            c = r.get("total_list_cost")
        if c is not None:
            costs.append(float(c))
        if r.get("duration_s") is not None:
            durs.append(float(r["duration_s"]))
    cost_val = sum(costs) if costs else None
    return {
        "cost": f"{cost_val:.4f}" if cost_val is not None else "n/d",
        "cost_val": cost_val,
        "dur": f"{max(durs):.0f}" if durs else "n/d",
        "mode": "summary",
    }


def _metrics_from_meta(cdir):
    meta_path = cdir / "runs" / "run-meta.json"
    if not meta_path.exists() and (cdir / "bench" / "run-meta.json").exists():
        meta_path = cdir / "bench" / "run-meta.json"
    if not meta_path.exists():
        return {"cost": "n/d", "cost_val": None, "dur": "n/d", "mode": "meta"}
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    runs = meta.get("runs", []) if isinstance(meta, dict) else []
    costs = [float(r["cost"]) for r in runs if r.get("cost") is not None]
    durs = [float(r["duration_s"]) for r in runs if r.get("duration_s") is not None]
    cost_val = sum(costs) if costs else None
    return {
        "cost": f"{cost_val:.4f}" if cost_val is not None else "n/d",
        "cost_val": cost_val,
        "dur": f"{max(durs):.0f}" if durs else "n/d",
        "mode": "meta",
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
    ed_raw = (m_ed.group(1).strip().lower() if m_ed else "")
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
    urls = url_line.group(1).strip() if url_line else ""
    return {"retenu": retenu, "ed": ed, "ln": ln, "cit": cit, "urls": urls}


def case_info(case_id, cases_dir=ROOT / "cases"):
    cdir = cases_dir / case_id
    flag = json.loads((cdir / "audit_flag.json").read_text(encoding="utf-8"))
    meta = _read_selection_meta(cdir)
    retenu, ed, ln, cit, urls = meta["retenu"], meta["ed"], meta["ln"], meta["cit"], meta["urls"]
    reg = json.loads((cdir / "registry.json").read_text(encoding="utf-8"))
    lines = reg.get("fts", {}).get("lines", {})
    if lines and all(v == "Indéterminé" for v in lines.values()):
        fts = "Indéterminé"
    else:
        fts = (f"A={lines.get('Engagement initial FTS')} · B={lines.get('Variation FTS')} · "
               f"P={lines.get('Paiements FTS')} · {lines.get('Part payée')}")
    if (cdir / "runs" / "run-summary.json").exists():
        metrics = _metrics_from_summary(cdir)
    else:
        metrics = _metrics_from_meta(cdir)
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
        "fts": fts, "statut": "FINAL", "retenu": retenu, "car": ln, "cit": cit, "ed": ed,
        "cost": metrics["cost"], "cost_val": metrics["cost_val"], "dur": metrics["dur"],
        "fichier": f"cases/{case_id}/FINAL/TE-{case_id}.md", "urls": urls,
    }


def fmt(r):
    return (f"| [ ] | {r['id']} | {r['cat']} | {r['cap']} | {r['fts']} | {r['statut']} | {r['retenu']} | "
            f"{r['car']} | {r['cit']} | {r['ed']} | {r['cost']} | {r['dur']} | "
            f"`{r['fichier']}` · {r['urls']} |")


def build_all(out_path=ROOT / "QUEUE-TO-SUBMIT.md", cases_dir=ROOT / "cases"):
    cases_dir = Path(cases_dir)
    ids = sorted(p.parent.parent.name for p in cases_dir.glob("*/FINAL/TE-*.md"))
    rows = [case_info(i, cases_dir) for i in ids]
    ed_non = sorted([r for r in rows if r["ed"] == "non"], key=lambda r: -r["cap_val"])
    ed_oui = sorted([r for r in rows if r["ed"] != "non"], key=lambda r: -r["cap_val"])
    total_cost = sum((r["cost_val"] or 0.0) for r in rows)
    all_dirs = [d for d in cases_dir.iterdir() if d.is_dir()] if cases_dir.is_dir() else []
    no_final = [d.name for d in all_dirs if not (d / "FINAL").exists() or not list((d / "FINAL").glob("TE-*.md"))]
    lines = [
        "# QUEUE-TO-SUBMIT",
        "",
        REMINDER,
        "",
        "Aucun `POST /api`, aucun upload, aucun dépôt automatique, aucun commit des dossiers `cases/`. "
        "File prête à dépiler manuellement.",
        "",
        f"## 1. EDITO_DIFF = non — {len(ed_non)} dossiers (à déposer en premier, triés par plafond UE décroissant)",
        "",
        HDR, SEP,
    ]
    lines += [fmt(r) for r in ed_non]
    lines += [
        "",
        f"## 2. EDITO_DIFF = oui ou mono-modèle — {len(ed_oui)} dossiers (relecture humaine prioritaire, triés par plafond UE décroissant)",
        "",
        HDR, SEP,
    ]
    lines += [fmt(r) for r in ed_oui]
    lines += [
        "",
        "## Note finale",
        f"- Total `FINAL/` : **{len(rows)}** dossiers.",
        f"- Coût estimé cumulé : **≈ {total_cost:.4f} $** (quand disponible).",
        f"- Dossiers `cases/` sans `FINAL/` : **{len(no_final)}**.",
        "- Colonne `Citations` = score du modèle retenu ; `Durée (s)` = durée murale (`max` des runs).",
        "",
    ]
    out_path = Path(out_path)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"OK: {out_path} ({len(rows)} FINAL, EDITO_DIFF non={len(ed_non)}, oui={len(ed_oui)}, sans FINAL={len(no_final)})")
    return out_path


def build(ids=None, out_path=ROOT / "QUEUE-TO-SUBMIT.md", cases_dir=ROOT / "cases"):
    if not ids:
        return build_all(out_path, cases_dir)
    rows = [case_info(i, cases_dir) for i in ids]
    lines = [
        "# QUEUE-TO-SUBMIT",
        "",
        REMINDER,
        "",
        "Aucun `POST /api`, aucun upload, aucun dépôt automatique, aucun commit des dossiers `cases/`.",
        "",
        "## Dossiers demandés",
        "",
        HDR, SEP,
    ]
    lines += [fmt(r) for r in rows]
    lines.append("")
    out_path = Path(out_path)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"OK: {out_path} ({len(rows)} dossiers)")
    return out_path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Génère QUEUE-TO-SUBMIT.md.")
    ap.add_argument("--all", action="store_true", help="Tous les cases/*/FINAL/TE-*.md (défaut).")
    ap.add_argument("--ids", nargs="+", default=None)
    ap.add_argument("--out", default=str(ROOT / "QUEUE-TO-SUBMIT.md"))
    ap.add_argument("--cases-dir", default=str(ROOT / "cases"))
    args = ap.parse_args(argv)
    if args.ids and not args.all:
        build(args.ids, Path(args.out), Path(args.cases_dir))
    else:
        build_all(Path(args.out), Path(args.cases_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
