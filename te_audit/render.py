"""Rendu hybride déterministe : squelette Python exact + JSON analytique compact produit par le LLM."""
import json
import re
from datetime import date

from .common import FTS_LABELS

TARGET_MAX_CHARS = 3740
REQ_ANALYSIS_KEYS = (
    "verdict", "confidence", "sources_versions", "qualitative_claims",
    "conclusion", "analyse_financement", "objectifs_resultats", "pertinence_limites",
)
REQ_VERDICT_KEYS = ("Constat", "Résultat du calcul", "Signalement associé", "Pertinence")


def _clean_prose(text):
    """Normalise le texte libre généré sans ajouter de marqueurs markdown interdits."""
    s = str(text or "").strip()
    s = s.replace("**", "").replace("•", "-").replace("```", "")
    s = re.sub(r"\r\n?|\n+", " ", s)
    s = re.sub(r"[ \t]+", " ", s).strip()
    return s


def _sources_for_case(facts_base):
    cid = str(facts_base.get("id") or "")
    src = facts_base.get("sources") or {}
    flag = facts_base.get("audit_flag") or {}
    is_overlap = flag.get("kind") == "overlap" and bool(flag.get("other"))
    u1 = src.get("cordis_fiche") or f"https://cordis.europa.eu/project/id/{cid}/fr"
    u2 = src.get("fts_help") or "https://ec.europa.eu/budget/financial-transparency-system/help.html"
    if is_overlap:
        u3 = f"https://cordis.europa.eu/project/id/{flag['other']}/fr"
        n3 = f"Fiche primaire CORDIS /fr (projet appairé {flag['other']})"
    else:
        u3 = src.get("cordis_reporting") or f"https://cordis.europa.eu/project/id/{cid}/reporting"
        n3 = "Reporting CORDIS"
    return [
        {"ref": "[1]", "url": u1, "nature": "Fiche primaire CORDIS /fr"},
        {"ref": "[2]", "url": u2, "nature": "Aide FTS"},
        {"ref": "[3]", "url": u3, "nature": n3},
    ]


def _clean_version(raw, fallback):
    """Nettoie les préfixes redondants ('version', 'Dernière mise à jour:', 'consultée le') dans sources_versions."""
    s = _clean_prose(raw)
    if not s:
        return fallback
    s = re.sub(r"^(?:version\s*[:\-–—]?\s*)+", "", s, flags=re.I)
    s = re.sub(r"^(?:derni[èe]re\s+mise\s+[àa]\s+jour|last\s+update)\s*[:\-–—]?\s*", "", s, flags=re.I)
    s = re.sub(r";\s*version\b", ";", s, flags=re.I)
    s = re.sub(r"\bversion\s+version\b", "version", s, flags=re.I)
    s = s.strip(" :;,-–—")
    if not s or re.fullmatch(r"non\s+dat[ée]e", s, flags=re.I):
        return fallback
    if re.fullmatch(r"consult[ée]e?\s+le\s+\d{4}-\d{2}-\d{2}", s, flags=re.I):
        return fallback
    s = re.sub(r"^consult[ée]e?\s+le\s+\d{4}-\d{2}-\d{2}\s*[;,]\s*", "", s, flags=re.I).strip(" :;,-–—")
    return s or fallback


def _traceability_line(facts_base):
    c = facts_base.get("cordis") or {}
    f = facts_base.get("fts") or {}
    proj_line = c.get("project_csv_line")
    org_lines = c.get("org_csv_lines") or []
    if isinstance(org_lines, list) and len(org_lines) >= 2:
        if org_lines[0] == org_lines[1]:
            org_txt = f"organization.csv ligne {org_lines[0]}"
        else:
            org_txt = f"organization.csv lignes {org_lines[0]} à {org_lines[1]}"
    elif isinstance(org_lines, list) and len(org_lines) == 1:
        org_txt = f"organization.csv ligne {org_lines[0]}"
    else:
        org_txt = "organization.csv (lignes non disponibles)"
    hit_range = f.get("hits_lines_range") or []
    files = f.get("files") or []
    fts_file = files[0] if len(files) == 1 else (f"{files[0]} à {files[-1]}" if files else "FTS")
    if isinstance(hit_range, list) and len(hit_range) >= 2:
        fts_txt = (
            f"FTS ({fts_file}) ligne {hit_range[0]}"
            if hit_range[0] == hit_range[1]
            else f"FTS ({fts_file}) lignes {hit_range[0]} à {hit_range[1]}"
        )
    else:
        fts_txt = f"FTS ({fts_file}) aucune correspondance exacte"
    return f"Traçabilité : project.csv ligne {proj_line}, {org_txt}, {fts_txt}."


def _termination_label(cordis):
    if cordis.get("statut") != "TERMINATED":
        return None
    debut = str(cordis.get("debut") or "")[:10]
    resil = str(cordis.get("resiliation") or "")[:10]
    if debut and resil and resil <= debut:
        return "Annulation"
    return "Arrêt en cours de projet"


def _project_title(facts_base):
    c = facts_base.get("cordis") or {}
    title = _clean_prose(c.get("title") or c.get("acronym") or f"Projet {facts_base.get('id')}")
    return title


def _build_skeleton(facts_base, model_label, verdict, verified_date, sources_versions):
    cid = str(facts_base.get("id") or "")
    c = facts_base.get("cordis") or {}
    f = facts_base.get("fts") or {}
    flines = f.get("lines") or {}
    srcs = _sources_for_case(facts_base)
    smeta = facts_base.get("sources_meta") or {}
    default_ver = str(smeta.get("cordis_content_update_date") or verified_date[:4])
    ver_map = sources_versions if isinstance(sources_versions, dict) else {}
    v1 = _clean_version(ver_map.get("[1]"), default_ver)
    v2 = _clean_version(ver_map.get("[2]"), verified_date[:4])
    v3 = _clean_version(ver_map.get("[3]"), default_ver)

    term_label = _termination_label(c)
    sum_net = c.get("sum_net_ec_contribution", "Non calculable")
    gap = c.get("gap", "Non calculable")
    calc_line = f"Somme des contributions nettes : {sum_net} ; écart : {gap}."
    if term_label:
        calc_line = f"{term_label} (résiliation : {c.get('resiliation') or 'Non disponible'}). {calc_line}"
    consult_line = (
        f"Sources consultées le {verified_date} : [1] version {v1} ; [2] version {v2} ; [3] version {v3}. "
        + _traceability_line(facts_base)
    )

    header = [
        f"# {cid} — {_project_title(facts_base)}",
        "",
        f"- Date de vérification — {verified_date}",
        f"- Modèle — {model_label}",
        f"- Constat — {verdict.get('Constat', 'Analyse simple')}",
        f"- Résultat du calcul — {verdict.get('Résultat du calcul', 'Calcul reproduit')}",
        f"- Signalement associé — {verdict.get('Signalement associé', 'Aucun')}",
        f"- Pertinence — {verdict.get('Pertinence', 'Intérêt documenté')}",
    ]
    cordis_lines = [
        f"Convention: {c.get('convention', cid)}",
        f"Plafond UE: {c.get('plafond_ue', 'Non disponible')}",
        f"Coût total: {c.get('cout_total', 'Non disponible')}",
        f"Coordinateur: {c.get('coordinateur', 'Non disponible')}",
        f"Pays du coordinateur: {c.get('pays_coordinateur', 'Non disponible')}",
        f"Début: {c.get('debut', 'Non disponible')}",
        f"Fin: {c.get('fin', 'Non disponible')}",
        f"Statut: {c.get('statut', 'Non disponible')}",
    ]
    fts_lines = [f"{lbl}: {flines.get(lbl, 'Indéterminé')}" for lbl in FTS_LABELS]
    source_lines = [f"{s['ref']} {s['url']}" for s in srcs]
    return {
        "header": "\n".join(header),
        "cordis_block": "\n".join(cordis_lines),
        "calc_line": calc_line,
        "consult_line": consult_line,
        "fts_block": "\n".join(fts_lines),
        "sources_block": "\n".join(source_lines),
        "sources_meta": srcs,
        "versions": {"[1]": v1, "[2]": v2, "[3]": v3},
    }


def prose_budget(facts_base, model_label="Modele", verified_date=None):
    """Calcule l'enveloppe exacte de caractères disponible pour la prose analytique du LLM."""
    vdate = verified_date or str(facts_base.get("verified") or date.today().isoformat())[:10]
    default_verdict = {
        "Constat": "Contre-expertise concordante",
        "Résultat du calcul": "Calcul reproduit",
        "Signalement associé": "Contrôle automatique",
        "Pertinence": "Proportionnalité à examiner",
    }
    sk = _build_skeleton(facts_base, model_label, default_verdict, vdate, {})
    fixed = (
        f"{sk['header']}\n\n"
        f"## Conclusion\n\n\n"
        f"## Financement et calcul\n{sk['cordis_block']}\n\n"
        f"{sk['calc_line']} {sk['consult_line']}\n"
        f"{sk['fts_block']}\n\n"
        f"## Objectifs et résultats\n\n\n"
        f"## Pertinence et limites\n\n\n"
        f"## Sources\n{sk['sources_block']}\n"
    )
    return max(200, TARGET_MAX_CHARS - len(fixed))


def extract_analysis_json(text):
    """Parse le JSON analytique compact produit en mode assisted."""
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
                if isinstance(cand, dict) and "verdict" in cand and "conclusion" in cand:
                    obj = cand
                    break
    if not isinstance(obj, dict):
        raise ValueError("JSON analytique invalide ou introuvable")
    missing = [k for k in REQ_ANALYSIS_KEYS if k not in obj]
    if missing:
        raise ValueError(f"JSON analytique incomplet (clés manquantes: {missing})")
    verdict = obj.get("verdict")
    if not isinstance(verdict, dict):
        raise ValueError("verdict doit être un objet")
    vm = [k for k in REQ_VERDICT_KEYS if not str(verdict.get(k, "")).strip()]
    if vm:
        raise ValueError(f"verdict incomplet (clés manquantes: {vm})")
    if not isinstance(obj.get("qualitative_claims"), list) or not obj["qualitative_claims"]:
        raise ValueError("qualitative_claims doit être une liste non vide")
    return obj


def render_case_outputs(facts_base, analysis, model_label, effort, verified_date=None):
    """Assemble de manière 100 % déterministe TE-<ID>.md et facts-<ID>.json."""
    vdate = verified_date or str(facts_base.get("verified") or date.today().isoformat())[:10]
    verdict = {k: str(analysis["verdict"][k]).strip() for k in REQ_VERDICT_KEYS}
    sk = _build_skeleton(facts_base, model_label, verdict, vdate, analysis.get("sources_versions"))

    conc = _clean_prose(analysis.get("conclusion"))
    conf = _clean_prose(analysis.get("confidence") or "")
    if conf and "confiance" not in conc.lower():
        conc = conc.rstrip(".") + f" (confiance {conf})."
    fin_prose = _clean_prose(analysis.get("analyse_financement"))
    obj_prose = _clean_prose(analysis.get("objectifs_resultats"))
    lim_prose = _clean_prose(analysis.get("pertinence_limites"))

    md_text = (
        f"{sk['header']}\n\n"
        f"## Conclusion\n{conc}\n\n"
        f"## Financement et calcul\n{sk['cordis_block']}\n\n"
        f"{sk['calc_line']} {sk['consult_line']}" + (f" {fin_prose}" if fin_prose else "") + "\n"
        f"{sk['fts_block']}\n\n"
        f"## Objectifs et résultats\n{obj_prose}\n\n"
        f"## Pertinence et limites\n{lim_prose}\n\n"
        f"## Sources\n{sk['sources_block']}\n"
    )

    cordis_out = dict(facts_base.get("cordis") or {})
    fts_raw = facts_base.get("fts") or {}
    fts_out = {
        "years_checked": list(fts_raw.get("years_checked") or []),
        "missing_years": list(fts_raw.get("missing_years") or []),
        "files": list(fts_raw.get("files") or []),
        "exact_project_id_hits": fts_raw.get("exact_project_id_hits", 0),
        "acronym_hits": fts_raw.get("acronym_hits", 0),
        "references": list(fts_raw.get("references") or []),
        "conflicts": list(fts_raw.get("conflicts") or []),
        "lines": dict(fts_raw.get("lines") or {}),
        "engagements": dict(fts_raw.get("engagements") or {}),
    }
    sources_consulted = [
        {
            "ref": s["ref"],
            "url": s["url"],
            "date": vdate,
            "consulted": vdate,
            "version": sk["versions"][s["ref"]],
            "nature": s["nature"],
        }
        for s in sk["sources_meta"]
    ]
    limitations = analysis.get("limitations") or []
    if isinstance(limitations, str):
        limitations = [limitations.strip()] if limitations.strip() else []
    elif not isinstance(limitations, list):
        limitations = []

    full_facts = {
        "id": str(facts_base.get("id") or ""),
        "model": model_label,
        "reasoning_effort": effort,
        "sources_consulted": sources_consulted,
        "verdict": verdict,
        "cordis": cordis_out,
        "fts": fts_out,
        "qualitative_claims": analysis["qualitative_claims"],
        "limitations": [str(x).strip() for x in limitations if str(x).strip()],
    }
    return md_text, full_facts
