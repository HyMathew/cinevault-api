# Provenance de l'audit des dépendances Python

Ce document décrit le reçu généré par [`scripts/audit_dependencies.py`](../../scripts/audit_dependencies.py) et la manière de vérifier sa correspondance avec un commit Git et les quatre fichiers de verrous.

## Usage inchangé

Dans l'environnement de qualité (`requirements-quality.txt`), la commande reste inchangée et ne demande aucune option supplémentaire :

```text
python scripts/audit_dependencies.py
```

Le script exécute `pip_audit -r <verrou> --no-deps --disable-pip --strict -f json` pour les quatre verrous (`requirements.txt`, `requirements-dev.txt`, `requirements-quality.txt`, `requirements-mongodb.txt`), sans exclusion d'avis ni installation. Il écrit sous `reports/` :

- les rapports bruts `reports/<profil>-audit.json` et journaux `reports/<profil>-audit.log` ;
- le résumé compatible `reports/dependency-summary.json` (`requirements`, `exit_code`, et `error` le cas échéant) ;
- un reçu unique `reports/dependency-audit-receipt.json`.

## Contenu du reçu et garanties

Le reçu est réinitialisé au statut `pending` dès le début de l'exécution, puis mis à jour au fil des verrous jusqu'au statut final (`passed` ou `failed`). Il contient :

- `recorded_at` : horodatage UTC du relevé ;
- `git_commit` : SHA Git complet (40 caractères hexadécimaux) lorsqu'il est observable, sinon `null` ;
- `pip_audit_version` : ligne de version effectivement renvoyée par `pip_audit --version`, sinon `null` ;
- `status` : `pending`, `passed` ou `failed` ;
- `profiles` : une entrée par verrou avec `requirements`, `input_sha256`, `report_path`, `report_sha256`, `exit_code`, `status` et `error`.

Garanties appliquées pendant l'audit :

- **Snapshot avant / après** : le SHA-256 de chaque verrou est calculé avant et après l'appel `pip-audit`. Si le fichier disparaît (`MissingLockfile`) ou change pendant l'audit (`LockfileChanged`), `input_sha256` est mis à `null` et l'audit échoue.
- **Rapport nul ou incohérent après succès** : si `pip-audit` retourne `0` avec une sortie vide, `null`, malformée, sans liste `dependencies`, ou contenant malgré tout des vulnérabilités ou paquets ignorés, le script force un échec (`InvalidAuditReport` ou `InconsistentAuditReport`, code de sortie `1`).
- **Préservation des échecs** : toute sortie non nulle et tout rapport brut contenant des avis sont conservés intacts sur disque et remontés en échec.

## Contrôle de correspondance avec le commit et les entrées

Pour vérifier qu'un reçu correspond bien à une révision donnée et aux fichiers présents sur disque :

1. Vérifier dans `reports/dependency-audit-receipt.json` que `status` vaut `"passed"` et que `git_commit` correspond au SHA complet du commit cible (`git rev-parse --verify HEAD`).
2. Recalculer le SHA-256 des quatre verrous (`requirements.txt`, `requirements-dev.txt`, `requirements-quality.txt`, `requirements-mongodb.txt`) et vérifier l'égalité avec chaque `profiles[].input_sha256`.
3. Recalculer le SHA-256 des quatre rapports bruts `reports/<profil>-audit.json` et vérifier l'égalité avec chaque `profiles[].report_sha256`.

Le module expose aussi la fonction `verify_receipt(receipt_path, root=None, expected_commit=None)`, qui réalise ces contrôles hors réseau et retourne une liste vide en cas de correspondance complète :

```text
python -c "from scripts.audit_dependencies import verify_receipt; errs = verify_receipt('reports/dependency-audit-receipt.json'); assert not errs, errs"
```

Passer `expected_commit='<sha-40-hex>'` pour comparer explicitement à un commit CI sans invoquer `git`.

## Périmètres distincts et limites

| Périmètre | Artefacts | Ce qui est établi | Limite explicite |
| --- | --- | --- | --- |
| **Preuve source** | `reports/dependency-audit-receipt.json` via [`scripts/audit_dependencies.py`](../../scripts/audit_dependencies.py) | Relie l'horodatage, le SHA Git observable, la version lue de `pip-audit`, les empreintes des 4 verrous et les empreintes des 4 rapports bruts. | Ne prouve pas l'absence de faille inconnue ni l'état des paquets système du conteneur. |
| **Données d'avis** | `reports/<profil>-audit.json` | Conserve les avis bruts connus de `pip-audit` à la date du relevé, sans filtre ni ignore. | Résultat daté ; peut devenir obsolète dès la publication d'un nouvel avis. |
| **Audit d'image OpenSSL / Alpine** | Rapports produits par [`scripts/check_image.py`](../../scripts/check_image.py) | Contrôle l'image conteneur (Syft / Grype, bibliothèques système dont OpenSSL). | Indépendant de `pip-audit` : un audit Python vert ne lève aucun blocage OpenSSL/Alpine. |

Références internes : [contrôles qualité](../quality.md), [runtime](../runtime.md) et tests déterministes dans [`tests/test_audit_dependencies_receipt.py`](../../tests/test_audit_dependencies_receipt.py).
