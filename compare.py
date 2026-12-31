#!/usr/bin/env python3
"""Comparateur déterministe Transparence Europe (aucun modèle).
Usage: python3 compare.py <registry.json> <ds.json> <hy.json> <ds_report.md> <hy_report.md> [--skip-network] [--allow-any-model]
Sort une fiche d'exceptions d'un écran.
Codes: 0 = données + citations + URLs + JSON/MD OK (diffs éditoriaux possibles) ; 1 = exception réelle.
"""
import argparse
import html
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from config_utils import allowed_model_pairs, load_config  # noqa: E402

RAW = Path(os.environ.get("TE_RAW_DIR") or (ROOT / "raw"))
CHECK = ROOT / "check_te.py"
SOURCE_HEALTH_LOG = ROOT / "source_health_log.json"
DEFAULT_LINK_TIMEOUT = 90
DEFAULT_LINK_RETRIES = 2
MAX_HEALTH_LOG_ENTRIES = 500
WAF_BLOCK_RE = re.compile(r"\bHTTP (403|429)\b")

# Adapté de VektorError/open-eu-audit (MIT).
OFFICIAL_EU_DOMAINS = (
    "europa.eu",
    "cordis.europa.eu",
    "ec.europa.eu",
    "eca.europa.eu",
    "data.europa.eu",
)

BOILERPLATE = (
    "you can also download the complete set of data",
    "download fts data",
    "2025_fts_dataset_en.csv",
)

ALLOWED_MODELS = set()


def basenames(values):
    if not isinstance(values, list):
        return set()
    return {os.path.basename(str(v).replace("\\", "/")) for v in values}


def year_set(values):
    out = set()
    if not isinstance(values, list):
        return out
    for v in values:
        try:
            out.add(int(v))
        except (TypeError, ValueError):
            out.add(str(v))
    return out


def is_official_eu_url(url):
    try:
        p = urllib.parse.urlparse(str(url))
        host = (p.hostname or "").lower()
    except ValueError:
        return False
    if p.scheme != "https":
        return False
    return any(host == d or host.endswith("." + d) for d in OFFICIAL_EU_DOMAINS)


def is_waf_or_rate_limit_error(msg):
    return bool(WAF_BLOCK_RE.search(msg or ""))


def is_canonical_waf_waiver(url, msg, canonical_urls):
    return (
        url in canonical_urls
        and is_official_eu_url(url)
        and is_waf_or_rate_limit_error(msg)
    )


def record_source_incident(*, grant_id, url, error, attempts, timeout_seconds,
                           ai_model="", log_path=None):
    log_path = Path(log_path) if log_path is not None else SOURCE_HEALTH_LOG
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        host = ""
    payload = {
        "schema_version": "1.0",
        "description": (
            "Journal partagé des échecs ou timeouts de chargement de sources officielles/externes "
            "(après 2 tentatives de 90 s chacune) rencontrés par compare.py."
        ),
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
        "grant_id": str(grant_id),
        "url": url,
        "host": host,
        "error": error,
        "attempts": attempts,
        "timeout_seconds": timeout_seconds,
        "reported_by": "compare.py",
        "ai_model": ai_model,
    })
    if len(payload["incidents"]) > MAX_HEALTH_LOG_ENTRIES:
        payload["incidents"] = payload["incidents"][-MAX_HEALTH_LOG_ENTRIES:]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _validate_public_https_url(url):
    """Bloque tout schéma non-HTTPS et toute IP non globale (anti-SSRF)."""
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
        ip = ipaddress.ip_address(addr.split("%")[0])
        if not ip.is_global:
            raise ValueError(f"SSRF guard: IP non publique refusée ({host} -> {addr})")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_public_https_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_url_live(url, timeout=DEFAULT_LINK_TIMEOUT, retries=DEFAULT_LINK_RETRIES):
    """Vérifie HTTP 200-399 (HTTPS + anti-SSRF) ; HEAD puis GET (405/403/501), retry 90 s × 2 par défaut.
    Retourne (ok, status_or_error, attempts_made)."""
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
    """Retourne (kind, message, attempts) avec kind in OK/WARN/MISS/SKIP."""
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


def dec(v):
    try:
        return Decimal(str(v).replace(" ", "").replace("\u00a0", "").replace(",", ".").replace("%", ""))
    except Exception:
        return None


def norm(s):
    s = html.unescape(str(s))
    s = s.replace("\u00a0", " ").replace("’", "'").replace("‘", "'")
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip()


def is_boilerplate(q):
    ql = norm(q).lower()
    return any(p in ql for p in BOILERPLATE)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Comparateur déterministe Transparence Europe.")
    parser.add_argument("registry")
    parser.add_argument("ds_path")
    parser.add_argument("hy_path")
    parser.add_argument("ds_rep")
    parser.add_argument("hy_rep")
    parser.add_argument("--skip-network", action="store_true", help="Ne pas vérifier les URLs en ligne.")
    parser.add_argument("--allow-any-model", action="store_true", help="Autoriser tout modèle (benchmark).")
    parser.add_argument("--config", default=None, help="Chemin config.json (défaut: config.json ou TE_CONFIG).")
    parser.add_argument("--link-timeout", type=int, default=DEFAULT_LINK_TIMEOUT)
    args = parser.parse_args(argv)

    reg_path, ds_path, hy_path, ds_rep, hy_rep = (
        args.registry, args.ds_path, args.hy_path, args.ds_rep, args.hy_rep
    )
    reg = json.load(open(reg_path, encoding="utf-8"))
    ds = json.load(open(ds_path, encoding="utf-8"))
    hy = json.load(open(hy_path, encoding="utf-8"))
    ID = str(reg["id"])
    VERIFIED = str(reg["verified"])
    BASE = Path(reg_path).resolve().parent
    out = []
    counts = {"DATA": 0, "EDITO": 0, "SRC": 0, "MANQ": 0}

    def ok(msg): out.append("OK    " + msg)
    def note(msg): out.append("NOTE  " + msg)
    def edito(msg):
        counts["EDITO"] += 1; out.append("EDITO " + msg)
    def diff(msg):
        counts["DATA"] += 1; out.append("DIFF  " + msg)
    def src(msg):
        counts["SRC"] += 1; out.append("SRC   " + msg)
    def miss(msg):
        counts["MANQ"] += 1; out.append("MANQ  " + msg)

    def eq_field(name, a, b, expected=None, numeric=False, editorial=False):
        if numeric:
            da, db = dec(a), dec(b)
            de = dec(expected) if expected is not None else None
            good = da is not None and db is not None and da == db and (de is None or da == de)
            (ok if good else (edito if editorial else diff))(f"{name}: DS={a} HY={b}" + (f" attendu={expected}" if expected is not None else ""))
        else:
            good = a == b and (expected is None or a == expected)
            (ok if good else (edito if editorial else diff))(f"{name}: DS={a!r} HY={b!r}" + (f" attendu={expected!r}" if expected is not None else ""))

    # --- modèles (allow-list stricte du duo de production, sauf --allow-any-model) ---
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
        global ALLOWED_MODELS
        ALLOWED_MODELS = labels
        for tag, obj, eff in [("DS", ds, ds_eff), ("HY", hy, hy_eff)]:
            model = obj.get("model")
            eff_ok = eff in (None, "") or (model, str(eff)) in pairs
            if model in labels and eff_ok:
                ok(f"modèle {tag}={model}" + (f" #{eff}" if eff else ""))
            else:
                diff(f"modèle {tag} inattendu: {model} #{eff}")

    # --- CORDIS ---
    rc, dc, hc = reg["cordis"], ds["cordis"], hy["cordis"]
    for k in ["convention", "plafond_ue", "cout_total", "coordinateur", "pays_coordinateur", "debut", "fin", "statut"]:
        eq_field("cordis." + k, dc.get(k), hc.get(k), rc.get(k), numeric=k in ("plafond_ue", "cout_total"))
    for k in ["project_csv_line", "org_rows"]:
        eq_field("cordis." + k, dc.get(k), hc.get(k), rc.get(k), numeric=True)

    def line_range(v):
        if isinstance(v, list) and len(v) == 1:
            return [v[0], v[0]]
        return v
    if line_range(dc.get("org_csv_lines")) == line_range(hc.get("org_csv_lines")) == line_range(rc.get("org_csv_lines")):
        ok(f"cordis.org_csv_lines={rc['org_csv_lines']}")
    else:
        diff(f"cordis.org_csv_lines: DS={dc.get('org_csv_lines')} HY={hc.get('org_csv_lines')} attendu={rc.get('org_csv_lines')}")
    for dk, rk in [("sum_net_ec_contribution", "somme_net_ec_contribution"), ("gap", "ecart")]:
        eq_field("cordis." + dk, dc.get(dk), hc.get(dk), rc.get(rk), numeric=True)

    # --- FTS ---
    rf, df, hf = reg, ds["fts"], hy["fts"]
    req_years = year_set(rf["fts"].get("years_checked", []))
    req_files = basenames(rf["fts"].get("files", []))
    for tag, obj in [("DS", df), ("HY", hf)]:
        if req_years <= year_set(obj.get("years_checked", [])) and req_files <= basenames(obj.get("files", [])):
            ok(f"fts.annees/fichiers requis couverts par {tag}")
        else:
            diff(f"fts.{tag} incomplet: years={obj.get('years_checked')} files={obj.get('files')} requis={sorted(req_years)}")
    for k, rk in [("exact_project_id_hits", "exact_project_id_hits"), ("acronym_hits", "acronym_hits")]:
        exp = rf["fts"].get(rk)
        if exp is None and k == "acronym_hits":
            exp = rf["fts"].get("project_acronym_trophy_hits", 0)
        eq_field("fts." + k, df.get(k), hf.get(k), exp, numeric=True)
    for label in ["Engagement initial FTS", "Variation FTS", "Paiements FTS", "Part payée"]:
        exp = rf["expected"]["fts"].get(label) if "expected" in rf else rf["fts"]["lines"].get(label)
        eq_field("fts." + label, df.get("lines", {}).get(label), hf.get("lines", {}).get(label),
                 exp, numeric=(exp != "Indéterminé"))

    def ref_ids(obj):
        refs = obj.get("references")
        if refs is None:
            return None
        if refs and isinstance(refs[0], dict):
            return sorted(str(x.get("ref", "")) for x in refs)
        return sorted(str(x) for x in refs)

    def conflict_ids(obj):
        c = obj.get("conflicts")
        return None if c is None else sorted(str(x) for x in c)
    r_refs = ref_ids(rf["fts"])
    r_conf = conflict_ids(rf["fts"])
    for name, getter in [("references", ref_ids), ("conflicts", conflict_ids)]:
        vals = [(tag, getter(obj)) for tag, obj in [("DS", df), ("HY", hf)]]
        exp = r_refs if name == "references" else r_conf
        for tag, v in vals:
            if v is None:
                diff(f"fts.{name} absent du JSON {tag}")
            elif v == exp:
                ok(f"fts.{name} {tag}={v}")
            else:
                diff(f"fts.{name} {tag}={v} attendu={exp}")

    # --- verdicts (éditoriaux : dépendent du contexte du site, pas des données) ---
    vmap = {"Constat": "constat", "Résultat du calcul": "resultat", "Signalement associé": "signalement", "Pertinence": "pertinence"}
    for k in vmap:
        exp = reg.get("expected", {}).get(vmap[k])
        eq_field("verdict." + k, ds["verdict"].get(k), hy.get("verdict", {}).get(k), exp, editorial=True)

    # --- sources + HTTP ---
    exp_src = reg.get("expected", {}).get("sources") or {
        "[1]": reg.get("sources", {}).get("cordis_fiche"),
        "[2]": reg.get("sources", {}).get("fts_help"),
        "[3]": reg.get("sources", {}).get("caar2024") or reg.get("sources", {}).get("cordis_reporting"),
    }

    def urls_by_ref(obj):
        d = {}
        for s in obj.get("sources_consulted", []):
            ref, u = s.get("ref"), s.get("url", "")
            if not re.match(r"^https?://", str(u)):
                continue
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

    canonical_urls = set()
    for cand in [reg.get("sources", {}).get("cordis_fiche"), exp_src.get("[1]")]:
        if cand and is_official_eu_url(cand):
            canonical_urls.add(str(cand).strip())
    ai_model = str(hy.get("model", ""))
    for u in sorted(all_urls):
        kind, msg, attempts = evaluate_url(
            u, canonical_urls, grant_id=ID, ai_model=ai_model,
            skip_network=args.skip_network, timeout=args.link_timeout,
        )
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
            if seen_date != VERIFIED:
                src(f"{tag} source {s.get('ref')} date consultation={seen_date} attendu={VERIFIED}")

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

    # --- citations littérales (corpus local dynamique du dossier) ---
    def text_of(p):
        t = p.read_text(encoding="utf-8", errors="ignore")
        if p.suffix == ".html":
            t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", t, flags=re.S | re.I)
            t = html.unescape(re.sub(r"<[^>]+>", " ", t))
        return norm(t)
    corpus = {}
    case_raw = BASE / "raw"
    if case_raw.is_dir():
        for p in sorted(list(case_raw.glob("*.html")) + list(case_raw.glob("*.txt"))):
            corpus[p.name] = text_of(p)
    raw_dir = Path(os.environ.get("TE_RAW_DIR") or (ROOT / "raw"))
    if (raw_dir / "fts_help.html").exists():
        corpus["fts_help.html"] = text_of(raw_dir / "fts_help.html")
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

    # --- rapports : v6 via check_te.py + cohérence JSON -> MD ---
    cordis_labels = [("Convention", "convention", False), ("Plafond UE", "plafond_ue", True),
                     ("Coût total", "cout_total", True), ("Coordinateur", "coordinateur", False),
                     ("Pays du coordinateur", "pays_coordinateur", False), ("Début", "debut", False),
                     ("Fin", "fin", False), ("Statut", "statut", False)]
    for tag, path, obj in [("DS", ds_rep, ds), ("HY", hy_rep, hy)]:
        try:
            t = open(path, encoding="utf-8").read()
        except Exception as e:
            miss(f"{tag} rapport illisible: {e}"); continue
        exp = {
            "modele": obj.get("model"),
            "constat": obj.get("verdict", {}).get("Constat"),
            "resultat": obj.get("verdict", {}).get("Résultat du calcul"),
            "signalement": obj.get("verdict", {}).get("Signalement associé"),
            "pertinence": obj.get("verdict", {}).get("Pertinence"),
            "fts": obj.get("fts", {}).get("lines", {}),
            "sources": {ref: urls[0] for ref, urls in urls_by_ref(obj).items() if ref in ("[1]", "[2]", "[3]")},
        }
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump({"id": ID, "cordis": obj.get("cordis", {}), "expected": exp}, tmp, ensure_ascii=False)
        tmp.close()
        try:
            check_cmd = [sys.executable, str(CHECK), path, tmp.name]
            if Path(path).name.startswith(f"TE-{ID}__"):
                check_cmd.append("--allow-suffixed-name")
            res = subprocess.run(check_cmd, capture_output=True, text=True)
            lines = res.stdout.strip().splitlines()
            if res.returncode == 0:
                ok(f"{tag} check_te OK ({len(t)} car.)")
                for l in lines:
                    if l.strip().startswith("WARN"):
                        note(f"{tag} {l.strip()}")
            else:
                errs = [l.strip(" -") for l in lines if l.startswith(" -")]
                miss(f"{tag} check_te FAIL: " + "; ".join(errs or [res.stderr.strip()[:160]]))
        finally:
            os.unlink(tmp.name)
        # JSON -> MD
        nmd = norm(t)
        m = re.search(r"^- Modèle — (.+)$", t, re.M)
        if not m or m.group(1).strip() != obj.get("model"):
            miss(f"{tag} modèle JSON absent/différent du MD")
        for k, v in obj.get("verdict", {}).items():
            m = re.search(rf"^- {re.escape(k)} — (.+)$", t, re.M)
            if not m or m.group(1).strip() != v:
                miss(f"{tag} verdict {k} JSON={v!r} absent/différent du MD")
        for label, key, is_num in cordis_labels:
            m = re.search(rf"^{re.escape(label)}:\s*(.+)$", t, re.M)
            jv = obj.get("cordis", {}).get(key)
            good = bool(m) and ((dec(m.group(1)) == dec(jv)) if is_num else (m.group(1).strip() == jv))
            if not good:
                miss(f"{tag} ligne MD {label}: {m.group(1).strip() if m else None!r} != JSON {jv!r}")
        for label, jv in obj.get("fts", {}).get("lines", {}).items():
            m = re.search(rf"^{re.escape(label)}:\s*(.+)$", t, re.M)
            good = bool(m) and m.group(1).strip() == jv
            if not good:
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

    print(f"=== Comparateur Transparence Europe {ID} ===")
    print("\n".join(out))
    print(f"BILAN: DATA_DIFF={counts['DATA']} MANQUANT={counts['MANQ']} SOURCE_DIFF={counts['SRC']} EDITO_DIFF={counts['EDITO']}")
    if counts["DATA"] == 0 and counts["MANQ"] == 0 and counts["SRC"] == 0:
        print("RESULTAT: DONNEES VALIDEES (mécanique)" + (" — verdicts à arbitrer" if counts["EDITO"] else ""))
        return 0
    print("RESULTAT: NON VALIDE — exception(s) réelle(s) à corriger")
    return 1


if __name__ == "__main__":
    sys.exit(main())
