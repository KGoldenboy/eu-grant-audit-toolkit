"""Utilitaires partagés stdlib uniquement (config, parsing Decimal, HTML, citations, URL)."""
import html
import json
import os
import re
import urllib.parse
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config.json"
DEFAULT_SITE_BASE = "https://transparence-europe.encouragingskylark16.chatgpt.site"
BRANDS = {"openai", "xai", "anthropic", "google", "deepseek", "mistral", "qwen", "other"}
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
RUN_RE = re.compile(r"^(?!\.\.)[A-Za-z0-9._-]{1,80}$")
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
REQ_PROJ = {
    "id", "acronym", "status", "startDate", "endDate",
    "terminationDate", "totalCost", "ecMaxContribution", "ecSignatureDate",
}
REQ_ORG = {
    "projectID", "organisationID", "name", "role", "endOfParticipation",
    "ecContribution", "netEcContribution", "totalCost", "country",
}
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


def raw_root():
    return Path(os.environ.get("TE_RAW_DIR") or (ROOT / "raw"))


def cases_root():
    return Path(os.environ.get("TE_CASES_DIR") or (ROOT / "cases"))


def norm_col(s):
    return re.sub(r"\s+", " ", str(s)).strip().lower()


def parse_cordis_money(x):
    if x is None:
        return None
    s = str(x).replace("\u00a0", " ").strip()
    if not s or s.upper() in ("N/A", "N/A - NOT APPLICABLE", "NA"):
        return None
    try:
        return Decimal(s.replace(" ", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def parse_fts_amount(x):
    if x is None:
        return None
    s = str(x).replace("\u00a0", " ").strip()
    if not s or s.upper() in ("N/A", "N/A - NOT APPLICABLE", "NA"):
        return None
    try:
        return Decimal(s.replace(",", "").replace(" ", ""))
    except (InvalidOperation, ValueError):
        return None


def parse_decimal(value):
    if value is None:
        return None
    s = str(value).replace("\u00a0", "").replace(" ", "").replace(",", ".").replace("%", "").strip()
    if not s or s.lower() in ("indéterminé", "indetermine", "non calculable", "non disponible", "none"):
        return None
    try:
        return Decimal(s)
    except (InvalidOperation, ValueError):
        return None


def dec_str(d):
    return str(d) if d is not None else "Non disponible"


def norm(s):
    s = html.unescape(str(s))
    s = s.replace("\u00a0", " ").replace("’", "'").replace("‘", "'")
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip()


def clean_html_text(raw_bytes):
    t = raw_bytes.decode("utf-8", errors="ignore") if isinstance(raw_bytes, (bytes, bytearray)) else str(raw_bytes)
    t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", t, flags=re.S | re.I)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"</(?:p|div|li|tr|h[1-6]|section|article|td|th)[^>]*>", "\n", t, flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in t.splitlines()]
    return "\n".join(ln for ln in lines if ln) + "\n"


def text_of(path):
    p = Path(path)
    t = p.read_text(encoding="utf-8", errors="ignore")
    if p.suffix.lower() == ".html":
        t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", t, flags=re.S | re.I)
        t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    return norm(t)


def is_boilerplate(q):
    ql = norm(q).lower()
    return any(p in ql for p in BOILERPLATE)


def is_official_eu_url(url):
    try:
        p = urllib.parse.urlparse(str(url))
        host = (p.hostname or "").lower()
    except ValueError:
        return False
    if p.scheme != "https":
        return False
    return any(host == d or host.endswith("." + d) for d in OFFICIAL_EU_DOMAINS)


def is_overlap_case(case_dir):
    if not case_dir:
        return False
    flag_path = Path(case_dir) / "audit_flag.json"
    if not flag_path.exists():
        return False
    try:
        flag = json.loads(flag_path.read_text(encoding="utf-8"))
        return flag.get("kind") == "overlap" and bool(flag.get("other"))
    except Exception:
        return False


def source_ref_for_name(name, case_id, is_overlap=False):
    lower = name.lower()
    if "fts_help" in lower:
        return "[2]"
    if "_reporting" in lower:
        return None if is_overlap else "[3]"
    if case_id and f"cordis_{str(case_id).lower()}" in lower:
        return "[1]"
    if "_fr" in lower:
        return "[1]" if (case_id and str(case_id).lower() in lower) else "[3]"
    return None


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


def load_config(path=None):
    if path is None:
        path = os.environ.get("TE_CONFIG") or DEFAULT_CONFIG
    p = Path(path)
    if not p.exists():
        return None
    cfg = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise ValueError("config.json doit contenir un objet JSON")
    return cfg


def site_base():
    env = os.environ.get("TE_SITE_BASE")
    if env:
        return env.rstrip("/")
    cfg = load_config(os.environ.get("TE_CONFIG"))
    if cfg and cfg.get("site_base"):
        return str(cfg["site_base"]).rstrip("/")
    return DEFAULT_SITE_BASE


def models_from_config(cfg):
    if not cfg or not isinstance(cfg.get("models"), list):
        return []
    models = []
    for i, m in enumerate(cfg["models"]):
        if not isinstance(m, dict):
            continue
        slug = str(m.get("slug") or "").strip()
        if not slug:
            continue
        out = dict(m)
        out["slug"] = slug
        out["label"] = str(m.get("label") or slug)
        out["provider"] = str(m.get("provider") or "openai_compatible")
        out["effort"] = str(m.get("effort") or "high")
        out["priority"] = int(m.get("priority", i))
        out["brand"] = str(m.get("brand") or "other").lower()
        if out["brand"] not in BRANDS:
            out["brand"] = "other"
        models.append(out)
    return sorted(models, key=lambda x: (x["priority"], x["slug"]))


def candidates_from_config(cfg):
    return [
        {
            "slug": m["slug"], "effort": m["effort"], "label": m["label"],
            "priority": m["priority"], "brand": m["brand"],
        }
        for m in models_from_config(cfg)
    ]


def discover_candidates(case_id, runs_dir):
    runs_dir = Path(runs_dir)
    found = {}
    if runs_dir.is_dir():
        for p in sorted(runs_dir.iterdir()):
            if not p.is_file():
                continue
            m = re.fullmatch(rf"TE-{re.escape(case_id)}__([A-Za-z0-9._-]+?)(?:__([A-Za-z0-9._-]+))?\.md", p.name)
            if not m:
                m2 = re.fullmatch(rf"facts-{re.escape(case_id)}__([A-Za-z0-9._-]+?)(?:__([A-Za-z0-9._-]+))?\.json", p.name)
                if not m2:
                    continue
                m = m2
            slug = m.group(1)
            effort = m.group(2) or "high"
            found.setdefault(
                (slug, effort),
                {"slug": slug, "effort": effort, "label": slug, "priority": len(found), "brand": "other"},
            )
    return sorted(found.values(), key=lambda x: (x["priority"], x["slug"]))


def allowed_model_pairs(cfg):
    return {(m["label"], m["effort"]) for m in models_from_config(cfg)}


def brand_for_model(model_label, cfg=None, model_id=""):
    text = f"{model_label or ''} {model_id or ''}".lower()
    if cfg:
        for m in models_from_config(cfg):
            label = m["label"].lower()
            mid = str(m.get("model_id") or "").lower()
            if (model_label and model_label.lower() == label) or (mid and mid == str(model_id).lower() and model_id):
                return m["brand"]
            if label and label in text:
                return m["brand"]
    for needle, brand in (
        ("deepseek", "deepseek"), ("claude", "anthropic"), ("anthropic", "anthropic"),
        ("gemini", "google"), ("google", "google"), ("grok", "xai"), ("xai", "xai"),
        ("qwen", "qwen"), ("mistral", "mistral"), ("mixtral", "mistral"),
        ("gpt", "openai"), ("chatgpt", "openai"), ("openai", "openai"),
    ):
        if needle in text:
            return brand
    return "other"
