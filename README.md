![CineVault API — du client HTTP aux deux moteurs de persistance exclusifs, avec réponse de santé observée](docs/flagship/banner.png)

# CineVault API

**Le tiers métier de CineVault.** Une API REST Flask qui sépare le catalogue, les comptes, la circulation des œuvres et la persistance. Elle constitue l’autorité pour les accès, les versions et les invariants métier du projet universitaire RT0705.

[Contrats OpenAPI 3.1](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/openapi-v1.json) · [Service Web](https://github.com/HyMathew/cinevault-web) · [Infrastructure](https://github.com/HyMathew/cinevault-infra-report) · [Portail documentaire](https://hymathew.github.io/cinevault-infra-report/)

<!-- DELIVERY:START -->

- **Livraison en service** — [RC3](https://github.com/HyMathew/cinevault-api/releases/tag/v2.1.0-rt0705.rc3) · [Web](https://github.com/HyMathew/cinevault-web/releases/tag/v2.1.0-rt0705.rc3) · [Infrastructure](https://github.com/HyMathew/cinevault-infra-report/releases/tag/v2.1.0-rt0705.rc3) · [Manifeste](https://github.com/HyMathew/cinevault-infra-report/releases/download/v2.1.0-rt0705.rc3/delivery-manifest.json)
- **Candidat RC4 Auteur** — Révision API [`5208001`](https://github.com/HyMathew/cinevault-api/tree/5208001a2f2169e394828481d640fc03e823f68c) réutilisée à l'identique ; promotion opérationnelle du Web en attente
- **Image API attestée** — [Provenance CI](https://github.com/HyMathew/cinevault-api/actions/runs/46986227928) — source exécutable `e2c22dd`

<!-- DELIVERY:END -->

La branche par défaut reste la vitrine documentaire de [v1.0.0](https://github.com/HyMathew/cinevault-api/releases/tag/v1.0.0). Les exemples et références qui suivent portent sur le **contrat exact `5208001`** de la livraison universitaire. Sa différence avec `e2c22dd`, révision de construction de l'image signée, se limite à deux documents. Les sources et images sont distinguées dans le manifeste.

## Le modèle métier

L'API distingue les œuvres, leurs éditions physiques, les supports et les exemplaires. Une réservation peut concerner les exemplaires empruntables d'une œuvre sans révéler la situation d'un autre membre. Les opérations d'ajout, de prêt, de retour et de réservation sont soumises aux mêmes invariants, quel que soit le moteur de persistance Enterprise.

```mermaid
flowchart TD
  H["HTTP · Flask"] --> S["Services métier"]
  S --> P["Port Persistence"]
  P -->|"JSON"| J["Document v2"]
  P -->|"MongoDB"| M["Collections / transactions"]
  style S fill:#cab7ff,color:#100d18,stroke:#cab7ff
```

Deux modes sont effectivement disponibles.

| | Socle RT0705 | Enterprise (opt-in) |
| --- | --- | --- |
| Contrat | `/api/films` et `/api/films/<id>` | `/api/v1/*` |
| Données | Fichier JSON académique | Catalogue, exemplaires, comptes, sessions, collection et circulation |
| Stockage | Un document JSON | JSON v2 **ou** MongoDB, choix exclusif au démarrage |
| Accès | Sans authentification, utilisation locale | Bearer opaque, rôles member / manager / admin |
| Référence | [API pédagogique](https://github.com/HyMathew/cinevault-infra-report/blob/30f424431443ca8063c6b29f83a2885a14b0967c/docs/api.md) | [OpenAPI](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/openapi-v1.json) |

L'API est un service interne sur le port 8000. Les protections réseau et la terminaison HTTPS relèvent de l'infrastructure. Le navigateur passe par le Web.

## Prendre en main le contrat

Le profil JSON pédagogique suffit pour observer la création, la recherche et la reprise d'une œuvre sans dépendre de MongoDB ou de RemoteLabz.

### Lancement isolé

Prérequis : Git et Python 3.13. Cloner la révision universitaire et placer les données dans un répertoire local neuf :

```sh
git clone https://github.com/HyMathew/cinevault-api.git
cd cinevault-api
git checkout --detach 5208001a2f2169e394828481d640fc03e823f68c
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
CV_DEMO_DIR="$(mktemp -d)"
export DATA_FILE="$CV_DEMO_DIR/films.json"
export ENTERPRISE_ENABLED=false
export STORAGE_BACKEND=json
flask --app wsgi run --host 127.0.0.1 --port 8000
```

Sous PowerShell, activer `& .venv/Scripts/Activate.ps1`. Générer le répertoire de données neuf hors dépôt avec `$cvDemoDir = New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString()))`, puis définir `$env:DATA_FILE = Join-Path $cvDemoDir.FullName 'films.json'`, `$env:ENTERPRISE_ENABLED = 'false'` et `$env:STORAGE_BACKEND = 'json'`.

Ces instructions sont destinées au développement local. Éviter d'introduire le catalogue de test dans le suivi Git. Pour reproduire tout le projet avec les trois dépôts frères et Compose, partir du [guide de démarrage](https://github.com/HyMathew/cinevault-web#démarrage-local).

### Appels HTTP

Dans un autre terminal POSIX, vérifier la disponibilité, ajouter un film fictif et le rechercher :

```sh
curl -i http://127.0.0.1:8000/health
curl -i -X POST http://127.0.0.1:8000/api/films \
  -H 'Content-Type: application/json' \
  -d '{"titre":"Exemple RT0705","annee":2001,"realisateur":"A. Martin","acteurs":["B. Durand"],"support":"dvd","synopsis":"Film fictif de test."}'
curl -i 'http://127.0.0.1:8000/api/films?q=Exemple&support=dvd'
```

Le POST répond `201 Created` avec le nouveau film et un en-tête `Location`. Utiliser le chemin de cet en-tête pour lire le film par son identifiant. Le résultat d'une mutation se vérifie avant de réessayer en cas de timeout.

| Opération | Chemin | Résultat |
| --- | --- | --- |
| Santé | `GET /health` | `200 {"status":"ok"}` ou `503` |
| Consultation | `GET /api/films` | `200`, objet `films` |
| Recherche individuelle | `GET /api/films/<id>` | `200` ou `404` |
| Création | `POST /api/films` | `201` + `Location` |
| Remplacement | `PUT /api/films/<id>` | `200` ou `404` |
| Suppression | `DELETE /api/films/<id>` | `204` ou `404` |

Le [reçu HTTP de démonstration](docs/flagship/http-examples.json) contient les véritables réponses obtenues par le client de test Flask de `5208001` avec un fichier JSON jetable, y compris la lecture par une deuxième instance, une erreur `404` et une validation `422`. Le même reçu inclut un catalogue Enterprise vide (`200`), une mutation anonyme refusée (`401`) et le refus d’une écriture legacy en mode Enterprise (`403`). Toutes ces données sont synthétiques.

## Contrats Enterprise

Une écriture suit le précontrôle d'accès, le service métier puis un adaptateur de persistance transactionnel. Les mutations du catalogue nécessitent les rôles manager ou admin. La version d'une entité via `_etag` et l'en-tête `If-Match` permettent de refuser des modifications concurrentes, avec `428` lorsque la condition manque et `412` lorsqu'elle est périmée.

| Domaine | Contrat vérifiable |
| --- | --- |
| Authentification, Argon2id, sessions et admission | [Contrat](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/auth-contract.md) · [Contexte signé](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/auth-admission.md) |
| Œuvres, éditions et exemplaires | [Catalogue](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/catalogue-v1-contract.md) · [Modèle d'éditions](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/app/edition_model.py) |
| Collections privées | [Contrat](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/collections-contract.md) |
| Prêts et réservations | [Circulation](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/circulation-service.md) · [File FIFO](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/reservations.md) |
| Transfert, reprise et idempotence | [Import/export](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/import-export-contract.md) · [Idempotence](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/idempotency.md) |
| Découverte et métadonnées | [Statistiques](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/insights-contract.md) · [Wikidata et Commons](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/metadata-contract.md) |

Le [contrat du catalogue](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/catalogue-v1-contract.md) décrit notamment `GET /api/v1/movies?include=availability` et `GET /api/v1/movies/{id}?include=dossier`, dont la représentation publique agrège les métadonnées, éditions, exemplaires et disponibilité sans publier d'identités d’emprunteurs.

## Persistance et concurrence

**JSON académique.** Le fichier `DATA_FILE` (par défaut `/data/films.json`) est créé s'il est absent. Les écritures utilisent un verrou interprocessus, une écriture temporaire, `fsync` et un remplacement atomique. Un fichier présent et invalide renvoie 503. Une réplique API et un volume local persistent les données.

**JSON v2 Enterprise.** Un magasin initialisé explicitement fournit la transaction sous verrou, les contrôles d’intégrité et la révision du document. Les règles croisées, les versions et les références entre entités complètent les schémas JSON.

**MongoDB Enterprise.** Le port de persistance commun sélectionne un adaptateur au démarrage. L'adaptateur MongoDB utilise des transactions sur replica set, TLS et authentification SCRAM, avec provisionnement et migration explicites. La qualification du staging et de RemoteLabz relève de l'infrastructure. [Architecture et limites](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/architecture.md) · [Unité de travail](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/mongodb-uow.md) · [Migration](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/mongodb-migration.md).

La restauration sur une cible neuve, sans écraser le magasin existant, est prévue par les [procédures de reprise](https://github.com/HyMathew/cinevault-api/blob/5208001a2f2169e394828481d640fc03e823f68c/docs/recovery.md). Le mode opérateur révoque les sessions et met en quarantaine les anciens comptes. Une seule réplique API avec volume local ne constitue pas de haute disponibilité.

## Contrôles et qualité

À la révision exacte `5208001`, effectuer les vérifications hors réseau du contrat OpenAPI, des exemples JSON et des tests :

```sh
python scripts/check_docs.py
python -m pytest -q
```

| Preuve | Périmètre |
| --- | --- |
| [CI de la source API](https://github.com/HyMathew/cinevault-api/actions/runs/47243398712) | Qualification de la révision documentaire de livraison |
| [CI de l'image attestée](https://github.com/HyMathew/cinevault-api/actions/runs/46986227928) | Révision exécutable `e2c22dd` |
| [Qualification native et tests par propriétés](https://github.com/HyMathew/cinevault-api/tree/5208001a2f2169e394828481d640fc03e823f68c/docs/evidence) | Preuves datées, rattachées à leurs versions |
| [Infrastructure et réseau](https://hymathew.github.io/cinevault-infra-report/) | Profils, déploiement, TLS, segmentation et retour arrière |

L'image de déploiement s'exécute avec l'identifiant non privilégié 10001. L’API traite les données sensibles dans son réseau privé. Les sauvegardes contiennent potentiellement des données et des empreintes de session confidentielles. Le scan et l’attestation de provenance ont chacun un périmètre distinct et ne constituent pas une certification de sécurité.

[Licence MIT](LICENSE) pour le code et la documentation originale. [Construction de la bannière](docs/flagship/VISUALS.md) · [Contrats de cette branche historique](docs/openapi-v1.json).
