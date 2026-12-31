# Notice légale et méthodologie — Transparence Europe

## 1. Objet non accusatoire

Transparence Europe produit des fiches d'audit citoyen sur des subventions européennes à partir de données publiques officielles (CORDIS, Financial Transparency System). Une différence entre un plafond de subvention (`ecMaxContribution`) et la somme des contributions nettes listées (`netEcContribution`) n'est pas une preuve de fonds manquants, de mauvaise gestion ou d'irrégularité. Ces écarts peuvent provenir d'avenants, de plafonds non consommés, de retraits de partenaires, de restructurations ou de partenaires associés financés au niveau national.

Aucun rapport, calcul ou scorecard n'est un avis juridique, financier ou d'audit officiel, ni une accusation de faute ou d'illégalité contre une personne, une entreprise, une université ou un organisme public. Les rapports emploient des formulations neutres (« ni faute ni perte », « aucune irrégularité établie ») et aucun terme accusatoire n'est accepté par les contrôleurs (`check_te.py`, `check_format_only.py`).

## 2. Sources officielles et traçabilité

- **CORDIS HORIZON** : archive `cordis-HORIZONprojects-csv.zip` (`project.csv`, `organization.csv`), lignes et champs cités, SHA-256 consigné dans `raw/manifest.json`.
- **FTS** : jeux CSV annuels `AAAA_FTS_dataset_en.csv` (2021 à 2025), recherche de l'identifiant exact dans toutes les colonnes, colonnes repérées par nom, une ligne par `Reference (Budget)`, gestion des conflits et des lignes incomplètes.
- **Fiches et rapports CORDIS** : copies locales dans `cases/<ID>/raw/`, dates de consultation, nature et version/mise à jour indiquées dans le corps du rapport.
- **Autres pièces primaires** : URL HTTPS directes uniquement (maximum 800 caractères), trois emplacements `[1]`, `[2]`, `[3]` dans `## Sources`, `Non utilisée` autorisé.

## 3. Méthode de calcul

- **CORDIS** : `Plafond UE − somme des netEcContribution de tous les bénéficiaires` (sans double compte du coordinateur), `Decimal` et `ROUND_HALF_UP` à deux décimales. Si une valeur manque : `Non calculable` / `Indéterminé`, jamais zéro par défaut.
- **FTS** : `Engagement initial FTS` = somme des `Commitment contracted amount (A)`, `Variation FTS` = somme des `Additional/Reduced amount (B)`, `Paiements FTS` = somme des `Commitment consumed amount`, `Part payée = 100 × paiements / plafond CORDIS positif` (deux décimales, `%`). Une référence en conflit ou incomplète rend les valeurs concernées `Indéterminé` sans totalisation.
- **TERMINATED** : `Annulation` si la résiliation est au plus tard au démarrage, sinon `Arrêt en cours de projet`. Une résiliation ou une faillite ne prouve ni faute ni perte.
- **Overlap** : comparaison des périodes, bénéficiaires communs, objectifs et work packages ; un partenaire commun ne prouve pas un double financement.

## 4. Revue humaine obligatoire

Le pipeline déterministe (`extract_facts.py`, `check_te.py`, `check_format_only.py`, `compare.py`) ne décide pas seul de la publication. Un ou deux modèles configurés dans `config.json` (clés API uniquement via variables d'environnement) produisent des runs comparés ; les écarts de données, sources ou citations sont examinés par un humain, qui valide les verdicts, arbitre les exceptions et soumet manuellement les rapports. Aucun auto-merge, aucun `POST` vers l'API du site, aucun dépôt automatique n'est intégré.

## 5. Droit de réponse

Toute personne ou entité peut demander une correction ou exercer un droit de réponse documenté dans `cases/<ID>/replies/` selon `REPLY-TEMPLATE.md`. La réponse est conservée avec le dossier et n'écrase jamais le rapport initial.

## 6. Limites et attribution

La couverture FTS dépend des fichiers publiés (pas de CSV 2026 au moment des contrôles), certaines colonnes `Project ID` sont `N/A` avant 2025, et un paiement a pu être remboursé. Les pièces absentes sont signalées comme limites, pas comme preuves.

Éléments adaptés de `VektorError/open-eu-audit` (MIT, Copyright (c) 2026 open-eu-audit contributors), notamment le filtre de mots accusatoires, le motif de retry HTTP/journal de santé des sources et le schéma de scorecard ; voir `LICENSE`.
