# Protocole de production — audit citoyen CORDIS/FTS (BYO LLM)

Pipeline local, déterministe, Python 3 stdlib uniquement. Aucun `POST` vers l'API de Transparence Europe, aucun upload, aucun dépôt automatique : la revue humaine et la soumission manuelle restent obligatoires.

## Modèles configurables

Les modèles sont déclarés dans `config.json` (copier un preset de `examples/configs/`). Chaque entrée définit `slug`, `label`, `provider` (`openai_compatible` ou `anthropic`), `base_url`, `api_key_env` (nom de variable d'environnement, jamais la clé en dur), `model_id`, `effort`, `priority` et `brand` (`openai`, `xai`, `anthropic`, `google`, `deepseek`, `mistral`, `qwen`, `other`).

`run_llm.py` interroge un ou deux modèles configurés via HTTP(S) et écrit leurs sorties. Le mode 100 % manuel sans clé API est documenté dans `README.md`.

## Cycle par dossier

1. `python3 download_raw.py --years 2021 2022 2023 2024 2025` : télécharge les archives officielles dans `raw/` et écrit `raw/manifest.json` (dates + SHA-256).
2. `python3 prepare_case.py <ID>` : vérifie en lecture seule `GET /api?case=<ID>` (retry ×2 sur HTTP 500 ; `--skip-api-check` et `--refresh-base` disponibles), crée `cases/<ID>/{raw,runs,FINAL}/`, télécharge `/fr`, `/reporting` (et `/fr` appairé si `overlap`), génère les `.txt` nettoyés, `mission.md`, `audit_flag.json`, `sources.txt`, puis un **`facts-base.json` compact (`< 4 Ko`)** contenant uniquement les faits déterministes. **Ne génère jamais `registry.json` ni `expected-audit.json`** (aveugle avant les runs).
3. Lancer les runs (1 ou 2 modèles configurés) : `python3 run_llm.py <ID>` ou en mode manuel (copier les pièces dans l'interface web du modèle). Les fichiers attendus dans `cases/<ID>/runs/` sont :
   - `TE-<ID>__<slug>__<effort>.md` + `facts-<ID>__<slug>__<effort>.json`
   - `run-summary.json` (temps, tokens, statut) et éventuellement `run-meta.json` (sessionID optionnel).
4. `python3 finalize_case.py <ID> [--runs-dir DIR] [--config config.json]` : lance `extract_facts.py` → `registry.json` + `expected-audit.json` → `select_best.py` → unique `cases/<ID>/FINAL/TE-<ID>.md`.

## Mode allégé d'un run aveugle (obligatoire)

- Lire `PROD-PROTOCOL.md`, `consignes-ia.md`, `cases/<ID>/facts-base.json`, `cases/<ID>/mission.md`, `cases/<ID>/sources.txt` et `cases/<ID>/raw/*.txt` (les `.txt` nettoyés ; ne pas lire les `.html`, `.csv`, `.zip` ni les autres dossiers `cases/`).
- **Interdiction de lire les `.py` du dépôt** (tout est décrit ici) et **interdiction de créer des `_probe*.py` dans `runs/`**.
- Écrire directement les deux livrables dans `cases/<ID>/runs/` ; aucun script d'exploration n'est nécessaire, les faits déterministes sont déjà dans `facts-base.json`.
- **3 appels maximum** à `python3 check_format_only.py cases/<ID>/runs/TE-<ID>__<slug>__<effort>.md cases/<ID>/runs/facts-<ID>__<slug>__<effort>.json --allow-suffixed-name`.

## Règles de sortie des runs (obligatoires)

- `qualitative_claims` = **obligatoirement** une liste non vide d'objets `{"ref": "[1]|[3]", "quote": "citation littérale exacte"}` (jamais de chaîne brute), avec au moins 1 citation `[1]` ou `[3]` reprise littéralement dans le MD et le corpus.
- Citations **BOILERPLATE interdites** (comparaison insensible à la casse/espaces) : `you can also download the complete set of data`, `download fts data`, `2025_fts_dataset_en.csv`.
- `fts.files` = noms de fichiers seuls, sans préfixe de dossier (`2023_FTS_dataset_en.csv`).
- `fts.acronym_hits` = recherche de l'acronyme dans `Project Acronym` **et** `Subject of grant or contract`.
- `cordis` doit utiliser les clés canoniques `sum_net_ec_contribution` et `gap` (les anciennes clés `somme_net_ec_contribution`/`ecart` ne sont qu'un fallback toléré avec avertissement).
- **`Résultat du calcul`** : utiliser `Calcul reproduit` dès que le calcul CORDIS (`plafond - somme nette`) est reproduit, **même si FTS est `Indéterminé`** ; ne mettre `Indéterminé` que si le calcul CORDIS lui-même est impossible.
- Traçabilité obligatoire : citer systématiquement `project.csv` (ligne), `organization.csv` (plage de lignes) et la plage de lignes FTS depuis `facts-base.json` (les numéros de lignes CSV/FTS omis font tomber la traçabilité à `1/3`).
- Cible `≤ 3 740` caractères (maximum absolu 3 800) ; taille du JSON `≤ 12 288` octets ; `## Conclusion` ≤ 2 phrases ; 6 champs d'en-tête ; 5 sections ; 3 lignes `Sources` ; filtre légal FR/EN ; dates et versions dans le corps ; `Indéterminé` jamais zéro par défaut ; `TERMINATED` = `Annulation` ou `Arrêt en cours de projet` ; point décimal sans `€` sur les 8+4 lignes contrôlées ; zéro terme accusatoire.
- Pour un `overlap`, comparer objectivement les deux projets (durée, bénéficiaires communs, périmètre/WP, phases parallèles légitimes vs redondance non expliquée) avec `[3]` = fiche `/fr` du projet appairé (bloc `paired_project` de `facts-base.json`).
- Pour un `terminated`, distinguer `Annulation` (résiliation au plus tard au démarrage) / `Arrêt en cours de projet` (postérieure) et laisser tout FTS absent/ambigu à `Indéterminé`.

## Gabarit JSON complet de `facts-<ID>__<slug>__<effort>.json`

Reprendre les faits de `facts-base.json` et compléter avec le modèle, les sources consultées, le verdict et les citations. Ne renommer aucune clé.

```json
{
  "id": "<ID>",
  "model": "<label exact du modèle>",
  "reasoning_effort": "high",
  "sources_consulted": [
    {"ref": "[1]", "url": "https://cordis.europa.eu/project/id/<ID>/fr", "date": "AAAA-MM-JJ", "consulted": "AAAA-MM-JJ", "version": "<date de mise à jour ou année>", "nature": "Fiche primaire CORDIS /fr"},
    {"ref": "[2]", "url": "https://ec.europa.eu/budget/financial-transparency-system/help.html", "date": "AAAA-MM-JJ", "consulted": "AAAA-MM-JJ", "version": "<date de mise à jour ou année>", "nature": "Aide FTS"},
    {"ref": "[3]", "url": "https://cordis.europa.eu/project/id/<ID>/reporting", "date": "AAAA-MM-JJ", "consulted": "AAAA-MM-JJ", "version": "<date de mise à jour ou année>", "nature": "Reporting CORDIS"}
  ],
  "verdict": {
    "Constat": "Analyse simple",
    "Résultat du calcul": "Calcul reproduit",
    "Signalement associé": "Aucun",
    "Pertinence": "Intérêt documenté"
  },
  "cordis": {
    "convention": "<ID>",
    "plafond_ue": "2500000",
    "cout_total": "2628458.75",
    "coordinateur": "<nom officiel>",
    "pays_coordinateur": "FR",
    "debut": "AAAA-MM-JJ",
    "fin": "AAAA-MM-JJ",
    "statut": "SIGNED",
    "signature_ce": "AAAA-MM-JJ",
    "resiliation": null,
    "project_csv_line": 0,
    "org_csv_lines": [0, 0],
    "org_rows": 0,
    "roles": {"coordinator": 1},
    "sum_net_ec_contribution": "2500000.00",
    "gap": "0.00",
    "beneficiaries": [
      {"organisationID": "<PIC>", "name": "<nom>", "role": "coordinator", "endOfParticipation": "false", "netEcContribution": "2500000.00"}
    ]
  },
  "fts": {
    "years_checked": [2024, 2025],
    "missing_years": [],
    "files": ["2024_FTS_dataset_en.csv", "2025_FTS_dataset_en.csv"],
    "exact_project_id_hits": 0,
    "acronym_hits": 0,
    "lines": {
      "Engagement initial FTS": "Indéterminé",
      "Variation FTS": "Indéterminé",
      "Paiements FTS": "Indéterminé",
      "Part payée": "Indéterminé"
    },
    "references": [],
    "conflicts": []
  },
  "qualitative_claims": [
    {"ref": "[1]", "quote": "citation littérale exacte reprise dans le MD"}
  ]
}
```

Notes : `[3]` est l'URL `/fr` du projet appairé si `audit_flag.kind == "overlap"`, sinon `/reporting`. `fts.references` reprend les entrées compactes de `facts-base.json` (`year`, `ref`, `A`, `B`, `consumed`, `lines`) ; `fts.files` doit couvrir les fichiers de `facts-base.json` en noms seuls. Les champs `cordis` doivent être recopiés exactement depuis `facts-base.json` (ne pas arrondir ni reformater).

## Modes d'exécution (`assisted` vs `raw`)

- **`--mode assisted` (défaut de `te.py run` / `run_llm.py`)** : le modèle renvoie uniquement un JSON analytique compact (`verdict`, `confidence`, `sources_versions`, `qualitative_claims`, `conclusion`, `analyse_financement`, `objectifs_resultats`, `pertinence_limites`, `limitations`). `te_audit/render.py` assemble ensuite de manière 100 % déterministe le Markdown v6 (en-tête, 8 lignes CORDIS, 4 lignes FTS, traçabilité CSV/FTS exacte, `## Sources`) et le `facts-<ID>.json` complet.
- **`--mode raw`** : enveloppe complète `{"md": ..., "facts": ...}` décrite ci-dessous, conservée pour le benchmark brut et le copier-coller Web manuel.

## Sélection déterministe (`select_best.py` / `te.py finalize`)

Les candidats viennent de `config.json` (`--config`), avec repli automatique sur les fichiers `TE-<ID>__*.md` de `runs/` si aucun `config.json` n'est présent. Verrous bloquants : `LEAK == False` (audit `opencode.db` strictement optionnel), `check_te.py --allow-suffixed-name` = `OK`, `0` erreur factuelle/chiffrée CORDIS ou FTS contre `registry.json`, au moins `1` citation littérale non-boilerplate vérifiée dans le MD **et** dans le fichier exact correspondant à sa référence `[1]` ou `[3]`.

**Arbitrage critique :** si deux candidats éligibles divergent sur `Constat` avec au moins un `"Signaler une anomalie"`, ou sur `Résultat du calcul` (`"Calcul reproduit"` vs `"Contesté"`), la génération de `FINAL/` est bloquée (`NEEDS-REVIEW.md`, `selection.json` avec `"status": "needs_review"`, code de sortie `2`).

Si deux candidats passent sans désaccord critique : plus bas nombre d'avertissements secondaires, puis `min(probative_valid, 2)`, puis traçabilité fine (`project.csv` + `organization.csv` + lignes FTS avec contexte de ligne explicite), puis nombre total de citations probantes et marge `≤ 3 740`, puis priorité config.

Sorties : `cases/<ID>/FINAL/TE-<ID>.md`, `cases/<ID>/SELECTION.md` et `cases/<ID>/selection.json`.
