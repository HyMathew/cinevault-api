"""Inventory desk boundaries over real storage and the production API."""

from uuid import uuid4

from test_copy_service import ATTRIBUTES, NOW, seed
from test_enterprise_auth import account
from test_enterprise_auth import enterprise as enterprise
from test_enterprise_catalogue import COPY, MOVIE, manager

from app.storage_v2 import V2Store

LOOKUP = "/api/v1/inventory/lookup"
EAN = "4006381333931"


def test_lookup_is_manager_only_and_keeps_an_ean_separate_from_a_copy(enterprise):
    client, path, auth = manager(enterprise)
    _, member = account(client, "inventmember")
    assert client.get(LOOKUP, query_string={"code": EAN}).status_code == 401
    assert client.get(LOOKUP, headers=member, query_string={"code": EAN}).status_code == 403

    editions = [
        {"id": str(uuid4()), "label": "Édition A", "support": "blu-ray", "ean": EAN},
        {"id": str(uuid4()), "label": "Édition B", "support": "blu-ray", "ean": EAN},
    ]
    created = client.post("/api/v1/movies", headers=auth, json={**MOVIE, "editions": editions})
    assert created.status_code == 201
    film = created.json["id"]
    copy = client.post(
        "/api/v1/copies",
        headers=auth,
        json={
            **COPY,
            "movie_id": film,
            "edition_id": editions[0]["id"],
        },
    ).json
    before = V2Store(path).read()
    lookup = client.get(
        LOOKUP, headers=auth, query_string={"code": "CINEVAULT:COPY:" + copy["id"].upper()}
    )
    assert lookup.status_code == 200
    assert lookup.headers["Cache-Control"] == "no-store"
    assert lookup.json["kind"] == "copy"
    assert lookup.json["copy"]["id"] == copy["id"]
    assert lookup.json["edition"] == editions[0]
    assert lookup.json["state"] == "on_shelf" and lookup.json["active_loan_id"] is None

    edition_results = client.get(LOOKUP, headers=auth, query_string={"code": EAN})
    assert edition_results.status_code == 200
    body = edition_results.json
    assert body["kind"] == "edition" and "copy" not in body
    assert {row["edition"]["id"] for row in body["matches"]} == {
        edition["id"] for edition in editions
    }
    assert all(row["movie"]["id"] == film and "copy_id" not in row for row in body["matches"])
    assert body["next_after"] is None
    assert V2Store(path).read() == before

    assert (
        client.get(
            LOOKUP, headers=auth, query_string=[("code", EAN), ("code", copy["id"])]
        ).status_code
        == 422
    )
    for invalid in ("https://example.org/qr", "4006381333932", "CINEVAULT:COPY:unknown"):
        assert client.get(LOOKUP, headers=auth, query_string={"code": invalid}).status_code == 422
    assert client.get(LOOKUP, headers=auth, query_string={"code": str(uuid4())}).status_code == 404


def test_inventory_work_snapshot_is_restricted_and_complete(enterprise):
    client, path, auth = manager(enterprise)
    _, member = account(client, "invenregistre")
    film = client.post("/api/v1/movies", headers=auth, json=MOVIE).json["id"]
    copy = client.post("/api/v1/copies", headers=auth, json={**COPY, "movie_id": film}).json
    route = f"/api/v1/inventory/movies/{film}"
    before = V2Store(path).read()
    assert client.get(route).status_code == 401
    assert client.get(route, headers=member).status_code == 403
    response = client.get(route, headers=auth)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    data = response.json
    assert data["movie"]["id"] == film and data["copies"] == [copy]
    assert data["stock"]["loaned_copy_ids"] == []
    assert data["stock"]["free_copy_ids"] == [copy["id"]]
    assert "borrower" not in response.text
    assert client.get(route + "?extra=1", headers=auth).status_code == 422
    assert client.get("/api/v1/inventory/movies/" + str(uuid4()), headers=auth).status_code == 404
    assert V2Store(path).read() == before


def exercise_inventory_lookup(backend):
    from app.services.catalogue_model import etag
    from app.services.circulation import CirculationService
    from app.services.copies import CopyService

    actors, movie = seed(backend, movie_title="Œuvre synthétique du scanner")
    manager_token, member_token = (actors[role][1] for role in ("manager", "member"))
    lending = CirculationService(backend)
    copies = CopyService(backend)
    available = copies.create(manager_token, {"movie_id": movie["id"], **ATTRIBUTES}, timestamp=NOW)
    damaged = copies.create(
        manager_token,
        {"movie_id": movie["id"], **ATTRIBUTES, "condition": "damaged"},
        timestamp=NOW,
    )
    identity = available.body["id"]
    copy_code = ("code", identity)
    assert copies.lookup(manager_token, [copy_code], timestamp=NOW).body["edition"] is None
    assert (
        copies.lookup(
            manager_token,
            [("code", damaged.body["id"])],
            timestamp=NOW,
        ).body["state"]
        == "damaged"
    )
    requested = lending.request_loan(member_token, {"movie_id": movie["id"]}, timestamp=NOW)
    assert requested.status == 201
    approved = lending.approve(
        manager_token,
        requested.body["id"],
        {"copy_id": identity, "due_at": NOW + 86400},
        if_match=requested.headers["ETag"],
        timestamp=NOW + 1,
    )
    assert approved.status == 200

    def mark_damaged(work):
        stored = work.catalogue.copy(identity)
        work.catalogue.save_copy({**stored, "condition": "damaged"})

    backend.run(mark_damaged)
    native_revision = backend.query(lambda work: work.revision)
    snapshot = copies.work_snapshot(manager_token, movie["id"], timestamp=NOW + 1)
    assert snapshot.status == 200
    assert {row["id"]: row["condition"] for row in snapshot.body["copies"]}[identity] == "damaged"
    assert snapshot.body["stock"]["loaned_copy_ids"] == [identity]
    assert not snapshot.body["stock"]["free_copy_ids"]
    assert not snapshot.body["stock"]["available"]
    assert set(snapshot.body) == {"movie", "copies", "stock"}
    assert backend.query(lambda work: work.revision) == native_revision
    backend.run(
        lambda work: work.catalogue.save_copy(
            {**work.catalogue.copy(identity), "condition": "good"}
        )
    )
    state_before = backend.query(lambda work: work.revision)
    active = copies.lookup(manager_token, [copy_code], timestamp=NOW + 1).body
    assert active["state"] == "on_loan" and active["active_loan_id"] == requested.body["id"]
    assert "borrower_id" not in active and "borrower_id" not in active["copy"]
    assert backend.query(lambda work: work.revision) == state_before
    queue = lending.create_reservation(manager_token, {"movie_id": movie["id"]}, timestamp=NOW + 1)
    assert queue.status == 201
    assert (
        lending.return_loan(
            manager_token,
            approved.body["id"],
            if_match=etag({k: v for k, v in approved.body.items() if k != "_etag"}),
            timestamp=NOW + 2,
        ).status
        == 200
    )
    returned = copies.lookup(manager_token, [copy_code], timestamp=NOW + 2).body
    assert returned["state"] == "on_shelf" and returned["active_loan_id"] is None
    assert returned["work_waiting"] == 1 and returned["work_available"] == 0
    snapshot_after_return = copies.work_snapshot(manager_token, movie["id"], timestamp=NOW + 2)
    stock = snapshot_after_return.body["stock"]
    assert stock["loaned_copy_ids"] == [] and stock["free_copy_ids"] == [identity]
    assert stock["reserved"] == 1 and stock["available"] == 0
    assert copies.work_snapshot(member_token, movie["id"], timestamp=NOW + 2).status == 403

    ean = "9638507400101"
    catalogue_ids = [str(uuid4()) for _ in range(12)]

    def seed_ean(work):
        for position, film_id in enumerate(catalogue_ids, start=1):
            work.catalogue.insert_movie(
                {
                    **movie,
                    "id": film_id,
                    "title": "Ouvrage synthétique " + str(position),
                    "editions": [
                        {
                            "id": str(uuid4()),
                            "label": "Archives du banc",
                            "support": "dvd",
                            "ean": ean,
                        }
                    ],
                }
            )

    backend.run(seed_ean)
    first = copies.lookup(manager_token, [("code", ean)], timestamp=NOW + 2).body
    second = copies.lookup(
        manager_token,
        [("code", ean), ("after", first["next_after"])],
        timestamp=NOW + 2,
    ).body
    assert len(first["matches"]) == 10 and len(second["matches"]) == 2
    assert [row["movie"]["id"] for row in first["matches"] + second["matches"]] == sorted(
        catalogue_ids
    )
    assert second["next_after"] is None
    return {
        "assignment_recognized": True,
        "no_private_borrower": True,
        "read_only": True,
        "return_recognized": True,
        "queue_remains_at_movie_level": True,
        "ordered_ean_pagination": True,
    }


def test_lookup_uses_current_circulation_state_on_real_json(tmp_path):
    from app.persistence.json import JsonPersistence

    path = tmp_path / "inventory.json"
    V2Store(path).initialize()
    assert exercise_inventory_lookup(JsonPersistence(path))["return_recognized"]
