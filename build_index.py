#!/usr/bin/env python3
"""Construit l'index SQLite local raw/index.db (CORDIS + FTS) à partir des fichiers bruts.
Usage: python3 build_index.py [--raw-dir raw] [--out raw/index.db]
Aucun réseau. Les CSV/ZIP ne sont jamais modifiés.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_RAW = Path(os.environ.get("TE_RAW_DIR") or (ROOT / "raw"))
TOKEN_RE = re.compile(r"(?<![\d.])\d{6,10}(?![\d.])")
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
REQ_ORG = {"projectID", "organisationID", "name", "role", "endOfParticipation", "ecContribution", "netEcContribution", "totalCost", "country"}


def norm_col(s):
    return re.sub(r"\s+", " ", str(s)).strip().lower()


def manifest_info(raw_dir):
    mp = raw_dir / "manifest.json"
    if not mp.exists():
        return None, {}
    data = mp.read_bytes()
    msha = hashlib.sha256(data).hexdigest()
    try:
        files = json.loads(data.decode("utf-8")).get("files", {})
    except Exception:
        files = {}
    return msha, files


def index_is_current(raw_dir, db_path=None):
    """Vrai si index.db existe et correspond au manifest.json courant + tailles des sources."""
    raw_dir = Path(raw_dir)
    db_path = Path(db_path) if db_path else raw_dir / "index.db"
    if not db_path.exists():
        return False
    msha, files = manifest_info(raw_dir)
    if not msha:
        return False
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        row = con.execute("select value from meta where key='manifest_sha256'").fetchone()
        con.close()
    except sqlite3.Error:
        return False
    if not row or row[0] != msha:
        return False
    for name, meta in files.items():
        p = raw_dir / name
        if p.exists() and p.stat().st_size != meta.get("bytes"):
            return False
    return True


def build(raw_dir=DEFAULT_RAW, out=None):
    raw_dir = Path(raw_dir)
    out = Path(out) if out else raw_dir / "index.db"
    tmp = out.with_suffix(".db.tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    con.executescript("""
        create table meta(key text primary key, value text);
        create table cordis_projects(id text primary key, line integer, data text);
        create table cordis_orgs(project_id text, org_id text, line integer, data text);
        create table fts_rows(year integer, line integer, ref text, subject text, project_id text,
                              acronym text, a text, b text, consumed text, ab text,
                              primary key(year, line));
        create table fts_id_index(token text, year integer, line integer);
        create table fts_acronym_index(year integer, line integer, acronym_lower text, subject_lower text);
    """)

    msha, files = manifest_info(raw_dir)
    con.execute("insert into meta values ('manifest_sha256', ?)", (msha or "",))
    for name, meta in files.items():
        con.execute("insert into meta values (?, ?)", (f"file:{name}:sha256", meta.get("sha256", "")))

    z = zipfile.ZipFile(raw_dir / "cordis-HORIZONprojects-csv.zip")
    with z.open("project.csv") as f:
        reader = csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"), delimiter=";")
        if reader.fieldnames is None or REQ_PROJ - set(reader.fieldnames):
            sys.exit("project.csv: colonnes manquantes")
        batch = []
        for i, r in enumerate(reader, 2):
            batch.append((r["id"], i, json.dumps(r, ensure_ascii=False)))
            if len(batch) >= 2000:
                con.executemany("insert or replace into cordis_projects values (?,?,?)", batch)
                batch.clear()
        if batch:
            con.executemany("insert or replace into cordis_projects values (?,?,?)", batch)
    with z.open("organization.csv") as f:
        reader = csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"), delimiter=";")
        if reader.fieldnames is None or REQ_ORG - set(reader.fieldnames):
            sys.exit("organization.csv: colonnes manquantes")
        batch = []
        for i, r in enumerate(reader, 2):
            batch.append((r["projectID"], r["organisationID"], i, json.dumps(r, ensure_ascii=False)))
            if len(batch) >= 4000:
                con.executemany("insert into cordis_orgs values (?,?,?,?)", batch)
                batch.clear()
        if batch:
            con.executemany("insert into cordis_orgs values (?,?,?,?)", batch)

    for fn in sorted(raw_dir.glob("*_FTS_dataset_en.csv")):
        year = int(fn.name[:4])
        with open(fn, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            cmap = {norm_col(c): c for c in (reader.fieldnames or [])}
            missing = [c for c in REQ_FTS if norm_col(c) not in cmap]
            if missing:
                sys.exit(f"{fn.name}: colonnes FTS manquantes {missing}")
            col = {c: cmap[norm_col(c)] for c in REQ_FTS}
            lc_col = cmap.get(norm_col("Reference of the Legal Commitment (LC)"))
            excluded = {col["Reference (Budget)"]}
            if lc_col:
                excluded.add(lc_col)
            rows_batch, tok_batch, acr_batch = [], [], []
            for i, row in enumerate(reader, 2):
                ref = row.get(col["Reference (Budget)"])
                subject = row.get(col["Subject of grant or contract"])
                pid = row.get(col["Project ID"])
                acr = row.get(col["Project Acronym"])
                rows_batch.append((
                    year, i, ref, subject, pid, acr,
                    row.get(col["Commitment contracted amount (EUR) (A)"]),
                    row.get(col["Additional/Reduced amount (EUR) (B)"]),
                    row.get(col["Commitment consumed amount (EUR)"]),
                    row.get(col["Commitment total amount (EUR) (A+B)"]),
                ))
                acr_batch.append((year, i, (acr or "").lower(), (subject or "").lower()))
                toks = set()
                for k, v in row.items():
                    if k in excluded or not v:
                        continue
                    for m in TOKEN_RE.finditer(v):
                        toks.add(m.group(0))
                for t in toks:
                    tok_batch.append((t, year, i))
                if len(rows_batch) >= 5000:
                    con.executemany("insert into fts_rows values (?,?,?,?,?,?,?,?,?,?)", rows_batch)
                    con.executemany("insert into fts_id_index values (?,?,?)", tok_batch)
                    con.executemany("insert into fts_acronym_index values (?,?,?,?)", acr_batch)
                    rows_batch.clear(); tok_batch.clear(); acr_batch.clear()
            if rows_batch:
                con.executemany("insert into fts_rows values (?,?,?,?,?,?,?,?,?,?)", rows_batch)
                con.executemany("insert into fts_id_index values (?,?,?)", tok_batch)
                con.executemany("insert into fts_acronym_index values (?,?,?,?)", acr_batch)
        print(f"indexé {fn.name}")

    con.executescript("""
        create index idx_orgs_project on cordis_orgs(project_id);
        create index idx_orgs_org on cordis_orgs(org_id);
        create index idx_fts_id on fts_id_index(token);
        create index idx_fts_acr on fts_acronym_index(year, line);
    """)
    con.commit()
    con.close()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp.replace(out)
    print(f"OK: {out} ({out.stat().st_size} octets)")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Construit raw/index.db (CORDIS + FTS).")
    ap.add_argument("--raw-dir", default=str(DEFAULT_RAW))
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    build(Path(args.raw_dir), Path(args.out) if args.out else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
