# EU Grant Audit Toolkit — CORDIS + FTS (BYO LLM)

Boîte à outils locale, **Python 3 stdlib uniquement** (zéro `pip`), pour produire des fiches d'audit citoyen en français sur des subventions européennes (Horizon Europe & H2020) à partir de sources publiques officielles : CORDIS et Financial Transparency System (FTS) multi-années.

> **Cadre non accusatoire.** Un écart entre un plafond UE et la somme des contributions nettes, ou une résiliation anticipée, n'est **pas** une preuve de faute, de fraude ou de perte. Les rapports emploient des formulations neutres ; les contrôleurs (`check_te.py`, `check_format_only.py`) filtrent les termes accusatoires hors titre officiel, coordinateur et citations verbatim. **La revue humaine et la soumission manuelle sont obligatoires.** Aucun `POST` vers l'API de Transparence Europe, aucun upload, aucun dépôt automatique n'est intégré.

## Démarrage rapide (CLI unifié `te.py`)

```bash
git clone <URL_DE_VOTRE_DEPOT> eu-grant-audit-toolkit
cd eu-grant-audit-toolkit
cp examples/configs/opencode-go.json config.json
export OPENCODE_GO_API_KEY="..."
python3 te.py sync --years 2021 2022 2023 2024 2025 --programme all
python3 te.py index --programme all
python3 te.py scan --out audit.json --limit 50
python3 te.py audit 101134993
```

Ou en lot résilient (reprise automatique + plafond budgétaire) :

```bash
python3 te.py batch --from-scan audit.json --limit 10 --workers 2 --max-cost-usd 2.00
python3 te.py queue --all
```

Toutes les anciennes commandes racine (`download_raw.py`, `build_index.py`, `extract_facts.py`, `prepare_case.py`, `run_llm.py`, `finalize_case.py`, `select_best.py`, `check_te.py`, `check_format_only.py`, `compare.py`, `build_queue.py`, `export_scorecard.py`) restent disponibles comme **wrappers rétrocompatibles** vers le package interne `te_audit/`.

## Sous-commandes `te.py`

| Commande | Rôle |
|---|---|
| `sync [--years ...] [--programme horizon\|h2020\|all]` | Télécharge les archives officielles CORDIS (ZIP validé) et FTS (en-têtes CSV validés) + `raw/manifest.json` (SHA-256). |
| `index [--programme horizon\|h2020\|all]` | Construit `raw/index.db` (SQLite + `FTS5` si disponible, sinon table de tokens indexée). |
| `scan [--out audit.json] [--limit N] [--programme ...]` | Radar déterministe SQL sur `index.db` : `allocation_gap` (avec pré-étiquetage `uk_ch_associated_partner`), `terminated` (`Annulation` / `Arrêt en cours de projet` + `fts_consumed`), `fts_anomaly` (conflits / dépassements), `overlap` (≥ 2 PIC communs + dates + similarité). |
| `prepare <ID> [--programme ...] [--skip-api-check] [--with-xml]` | Prépare un dossier (`raw/`, `sources.txt`, `facts-base.json` enrichi des conflits FTS et de la date officielle de mise à jour extraite en ISO depuis le HTML `/fr` ; `--with-xml` optionnel pour tenter `?format=xml`). |
| `run <ID> [--mode assisted\|raw] [--model slug]` | Exécute les modèles configurés en parallèle avec prompt caching, retry exponentiel `429/5xx`, température `0` par défaut et autocorrection in-process. |
| `finalize <ID>` | Extrait `registry.json` + `expected-audit.json`, arbitre les runs (bloque sur désaccord critique `Signaler une anomalie` ou `Calcul reproduit` vs `Contesté`), produit `FINAL/TE-<ID>.md`, `SELECTION.md` et `selection.json`. |
| `audit <ID> [--mode assisted\|raw]` | Enchaîne `prepare -> run -> finalize` in-process. |
| `batch [--ids ... \| --ids-file ... \| --from-scan audit.json] [--max-cost-usd X]` | Exécution par lot avec reprise (saute les dossiers `FINAL/` existants) et arrêt au plafond budgétaire. |
| `check [--format-only] <TE-ID.md> <facts.json>` | Contrôle v6, contrat JSON, cohérence `facts-base.json`, citations scopées par source `[1]`/`[3]`, filtre légal et RGPD (e-mails/téléphones bloquants). |
| `compare <reg> <ds.json> <hy.json> <ds.md> <hy.md>` | Comparateur déterministe avec vérification HTTP HTTPS anti-SSRF (refuse downgrade `http://` et IP non publiques). |
| `queue [--all \| --ids ...]` | Génère `QUEUE-TO-SUBMIT.md` depuis `selection.json` (tri `EDITO_DIFF = non` puis `oui ou mono-modèle`). |
| `scorecard <ID> <run>` | Exporte `scorecard-<run>.json` validé contre `schema/scorecard.schema.json` (programme dynamique `HORIZON`/`H2020`, rejette `"your-github-handle"` sauf `--allow-placeholder`). |

## Modes `--mode assisted` vs `--mode raw`

- **`assisted` (défaut API)** : le LLM produit uniquement un petit JSON analytique (`verdict`, `confidence`, `sources_versions`, `qualitative_claims`, `conclusion`, `analyse_financement`, `objectifs_resultats`, `pertinence_limites`, `limitations`) ; `te_audit/render.py` assemble de manière 100 % déterministe le Markdown v6 (en-tête, 8 lignes CORDIS, 4 lignes FTS, traçabilité CSV/FTS exacte, `## Sources`) et le `facts.json` complet.
- **`raw`** : conservé pour le benchmark de discipline brute et le mode 100 % manuel Web (`{"md": ..., "facts": ...}`).

## Changer d'endpoint (BYO LLM)

Copiez un preset de `examples/configs/` vers `config.json` (`chatgpt-grok.json`, `chatgpt-claude.json`, `openrouter.json`, `ollama-local.json`, `opencode-go.json`). Les clés API sont lues **uniquement** dans `os.environ[api_key_env]`. Options par modèle : `send_temperature` (défaut `true`, envoie `temperature: 0` par défaut), `send_reasoning_effort`, `json_mode` (`response_format: json_object`), `headers`, `pricing`.

## Mode 100 % manuel (sans clé API)

1. `python3 te.py sync --years 2021 2022 2023 2024 2025`
2. `python3 te.py prepare <ID>`
3. Copiez dans ChatGPT / Grok / Claude web : `PROD-PROTOCOL.md`, `consignes-ia.md`, `cases/<ID>/facts-base.json`, `sources.txt` et les `.txt` de `cases/<ID>/raw/`. Demandez la réponse en JSON `{"md": ..., "facts": ...}` (`--mode raw`).
4. Enregistrez `cases/<ID>/runs/TE-<ID>__<slug>__<effort>.md` et `facts-<ID>__<slug>__<effort>.json`.
5. `python3 te.py finalize <ID>`.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Tests 100 % hors ligne (fixtures synthétiques, archives HORIZON/H2020 miniatures, mocks HTTP LLM/download/XML, tests SSRF/RGPD/arbitrage/radar/batch).

---

## English summary

Local, Python 3 stdlib-only toolkit to audit EU grants (Horizon Europe & H2020) from official CORDIS and multi-year FTS public data. Use `python3 te.py` (`sync`, `index`, `scan`, `prepare`, `run`, `finalize`, `audit`, `batch`, `check`, `compare`, `queue`, `scorecard`); all legacy root scripts remain compatible wrappers. API runs default to `--mode assisted` (deterministic Python skeleton + compact analytical LLM JSON) while `--mode raw` remains available for benchmarking and manual web paste. Bring your own LLM via `config.json` (API keys from env vars only). No automatic submission, no `POST` to Transparence Europe, and no accusatory wording. Adapted in part from `VektorError/open-eu-audit` (MIT); see `LICENSE`.
