"""Private collection shelf and persisted empty-list contracts."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from jsonschema import Draft202012Validator
from test_copy_service import NOW, seed
from test_enterprise_auth import account
from test_enterprise_auth import enterprise as enterprise

from app.storage_v2 import V2Store

SHELVES = "/api/v1/collections/shelves"


def test_empty_list_is_created_without_a_film_and_visible_only_to_its_owner(enterprise):
    client, path = enterprise
    _, owner = account(client, "banc_owner")
    _, other = account(client, "banc_other", "manager", path)
    assert client.get(SHELVES).status_code == 401
    assert client.post(SHELVES, json={"name": "Répertoire privé"}).status_code == 401
    created = client.post(SHELVES, headers=owner, json={"name": "Répertoire privé"})
    assert created.status_code == 201 and created.json["name"] == "Répertoire privé"
    assert client.post(SHELVES, headers=owner, json={"name": "RÉPERTOIRE PRIVÉ"}).status_code == 200
    assert client.post(SHELVES, headers=owner, json={"name": "   "}).status_code == 422
    before = V2Store(path).read()
    owned = client.get(SHELVES, headers=owner)
    assert owned.status_code == 200 and owned.headers["Cache-Control"] == "no-store"
    assert owned.json["custom"] == [
        {"name": "Répertoire privé", "kind": "custom", "count": 0, "film_ids": []}
    ]
    assert owned.json["movies"] == {}
    assert V2Store(path).read() == before
    assert client.get(SHELVES, headers=other).json["custom"] == []
    profile = client.get("/api/v1/me", headers=owner)
    assert b"collection_names" not in profile.data and b"pertoire priv" not in profile.data
    assert (
        client.get(
            SHELVES, headers=other, query_string={"owner_id": profile.json["id"]}
        ).status_code
        == 422
    )
    assert client.get(SHELVES, headers=owner, query_string={"limit": 25}).status_code == 422
    assert (
        client.get(SHELVES, headers=owner, query_string=[("offset", 1), ("offset", 2)]).status_code
        == 422
    )
    assert V2Store(path).read()["collections"] == []
    document = V2Store(path).read()
    root = Path(__file__).resolve().parents[1]
    schema = json.loads((root / "schemas" / "catalogue-v2.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(document)
    spec = json.loads((root / "docs" / "openapi-v1.json").read_text(encoding="utf-8"))
    for response, name in ((owned, "CollectionShelves"), (created, "CollectionShelfName")):
        Draft202012Validator(
            {"$ref": f"#/components/schemas/{name}", "components": spec["components"]}
        ).validate(response.json)


def exercise_shelves(backend):
    from app.services.personal import PersonalCollectionService

    users, film = seed(backend, movie_title="Œuvre du banc des jaquettes")
    owner, other = (users[role][1] for role in ("member", "manager"))
    personal = PersonalCollectionService(backend)
    extra = [str(uuid4()) for _ in range(6)]

    def add_films(work):
        for index, identity in enumerate(extra):
            work.catalogue.insert_movie(
                {**film, "id": identity, "title": f"Affiche de test {index}"}
            )

    backend.run(add_films)
    assert personal.declare_shelf(owner, "Dossier A", timestamp=NOW).status == 201
    legacy = personal.create(
        owner, {"kind": "custom", "movie_id": film["id"], "list_name": "Archives"}, timestamp=NOW
    )
    added = []
    for index, identity in enumerate(extra, start=1):
        spelling = "DOSSIER A" if index % 2 else "Dossier A"
        entry = personal.create(
            owner,
            {"kind": "custom", "movie_id": identity, "list_name": spelling},
            timestamp=NOW + index,
        )
        assert entry.status == 201
        added.append(entry.body)
    owner_read = personal.shelves(owner, [], timestamp=NOW + 7).body
    selected = next(item for item in owner_read["custom"] if item["name"] == "Dossier A")
    assert selected["count"] == 6 and selected["film_ids"] == list(reversed(extra[-3:]))
    assert {film["id"], *extra[-3:]} == set(owner_read["movies"])
    assert any(item["name"] == "Archives" for item in owner_read["custom"])
    assert (
        personal.delete(
            owner, legacy.body["id"], if_match=legacy.body["_etag"], timestamp=NOW + 8
        ).status
        == 204
    )
    assert not any(
        item["name"] == "Archives"
        for item in personal.shelves(owner, [], timestamp=NOW + 8).body["custom"]
    )
    assert personal.shelves(other, [], timestamp=NOW + 8).body["movies"] == {}
    assert personal.shelves(other, [], timestamp=NOW + 8).body["custom"] == []
    next_ = personal.shelves(owner, [("limit", "1")], timestamp=NOW + 8).body
    assert next_["total"] == 1 and next_["next_offset"] is None
    for index in range(10):
        assert personal.declare_shelf(owner, f"Vide {index}", timestamp=NOW + 8).status == 201
    page = personal.shelves(owner, [("limit", "8")], timestamp=NOW + 8).body
    rest = personal.shelves(
        owner, [("limit", "8"), ("offset", str(page["next_offset"]))], timestamp=NOW + 8
    ).body
    assert page["total"] == rest["total"] == 11
    assert len(page["custom"]) == 8 and len(rest["custom"]) == 3 and rest["next_offset"] is None
    for entry in added:
        assert (
            personal.delete(owner, entry["id"], if_match=entry["_etag"], timestamp=NOW + 9).status
            == 204
        )
    empty = personal.shelves(owner, [("limit", "1")], timestamp=NOW + 9).body
    assert empty["custom"] == [{"name": "Dossier A", "kind": "custom", "count": 0, "film_ids": []}]
    assert empty["movies"] == {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(personal.declare_shelf, owner, "Étagère A", timestamp=NOW + 10)
        second = pool.submit(personal.declare_shelf, owner, "Étagère B", timestamp=NOW + 10)
        assert first.result().status == second.result().status == 201
        first = pool.submit(personal.declare_shelf, owner, "Nuit", timestamp=NOW + 10)
        second = pool.submit(personal.declare_shelf, owner, "NUIT", timestamp=NOW + 10)
        outcomes = first.result(), second.result()
    assert sorted(result.status for result in outcomes) == [200, 201]
    assert outcomes[0].body == outcomes[1].body
    assert personal.shelves(owner, [], timestamp=NOW + 10).body["total"] == 14
    return {
        "owner_isolation": True,
        "legacy_grouping": True,
        "covers_bounded": True,
        "empty_and_paginated": True,
        "empty_persists_after_removal": True,
        "concurrent_distinct_and_same_name": True,
    }


def test_shelves_use_private_entries_and_stable_totals_on_json(tmp_path):
    from app.persistence.json import JsonPersistence

    path = tmp_path / "personal.json"
    V2Store(path).initialize()
    assert all(exercise_shelves(JsonPersistence(path)).values())
