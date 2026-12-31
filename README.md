# EU Grant Audit Toolkit — CORDIS + FTS (BYO LLM)

Boîte à outils locale, **Python 3 stdlib uniquement** (zéro `pip`), pour produire des fiches d'audit citoyen en français sur des subventions européennes à partir de sources publiques officielles : CORDIS et Financial Transparency System (FTS) multi-années.

> **Cadre non accusatoire.** Un écart entre un plafond UE et la somme des contributions nettes, ou une résiliation anticipée, n'est **pas** une preuve de faute, de fraude ou de perte. Les rapports emploient des formulations neutres ; aucun terme accusatoire n'est accepté par les contrôleurs (`check_te.py`, `check_format_only.py`). **La revue humaine et la soumission manuelle sont obligatoires.** Aucun `POST` vers l'API de Transparence Europe, aucun upload, aucun dépôt automatique n'est intégré. Les seuls appels réseau sortants sont des `GET` vers `europa.eu` et, si vous lancez `run_llm.py`, des requêtes vers l'endpoint LLM que **vous** configurez.

## Démarrage en 5 commandes

```bash
git clone <URL_DE_VOTRE_DEPOT> eu-grant-audit-toolkit
cd eu-grant-audit-toolkit
cp examples/configs/chatgpt-grok.json config.json
export OPENAI_API_KEY="..." XAI_API_KEY="..."
python3 download_raw.py --years 2021 2022 2023 2024 2025
python3 prepare_case.py 101134993
python3 run_llm.py 101134993
python3 finalize_case.py 101134993
```

`config.json` est ignoré par git (`.gitignore`). Ne mettez **jamais** de clé API dans un fichier suivi : `run_llm.py` lit uniquement `os.environ[api_key_env]`.

## Changer d'endpoint (ChatGPT, Grok, Claude, Gemini, DeepSeek, OpenRouter, Ollama…)

Copiez un preset de `examples/configs/` vers `config.json` et ajustez `models` :

| Preset | Endpoints |
|---|---|
| `chatgpt-grok.json` | OpenAI `https://api.openai.com/v1` + xAI `https://api.x.ai/v1` |
| `chatgpt-claude.json` | OpenAI + Anthropic `https://api.anthropic.com/v1/messages` |
| `openrouter.json` | OpenRouter `https://openrouter.ai/api/v1` |
| `ollama-local.json` | Ollama `http://localhost:11434/v1` (sans clé API) |
| `opencode-go.json` | OpenCode Go `https://opencode.ai/inference/go/openai/v1` (URL vérifiée, exemple Hy4.1 priority 0 + DeepSeek V4.1 Flash 1214 priority 1) |

Chaque modèle déclare `slug`, `label`, `provider` (`openai_compatible` ou `anthropic`), `base_url`, `api_key_env`, `model_id`, `effort`, `priority`, `brand` (`openai`/`xai`/`anthropic`/`google`/`deepseek`/`mistral`/`qwen`/`other`). Champs optionnels : `send_temperature` (défaut `true`, mettre `false` pour les modèles de raisonnement Kimi/`o*`/`gpt-5*`), `send_reasoning_effort` (défaut `false`, envoie `reasoning_effort: <effort>`), `headers` (en-têtes personnalisés), `pricing` (`input`/`output`/`cached_input`/`cache_write` USD par million de tokens pour estimer `cost`), `usage_url`. **Vérifiez les `model_id` actifs chez chaque fournisseur avant de lancer** (les noms évoluent) ; pour un endpoint dont l'URL n'est pas fournie, remplacez le placeholder par votre `base_url`. Tout endpoint compatible OpenAI (LM Studio, vLLM, Mistral, DeepSeek, Gemini via passerelle OpenAI-compatible, etc.) fonctionne avec `provider: "openai_compatible"`.

`run_llm.py <ID> [--config config.json] [--model slug]` :
- charge `PROD-PROTOCOL.md`, `consignes-ia.md`, `facts-base.json`, `mission.md`, `sources.txt`, `raw/*.txt` ;
- demande au modèle une enveloppe JSON `{"md": "...", "facts": {...}}` ;
- écrit `cases/<ID>/runs/TE-<ID>__<slug>__<effort>.md` et `facts-<ID>__<slug>__<effort>.json` ;
- exécute `check_format_only.py --allow-suffixed-name` et renvoie les erreurs au modèle (2 tours d'autocorrection max) ;
- journalise durée, tokens, coût estimé, tentatives (`attempts_detail`), statut dans `cases/<ID>/runs/run-summary.json` ;
- lance les modèles configurés en parallèle (`ThreadPoolExecutor(max_workers=2)`) quand aucun `--model` n'est filtré, avec en-têtes `User-Agent: eu-grant-audit/1.0` et `x-opencode-session: audit-<ID>-<slug>`.

## Mode 100 % manuel (sans clé API)

1. `python3 download_raw.py --years 2021 2022 2023 2024 2025`
2. `python3 prepare_case.py <ID>`
3. Copiez dans ChatGPT / Grok / Claude web : `PROD-PROTOCOL.md`, `consignes-ia.md`, `cases/<ID>/facts-base.json`, `mission.md`, `sources.txt` et les `.txt` de `cases/<ID>/raw/`. Demandez la réponse en JSON `{"md": ..., "facts": ...}`.
4. Enregistrez `cases/<ID>/runs/TE-<ID>__<slug>__<effort>.md` et `facts-<ID>__<slug>__<effort>.json`.
5. `python3 finalize_case.py <ID>` (ou `python3 check_format_only.py ... --allow-suffixed-name` avant).

Sans `config.json`, `select_best.py` découvre automatiquement les runs `TE-<ID>__*.md` présents dans `cases/<ID>/runs/`.

## Scripts

- `download_raw.py` : `GET` officiels `europa.eu` (ZIP CORDIS, aide FTS, CSV FTS annuels) dans `raw/` + `raw/manifest.json` (dates, tailles, SHA-256).
- `build_index.py` : construit `raw/index.db` (SQLite local CORDIS + FTS) pour accélérer `extract_facts.py` (~0,26 s au lieu de ~35 s) ; repli transparent sur CSV/ZIP si l'index est absent ou obsolète (`manifest.json` modifié).
- `extract_facts.py` : extraction déterministe CORDIS/FTS (`Decimal`), via `raw/index.db` si à jour sinon CSV pré-filtré.
- `build_queue.py` : génère `QUEUE-TO-SUBMIT.md` (`--all` découvre tous les `cases/*/FINAL/TE-*.md`, citations du modèle retenu lues dans `SELECTION.md`, durée murale `max` depuis `run-summary.json`, tri `EDITO_DIFF = non` puis `oui`).
- `prepare_case.py` : préparation aveugle (`GET /api?case=<ID>` lecture seule, retry 500, `--skip-api-check`, `--refresh-base`, `facts-base.json` compact `< 4 Ko`, sans `registry.json`).
- `check_te.py` / `check_format_only.py` : contrôle v6 de structure, calculs, légalité, contrat JSON (`≤ 12 288` octets) et citations littérales.
- `compare.py` : comparateur déterministe de deux runs (`--allow-any-model` conservé).
- `select_best.py` : sélection déterministe config-driven (ou repli sur les runs) → `FINAL/TE-<ID>.md` + `SELECTION.md` (ou `NEEDS-REVIEW.md`). L'audit `opencode.db` est optionnel et ignoré si aucun `sessionID`/base locale n'est fourni.
- `finalize_case.py` : `extract_facts.py` → `registry.json` + `expected-audit.json` → `select_best.py`.
- `export_scorecard.py` : export JSON validé contre `schema/scorecard.schema.json`, `brand` et `contributor.github_handle` lus depuis `config.json`, n'importe quel `slug` présent dans `runs/`.
- `PROD-PROTOCOL.md` : protocole autonome (gabarit JSON complet, mode allégé, règles de sortie).
- `LEGAL_AND_METHODOLOGY.md`, `REPLY-TEMPLATE.md`, `LICENSE` (MIT + attribution `VektorError/open-eu-audit`).

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Les tests sont 100 % hors ligne (fixtures synthétiques `tests/fixtures/`, ZIP CORDIS + CSV FTS miniatures, mocks HTTP pour `run_llm.py` et `download_raw.py`).

---

## English summary

Local, stdlib-only toolkit to audit EU grants from official CORDIS and multi-year FTS public data. Bring your own LLM: configure one or two models in `config.json` (OpenAI-compatible endpoints such as ChatGPT, Grok, DeepSeek, OpenRouter, Mistral, Ollama/LM Studio, or Anthropic `/v1/messages`). API keys are read only from environment variables. The deterministic pipeline extracts facts, prepares blind cases, validates report format and citations, and selects a final report; human review and manual submission remain mandatory. No automatic submission, no POST to the Transparence Europe site API, and no accusatory wording. Adapted in part from `VektorError/open-eu-audit` (MIT); see `LICENSE`.
