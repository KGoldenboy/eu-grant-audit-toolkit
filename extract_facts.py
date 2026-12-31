#!/usr/bin/env python3
"""Extraction déterministe CORDIS + FTS (stdlib + Decimal).
Usage: python3 extract_facts.py <ID> <registry_out.json> [raw_dir]
Utilise raw/index.db s'il est présent et à jour, sinon repli CSV/ZIP avec pré-filtre.
Aucun modèle, aucun réseau. raw/ n'est jamais modifié.
"""
import csv, io, json, os, re, sqlite3, sys, zipfile
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ID = sys.argv[1]
OUT = Path(sys.argv[2])
RAW = Path(sys.argv[3]) if len(sys.argv) > 3 else Path(os.environ.get("TE_RAW_DIR") or (Path(__file__).resolve().parent / "raw"))
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import build_index  # noqa: E402

def norm_col(s):
    return re.sub(r"\s+", " ", str(s)).strip().lower()

def parse_money(x):
    if x is None:
        return None
    s = str(x).replace("\u00a0", " ").strip()
    if not s or s.upper() in ("N/A", "N/A - NOT APPLICABLE", "NA"):
        return None
    try:
        return Decimal(s.replace(" ", "").replace(",", "."))
    except Exception:
        return None

def fts_amount(x):
    if x is None:
        return None
    s = str(x).replace("\u00a0", " ").strip()
    if not s or s.upper() in ("N/A", "N/A - NOT APPLICABLE", "NA"):
        return None
    try:
        return Decimal(s.replace(",", "").replace(" ", ""))
    except Exception:
        return None

def dec_str(d):
    return str(d) if d is not None else "Non disponible"

REQ_FTS = [
    "Reference (Budget)",
    "Commitment contracted amount (EUR) (A)",
    "Additional/Reduced amount (EUR) (B)",
    "Commitment total amount (EUR) (A+B)",
    "Commitment consumed amount (EUR)",
    "Subject of grant or contract",
    "Project ID",
    "Project Acronym",
]
REQ_PROJ = {"id", "acronym", "status", "startDate", "endDate", "terminationDate", "totalCost", "ecMaxContribution", "ecSignatureDate"}
REQ_ORG = {"projectID", "organisationID", "name", "role", "endOfParticipation",
           "ecContribution", "netEcContribution", "totalCost", "country"}

USE_INDEX = len(ID) in range(6, 11) and build_index.index_is_current(RAW)

# --- CORDIS ---
if USE_INDEX:
    con = sqlite3.connect(f"file:{RAW / 'index.db'}?mode=ro", uri=True)
    row = con.execute("select line, data from cordis_projects where id=?", (ID,)).fetchone()
    if not row:
        sys.exit(f"CORDIS project {ID} introuvable dans le zip")
    proj_line, proj = row[0], json.loads(row[1])
    org_rows = con.execute(
        "select line, data from cordis_orgs where project_id=? order by line", (ID,)
    ).fetchall()
    orgs = [json.loads(d) for _, d in org_rows]
    org_lines = [ln for ln, _ in org_rows]
    pics = {r["organisationID"] for r in orgs if r["organisationID"]}
    other_links = []
    if pics:
        ph = ",".join("?" * len(pics))
        for data in con.execute(
            f"select data from cordis_orgs where org_id in ({ph}) and project_id != ? order by line",
            (*sorted(pics), ID),
        ):
            r = json.loads(data[0])
            other_links.append({"organisationID": r["organisationID"], "name": r["name"],
                                "projectID": r["projectID"], "role": r["role"],
                                "endOfParticipation": r.get("endOfParticipation")})
    other_ids = {x["projectID"] for x in other_links}
    other_proj = {}
    if other_ids:
        ph = ",".join("?" * len(other_ids))
        for pid, data in con.execute(f"select id, data from cordis_projects where id in ({ph})", tuple(sorted(other_ids))):
            other_proj[pid] = json.loads(data)
    other_projects = []
    for link in other_links:
        p = other_proj.get(link["projectID"], {})
        other_projects.append({
            **link,
            "project_acronym": p.get("acronym"), "project_title": p.get("title"),
            "status": p.get("status"), "startDate": p.get("startDate"), "endDate": p.get("endDate"),
            "ecMaxContribution": p.get("ecMaxContribution"),
        })
    other_projects.sort(key=lambda x: (x["projectID"], x["organisationID"]))
else:
    con = None
    z = zipfile.ZipFile(RAW / "cordis-HORIZONprojects-csv.zip")
    def rows(name):
        with z.open(name + ".csv") as f:
            yield from csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"), delimiter=";")

    proj = None
    proj_line = None
    proj_fields = None
    for i, r in enumerate(rows("project"), 2):
        if proj_fields is None:
            proj_fields = set(r.keys())
            missing = REQ_PROJ - proj_fields
            if missing:
                sys.exit(f"project.csv: colonnes manquantes {sorted(missing)}")
        if r["id"] == ID:
            proj, proj_line = r, i
            break
    if not proj:
        sys.exit(f"CORDIS project {ID} introuvable dans le zip")

    orgs, org_lines = [], []
    org_fields = None
    for i, r in enumerate(rows("organization"), 2):
        if org_fields is None:
            org_fields = set(r.keys())
            missing = REQ_ORG - org_fields
            if missing:
                sys.exit(f"organization.csv: colonnes manquantes {sorted(missing)}")
        if r["projectID"] == ID:
            orgs.append(r)
            org_lines.append(i)

    pics = {r["organisationID"] for r in orgs if r["organisationID"]}
    other_links = []
    for i, r in enumerate(rows("organization"), 2):
        if r["organisationID"] in pics and r["projectID"] != ID:
            other_links.append({"organisationID": r["organisationID"], "name": r["name"],
                                "projectID": r["projectID"], "role": r["role"],
                                "endOfParticipation": r.get("endOfParticipation")})
    other_ids = {x["projectID"] for x in other_links}
    other_proj = {}
    if other_ids:
        for r in rows("project"):
            if r["id"] in other_ids:
                other_proj[r["id"]] = r
    other_projects = []
    for link in other_links:
        p = other_proj.get(link["projectID"], {})
        other_projects.append({
            **link,
            "project_acronym": p.get("acronym"), "project_title": p.get("title"),
            "status": p.get("status"), "startDate": p.get("startDate"), "endDate": p.get("endDate"),
            "ecMaxContribution": p.get("ecMaxContribution"),
        })
    other_projects.sort(key=lambda x: (x["projectID"], x["organisationID"]))

coord = next((r for r in orgs if r["role"] == "coordinator" and r.get("endOfParticipation") != "true"), None)
if coord is None:
    coord = next((r for r in orgs if r["role"] == "coordinator"), None)
roles = {}
for r in orgs:
    roles[r["role"]] = roles.get(r["role"], 0) + 1
cap = parse_money(proj["ecMaxContribution"])
total = parse_money(proj["totalCost"])
net_parts = [parse_money(r["netEcContribution"]) for r in orgs]
net = sum(net_parts, Decimal("0")) if orgs and all(x is not None for x in net_parts) else None
gap = (cap - net) if (cap is not None and net is not None) else None
sig = (proj.get("ecSignatureDate") or "")[:10] or None
term = (proj.get("terminationDate") or "")[:10] or None

beneficiaries = [{
    "organisationID": r["organisationID"], "name": r["name"], "role": r["role"],
    "endOfParticipation": r.get("endOfParticipation"),
    "ecContribution": dec_str(parse_money(r["ecContribution"])),
    "netEcContribution": dec_str(parse_money(r["netEcContribution"])),
    "totalCost": dec_str(parse_money(r["totalCost"])),
} for r in orgs]

# --- FTS ---
available = sorted(int(p.name[:4]) for p in RAW.glob("*_FTS_dataset_en.csv"))
if sig and sig[:4].isdigit():
    sy = int(sig[:4])
    wanted = list(range(sy - 2, sy + 3))
else:
    wanted = available
YEARS = [y for y in wanted if y in available]
missing_years = [y for y in wanted if y not in available]

hits_all, refs, conflicts_detail, rejected_rows = [], {}, [], []
acronym = proj.get("acronym") or ""
id_re = re.compile(rf"(?<![\d.]){re.escape(ID)}(?![\d.])")
acr_re = re.compile(rf"(?<![A-Za-z]){re.escape(acronym)}(?![A-Za-z])", re.I) if acronym else None
acronym_hits = 0

if USE_INDEX:
    ph = ",".join("?" * len(YEARS)) if YEARS else ""
    if acronym and YEARS:
        acr_low = acronym.lower()
        rows = con.execute(
            f"select acronym_lower, subject_lower from fts_acronym_index "
            f"where year in ({ph}) and (instr(acronym_lower, ?) > 0 or instr(subject_lower, ?) > 0)",
            (*YEARS, acr_low, acr_low),
        ).fetchall()
        for acr_l, subj_l in rows:
            if acr_re.search(acr_l or "") or acr_re.search(subj_l or ""):
                acronym_hits += 1
    raw_hits = []
    if YEARS:
        raw_hits = con.execute(
            f"select r.year, r.line, r.ref, r.subject, r.project_id, r.a, r.b, r.consumed, r.ab "
            f"from fts_id_index i join fts_rows r on r.year=i.year and r.line=i.line "
            f"where i.token=? and i.year in ({ph}) order by r.year, r.line",
            (ID, *YEARS),
        ).fetchall()
    con.close()
    for y, i, ref_raw, subject, pid, a_raw, b_raw, consumed_raw, ab_raw in raw_hits:
        ref = (ref_raw or "").strip()
        hits_all.append({"year": y, "line": i, "ref": ref, "subject": subject, "project_id": pid})
        if not ref:
            rejected_rows.append({"year": y, "line": i, "reason": "Reference (Budget) vide"})
            continue
        vals = {"A": fts_amount(a_raw), "B": fts_amount(b_raw),
                "consumed": fts_amount(consumed_raw), "AB": fts_amount(ab_raw)}
        rec = {"year": y, "line": i, "ref": ref,
               "A": dec_str(vals["A"]), "B": dec_str(vals["B"]),
               "consumed": dec_str(vals["consumed"]), "AB": dec_str(vals["AB"]),
               "subject": subject}
        if any(vals[k] is None for k in ("A", "B", "consumed")):
            rec["incomplete"] = True
        if ref in refs:
            prev = refs[ref]
            same = all(prev[k] == rec[k] for k in ("A", "B", "consumed"))
            if not same:
                prev["conflict"] = True
                entry = next((x for x in conflicts_detail if x["ref"] == ref), None)
                if entry is None:
                    conflicts_detail.append({"ref": ref, "rows": [dict(prev), rec]})
                else:
                    entry["rows"].append(rec)
        else:
            refs[ref] = rec
else:
    acr_low = acronym.lower() if acronym else None
    for y in YEARS:
        fn = RAW / f"{y}_FTS_dataset_en.csv"
        with open(fn, newline="", encoding="utf-8-sig") as f:
            header_line = f.readline()
            header = next(csv.reader([header_line]))
            cmap = {norm_col(c): c for c in header}
            missing = [c for c in REQ_FTS if norm_col(c) not in cmap]
            if missing:
                sys.exit(f"{fn.name}: colonnes FTS manquantes {missing}")
            col = {c: cmap[norm_col(c)] for c in REQ_FTS}
            lc_col = cmap.get(norm_col("Reference of the Legal Commitment (LC)"))
            excluded = {col["Reference (Budget)"]}
            if lc_col:
                excluded.add(lc_col)
            buf, in_quotes, idx = [], False, 1
            for line in f:
                buf.append(line)
                if line.count('"') % 2:
                    in_quotes = not in_quotes
                if in_quotes:
                    continue
                text = "".join(buf)
                buf = []
                idx += 1
                if ID not in text and not (acr_low and acr_low in text.lower()):
                    continue
                vals_row = next(csv.reader([text]))
                row = dict(zip(header, vals_row))
                if acr_re and any(acr_re.search(row.get(col[k]) or "") for k in ("Project Acronym", "Subject of grant or contract")):
                    acronym_hits += 1
                if not any(id_re.search(v or "") for k, v in row.items() if k not in excluded):
                    continue
                i = idx
                ref = (row.get(col["Reference (Budget)"]) or "").strip()
                subject = row.get(col["Subject of grant or contract"])
                hits_all.append({"year": y, "line": i, "ref": ref, "subject": subject,
                                 "project_id": row.get(col["Project ID"])})
                if not ref:
                    rejected_rows.append({"year": y, "line": i, "reason": "Reference (Budget) vide"})
                    continue
                vals = {
                    "A": fts_amount(row.get(col["Commitment contracted amount (EUR) (A)"])),
                    "B": fts_amount(row.get(col["Additional/Reduced amount (EUR) (B)"])),
                    "consumed": fts_amount(row.get(col["Commitment consumed amount (EUR)"])),
                    "AB": fts_amount(row.get(col["Commitment total amount (EUR) (A+B)"])),
                }
                rec = {"year": y, "line": i, "ref": ref,
                       "A": dec_str(vals["A"]), "B": dec_str(vals["B"]),
                       "consumed": dec_str(vals["consumed"]), "AB": dec_str(vals["AB"]),
                       "subject": subject}
                if any(vals[k] is None for k in ("A", "B", "consumed")):
                    rec["incomplete"] = True
                if ref in refs:
                    prev = refs[ref]
                    same = all(prev[k] == rec[k] for k in ("A", "B", "consumed"))
                    if not same:
                        prev["conflict"] = True
                        entry = next((x for x in conflicts_detail if x["ref"] == ref), None)
                        if entry is None:
                            conflicts_detail.append({"ref": ref, "rows": [dict(prev), rec]})
                        else:
                            entry["rows"].append(rec)
                else:
                    refs[ref] = rec

conflicts = sorted(r for r, v in refs.items() if v.get("conflict"))
incomplete_refs = sorted(r for r, v in refs.items() if v.get("incomplete"))
if hits_all and not conflicts and not rejected_rows and not incomplete_refs and cap is not None and cap > 0:
    unique = list(refs.values())
    A = sum((Decimal(r["A"]) for r in unique), Decimal("0"))
    B = sum((Decimal(r["B"]) for r in unique), Decimal("0"))
    consumed = sum((Decimal(r["consumed"]) for r in unique), Decimal("0"))
    revised = A + B
    part = (Decimal(100) * consumed / cap).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    lines = {
        "Engagement initial FTS": str(A),
        "Variation FTS": str(B),
        "Paiements FTS": str(consumed),
        "Part payée": f"{part} %",
    }
else:
    A = B = consumed = revised = part = None
    lines = {k: "Indéterminé" for k in ["Engagement initial FTS", "Variation FTS", "Paiements FTS", "Part payée"]}

registry = {
    "id": ID,
    "verified": date.today().isoformat(),
    "sources": {
        "cordis_fiche": f"https://cordis.europa.eu/project/id/{ID}/fr",
        "cordis_reporting": f"https://cordis.europa.eu/project/id/{ID}/reporting",
        "fts_help": "https://ec.europa.eu/budget/financial-transparency-system/help.html",
        "cordis_zip": "https://cordis.europa.eu/data/cordis-HORIZONprojects-csv.zip",
    },
    "cordis": {
        "project_csv_line": proj_line,
        "org_csv_lines": [min(org_lines), max(org_lines)] if org_lines else [],
        "org_rows": len(orgs),
        "roles": roles,
        "convention": ID,
        "plafond_ue": dec_str(cap),
        "cout_total": dec_str(total),
        "coordinateur": coord["name"] if coord else "Non disponible",
        "pays_coordinateur": coord["country"] if coord else "Non disponible",
        "debut": proj["startDate"],
        "fin": proj["endDate"],
        "statut": proj["status"],
        "signature_ce": sig,
        "resiliation": term,
        "somme_net_ec_contribution": dec_str(net) if net is not None else "Non calculable",
        "ecart": f"{gap:.2f}" if gap is not None else "Non calculable",
        "beneficiaries": beneficiaries,
    },
    "overlap_context": {
        "pics": sorted(pics),
        "other_projects_same_pic": other_projects,
    },
    "fts": {
        "years_checked": YEARS,
        "missing_years": missing_years,
        "files": [f"{y}_FTS_dataset_en.csv" for y in YEARS],
        "hits_all": hits_all,
        "references": list(refs.values()),
        "conflicts": conflicts,
        "conflicts_detail": conflicts_detail,
        "rejected_rows": rejected_rows,
        "incomplete_refs": incomplete_refs,
        "exact_project_id_hits": len(hits_all),
        "project_id_column_hits": sum(1 for h in hits_all if h["project_id"] == ID),
        "acronym_hits": acronym_hits,
        "lines": lines,
        "engagements": {"A": str(A) if A is not None else None, "B": str(B) if B is not None else None,
                        "revised": str(revised) if revised is not None else None,
                        "consumed": str(consumed) if consumed is not None else None},
    },
}
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(registry, ensure_ascii=False, indent=2))
