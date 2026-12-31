#!/usr/bin/env python3
"""Exécute un ou plusieurs modèles configurés sur un dossier préparé (stdlib uniquement).
Usage: python3 run_llm.py <ID> [--config config.json] [--model slug] [--max-corrections 2]
Endpoints supportés : OpenAI-compatible (/chat/completions) et Anthropic (/v1/messages).
La clé API est lue uniquement dans os.environ[api_key_env]. Aucun POST vers l'API du site.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from config_utils import load_config, models_from_config  # noqa: E402

CASES_DIR = Path(os.environ.get("TE_CASES_DIR", str(ROOT / "cases")))
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
CHECKER = ROOT / "check_format_only.py"
DEFAULT_TIMEOUT = int(os.environ.get("TE_LLM_TIMEOUT", "180"))

SYSTEM_PROMPT = (
    "Tu produis un rapport d'audit citoyen en français selon PROD-PROTOCOL.md et consignes-ia.md. "
    "Réponds uniquement avec un objet JSON valide, sans texte autour, de la forme "
    '{"md": "<contenu Markdown complet>", "facts": {<objet facts JSON complet>}}. '
    "Aucun terme accusatoire, aucune donnée personnelle, aucune invention de source."
)


def load_case_context(case_id, case_dir):
    parts = []
    for name in ("PROD-PROTOCOL.md", "consignes-ia.md"):
        p = ROOT / name
        if p.exists():
            parts.append(f"=== {name} ===\n{p.read_text(encoding='utf-8')}")
    for name in ("facts-base.json", "mission.md", "sources.txt"):
        p = case_dir / name
        if p.exists():
            parts.append(f"=== cases/{case_id}/{name} ===\n{p.read_text(encoding='utf-8')}")
    raw_dir = case_dir / "raw"
    if raw_dir.is_dir():
        for p in sorted(raw_dir.glob("*.txt")):
            text = p.read_text(encoding="utf-8", errors="ignore")
            parts.append(f"=== cases/{case_id}/raw/{p.name} ===\n{text}")
    return "\n\n".join(parts)


def extract_envelope(text):
    if isinstance(text, dict):
        obj = text
    else:
        s = str(text or "").strip()
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
        s = re.sub(r"\s*```$", "", s)
        obj = None
        try:
            cand = json.loads(s)
            if isinstance(cand, dict):
                obj = cand
        except Exception:
            obj = None
        if obj is None:
            dec = json.JSONDecoder()
            for i, ch in enumerate(s):
                if ch != "{":
                    continue
                try:
                    cand, _ = dec.raw_decode(s[i:])
                except Exception:
                    continue
                if isinstance(cand, dict) and "md" in cand and "facts" in cand:
                    obj = cand
                    break
    if not isinstance(obj, dict) or "md" not in obj or "facts" not in obj:
        raise ValueError("réponse JSON {md, facts} introuvable")
    md = obj.get("md")
    facts = obj.get("facts")
    if isinstance(facts, str):
        facts = json.loads(facts)
    if not isinstance(md, str) or not isinstance(facts, dict):
        raise ValueError("enveloppe invalide: md doit être une chaîne et facts un objet")
    return md, facts


def _http_post_json(url, headers, payload, timeout=DEFAULT_TIMEOUT):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace")
    return json.loads(body)


def _content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                out.append(block["text"])
            elif isinstance(block, str):
                out.append(block)
        return "".join(out)
    return str(content or "")


def call_model(model, system, messages, timeout=DEFAULT_TIMEOUT):
    provider = str(model.get("provider") or "openai_compatible")
    base = str(model.get("base_url") or "").rstrip("/")
    model_id = str(model.get("model_id") or model.get("slug") or "")
    key_env = str(model.get("api_key_env") or "").strip()
    key = os.environ.get(key_env, "") if key_env else ""
    if provider == "anthropic":
        if base.endswith("/messages"):
            url = base
        elif base.endswith("/v1"):
            url = base + "/messages"
        else:
            url = base + "/v1/messages"
        headers = {"Content-Type": "application/json", "anthropic-version": "2023-06-01"}
        if key:
            headers["x-api-key"] = key
        payload = {
            "model": model_id,
            "max_tokens": int(model.get("max_tokens", 8192)),
            "system": system,
            "messages": messages,
        }
        resp = _http_post_json(url, headers, payload, timeout=timeout)
        text = _content_text(resp.get("content", ""))
        usage = resp.get("usage") or {}
        tin = int(usage.get("input_tokens") or 0)
        tout = int(usage.get("output_tokens") or 0)
        return {"text": text, "usage": {"input": tin, "output": tout, "total": tin + tout}}
    if base.endswith("/chat/completions"):
        url = base
    else:
        url = base + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    payload = {
        "model": model_id,
        "messages": [{"role": "system", "content": system}] + messages,
    }
    if model.get("temperature") is not None:
        payload["temperature"] = model["temperature"]
    resp = _http_post_json(url, headers, payload, timeout=timeout)
    choices = resp.get("choices") or []
    msg = choices[0].get("message", {}) if choices else {}
    text = _content_text(msg.get("content", ""))
    usage = resp.get("usage") or {}
    tin = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    tout = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return {"text": text, "usage": {"input": tin, "output": tout, "total": tin + tout}}


def run_check(md_path, facts_path):
    r = subprocess.run(
        [sys.executable, str(CHECKER), str(md_path), str(facts_path), "--allow-suffixed-name"],
        capture_output=True, text=True,
    )
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def update_summary(case_dir, case_id, entry):
    path = case_dir / "runs" / "run-summary.json"
    data = {"case_id": case_id, "runs": []}
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(old, dict) and isinstance(old.get("runs"), list):
                data = old
        except Exception:
            pass
    data["case_id"] = case_id
    runs = [r for r in data["runs"] if not (r.get("slug") == entry["slug"] and r.get("effort") == entry["effort"])]
    runs.append(entry)
    data["runs"] = runs
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def run_for_model(case_id, case_dir, model, max_corrections=2):
    slug = model["slug"]
    effort = model["effort"]
    label = model["label"]
    md_path = case_dir / "runs" / f"TE-{case_id}__{slug}__{effort}.md"
    facts_path = case_dir / "runs" / f"facts-{case_id}__{slug}__{effort}.json"
    md_path.parent.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    t0 = time.time()
    tokens_in = tokens_out = 0
    turns = check_calls = 0
    status = "failed"
    error = None
    system = SYSTEM_PROMPT
    context = load_case_context(case_id, case_dir)
    user = (
        f"Dossier {case_id}. Modèle attendu : {label} (slug {slug}, effort {effort}).\n"
        f"Écris le rapport et le facts JSON complets dans l'enveloppe JSON {{\"md\": ..., \"facts\": ...}}. "
        f"facts.id = {case_id}, facts.model = {label!r}, facts.reasoning_effort = {effort!r}.\n\n" + context
    )
    messages = [{"role": "user", "content": user}]
    try:
        for attempt in range(max(0, int(max_corrections)) + 1):
            turns += 1
            resp = call_model(model, system, messages)
            tokens_in += resp["usage"]["input"]
            tokens_out += resp["usage"]["output"]
            text = resp["text"]
            try:
                md, facts = extract_envelope(text)
            except Exception as exc:
                error = f"parse: {exc}"
                if attempt >= max_corrections:
                    status = "failed_parse"
                    break
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": f"Erreur de format ({exc}). Réponds uniquement avec l'objet JSON {{\"md\": ..., \"facts\": ...}} valide."})
                continue
            facts.setdefault("id", case_id)
            facts.setdefault("model", label)
            facts.setdefault("reasoning_effort", effort)
            md_path.write_text(md if md.endswith("\n") else md + "\n", encoding="utf-8")
            facts_path.write_text(json.dumps(facts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            check_calls += 1
            rc, out = run_check(md_path, facts_path)
            if rc == 0:
                status = "succeeded"
                error = None
                break
            error = out.strip()[:2000]
            if attempt >= max_corrections:
                status = "failed_check"
                break
            messages.append({"role": "assistant", "content": text})
            messages.append({"role": "user", "content": (
                "check_format_only.py a échoué :\n" + out[:3000] +
                "\nCorrige et renvoie uniquement l'objet JSON {\"md\": ..., \"facts\": ...} complet."
            )})
    except Exception as exc:
        status = "failed_api"
        error = str(exc)[:1000]
    entry = {
        "slug": slug, "label": label, "model_id": model.get("model_id"), "provider": model.get("provider"),
        "effort": effort, "started_at": started, "duration_s": round(time.time() - t0, 2),
        "tokens": {"input": tokens_in, "output": tokens_out, "total": tokens_in + tokens_out},
        "turns": turns, "check_calls": check_calls, "status": status, "error": error,
        "files": [md_path.name, facts_path.name] if md_path.exists() else [],
    }
    update_summary(case_dir, case_id, entry)
    print(f"{slug}: {status} — {entry['duration_s']}s, tokens={tokens_in}/{tokens_out}, tours={turns}, check={check_calls}")
    if error and status != "succeeded":
        print("  " + error.splitlines()[0])
    return 0 if status == "succeeded" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Lance un ou plusieurs modèles configurés sur un dossier préparé.")
    parser.add_argument("case_id")
    parser.add_argument("--config", default=None, help="Chemin config.json (défaut: config.json ou TE_CONFIG).")
    parser.add_argument("--model", default=None, help="Slug du modèle à lancer (défaut: tous les modèles configurés).")
    parser.add_argument("--max-corrections", type=int, default=2, help="Tours d'autocorrection max après échec (défaut: 2).")
    args = parser.parse_args(argv)
    if not ID_RE.match(args.case_id):
        print(f"FAIL: ID invalide: {args.case_id!r}")
        return 1
    cfg = load_config(args.config) if args.config else load_config(os.environ.get("TE_CONFIG"))
    models = models_from_config(cfg)
    if not models:
        print("FAIL: aucun modèle configuré (copier examples/configs/*.json vers config.json)")
        return 1
    if args.model:
        models = [m for m in models if m["slug"] == args.model]
        if not models:
            print(f"FAIL: modèle inconnu dans config.json: {args.model!r}")
            return 1
    case_base = Path(os.environ.get("TE_CASES_DIR", str(ROOT / "cases")))
    case_dir = case_base / args.case_id
    if not case_dir.is_dir():
        print(f"FAIL: dossier introuvable: {case_dir} (lancer prepare_case.py)")
        return 1
    if not (case_dir / "facts-base.json").exists():
        print(f"FAIL: facts-base.json absent dans {case_dir} (lancer prepare_case.py)")
        return 1
    rc = 0
    for model in models:
        rc = run_for_model(args.case_id, case_dir, model, max_corrections=args.max_corrections) or rc
    return rc


if __name__ == "__main__":
    sys.exit(main())
