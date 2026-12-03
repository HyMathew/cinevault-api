# Architecture de CineVault API

Ce document décrit l'architecture technique de [`cinevault-api`](https://github.com/HyMathew/cinevault-api), tiers données et API REST Flask du projet CineVault (cadre académique RT0705, remise du 10 décembre 2026). Il complète le [guide d'accueil](../README.md) et la [spécification OpenAPI 3.1.0](openapi-v1.json).

## 1. Place dans les trois dépôts HyMathew

CineVault sépare explicitement la présentation web, le tiers données/métier et l'infrastructure d'exploitation en trois dépôts distincts :

| Dépôt GitHub | Rôle | Responsabilités principales |
|---|---|---|
| [`HyMathew/cinevault-api`](https://github.com/HyMathew/cinevault-api) | Tiers données et logique métier (ce dépôt) | API REST Flask, validation stricte, authentification bearer, contrôle d'accès, catalogue, éditions physiques, exemplaires, collections privées, prêts/réservations FIFO, transfert JSON/CSV, statistiques/recommandations, métadonnées Wikidata/Commons opt-in, persistance JSON ou MongoDB et outils opérateur. |
| [`HyMathew/cinevault-web`](https://github.com/HyMathew/cinevault-web) | Tiers présentation Flask/Jinja | Pages HTML, formulaires, cookies de session (`HttpOnly`, `SameSite=Lax`, `Secure` sous HTTPS), protection CSRF, relais du jeton bearer vers l'API, signature HMAC du contexte client (`X-CineVault-Client-*`) et téléchargements CSV/JSON. |
| [`HyMathew/cinevault-infra-report`](https://github.com/HyMathew/cinevault-infra-report) | Infrastructure et assemblage | Compositions Docker Compose / déploiement multi-services, réseau privé applicatif, terminaison TLS amont, montage des volumes persistants et injection des fichiers secrets. |

L'application `cinevault-api` ne fournit pas de terminaison TLS intégrée et ne doit pas exposer son port HTTP (`8000`) sur un réseau non fiable. Le service web y accède sur le réseau privé géré par l'infrastructure.

## 2. Diagramme de flux et couches internes

```mermaid
flowchart LR
    Browser["Navigateur utilisateur"] --> Web["cinevault-web (Flask / Jinja, CSRF, cookie HttpOnly)"]
    Web -->|"HTTP interne + Bearer + X-CineVault-Client-*"| Boundary["Frontière HTTP Flask (app/__init__.py, app/enterprise_*.py, telemetry.py)"]

    subgraph API["cinevault-api (Python 3.13 / Gunicorn)"]
        Boundary -->|"Mode par défaut (RT0705)"| Legacy["Contrat legacy /api/films (app/repository.py + validation.py)"]
        Boundary -->|"Mode Enterprise opt-in /api/v1/*"| Preflight["Précontrôle lecture seule (Persistence.query / authenticated_query)"]
        Preflight --> Services["Services métier partagés (app/services/*)"]
        Boundary -->|"POST /auth/register"| Admission["Admission pré-Argon2 (REGISTRATION_ADMISSION_FILE)"]
        Services -->|"I/O externe hors transaction"| MetaClient["Client Wikimedia opt-in (app/wikimedia.py)"]
        Services -->|"Commande atomique (Persistence.run)"| UoW["Ports Persistence (app/persistence/contracts.py + ExecutionGuard)"]
    end

    Legacy --> LegacyFile[("Fichier JSON legacy (DATA_FILE + .lock)")]
    MetaClient --> MetaCache[("Cache JSON jetable (METADATA_CACHE_FILE + .lock)")]
    MetaClient -.->|"HTTPS sans redirection, max 1 Mio, timeout 4 s"| Wikimedia["Wikidata / Wikimedia Commons"]

    UoW -->|"STORAGE_BACKEND=json"| JsonAdapter["JsonPersistence / V2Store (app/persistence/json*.py)"]
    UoW -->|"STORAGE_BACKEND=mongodb"| MongoAdapter["MongoPersistence / TransactionRunner (app/persistence/mongo*.py)"]

    JsonAdapter --> JsonV2[("Document JSON v2 (ENTERPRISE_DATA_FILE + .lock)")]
    MongoAdapter -->|"SCRAM-SHA-256 + TLS + Replica Set"| MongoDB[("MongoDB 8.0 (12 collections, 29 index déclarés)")]
```

### Découpage des couches dans `app/`

1. **Composition et télémétrie** ([`app/__init__.py`](../app/__init__.py), [`app/telemetry.py`](../app/telemetry.py), [`wsgi.py`](../wsgi.py)) :
   - Charge la configuration, sélectionne un unique moteur métier via [`app/persistence/factory.py`](../app/persistence/factory.py), installe les blueprints Enterprise si `ENTERPRISE_ENABLED=true`, et pose la restriction des routes legacy.
   - Ajoute à chaque réponse un en-tête `X-Request-ID` (32 caractères hexadécimaux) et émet une ligne JSON structurée (`service`, `request_id`, `method`, `route`, `status`, `duration_ms`) sur le flux d'erreurs WSGI ; le journal d'accès Gunicorn est désactivé dans l'image ([runtime.md](runtime.md)).
2. **Frontières HTTP** (`app/enterprise_auth.py`, `enterprise_catalogue.py`, `enterprise_collections.py`, `enterprise_lending.py`, `enterprise_reservations.py`, `enterprise_transfer.py`, `enterprise_insights.py`, `enterprise_metadata.py`) :
   - Appliquent `Cache-Control: no-store`, capturent le corps borné (64 Kio par défaut, 8 Mio pour l'enveloppe JSON d'`/api/v1/catalogue/import`), vérifient le contexte client signé sur `/auth/login` et `/auth/register`, traduisent les `ServiceResult` en réponses JSON et assainissent les erreurs de persistance (`503`).
3. **Services métier indépendants** (`app/services/`) :
   - `authentication.py`, `accounts.py`, `catalogue.py`, `public_catalogue.py`, `copies.py`, `personal.py`, `circulation.py`, `catalogue_transfer.py`, `insights.py`, `metadata.py`, `receipts.py`.
   - Ne dépendent ni de Flask ni de PyMongo. Les décisions d'autorisation, les versions (`_etag` / `If-Match`), les quotas, la priorité FIFO, l'audit et les reçus sont appliqués dans les transactions métier.
4. **Ports et adaptateurs de persistance** (`app/persistence/`) :
   - [`contracts.py`](../app/persistence/contracts.py) définit l'interface `Persistence` (`run`, `query`, `readiness`) et les ports typés (`accounts`, `sessions`, `attempts`, `receipts`, `catalogue`, `personal`, `events`, `circulation`, `insights`).
   - [`json.py`](../app/persistence/json.py) s'appuie sur [`storage_v2.py`](../app/storage_v2.py).
   - [`mongo.py`](../app/persistence/mongo.py) s'appuie sur [`mongo_transactions.py`](../app/persistence/mongo_transactions.py), [`mongo_model.py`](../app/persistence/mongo_model.py) et [`mongo_maintenance.py`](../app/persistence/mongo_maintenance.py).

## 3. Séparation entre contrat legacy JSON académique et contrat Enterprise

Les deux contrats coexistent dans le même dépôt sans se confondre au runtime. Le mode Enterprise est **désactivé par défaut** (`ENTERPRISE_ENABLED` différent de `true`).

| Critère | Contrat legacy JSON académique (RT0705) | Contrat Enterprise (JSON v2 ou MongoDB) |
|---|---|---|
| Activation | Par défaut (`ENTERPRISE_ENABLED` absent ou `false`) | Opt-in explicite : `ENTERPRISE_ENABLED=true` + clé `AUTH_THROTTLE_KEY_FILE` (≥ 32 octets) |
| Authentification & rôles | Aucune | Bearer opaque SHA-256, mots de passe Argon2id, rôles `member`, `manager`, `admin` |
| Préfixe et surface HTTP | `/health`, `/api/films`, `/api/films/<id>` (6 opérations) | `/health` + 34 chemins / 48 opérations sous `/api/v1/*` ([openapi-v1.json](openapi-v1.json)) |
| Modèle métier | Plat : un film embarque directement un unique champ `support` | Séparé : œuvre (`movie`), éditions physiques (`editions`), support (`support`), exemplaires (`copy`), comptes, sessions, collections privées, prêts, réservations, audit, reçus |
| Moteur de stockage | Fichier JSON unique (`DATA_FILE`, défaut `/data/films.json`) | Un seul moteur exclusif : `STORAGE_BACKEND=json` (`ENTERPRISE_DATA_FILE`) **ou** `STORAGE_BACKEND=mongodb` (`MONGODB_DATABASE` + `MONGODB_URI_FILE`) |
| Initialisation | Création automatique `{"films": []}` si le fichier est absent ; fichier corrompu → `503` sans écrasement | Aucune création silencieuse : fichier v2 initialisé/migré ou base MongoDB préprovisionnée explicitement |
| Concurrence | Verrou interprocessus `portalocker` + écriture temporaire + `fsync` + `os.replace` | `If-Match` / `_etag` + `Idempotency-Key` + UoW verrouillée (JSON v2) ou transactions MongoDB sérialisées par coordinateur |
| Comportement en mode Enterprise | Mutations `/api/films*` refusées (`403 legacy_write_disabled`) ; lectures `GET`/`HEAD` conservées sur `DATA_FILE` en mode JSON, refusées (`410 legacy_unavailable`) en mode MongoDB | Routes `/api/v1/*` absentes lorsque `ENTERPRISE_ENABLED` n'est pas `true` |

### 3.1 Contrat legacy JSON académique (RT0705)

Implémenté directement dans [`app/__init__.py`](../app/__init__.py), [`app/repository.py`](../app/repository.py) et [`app/validation.py`](../app/validation.py), il préserve le socle pédagogique RT0705 :

- **Routes** : `GET /health`, `GET /api/films?q=...&support=...`, `GET /api/films/<id>`, `POST /api/films`, `PUT /api/films/<id>`, `DELETE /api/films/<id>`.
- **Validation** : objet JSON strict (≤ 64 Kio, clés dupliquées et `NaN`/`Infinity` rejetés, champs inconnus refusés) portant `titre` (1–200), `annee` (entier 1888–2100), `realisateur` (1–120), `acteurs` (0–30 chaînes de 1–120 caractères), `support` (`numerique`, `dvd`, `blu-ray`, `vhs`, `autre`) et `synopsis` facultatif (0–4000). L'API génère l'UUID `id`.
- **Erreurs** : format homogène `{"error": {"code": "...", "message": "...", "fields": {...}}}` (`400`, `404`, `405`, `413`, `415`, `422`, `500`, `503`), sans fuite de secret.

### 3.2 Contrat Enterprise (JSON v2 ou MongoDB)

L'ensemble des 34 chemins et 48 opérations déclarés dans [`docs/openapi-v1.json`](openapi-v1.json) s'appuie sur le **même code de services métier**, quel que soit le moteur sélectionné (`STORAGE_BACKEND=json` ou `STORAGE_BACKEND=mongodb`) :

- **Comptes, sessions et admission** ([auth-contract.md](auth-contract.md), [auth-admission.md](auth-admission.md), [account-services.md](account-services.md)) : `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `POST /api/v1/auth/logout`, `GET`/`PATCH /api/v1/me`, `PUT /api/v1/me/password`, `GET /api/v1/users`, `GET`/`PATCH /api/v1/users/{id}`.
- **Catalogue, éditions, exemplaires et inventaire** ([catalogue-v1-contract.md](catalogue-v1-contract.md), [public-catalogue-service.md](public-catalogue-service.md)) : `GET`/`POST /api/v1/movies`, `GET`/`PUT`/`DELETE /api/v1/movies/{id}`, `GET`/`POST /api/v1/copies`, `GET`/`PUT`/`DELETE /api/v1/copies/{id}`, `GET /api/v1/inventory/movies/{movie_id}`, `GET /api/v1/inventory/lookup`.
- **Collections privées et audit minimal** ([collections-contract.md](collections-contract.md), [personal-service.md](personal-service.md)) : `GET`/`POST /api/v1/collections`, `GET`/`POST /api/v1/collections/shelves`, `GET`/`PUT`/`DELETE /api/v1/collections/{id}`, `GET /api/v1/audit-events`.
- **Circulation (prêts, disponibilité, réservations)** ([lending-contract.md](lending-contract.md), [reservations.md](reservations.md), [circulation-service.md](circulation-service.md)) : `POST`/`GET /api/v1/loans`, `GET /api/v1/loans/{id}`, `POST /api/v1/loans/{id}/approve`, `/return`, `/cancel`, `GET /api/v1/loans/{id}/options`, `GET /api/v1/availability`, `POST`/`GET /api/v1/reservations`, `GET /api/v1/reservations/{id}`, `POST /api/v1/reservations/{id}/cancel`.
- **Import / export catalogue** ([import-export-contract.md](import-export-contract.md)) : `POST /api/v1/catalogue/import`, `GET /api/v1/catalogue/export`.
- **Statistiques et recommandations** ([insights-contract.md](insights-contract.md)) : `GET /api/v1/statistics`, `GET /api/v1/recommendations`.
- **Métadonnées Wikidata/Commons et affiches** ([metadata-contract.md](metadata-contract.md)) : `GET /api/v1/metadata/search`, `GET /api/v1/metadata/{identity}`, `GET /api/v1/posters`.

La sélection du moteur est **mutuellement exclusive** ([`app/persistence/factory.py`](../app/persistence/factory.py)) : en mode MongoDB, `ENTERPRISE_DATA_FILE` doit être retiré ; en mode JSON, `MONGODB_URI_FILE` et `MONGODB_DATABASE` doivent être absents. Une panne MongoDB répond `503` sans jamais basculer silencieusement vers JSON.

## 4. Modèle de données : séparation Œuvre / Édition / Support / Exemplaire

Contrairement au modèle legacy qui fusionne l'œuvre et un unique support dans un même objet, le modèle Enterprise ([`schemas/catalogue-v2.schema.json`](../schemas/catalogue-v2.schema.json), [`app/edition_model.py`](../app/edition_model.py), [`app/services/catalogue_model.py`](../app/services/catalogue_model.py)) sépare quatre notions complémentaires :

```mermaid
erDiagram
    MOVIE ||--o{ PHYSICAL_EDITION : "editions (0..40, embarquées)"
    MOVIE ||--o{ COPY : "possède (movie_id immuable)"
    PHYSICAL_EDITION |o--o{ COPY : "qualifie (edition_id optionnel, même œuvre + même support)"
    MOVIE ||--o{ RESERVATION : "file FIFO sur l'œuvre"
    MOVIE ||--o{ COLLECTION_ENTRY : "référencée par"
    MOVIE ||--o{ LOAN : "demande sur l'œuvre"
    COPY |o--o{ LOAN : "attribuée à l'approbation (copy_id)"
    USER ||--o{ LOAN : "emprunteur"
    USER ||--o{ RESERVATION : "demandeur"
    USER ||--o{ COLLECTION_ENTRY : "propriétaire privé"
    LOAN |o--o| RESERVATION : "fulfilled via loan_id"

    MOVIE {
        uuid id PK
        string title
        int year
        string director
        array actors
        string synopsis
        array genres
        object external_source
    }

    PHYSICAL_EDITION {
        uuid id PK
        string label
        enum support "dvd | blu-ray | vhs | autre"
        string publisher
        int publication_year
        string ean "EAN-13 contrôlé"
    }

    COPY {
        uuid id PK
        uuid movie_id FK
        uuid edition_id FK "nullable"
        enum support "numerique | dvd | blu-ray | vhs | autre"
        string location
        enum condition "unknown | good | damaged"
    }
```

### Règles de chaque niveau

1. **Œuvre (`movie`)** :
   - Porte l'identité intellectuelle partagée : `id` (UUID canonique), `title` (1–200), `year` (1888–2100), `director` (1–120), `actors` (0–30), `synopsis` (0–4000), `genres` (0–30 distincts sans casse), `external_source` facultatif (`{qid, revision, retrieved_at}` ou `null`).
   - Clé naturelle de détection des doublons : `(title, year, director)` normalisés.
   - Une œuvre peut exister sans exemplaire. Les **collections privées** et les **réservations** portent sur l'œuvre, jamais sur un exemplaire particulier. Toute référence (exemplaire, collection, prêt ou réservation historique) bloque la suppression de l'œuvre (`409 referenced`).
2. **Édition physique (`PhysicalEdition` dans `movie.editions`)** :
   - Décrit jusqu'à **40 éditions commerciales physiques** rattachées à l'œuvre : `id` (UUID), `label` (1–160), `support` parmi les seuls supports physiques (`dvd`, `blu-ray`, `vhs`, `autre` — jamais `numerique`), et attributs facultatifs `publisher` (1–160), `publication_year` (1888–2100) et `ean` (code EAN-13 à 13 chiffres dont la clé de contrôle est validée côté serveur par [`app/edition_model.py`](../app/edition_model.py)).
   - Une édition référencée par au moins un exemplaire ne peut pas être supprimée ni changer de support lors d'un `PUT /api/v1/movies/{id}` (`409 edition_referenced`).
   - En MongoDB, `editions.ean` est indexé (`movie_edition_ean`, non unique car un coffret ou plusieurs fiches peuvent partager un EAN).
3. **Support (`support`)** :
   - Vocabulaire fermé à cinq valeurs : `numerique`, `dvd`, `blu-ray`, `vhs`, `autre`.
   - Joue trois rôles distincts et non confondus : format technique d'un exemplaire du stock partagé (`copy.support`), format physique d'une édition (`edition.support`, hors `numerique`), et supports déclarés par un membre dans son espace privé `owned` (`collection.supports`, qui ne comptent jamais dans le stock prêté).
   - Sert aux projections publiques (`copy_summaries`, `GET /api/v1/movies?include=availability-by-support`) et de gestion (`operations.stock_by_support`).
4. **Exemplaire (`copy`)** :
   - Représente une unité individuelle du stock partagé : `id` (UUID), `movie_id` (immuable après création), `support`, `location` (0–200), `condition` (`unknown`, `good`, `damaged`) et `edition_id` facultatif.
   - Si `edition_id` est renseigné, le serveur vérifie dans la transaction que cette édition appartient bien à `movie_id` **et** porte exactement le même `support` (`422 edition_mismatch`).
   - Identification opérationnelle (gestionnaire/admin, `Cache-Control: no-store`) :
     - `GET /api/v1/inventory/movies/{movie_id}` : œuvre, liste des copies et état du stock (`total`, `loaned`, `free`, `reserved`, `available`, `free_copy_ids`, `loaned_copy_ids`) au même instantané, sans exposer d'emprunteur ni d'identifiant de prêt.
     - `GET /api/v1/inventory/lookup?code=...` : accepte un UUID de copie, un QR `CINEVAULT:COPY:<UUID>` (renvoie `kind: "copy"`, la copie, l'œuvre, son édition éventuelle, `state` parmi `on_shelf`/`on_loan`/`damaged`, `active_loan_id`, `work_waiting`, `work_available`) ou un EAN-13 valide (renvoie `kind: "edition"`, correspondances paginées par curseur `after` sur 10 œuvres par page).
   - Un exemplaire `damaged` reste compté dans `total`, jamais dans `free`. Un historique de prêt bloque définitivement sa suppression (`409 referenced`).

### Représentation JSON v2 vs représentation MongoDB

| Aspect | Stockage JSON v2 ([`catalogue-v2.schema.json`](../schemas/catalogue-v2.schema.json)) | Stockage MongoDB ([`mongo_model.py`](../app/persistence/mongo_model.py), [`mongo_maintenance.py`](../app/persistence/mongo_maintenance.py)) |
|---|---|---|
| Structure racine | Un document JSON : `schema_version: 2`, `revision`, et 10 tableaux (`users`, `sessions`, `auth_attempts`, `idempotency_records`, `movies`, `copies`, `collections`, `loans`, `reservations`, `audit_events`) | **12 collections** : 10 collections métier (`collections` renommée en `collection_entries`) + 2 collections auxiliaires (`coordination`, `entity_ids`) |
| Identifiants | Champ `id` (UUID chaîne) ou `key` (HMAC SHA-256 pour `auth_attempts`) | `_id` stocké comme chaîne canonique (UUID ou HMAC) ; aucun `ObjectId` implicite ; `id`/`key` reconstruits au décodage |
| Types numériques et dates | Entiers JSON stricts (booléens refusés) ; horodatages en secondes UTC Unix | Tous les entiers persistés en **BSON `Int64`** (`[-2^63, 2^63-1]`) ; refus de `Int32`, `float`, `datetime` ; aucun TTL asynchrone MongoDB |
| Champs techniques internes | Aucun dans le document JSON | `movies`: `title_key`, `director_key`, `search_key`, `genre_keys` ; `collection_entries`: `list_name_key` ; `audit_events`: `_ordinal` (`Int64` positif) — tous vérifiés et retirés au décodage |
| Garde-fous d'intégrité | `validate_document` vérifie l'intégralité du document avant remplacement atomique | Validateurs `$jsonSchema` stricts (`validationAction: "error"`) + **29 index secondaires déclarés** (+ 12 index `_id` automatiques) + contrôles ciblés en transaction |
| Transfert catalogue | Export/import JSON (`format_version: 1`) et CSV (11 colonnes historiques, +`external_source`, ou +`external_source,editions,edition_id`) | Même service `CatalogueTransferService`, tri canonique par UUID, aucune donnée privée ni compte exporté |

## 5. Parcours de circulation : prêts, réservations FIFO et disponibilité

La circulation est portée par [`CirculationService`](../app/services/circulation.py) sur les deux moteurs ([circulation-service.md](circulation-service.md), [lending-contract.md](lending-contract.md), [reservations.md](reservations.md)).

### 5.1 États des prêts et des réservations

```mermaid
stateDiagram-v2
    state "Prêt (Loan)" as LoanSM {
        [*] --> pending : POST /api/v1/loans (membre, movie_id)
        pending --> active : POST /loans/{id}/approve (manager/admin, If-Match, copy_id, due_at)
        pending --> cancelled : POST /loans/{id}/cancel (propriétaire ou gestion, If-Match)
        active --> returned : POST /loans/{id}/return (manager/admin, If-Match)
        cancelled --> [*]
        returned --> [*]
    }

    state "Réservation (Reservation)" as ResSM {
        [*] --> waiting : POST /api/v1/reservations (available == 0, sequence = revision, +14 j)
        waiting --> fulfilled : Atomique lors de approve sur la tête de file (loan_id lié)
        waiting --> cancelled : POST /reservations/{id}/cancel ou désactivation du compte
        waiting --> expired : Maintenance UoW (expires_at <= now, actor_id = null)
        fulfilled --> [*]
        cancelled --> [*]
        expired --> [*]
    }
```

### 5.2 Flux d'approbation avec contrôle FIFO et disponibilité

```mermaid
flowchart TD
    Req["POST /api/v1/loans/{id}/approve (If-Match, copy_id, due_at)"] --> Auth["1. Authentification + rôle manager/admin dans l'UoW"]
    Auth --> Maint["2. Clôture globale des réservations waiting expirées (lots <= 500, ordre sequence croissant)"]
    Maint --> CheckLoan["3. Vérification prêt pending, ETag If-Match, bénéficiaire actif, < 5 prêts actifs"]
    CheckLoan --> CheckPayload["4. Décodage corps borné (copy_id, due_at entier futur <= 90 j)"]
    CheckPayload --> CheckCopy["5. Copie du même film, condition != damaged, aucun prêt actif"]
    CheckCopy --> FIFO{"6. Priorité FIFO sur l'œuvre"}
    FIFO -->|"Bénéficiaire en file mais pas en tête"| Refusal["409 Conflit de priorité"]
    FIFO -->|"Bénéficiaire hors file et free <= reserved"| Refusal
    FIFO -->|"Tête de file"| Fulfill["Remplir la réservation (fulfilled + loan_id) + audit reservation.fulfilled"]
    FIFO -->|"Hors file sur surplus (free > reserved)"| Activate["Activer le prêt (active, copy_id, approved_at, due_at) + audit loan.approved"]
    Fulfill --> Activate
    Activate --> Commit["Commit unique (UoW JSON v2 ou transaction MongoDB)"]
```

### Règles structurantes de la circulation

- **Disponibilité publique** (`GET /api/v1/availability?movie_id=...`) :
  - `total` = toutes les copies (y compris `damaged`) ; `loaned` = copies avec prêt `active` ; `free` = copies non `damaged` et non `active` ; `reserved` = réservations `waiting` dont `expires_at > now` ; `available = max(0, free - reserved)`.
  - `include=copy-stock` ajoute `free_copy_ids` (copies libres avant déduction de la file) ; sur `GET /api/v1/movies`, `include=availability-by-support` borne chaque support par ses copies libres **et** par la capacité restante de l'œuvre après file (les valeurs par support ne s'additionnent donc pas).
- **Quotas et délais** :
  - Par membre : au plus **10** demandes `pending`, **5** prêts `active`, **10** réservations `waiting` ; au plus **1** prêt ouvert (`pending`/`active`) et **1** attente `waiting` par couple `(membre, œuvre)`.
  - `due_at` est un entier Unix strict (booléen refusé), futur et au plus **90 jours** après `approved_at`. Le retard est dérivé (`status == "active" and due_at < now`), sans statut stocké supplémentaire.
  - Une réservation expire après **14 jours** et reçoit `sequence = work.revision`, strictement croissante et indépendante de la précision d'horloge.
- **Sémantique transactionnelle des expirations et des refus** :
  - Les endpoints réservations ainsi que `approve` et `options` clôturent les attentes échues dans la même UoW (ordre `sequence` croissant en v2, `actor_id = null`). Les `GET` de disponibilité ignorent les attentes échues sans écrire ; les `GET` prêts et les retours ne déclenchent pas cette maintenance.
  - Un **refus métier retourné normalement** (ex. `404` ou `412` après expiration) peut committer les expirations déjà constatées. Une **exception de corps** (`400`/`413`/`415`/`422`) annule intégralement la transaction, y compris ces expirations et le `touch` de session.
- **Concurrence optimiste et idempotence** ([idempotency.md](idempotency.md)) :
  - Toute transition (`approve`, `return`, `cancel`) et toute modification/suppression d'entité exige `If-Match` avec l'`_etag` SHA-256 canonique de l'entité (`428` si absent, `412` si périmé).
  - Les créations `POST /api/v1/copies` (`copy.create`), `POST /api/v1/loans` (`loan.request`) et `POST /api/v1/reservations` (`reservation.create`) acceptent un en-tête `Idempotency-Key` facultatif (16–128 caractères `[A-Za-z0-9_-]`) ; `POST /api/v1/catalogue/import` (`catalog.import`) l'exige (`428` si absent). Le namespace `(actor_id, key_hash)` est commun, valable **24 heures** dans la limite de **10 000** reçus : même clé et même corps rejouent la réponse initiale avec `Idempotency-Replayed: true` ; autre contenu ou autre opération renvoie `409`. Aucun historique de prêt ou de réservation n'est supprimable.

## 6. Transactions, unité de travail et moteurs de persistance

### 6.1 Contrats communs

- **`Persistence.query` vs `Persistence.run`** ([persistence-uow.md](persistence-uow.md), [authorization-preflight.md](authorization-preflight.md)) :
  - Les précontrôles avant parsing (`authenticated_query`) s'exécutent dans `Persistence.query`, en lecture seule, sans incrémenter la révision ni modifier `last_seen`. Les rejets `400`/`412`/`422`/`428` avant commande ne produisent aucune écriture.
  - Les mutations s'exécutent dans `Persistence.run`, relisent compte/session, droits, versions et invariants dans la transaction finale, et mettent à jour la session, l'audit et les reçus atomiquement.
  - Les appels externes Wikimedia/Commons s'exécutent **hors transaction**, entre deux vérifications d'autorisation ; une révocation survenue pendant l'appel réseau entraîne un `401` sans mutation ([metadata-contract.md](metadata-contract.md)).
- **Garde d'exécution** (`app/persistence/execution.py`) :
  - Interdit les callbacks asynchrones, générateurs, itérateurs, futures et toute imbrication sur une même instance `Persistence`. Les UUID, horodatages et namespaces d'audit (UUIDv5 déterministe pour les expirations en lot) sont préparés **avant** le callback afin que les reprises transactionnelles restent idempotentes et déterministes.

### 6.2 Moteur JSON v2 (`V2Store` / `JsonPersistence`)

- Verrou interprocessus exclusif via `portalocker` sur `<ENTERPRISE_DATA_FILE>.lock` (timeout 10 s).
- `transact(mutation)` lit et valide le document courant, exécute le callback métier, incrémente `revision` de 1, revalide intégralement le document (`validate_document` : UTF-8, UUID uniques, clés étrangères, transitions, quotas, reçus, audit ≤ 2 000), puis écrit un fichier temporaire dans le même répertoire, appelle `fsync`, remplace atomiquement via `os.replace` et synchronise le répertoire parent sous POSIX.
- Les créations sans écrasement (`initialize`, `snapshot`, `restore`, `promote_candidate`, `recovery restore`) utilisent un lien physique (`os.link`) et échouent si la cible existe déjà.

### 6.3 Moteur MongoDB (`MongoPersistence` / `TransactionRunner`)

- Chaque worker Gunicorn instancie son propre `MongoClient` (lancer Gunicorn **sans `--preload`**) et le ferme à l'arrêt. Le processus propriétaire est vérifié (`_owner_pid == getpid()`).
- **Sérialisation par coordinateur** : toute commande d'écriture commence par `coordination.find_one_and_update({"_id": "business", "revision": {"$lt": INT64_MAX}}, {"$inc": {"revision": 1}})` dans la session transactionnelle. Ce point de contention volontaire sérialise les commandes métier pour garantir les quotas globaux, l'ordre des ordinaux d'audit (`_ordinal`) et la priorité FIFO entre processus.
- **Options transactionnelles** ([`app/persistence/mongo_transactions.py`](../app/persistence/mongo_transactions.py)) :
  - `ReadConcern("snapshot")`, `WriteConcern("majority", wtimeout=5000)`, `ReadPreference.PRIMARY`.
  - Fenêtre CSOT par défaut : **10 secondes** (`timeout_seconds=10`).
  - Reprises de corps sur `TransientTransactionError` : jusqu'à **64 tentatives** (`max_attempts=64`), avec backoff exponentiel et jitter uniforme complet (`20 ms → 40 → 80 → 160 → 320 → 500 ms` max, tronqué au temps restant).
  - Reprises du même commit sur `UnknownTransactionCommitResult` : jusqu'à **5 tentatives** (`max_commit_attempts=5`, pauses ≤ 20 ms), sans réexécuter le callback métier.
  - Les erreurs driver, URI et détails internes ne traversent jamais la frontière HTTP : elles deviennent `503` (`storage_unavailable` ou `commit_unknown`). En cas de `commit_unknown`, le client doit vérifier l'état par `GET` (ou réessayer manuellement avec la même `Idempotency-Key` et le même corps pour les créations à clé).
- **Moindre privilège** : l'identité applicative dispose uniquement des opérations de données (`find`, `insert`, `update`, `remove`) sur la base applicative et n'exécute jamais de DDL (`createCollection`, `createIndex`, `collMod`).

## 7. Configuration, fichiers techniques et outillage opérateur

### Variables d'environnement et fichiers (sans valeur secrète)

| Variable | Mode | Rôle et consignes |
|---|---|---|
| `DATA_FILE` | Legacy / Enterprise JSON | Chemin du catalogue pédagogique (défaut `/data/films.json`). Volume persistant inscriptible par UID/GID 10001. |
| `ENTERPRISE_ENABLED` | Enterprise | `true` pour activer `/api/v1/*` et verrouiller les mutations legacy. |
| `STORAGE_BACKEND` | Enterprise | `json` (défaut) ou `mongodb`. Sélection exclusive au démarrage. |
| `AUTH_THROTTLE_KEY_FILE` | Enterprise | **Requis.** Fichier privé (≥ 32 octets) pour les clés HMAC des compteurs de connexion, changement de mot de passe et admission. |
| `ENTERPRISE_DATA_FILE` | Enterprise JSON | **Requis en JSON**, **interdit en MongoDB**. Chemin d'un document v2 déjà initialisé ou migré. |
| `MONGODB_DATABASE` | Enterprise MongoDB | **Requis en MongoDB**, **interdit en JSON**. Nom de base `[a-z][a-z0-9_]{0,62}` hors `admin`, `config`, `local`. |
| `MONGODB_URI_FILE` | Enterprise MongoDB | **Requis en MongoDB**, **interdit en JSON**. Fichier privé monté en lecture seule (UID 10001) contenant une URI `mongodb://` avec utilisateur, mot de passe, `authSource`, `authMechanism=SCRAM-SHA-256`, `replicaSet`, `tls=true` obligatoire hors loopback `directConnection=true`, et `tlsCAFile` optionnel. |
| `REGISTRATION_ADMISSION_FILE` | Enterprise | État technique dérivé d'admission pré-Argon2 (fenêtre 60 s : 20/source, 60 global, verrou non bloquant 1 calcul à la fois). Par défaut `<ENTERPRISE_DATA_FILE>.registration.json` en JSON ; **obligatoire** en MongoDB. |
| `CLIENT_CONTEXT_KEY_FILE` | Enterprise (avec web) | Clé dédiée (≥ 32 octets) partagée uniquement entre `cinevault-web` et `cinevault-api` pour vérifier `X-CineVault-Client-IP/Time/Signature` (±30 s). |
| `CLIENT_CONTEXT_REQUIRED` | Enterprise (avec web) | `true` pour exiger le contexte client signé sur `POST /api/v1/auth/login` et `POST /api/v1/auth/register`. |
| `METADATA_ENABLED` | Enterprise (opt-in) | `true` pour activer le client Wikidata/Commons (défaut `false`). |
| `WIKIMEDIA_USER_AGENT` | Si `METADATA_ENABLED=true` | Chaîne ASCII (20–200 caractères) contenant une URL de contact `https://` réelle, sans secret. |
| `METADATA_CACHE_FILE` | Si `METADATA_ENABLED=true` | Cache JSON jetable (max 100 entrées, 24 h frais / 7 j secours, quota 20 appels/min). Défaut `metadata-cache.json` à côté d'`ENTERPRISE_DATA_FILE` en JSON ; **obligatoire** en MongoDB. |
| `CINEVAULT_MIGRATION_MONGODB_URI` | CLI `app.migrate_backends` | Injectée uniquement au processus opérateur de migration (mêmes règles d'URI que le runtime), jamais committée ni conservée dans l'historique shell. |

L'application vérifie au démarrage ([`protected_file_paths`](../app/persistence/factory.py)) que `REGISTRATION_ADMISSION_FILE`, `METADATA_CACHE_FILE`, les fichiers métier, les fichiers secrets et leurs verrous `.lock` sont strictement distincts.

### Commandes opérateur et maintenance réellement présentes

- **Premier administrateur** ([`app/bootstrap.py`](../app/bootstrap.py)) : saisie interactive masquée obligatoire, refus des pipes et arguments contenant un secret.
  - JSON : `python -m app.bootstrap --store <chemin>`
  - MongoDB : `python -m app.bootstrap --storage-backend mongodb --mongo-uri-file <chemin> --mongo-database <nom>`
- **Migration legacy → JSON v2** ([`app/migrate_v2.py`](../app/migrate_v2.py)) : fonctions `create_candidate` et `promote_candidate` hors ligne après arrêt complet des écrivains et vérification SHA-256.
- **Provisionnement et migration MongoDB** ([`app/persistence/mongo_maintenance.py`](../app/persistence/mongo_maintenance.py), [`app/migrate_backends.py`](../app/migrate_backends.py), [mongodb-migration.md](mongodb-migration.md)) :
  - `provision(database)` depuis une identité de maintenance dédiée (crée collections/validateurs/index manquants sans `collMod` implicite).
  - `python -m app.migrate_backends inspect-json | apply-forward | reconcile-forward | inspect-mongo | apply-reverse | expand-edition-validators | expand-collection-name-validator ...` (code de sortie `3` en cas de `commit_outcome_unknown` → réconciliation lecture seule).
- **Reprise contrôlée avec quarantaine** ([`app/recovery.py`](../app/recovery.py), [`app/recover_mongo.py`](../app/recover_mongo.py), [recovery.md](recovery.md)) :
  - JSON : `python -m app.recovery restore --snapshot <archive> --target <cible_absente> --sha256 <empreinte>` (option `--retain-verified-admin` à capacité maximale de 10 000 comptes) et `python -m app.recovery reset-password ...`.
  - MongoDB : `python -m app.recover_mongo inspect-source | apply | reconcile ...` avec deux fichiers URI et deux identités distinctes (lecteur source / écrivain cible), plus `app.recovery reset-password --storage-backend mongodb ...`.
- **Conteneur runtime** ([`Dockerfile`](../Dockerfile), [runtime.md](runtime.md)) : image multi-étapes basée sur `python:3.13-alpine` et `alpine:3.24` fixées au digest, compilation hors réseau de PyMongo 4.19.0 pur Python (`NO_EXT=1`), suppression du module `sqlite3`, verrous SHA-256 sous `docker/python-runtime.txt`, `docker/mongodb/` et `docker/alpine-runtime/`, exécution en UID/GID `10001`, port `8000` et `HEALTHCHECK` sur `/health`.

## 8. Stratégie de tests, vérification et preuves

Les environnements de test (`requirements-dev.txt`) et de qualité (`requirements-quality.txt`) sont volontairement séparés ([quality.md](quality.md)).

- **Contrôles statiques, contrat et dépendances** (venv qualité) : `ruff check .`, `ruff format --check .`, `python scripts/check_docs.py` (liens Markdown locaux, UTF-8, schémas/exemples), `python -m openapi_spec_validator docs/openapi-v1.json`, `python scripts/audit_dependencies.py`, `python scripts/check_lock.py requirements-quality.txt`, `python -m pip check`.
- **Tests fonctionnels, concurrence et contrats** (venv test) : `python scripts/check_lock.py requirements.txt requirements-dev.txt`, `python -m pytest -q -W error` (dont courses multiprocessus JSON, contrats de services partagés, cohérence `url_map` Flask / OpenAPI, intégrité référentielle et rollbacks).
- **Propriétés générées et mutations ciblées** ([property-testing.md](property-testing.md), `.github/workflows/property-testing.yml`) :
  - `python -m pytest -q tests/properties -W error --hypothesis-show-statistics --junitxml=reports/property-tests.xml` (collections privées, idempotence exemplaires, précontrôle HTTP, BSON, limites, circulation FIFO/quotas/reçus).
  - Exports déterministes de corpus sans Hypothesis pour rejeu natif (`tests/properties/export_corpus.py`, `tests/properties/export_circulation_corpus.py`).
  - Expériences de mutation nommées dans un export Git immuable hors checkout : `tests/properties/mutation_gate.py` (12 défauts P1–P3) et `tests/properties/circulation_mutation_gate.py` (4 défauts P4).
- **Contrôle image et gate MongoDB natif** (Linux avec Docker) :
  - `python scripts/check_image.py --image cinevault-api:local-audit` (construction, UID 10001, `HEALTHCHECK`, sonde PyMongo pur Python, archive immuable, scan Grype seuil High/Critical).
  - `python scripts/check_mongodb.py` (et option `--circulation-corpus`) sur replica set MongoDB jetable authentifié avec nettoyage vérifié.
- **Reçus natifs datés** : conservés sous `docs/evidence/` (par exemple [reçu P4 natif](evidence/property-p4-native-20261114.json), [reçu C4 circulation](evidence/circulation-c4-native.json), [reçu C5 comptes](evidence/account-services-native-20261120.json), [reçu P5 migration/CLI](evidence/mongodb-p5-operator-native-20261120.json), [reçu services lecture](evidence/read-services-native-20261120.json), [reçu transfert](evidence/catalogue-transfer-native-20261121.json), [reçu TLS 1.3](evidence/mongodb-tls-native-20261121.json), [reçu quarantaine MongoDB](evidence/mongodb-quarantine-native-20261121.json)). Ces reçus qualifient chacun leur révision et leur périmètre exacts ; ils ne remplacent pas une exécution CI GitHub Actions récente.

## 9. Limites architecturales connues

- **Transport et réseau** : aucun TLS intégré ; la confidentialité entre navigateur, `cinevault-web` et `cinevault-api` dépend du déploiement `cinevault-infra`.
- **Scalabilité et haute disponibilité** :
  - En mode JSON (legacy et v2), **une seule réplique API** sur un **unique volume local** est prise en charge ; aucune réplication ni bascule automatique.
  - En mode MongoDB, le coordinateur global sérialise les transactions d'écriture (limite le débit sous forte contention ; un budget de 10 s peut être épuisé et renvoyer `503`). Les campagnes natives sur replica set à un membre ne démontrent ni redondance physique ni charge de production.
- **Capacité et volumes** :
  - JSON v2 applique des plafonds fixes de **10 000** éléments pour `users`, `sessions`, `auth_attempts`, `idempotency_records`, `collections`, `loans` et `reservations`. MongoDB n'impose pas ce cap physique de 10 000 sur les collections métier, mais l'admission équitable de capacité par membre (constat CWE-770) reste un chantier ouvert.
  - `GET /api/v1/copies` n'est pas paginé (contrat historique conservé).
  - La recherche par sous-chaîne littérale `q` en MongoDB utilise une expression régulière échappée pouvant entraîner un `COLLSCAN` (pas de recherche plein texte indexée revendiquée).
  - L'import catalogue est borné à 1 Mio décodé, 1 000 films et 5 000 exemplaires par lot (enveloppe JSON HTTP 8 Mio) ; un export complet plus grand doit être découpé manuellement avant réimport.
- **Audit et reprise** :
  - Le journal d'audit interne conserve les **2 000** derniers événements métier (rétention circulaire explicite, distincte d'un archivage réglementaire ou d'un journal complet des échecs d'authentification).
  - Une erreur après remplacement/lien fichier mais avant synchronisation du répertoire, ou un `503 commit_unknown` en MongoDB, laisse l'issue incertaine : ne jamais réessayer automatiquement une mutation sans réconciliation préalable.
  - Les sauvegardes Enterprise contiennent des hachages Argon2id et des empreintes de sessions ; leur protection et l'authenticité des empreintes SHA-256 relèvent de l'exploitation.
- **Recommandations et métadonnées externes** :
  - Les recommandations (`content-rules-v1`) sont des scores additifs déterministes sans apprentissage automatique ni validation par étude utilisateur.
  - Les métadonnées Wikidata/Commons sont opt-in, soumises à quota partagé (20 appels/min) et à un cache jetable ; les mentions de licence reflètent ce qui est déclaré sur Commons sans garantie juridique universelle.
- **Build conteneur et validations restantes** :
  - Malgré les digests et verrous SHA-256, la reproductibilité bit à bit de l'image Docker suppose les mêmes sources et la même version de BuildKit ; tout avis critique/élevé Grype (comme le contrôle OpenSSL/Alpine documenté dans [runtime.md](runtime.md)) bloque la distribution jusqu'à mise à jour validée.
  - Les contrôles navigateur complets de bout en bout, le déploiement distribué inter-VM/Swarm et l'audit indépendant final restent distincts de la documentation et des preuves locales de ce dépôt.
