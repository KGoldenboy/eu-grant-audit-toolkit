"""Radar déterministe SQLite (raw/index.db) : détecte écarts, résiliations, anomalies FTS et overlaps."""
import argparse
import json
import re
import sqlite3
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from .common import ROOT, parse_cordis_money, parse_fts_amount, raw_root

STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "over", "under",
    "using", "based", "towards", "toward", "through", "between", "within", "new",
    "project", "european", "horizon", "research", "innovation", "development",
    "system", "systems", "platform", "network", "study", "pilot", "action",
}
WORD_RE = re.compile(r"[a-z0-9]{3,}")
ERC_MSCA_RE = re.compile(r"(?<![A-Z0-9])(?:ERC|MSCA)(?![A-Z0-9])")
UK_CH_CODES = {"UK", "GB", "CH"}


def _title_tokens(title):
    return {w for w in WORD_RE.findall(str(title or "").lower()) if w not in STOPWORDS}


def _jaccard(a, b):
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _dates_overlap(s1, e1, s2, e2):
    a1, b1 = str(s1 or "")[:10], str(e1 or "")[:10]
    a2, b2 = str(s2 or "")[:10], str(e2 or "")[:10]
    if not (a1 and b1 and a2 and b2):
        return False
    return a1 <= b2 and a2 <= b1


def _fts_summary_by_project(con):
    """Agrège les références FTS uniques et conflits par identifiant de projet."""
    refs_by_pid = defaultdict(lambda: defaultdict(list))
    cur = con.execute(
        "select i.token, r.year, r.ref, r.a, r.b, r.consumed "
        "from fts_id_index i "
        "join cordis_projects p on p.id = i.token "
        "join fts_rows r on r.year=i.year and r.line=i.line"
    )
    for token, year, ref, a_raw, b_raw, consumed_raw in cur:
        ref_key = (ref or "").strip()
        if not ref_key:
            continue
        refs_by_pid[token][ref_key].append((
            year,
            parse_fts_amount(a_raw),
            parse_fts_amount(b_raw),
            parse_fts_amount(consumed_raw),
        ))
    out = {}
    for pid, ref_map in refs_by_pid.items():
        conflicts = []
        consumed_total = Decimal("0")
        incomplete = False
        for ref_key, entries in ref_map.items():
            vals = {(e[1], e[2], e[3]) for e in entries}
            if len(vals) > 1:
                conflicts.append(ref_key)
                incomplete = True
            else:
                a_v, b_v, c_v = entries[0][1], entries[0][2], entries[0][3]
                if a_v is None or b_v is None or c_v is None:
                    incomplete = True
                else:
                    consumed_total += c_v
        out[pid] = {
            "conflicts": sorted(conflicts),
            "incomplete": incomplete,
            "consumed": None if incomplete else consumed_total,
            "ref_count": len(ref_map),
        }
    return out


def scan_index(raw_dir=None, programme="all", limit=None, max_org_projects=200, min_title_jaccard=0.25):
    """Analyse raw/index.db en lecture seule et renvoie le dict audit.json."""
    rdir = Path(raw_dir) if raw_dir is not None else raw_root()
    db_path = rdir / "index.db"
    if not db_path.exists():
        raise FileNotFoundError(f"index.db introuvable: {db_path} (lancer 'python3 te.py index')")
    prog_filter = (programme or "all").upper()

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cols = {r[1] for r in con.execute("pragma table_info(cordis_projects)").fetchall()}
        has_prog = "programme" in cols
        if has_prog:
            p_rows = con.execute("select id, data, programme from cordis_projects").fetchall()
        else:
            p_rows = [(pid, data, "HORIZON") for pid, data in con.execute("select id, data from cordis_projects").fetchall()]

        projects = {}
        for pid, data_str, prog in p_rows:
            pprog = str(prog or "HORIZON").upper()
            if prog_filter != "ALL" and pprog != prog_filter:
                continue
            p = json.loads(data_str)
            p["_programme"] = pprog
            projects[pid] = p

        orgs_by_proj = defaultdict(list)
        org_to_projs = defaultdict(set)
        for pid, oid, data_str in con.execute("select project_id, org_id, data from cordis_orgs"):
            if pid not in projects:
                continue
            o = json.loads(data_str)
            orgs_by_proj[pid].append(o)
            if oid:
                org_to_projs[oid].add(pid)

        fts_by_pid = _fts_summary_by_project(con)
    finally:
        con.close()

    flags = []
    # 1-3: allocation_gap, terminated, fts_anomaly
    for pid, p in projects.items():
        orgs = orgs_by_proj.get(pid, [])
        cap = parse_cordis_money(p.get("ecMaxContribution"))
        net_parts = [parse_cordis_money(o.get("netEcContribution")) for o in orgs]
        cap_f = float(cap) if cap is not None else 0.0
        prog = p["_programme"]

        # allocation_gap
        if cap is not None and orgs and all(x is not None for x in net_parts):
            net_sum = sum(net_parts, Decimal("0"))
            gap = cap - net_sum
            if abs(gap) >= Decimal("0.01"):
                uk_ch_assoc = any(
                    str(o.get("country") or "").upper() in UK_CH_CODES
                    and parse_cordis_money(o.get("netEcContribution")) == Decimal("0")
                    for o in orgs
                )
                assoc_zero = any(
                    str(o.get("role") or "").lower() == "associatedpartner"
                    and parse_cordis_money(o.get("netEcContribution")) == Decimal("0")
                    for o in orgs
                )
                subtype = "uk_ch_associated_partner" if (uk_ch_assoc or assoc_zero) else "unexplained_allocation_gap"
                flags.append({
                    "id": pid,
                    "kind": "allocation_gap",
                    "subtype": subtype,
                    "programme": prog,
                    "cap": cap_f,
                    "sum_net": float(net_sum),
                    "gap": float(gap),
                    "severity": 2 if subtype == "unexplained_allocation_gap" else 1,
                })

        # terminated
        if str(p.get("status") or "").upper() == "TERMINATED":
            debut = str(p.get("startDate") or "")[:10]
            resil = str(p.get("terminationDate") or "")[:10]
            term_kind = "Annulation" if (debut and resil and resil <= debut) else "Arrêt en cours de projet"
            fts_info = fts_by_pid.get(pid)
            consumed = fts_info["consumed"] if fts_info else None
            flags.append({
                "id": pid,
                "kind": "terminated",
                "programme": prog,
                "termination_kind": term_kind,
                "date": resil or None,
                "cap": cap_f,
                "fts_consumed": float(consumed) if consumed is not None else None,
                "fts_consumed_positive": bool(consumed is not None and consumed > Decimal("0")),
                "severity": 2 if (consumed is not None and consumed > Decimal("0")) else 1,
            })

        # fts_anomaly
        fts_info = fts_by_pid.get(pid)
        if fts_info:
            if fts_info["conflicts"]:
                flags.append({
                    "id": pid,
                    "kind": "fts_anomaly",
                    "subtype": "fts_conflict",
                    "programme": prog,
                    "cap": cap_f,
                    "conflicts": fts_info["conflicts"],
                    "severity": 3,
                })
            if fts_info["consumed"] is not None and cap is not None and cap > 0 and (fts_info["consumed"] - cap) >= Decimal("1.00"):
                scheme_blob = f"{p.get('fundingScheme', '')} {p.get('masterCall', '')}".upper()
                is_erc_msca = bool(ERC_MSCA_RE.search(scheme_blob))
                end_iso = str(p.get("endDate") or "")[:10]
                is_ended = str(p.get("status") or "").upper() in ("CLOSED", "TERMINATED") or bool(
                    end_iso and end_iso <= date.today().isoformat()
                )
                if is_erc_msca and is_ended:
                    flags.append({
                        "id": pid,
                        "kind": "fts_anomaly",
                        "subtype": "fts_over_ceiling_check_prefinancing",
                        "programme": prog,
                        "funding_scheme": p.get("fundingScheme"),
                        "cap": cap_f,
                        "fts_consumed": float(fts_info["consumed"]),
                        "severity": 1,
                    })
                else:
                    flags.append({
                        "id": pid,
                        "kind": "fts_anomaly",
                        "subtype": "fts_over_ceiling",
                        "programme": prog,
                        "cap": cap_f,
                        "fts_consumed": float(fts_info["consumed"]),
                        "severity": 3,
                    })

    # 4: overlap (>= 2 shared PICs, overlapping dates, title token similarity >= min_title_jaccard)
    pair_pics = defaultdict(set)
    for oid, pids in org_to_projs.items():
        if len(pids) < 2 or len(pids) > max_org_projects:
            continue
        sorted_pids = sorted(pids)
        for i in range(len(sorted_pids)):
            for j in range(i + 1, len(sorted_pids)):
                pair_pics[(sorted_pids[i], sorted_pids[j])].add(oid)

    title_tok_cache = {pid: _title_tokens(p.get("title") or p.get("acronym")) for pid, p in projects.items()}
    for (p1, p2), shared in pair_pics.items():
        if len(shared) < 2:
            continue
        pr1, pr2 = projects[p1], projects[p2]
        if not _dates_overlap(pr1.get("startDate"), pr1.get("endDate"), pr2.get("startDate"), pr2.get("endDate")):
            continue
        sim = _jaccard(title_tok_cache[p1], title_tok_cache[p2])
        if sim < min_title_jaccard:
            continue
        c1 = float(parse_cordis_money(pr1.get("ecMaxContribution")) or 0)
        c2 = float(parse_cordis_money(pr2.get("ecMaxContribution")) or 0)
        flags.append({
            "id": p1,
            "kind": "overlap",
            "other": p2,
            "programme": pr1["_programme"],
            "cap": max(c1, c2),
            "common_pics": len(shared),
            "title_similarity": round(sim, 3),
            "severity": 2,
        })

    flags.sort(key=lambda x: (-x.get("severity", 0), -float(x.get("cap", 0.0)), x["kind"], x["id"]))
    if limit is not None and limit >= 0:
        flags = flags[:limit]
    return {
        "generated": date.today().isoformat(),
        "programme": programme.lower() if programme else "all",
        "total_projects_scanned": len(projects),
        "flags": flags,
    }


def scan_main(argv=None):
    ap = argparse.ArgumentParser(description="Radar déterministe SQLite CORDIS/FTS -> audit.json.")
    ap.add_argument("--raw-dir", default=None)
    ap.add_argument("--out", default=str(ROOT / "audit.json"))
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--programme", choices=("horizon", "h2020", "all"), default="all")
    ap.add_argument("--max-org-projects", type=int, default=200)
    args = ap.parse_args(argv)
    try:
        payload = scan_index(
            raw_dir=args.raw_dir,
            programme=args.programme,
            limit=args.limit,
            max_org_projects=args.max_org_projects,
        )
    except Exception as exc:
        print(f"FAIL: {exc}")
        return 1
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    counts = defaultdict(int)
    for f in payload["flags"]:
        counts[f["kind"]] += 1
    summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "aucun signal"
    print(f"OK: {out} ({len(payload['flags'])} signal(s) sur {payload['total_projects_scanned']} projet(s) : {summary})")
    return 0
