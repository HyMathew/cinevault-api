# CineVault API

API Flask du tiers données de **CineVault** (Python 3.13, projet académique **RT0705** — remise du **10 décembre 2026**).

L'application fonctionne selon **deux modes explicites** et mutuellement distincts :

- **Catalogue pédagogique legacy (RT0705, activé par défaut)** : API JSON sans authentification sur un fichier unique (`DATA_FILE`), conçue pour le socle académique de base.
- **Mode Enterprise (opt-in)** : API REST versionnée (`/api/v1/*`, 34 chemins et 48 opérations déclarées dans [docs/openapi-v1.json](docs/openapi-v1.json)) avec comptes, sessions bearer, catalogue partagé séparant œuvre / édition physique / support / exemplaire, collections privées, prêts et réservations FIFO, import/export JSON/CSV, statistiques, recommandations explicables et métadonnées Wikidata/Commons opt-in. Enterprise sélectionne **un seul stockage métier** au démarrage : **JSON v2** ou **MongoDB**.

> **Sécurité transport** : TLS n'est pas fourni par l'application. Ne pas exposer directement son port (`8000`) à un réseau non fiable ; le frontend y accède sur le réseau privé géré par l'infrastructure.

> **Candidat universitaire** : [portail de livraison](https://hymathew.github.io/cinevault-infra-report/) · [preuves CI, RT0705 et Swarm](https://github.com/HyMathew/cinevault-infra-report/blob/quality/cinevault-v2/evidence/public/university-delivery-qualification-20261202.json). Runtime qualifié à [`e2c22dd`](https://github.com/HyMathew/cinevault-api/commit/e2c22dd24148ac38a3646e64b9fc35ee8b958ad2), [CI et image signée](https://github.com/HyMathew/cinevault-api/actions/runs/46986227928). Les mises à jour documentaires postérieures conservent le runtime et son digest.

> **Final Craft RC2 · en revue artistique.** Le runtime API signé `e2c22dd` a été qualifié avec le Web `dfa7eb5` sur les exercices RT0705 A/B/C et sur le profil MongoDB sous TLS 1.3. Le scanner annonce le résultat d’identification et la disponibilité. RC1 reste en service sur RemoteLabz. [Web RC2](https://github.com/HyMathew/cinevault-web/tree/dfa7eb56d3da585d7be05b046bafadb9d43a3703) · [CI Web](https://github.com/HyMathew/cinevault-web/actions/runs/47238889871) · [Infrastructure](https://github.com/HyMathew/cinevault-infra-report/tree/codex/final-craft-rc2-scanner-review).

Pour les diagrammes détaillés (flux, modèle de données, machine à états des prêts/réservations, unité de travail et limites complètes), consulter [docs/architecture.md](docs/architecture.md).

## Les trois dépôts CineVault (`HyMathew`)

| Dépôt | Rôle dans CineVault | Ce qu'il porte |
|---|---|---|
| [`HyMathew/cinevault-api`](https://github.com/HyMathew/cinevault-api) *(ce dépôt)* | Tiers données et règles métier | API REST Flask, contrats legacy et OpenAPI v1, validation, autorisation, transactions JSON v2 / MongoDB et outils opérateur CLI. |
| [`HyMathew/cinevault-web`](https://github.com/HyMathew/cinevault-web) | Interface web Flask/Jinja | Vues HTML, formulaires, cookies de session (`HttpOnly`, `SameSite=Lax`, `Secure` sous HTTPS), protection CSRF, relais bearer et contexte client signé. |
| [`HyMathew/cinevault-infra-report`](https://github.com/HyMathew/cinevault-infra-report) | Infrastructure et déploiement | Compositions multi-services, réseau privé interne, terminaison TLS, montage des volumes persistants et gestion des secrets hors dépôt. |

```mermaid
flowchart LR
    User["Navigateur"] --> Web["cinevault-web (Flask / Jinja)"]
    Web -->|"Réseau privé + Bearer + contexte signé"| API["cinevault-api (Flask / Gunicorn :8000)"]
    API -->|"Défaut RT0705"| Legacy[("JSON legacy (DATA_FILE)")]
    API -->|"Enterprise JSON v2"| JsonV2[("JSON v2 (ENTERPRISE_DATA_FILE)")]
    API -->|"Enterprise MongoDB"| Mongo[("MongoDB 8.0 (Replica Set)")]
    API -.->|"Opt-in hors transaction"| Wiki["Wikidata / Wikimedia Commons"]
```

## Organisation du dépôt

| Répertoire / fichier | Rôle |
|---|---|
| `app/` | Application Flask (`__init__.py`), frontières HTTP Enterprise (`enterprise_*.py`), persistance legacy (`repository.py`, `validation.py`), stockage v2 (`storage_v2.py`, `migrate_v2.py`), modèle d'éditions (`edition_model.py`), admission et contexte client, télémétrie et CLI opérateur (`bootstrap.py`, `recovery.py`, `recover_mongo.py`, `migrate_backends.py`). |
| `app/services/` | Services métier partagés, indépendants de Flask et de PyMongo (`accounts`, `authentication`, `catalogue`, `public_catalogue`, `copies`, `personal`, `circulation`, `catalogue_transfer`, `insights`, `metadata`, `receipts`). |
| `app/persistence/` | Ports `Persistence` (`contracts.py`), garde d'exécution (`execution.py`), fabrique exclusive (`factory.py`), adaptateur JSON (`json*.py`), adaptateur et maintenance MongoDB (`mongo*.py`, `migration_codec.py`). |
| `schemas/` | Schémas JSON Draft 2020-12 (`catalogue-v2.schema.json`, `catalogue-transfer-v1.schema.json`, `registration-admission.schema.json`) et exemples validés hors ligne. |
| `docs/` | [Architecture](docs/architecture.md), [spécification OpenAPI](docs/openapi-v1.json), contrats métier/exploitation et reçus natifs datés sous `docs/evidence/`. |
| `scripts/` | Contrôles hors ligne et gates (`check_docs.py`, `check_lock.py`, `audit_dependencies.py`, `check_image.py`, `check_mongodb.py`, `publish_image.py`). |
| `docker/` | Verrous SHA-256 pour le build Docker reproductible (`python-runtime.txt`, `alpine-runtime/`, `mongodb/`). |
| `tests/` | Tests unitaires, HTTP, concurrence multiprocessus, contrats partagés et campagnes de propriétés/mutations sous `tests/properties/`. |
| `.github/workflows/` | Workflows GitHub Actions configurés (dont `property-testing.yml`). |
| Racine | `wsgi.py`, `Dockerfile`, `pyproject.toml`, `requirements*.txt`, `LICENSE`, `README.md`. |

## Lancement, déploiement et stockage local

### Exécution locale (Python 3.13)

Créer un environnement virtuel Python 3.13, installer les dépendances de développement et lancer la suite de tests :

```text
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Pour un lancement local en mode pédagogique legacy, créer un répertoire de données accessible en écriture, définir `DATA_FILE` au chemin complet d'un fichier dans ce répertoire puis lancer Flask :

```text
flask --app wsgi run --port 8000
```

Sous Linux en déploiement :

```text
gunicorn --bind 0.0.0.0:8000 --workers 2 wsgi:app
```

> En mode Enterprise MongoDB, chaque worker instancie et ferme son propre client : démarrer Gunicorn **sans `--preload`**.

### Conteneur Docker, volume `/data` et garanties d'écriture

L'image Docker ([Dockerfile](Dockerfile)) écoute sur le port `8000`, tourne en **UID/GID 10001** et vérifie `/health` ([docs/runtime.md](docs/runtime.md)).

- `DATA_FILE` vaut `/data/films.json` par défaut. Monter un volume persistant sur `/data`, avec droit d'écriture pour UID/GID 10001. Un volume nommé neuf reçoit les droits initiaux du répertoire de l'image ; un bind mount ou un volume préexistant exige de vérifier les droits.
- L'absence initiale du fichier legacy crée `{"films": []}` ; un fichier présent invalide produit une erreur `503` et n'est jamais remplacé automatiquement.
- Le volume de données doit être sauvegardé et restauré. Les créations utilisent des UUID et les écritures un verrou interprocessus (`portalocker`), une écriture temporaire, `fsync` et un remplacement atomique (`os.replace`).
- Une **unique réplique API** et un **volume local sur le nœud désigné** sont requis en mode JSON ; cette configuration ne fournit ni haute disponibilité ni réplication.
- La sonde `/health` vérifie que le document est lisible et valide et que l'initialisation peut être effectuée ; elle ne prouve pas que le système peut continuer à écrire après une panne.
- En cas d'erreur après remplacement mais avant synchronisation du répertoire, une requête peut signaler l'échec bien que la modification soit déjà visible : **ne pas réessayer automatiquement les mutations**, vérifier d'abord l'état.

## Contrat pédagogique legacy (JSON académique RT0705)

Ce contrat est actif par défaut lorsque `ENTERPRISE_ENABLED` n'est pas égal à `true`. Il reste sans authentification et persiste dans le fichier JSON désigné par `DATA_FILE`.

| Méthode | Chemin | Résultat |
|---|---|---|
| `GET` | `/health` | `200 {"status":"ok"}` ou `503` |
| `GET` | `/api/films?q=...&support=...` | liste `{"films":[...]}`, recherche insensible à la casse sur titre/réalisateur |
| `GET` | `/api/films/<id>` | film ou `404` |
| `POST` | `/api/films` | `201`, film et en-tête `Location` |
| `PUT` | `/api/films/<id>` | remplacement complet, `200` ou `404` |
| `DELETE` | `/api/films/<id>` | `204` sans corps ou `404` |

Corps d'entrée JSON : `titre` (1–200), `annee` (entier 1888–2100), `realisateur` (1–120), `acteurs` (tableau, 0–30 noms de 1–120 caractères), `support` (`numerique`, `dvd`, `blu-ray`, `vhs`, `autre`), `synopsis` facultatif (0–4000 caractères). L'API génère `id`. Taille maximale **64 Kio** ; propriétés inconnues et clés dupliquées rejetées. Exemple :

```json
{"titre":"Exemple","annee":2001,"realisateur":"A. Martin","acteurs":["B. Durand"],"support":"dvd","synopsis":"Fiction."}
```

Erreurs au format `{"error":{"code":"validation_error","message":"Données invalides.","fields":{"titre":"..."}}}` ; `fields` est facultatif. Codes HTTP : `400` JSON malformé, `415` type incompatible, `422` validation, `413` taille excessive, `404` absent, `405` méthode interdite, `503` stockage indisponible, `500` erreur interne. Les noms de champ ou messages ne contiennent aucun secret.

**Comportement lorsque Enterprise est activé** : toute mutation sur `/api/films*` renvoie `403` (`legacy_write_disabled`). En mode Enterprise JSON v2, les lectures `GET`/`HEAD` legacy restent desservies depuis le fichier pédagogique distinct `DATA_FILE` ; en mode Enterprise MongoDB, ces lectures renvoient `410` (`legacy_unavailable`).

## Mode Enterprise (opt-in : JSON v2 ou MongoDB)

Définir `ENTERPRISE_ENABLED=true` et `AUTH_THROTTLE_KEY_FILE` vers un fichier privé d'au moins 32 octets. L'API sélectionne ensuite **un seul** stockage métier :

- **JSON v2** (`STORAGE_BACKEND=json`, valeur par défaut). Fournir `ENTERPRISE_DATA_FILE` vers un document v2 initialisé ou migré. Ne pas configurer `MONGODB_URI_FILE` ni `MONGODB_DATABASE`. La commande interactive `python -m app.bootstrap --store <chemin>` crée le premier administrateur. Les lectures legacy gardent leur fichier pédagogique distinct.
- **MongoDB** (`STORAGE_BACKEND=mongodb`). Fournir `MONGODB_DATABASE`, `MONGODB_URI_FILE` et `REGISTRATION_ADMISSION_FILE` vers un fichier technique dédié. Retirer `ENTERPRISE_DATA_FILE` de la configuration. Les lectures legacy renvoient `410`. La commande `python -m app.bootstrap --storage-backend mongodb --mongo-uri-file <chemin> --mongo-database <nom>` crée le premier administrateur dans la base préprovisionnée.
- Les mutations legacy renvoient `403` en mode Enterprise. `/health` vérifie le stockage sélectionné. Une indisponibilité MongoDB renvoie `503` sans écrire en JSON ([docs/runtime.md](docs/runtime.md)).

### Variables et fichiers de configuration (sans valeurs secrètes)

| Variable | Obligatoire | Rôle et consignes de sécurité |
|---|---|---|
| `ENTERPRISE_ENABLED` | Oui (`true`) | Active les routes `/api/v1/*` et interdit les mutations legacy. |
| `STORAGE_BACKEND` | Non (`json` par défaut) | `json` ou `mongodb`. Sélection exclusive au démarrage. |
| `AUTH_THROTTLE_KEY_FILE` | Oui | Fichier privé (≥ 32 octets, hors dépôt) pour les clés HMAC anti-abus. |
| `ENTERPRISE_DATA_FILE` | Si `json` (interdit si `mongodb`) | Chemin d'un document v2 déjà initialisé ou migré. |
| `MONGODB_DATABASE` | Si `mongodb` (interdit si `json`) | Nom de base préprovisionnée (`[a-z][a-z0-9_]{0,62}`, hors `admin`, `config`, `local`). |
| `MONGODB_URI_FILE` | Si `mongodb` (interdit si `json`) | Fichier privé monté en lecture seule pour UID 10001 ; URI `mongodb://` avec identifiants, `authSource`, `authMechanism=SCRAM-SHA-256`, `replicaSet`, `tls=true` obligatoire hors loopback `directConnection=true`, `tlsCAFile` optionnel. |
| `REGISTRATION_ADMISSION_FILE` | Si `mongodb` (défaut `<ENTERPRISE_DATA_FILE>.registration.json` si `json`) | Fichier technique d'admission pré-Argon2 partagé entre workers sur un volume inscriptible ; distinct des fichiers métier et des secrets. |
| `CLIENT_CONTEXT_KEY_FILE` | Avec `cinevault-web` | Fichier privé (≥ 32 octets, clé distincte) partagé uniquement entre `cinevault-web` et `cinevault-api`. |
| `CLIENT_CONTEXT_REQUIRED` | Recommandé avec `cinevault-web` | `true` pour exiger les en-têtes signés `X-CineVault-Client-*` sur `/auth/login` et `/auth/register`. |
| `METADATA_ENABLED` | Non (`false` par défaut) | `true` pour activer le client Wikidata/Commons opt-in. |
| `WIKIMEDIA_USER_AGENT` | Si `METADATA_ENABLED=true` | Texte ASCII (20–200 caractères) incluant une URL de contact `https://` réelle, sans secret. |
| `METADATA_CACHE_FILE` | Si `METADATA_ENABLED=true` et `mongodb` | Cache JSON jetable distinct des fichiers métier, d'admission et des secrets (défaut `metadata-cache.json` à côté d'`ENTERPRISE_DATA_FILE` en JSON). |
| `CINEVAULT_MIGRATION_MONGODB_URI` | Uniquement pour `app.migrate_backends` | Injectée au seul processus de migration opérateur via le mécanisme de secrets ; ne jamais la copier dans un historique de shell. |

### Surface du contrat OpenAPI v1 et transactions

Le contrat [docs/openapi-v1.json](docs/openapi-v1.json) couvre 34 chemins (48 opérations) :

- **Comptes et sessions** : `POST /api/v1/auth/register`, `/login`, `/logout`, `GET`/`PATCH /api/v1/me`, `PUT /api/v1/me/password`, `GET /api/v1/users`, `GET`/`PATCH /api/v1/users/{id}`.
- **Catalogue, éditions physiques, exemplaires et inventaire** : `/api/v1/movies`, `/api/v1/movies/{id}` (avec `editions` physiques jusqu'à 40 par œuvre, EAN-13 contrôlé, projections `include=availability`, `availability-by-support`, `related`), `/api/v1/copies`, `/api/v1/copies/{id}` (`edition_id` cohérent avec l'œuvre et le support), `GET /api/v1/inventory/movies/{movie_id}` et `GET /api/v1/inventory/lookup` (UUID copie, QR `CINEVAULT:COPY:<UUID>` ou EAN-13).
- **Collections privées et audit minimal** : `/api/v1/collections`, `/api/v1/collections/shelves`, `/api/v1/collections/{id}`, `GET /api/v1/audit-events` (journal circulaire de 2 000 événements).
- **Circulation (prêts, disponibilité, réservations FIFO)** : `/api/v1/loans`, `/api/v1/loans/{id}`, `/approve`, `/return`, `/cancel`, `/options`, `GET /api/v1/availability` (avec `include=copy-stock`), `/api/v1/reservations`, `/api/v1/reservations/{id}`, `/cancel`.
- **Transfert, statistiques, recommandations et métadonnées** : `POST /api/v1/catalogue/import` (`Idempotency-Key` obligatoire, enveloppe HTTP jusqu'à 8 Mio pour un fichier UTF-8 ≤ 1 Mio), `GET /api/v1/catalogue/export`, `GET /api/v1/statistics`, `GET /api/v1/recommendations`, `GET /api/v1/metadata/search`, `GET /api/v1/metadata/{identity}`, `GET /api/v1/posters`.

Les décisions d'autorisation, les versions (`_etag` / `If-Match`) et les règles d'intégrité sont vérifiées au sein de la transaction métier (`JsonPersistence` sur `V2Store.transact` ou `MongoPersistence` sur `TransactionRunner` avec coordinateur global, `snapshot`/`majority`, budget 10 s CSOT et reprises bornées). Les précontrôles avant parsing s'exécutent en lecture seule (`Persistence.query`). Les appels externes Wikimedia sont effectués entre deux contrôles d'autorisation, hors transaction. En mode JSON, une seule réplique API détient le fichier.

## Stockage v2, migration et reprise contrôlée

`app/storage_v2.py` et `app/migrate_v2.py` fournissent le document transactionnel versionné et sa migration. L'adaptateur Enterprise JSON utilise ce document. Le catalogue legacy utilise son fichier distinct et ses mutations sont permises lorsque Enterprise est désactivé. Le schéma ([schemas/catalogue-v2.schema.json](schemas/catalogue-v2.schema.json)) décrit comptes, sessions, compteurs anti-abus, films (et leurs éditions physiques), exemplaires, collections, prêts, réservations, audit minimal et reçus de création d'exemplaire (`copy.create`), d'import (`catalog.import`), de demande de prêt (`loan.request`) ou de réservation (`reservation.create`). Les autres opérations mémorisées restent refusées jusqu'à leur implémentation. La validation Python contrôle aussi UTF-8, unicité, références, transitions cohérentes et dates, propriétés que le schéma seul ne garantit pas. Les exemples par type restent à compléter avant l'audit académique final.

- **Primitives `V2Store`** : `V2Store(path).initialize()` crée explicitement un document vierge sans écraser une cible. `read()` refuse un fichier manquant ou invalide. `transact(callback)` verrouille, lit, appelle le traitement, valide l'ensemble, incrémente la révision et remplace atomiquement le document ; une exception avant remplacement laisse l'ancien contenu. Le callback ne doit pas faire d'I/O externe ni retenir de référence mutable ; toute règle métier et autorisation est vérifiée dans cette même transaction. Le stockage JSON est à instance API unique sur un seul volume local ; aucune réplication ou haute disponibilité.
- **Sauvegarde et restauration brute** : `digest = store.snapshot(destination_absente)` prend sous verrou une copie validée sans écraser la cible ; `V2Store(cible_absente).restore(snapshot, digest)` vérifie SHA-256 et schéma avant restauration sans écraser. La valeur de contrôle doit être conservée séparément dans un endroit fiable. Le stockage, les sauvegardes et les répertoires doivent être protégés par des permissions adaptées ; SHA-256 seul n'assure pas leur authenticité face à un acteur malveillant.
- **Reprise contrôlée avec quarantaine (JSON et MongoDB)** : une sauvegarde Enterprise contient des hachages de mots de passe et des empreintes de sessions ; elle est confidentielle. La primitive `V2Store.restore` restaure les octets validés, y compris l'ancien état de comptes/sessions. La commande opérationnelle interactive `python -m app.recovery restore --snapshot <archive> --target <cible_absente> --sha256 <empreinte>` crée au contraire un nouveau candidat sans écrasement, révoque les sessions, met les anciens comptes en quarantaine avec mots de passe invalidés et crée un administrateur de reprise distinct (ou conserve un administrateur actif vérifié avec `--retain-verified-admin` à 10 000 comptes). L'outil local `python -m app.recovery reset-password` (compatible JSON et `--storage-backend mongodb`) permet ensuite le retour individuel d'un compte vérifié. Pour un instantané MongoDB, `python -m app.recover_mongo inspect-source | apply | reconcile` applique la même quarantaine entre deux bases et deux identités distinctes. Voir la [procédure complète et ses limites](docs/recovery.md), notamment arrêt des écrivains, renouvellement des clés, contrôles et rapprochement des changements perdus depuis la sauvegarde.
- **Migration legacy → JSON v2** : réservée à un opérateur après arrêt complet des anciennes écritures et sauvegarde vérifiée : `report = create_candidate(source_legacy, candidat_absent)` crée à côté un candidat v2, conserve l'identifiant de chaque film, crée un exemplaire au support d'origine avec identifiant déterministe et n'altère pas la source. Inspecter/valider les nombres et les empreintes avant `promote_candidate(candidat, cible_absente, source=source_legacy, expected_source_sha256=report['source_sha256'], expected_candidate_sha256=report['candidate_sha256'])`. La promotion prend les verrous source puis cible, vérifie les deux empreintes et ne remplace jamais une cible existante. L'ancien service doit rester arrêté pendant et après le basculement : le verrou ne l'empêche pas de réécrire le legacy après la promotion. Ne jamais lancer la migration sur un catalogue réel sans sauvegarde et plan de retour testés.
- **Migration et maintenance JSON v2 ↔ MongoDB** : `app.persistence.mongo_maintenance.provision` initialise les 12 collections et 29 index secondaires déclarés depuis un compte de maintenance. La CLI `python -m app.migrate_backends` fournit `inspect-json`, `apply-forward`, `reconcile-forward`, `inspect-mongo`, `apply-reverse`, `expand-edition-validators` et `expand-collection-name-validator` ([docs/mongodb-migration.md](docs/mongodb-migration.md)).
- **Contraintes système de fichiers** : les créations sans écrasement exigent la prise en charge des liens physiques (`os.link`) sur le système de fichiers de destination ; toute erreur est remontée, sans repli qui écraserait une cible. Une erreur après remplacement/lien réussi mais avant synchronisation du répertoire rend le résultat de l'opération ambigu : inspecter le fichier et son empreinte avant toute nouvelle tentative. Après une panne brutale, les fichiers temporaires laissés par le système nécessitent une inspection manuelle avant suppression ; aucune suppression automatique de données préexistantes.

## Qualité, tests et vérification

Les environnements de test (`requirements-dev.txt`) et de qualité (`requirements-quality.txt`) doivent être installés dans **deux environnements virtuels distincts** ([docs/quality.md](docs/quality.md)).

**Environnement de qualité (`requirements-quality.txt`)** :

```text
python -m ruff check .
python -m ruff format --check .
python scripts/check_docs.py
python -m openapi_spec_validator docs/openapi-v1.json
python scripts/audit_dependencies.py
python scripts/check_lock.py requirements-quality.txt
python -m pip check
```

**Environnement de test (`requirements-dev.txt`)** :

```text
python scripts/check_lock.py requirements.txt requirements-dev.txt
python -m pip check
python -m pytest -q --junitxml=reports/tests.xml
python -m pytest -q tests/properties -W error --hypothesis-show-statistics --junitxml=reports/property-tests.xml
python tests/properties/export_corpus.py --output reports/property-native-corpus.json
python tests/properties/export_circulation_corpus.py --output reports/circulation-native-corpus.json
```

**Expériences de mutation nommées (export Git immuable hors checkout)** :

```text
python tests/properties/mutation_gate.py --source-ref <SHA_EXACT> --output <REPERTOIRE_NEUF_HORS_CHECKOUT>
python tests/properties/circulation_mutation_gate.py --source-ref <SHA_EXACT> --output <REPERTOIRE_NEUF_HORS_CHECKOUT>
```

**Contrôle image Docker et gate MongoDB natif (Linux avec Docker)** :

```text
python scripts/check_image.py --image cinevault-api:local-audit
python scripts/check_mongodb.py
python scripts/check_mongodb.py --circulation-corpus reports/circulation-native-corpus.json
```

Les configurations de CI ne constituent pas une preuve d'exécution distante ; aucun badge de succès n'est ajouté avant un résultat GitHub réel rattaché à sa révision exacte.

## Documentation détaillée (`docs/`)

- [Architecture complète, flux, modèle œuvre/édition/support/exemplaire et limites](docs/architecture.md)
- [Configuration du runtime, image spécialisée et sélection du stockage](docs/runtime.md)
- [Spécification OpenAPI v1](docs/openapi-v1.json), schémas sous `schemas/`
- [Comptes et sessions](docs/auth-contract.md), [protections et limites historiques](docs/accounts-milestone.md)
- [Admission des opérations anonymes et contexte client signé](docs/auth-admission.md)
- [Services communs d'inscription et d'administration](docs/account-services.md)
- [Autorisation préalable sans activité de session](docs/authorization-preflight.md)
- [Catalogue, éditions et exemplaires versionnés](docs/catalogue-v1-contract.md), [requêtes publiques](docs/public-catalogue-service.md)
- [Collections privées et audit minimal](docs/collections-contract.md), [service partagé C3](docs/personal-service.md)
- [Prêts et réservations](docs/lending-contract.md), [file et expiration](docs/reservations.md)
- [Service commun de circulation JSON/MongoDB](docs/circulation-service.md) et [qualification native](docs/circulation-native-qualification.md)
- [Modèle MongoDB](docs/mongodb-model.md), [unité de travail commune](docs/persistence-uow.md) et [codec d'instantanés](docs/mongodb-migration-codec.md)
- [Propriétés générées, mutations ciblées et replay natif](docs/property-testing.md), avec [reçu P4 sur MongoDB réel](docs/evidence/property-p4-native-20261114.json)
- [Protection des créations contre les doubles envois](docs/idempotency.md)
- [Import/export JSON et CSV du catalogue](docs/import-export-contract.md)
- [Statistiques et recommandations explicables](docs/insights-contract.md)
- [Sauvegarde et reprise contrôlée](docs/recovery.md), [migration et retour JSON](docs/mongodb-migration.md)
- [Métadonnées Wikidata/Commons, cache et affiches](docs/metadata-contract.md)
- [Commandes, contrôles qualité, image et limites](docs/quality.md)

## État d'avancement et limites principales

Le projet reste en développement avant la remise finale : contrôles navigateur complets, infrastructure distribuée inter-VM/Swarm, admission équitable de capacité (CWE-770), suivi des avis de sécurité OpenSSL/Grype avant distribution de l'image et audit final restent à terminer. Les limites détaillées par domaine sont recensées dans [docs/architecture.md](docs/architecture.md).

## Licence et intégration

Le code original et sa documentation sont sous [licence MIT](LICENSE). Les dépendances tierces et les médias référencés conservent leurs propres licences ; aucune affiche externe n'est embarquée dans ce dépôt. Le déploiement complet avec le frontend utilise les configurations du projet d'infrastructure CineVault ([`HyMathew/cinevault-infra-report`](https://github.com/HyMathew/cinevault-infra-report)). Les anciens journaux privés de développement ne sont pas une preuve publique ; les résultats CI doivent être rattachés à leur révision exacte.
