#!/usr/bin/env python3
"""Télécharge les archives officielles CORDIS/FTS dans raw/ + raw/manifest.json (dates, SHA-256).
Usage: python3 download_raw.py [--years 2021 2022 2023 2024 2025] [--raw-dir raw] [--force]
Aucun POST, aucune donnée envoyée ; uniquement des GET HTTPS vers europa.eu.
"""
import argparse
import csv
import hashlib
import json
import re
import sys
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CORDIS_ZIP_URL = "https://cordis.europa.eu/data/cordis-HORIZONprojects-csv.zip"
FTS_HELP_URL = "https://ec.europa.eu/budget/financial-transparency-system/help.html"
FTS_CSV_URL = "https://ec.europa.eu/budget/financial-transparency-system/download/{year}_FTS_dataset_en.csv"
UA = "eu-grant-audit-toolkit/1.0"
CHUNK = 1024 * 1024
REQ_CORDIS_CSV = {"project.csv", "organization.csv"}
REQ_FTS_COLS = {
    "reference (budget)",
    "commitment contracted amount (eur) (a)",
    "commitment consumed amount (eur)",
    "subject of grant or contract",
}


def _norm_col(s):
    return re.sub(r"\s+", " ", str(s)).strip().lower()


def validate_downloaded_file(tmp_path, dest_name):
    """Vérifie l'intégrité minimale avant remplacement atomique (ZIP CORDIS / CSV FTS)."""
    lower = dest_name.lower()
    if lower.endswith(".zip"):
        if not zipfile.is_zipfile(tmp_path):
            raise ValueError(f"{dest_name}: archive ZIP invalide ou corrompue")
        with zipfile.ZipFile(tmp_path) as zf:
            names = set(zf.namelist())
            missing = sorted(REQ_CORDIS_CSV - names)
            if missing:
                raise ValueError(f"{dest_name}: fichier(s) manquant(s) dans le ZIP: {missing}")
    elif lower.endswith("_fts_dataset_en.csv"):
        with open(tmp_path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
            first_line = f.readline()
        if not first_line.strip():
            raise ValueError(f"{dest_name}: CSV FTS vide")
        cols = {_norm_col(c) for c in next(csv.reader([first_line]))}
        missing = sorted(REQ_FTS_COLS - cols)
        if missing:
            raise ValueError(f"{dest_name}: en-tête CSV FTS invalide (colonnes manquantes: {missing})")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def download(url, dest, force=False, timeout=180):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not force:
        print(f"SKIP {dest.name} (déjà présent, --force pour retélécharger)")
        return {"url": url, "bytes": dest.stat().st_size, "sha256": sha256_file(dest), "date": date.today().isoformat()}
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    tmp = dest.with_suffix(dest.suffix + ".part")
    h = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            with open(tmp, "wb") as f:
                while True:
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    size += len(chunk)
        validate_downloaded_file(tmp, dest.name)
        tmp.replace(dest)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    print(f"GET {url} -> {dest.name} ({size} octets)")
    return {"url": url, "bytes": size, "sha256": h.hexdigest(), "date": date.today().isoformat()}


def build_targets(years):
    targets = [
        ("cordis-HORIZONprojects-csv.zip", CORDIS_ZIP_URL),
        ("fts_help.html", FTS_HELP_URL),
    ]
    for y in years:
        y = str(y).strip()
        if not y.isdigit() or len(y) != 4:
            raise ValueError(f"année invalide: {y!r}")
        targets.append((f"{y}_FTS_dataset_en.csv", FTS_CSV_URL.format(year=y)))
    return targets


def main(argv=None):
    parser = argparse.ArgumentParser(description="Télécharge les archives officielles CORDIS/FTS dans raw/.")
    parser.add_argument("--years", nargs="*", default=[], help="Années FTS à télécharger (ex: 2021 2022 2023 2024 2025).")
    parser.add_argument("--raw-dir", default=str(ROOT / "raw"), help="Dossier de destination (défaut: raw/).")
    parser.add_argument("--force", action="store_true", help="Retélécharger même si le fichier existe.")
    args = parser.parse_args(argv)

    raw_dir = Path(args.raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = raw_dir / "manifest.json"
    manifest = {"generated": date.today().isoformat(), "note": "Téléchargements officiels CORDIS/FTS ; GET HTTPS uniquement.", "files": {}}
    if manifest_path.exists():
        try:
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(old, dict) and isinstance(old.get("files"), dict):
                manifest["files"] = old["files"]
        except Exception:
            pass
    try:
        for name, url in build_targets(args.years):
            info = download(url, raw_dir / name, force=args.force)
            manifest["files"][name] = info
        manifest["generated"] = date.today().isoformat()
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as exc:
        print(f"FAIL: {exc}")
        return 1
    print(f"OK: {len(manifest['files'])} fichier(s) dans {raw_dir} + {manifest_path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
