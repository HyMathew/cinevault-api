from test_enterprise_auth import account
from test_enterprise_auth import enterprise as enterprise
from test_enterprise_catalogue import COPY, MOVIE


def context(enterprise):
    client, path = enterprise
    client.application.config["AUTH_CLOCK"] = lambda: 1700000000
    _, manager = account(client, "insightmanager", "manager", path)
    _, member = account(client, "insightmember")
    _, other = account(client, "insightother")
    first = client.post(
        "/api/v1/movies", headers=manager, json={**MOVIE, "title": "Alpha", "genres": ["Drame"]}
    ).json
    second = client.post(
        "/api/v1/movies", headers=manager, json={**MOVIE, "title": "Beta", "genres": ["Drame"]}
    ).json
    third = client.post(
        "/api/v1/movies",
        headers=manager,
        json={**MOVIE, "title": "Gamma", "genres": ["Comédie"], "director": "Other", "actors": []},
    ).json
    copies = [
        client.post("/api/v1/copies", headers=manager, json={"movie_id": m["id"], **COPY}).json
        for m in (first, second)
    ]
    client.post(
        "/api/v1/copies",
        headers=manager,
        json={"movie_id": second["id"], **COPY, "condition": "damaged"},
    )
    return client, path, manager, member, other, first, second, third, copies


def test_statistics_exact_inventory_personal_scope_and_permissions(enterprise):
    client, path, manager, member, other, first, second, third, copies = context(enterprise)
    assert client.get("/api/v1/statistics").status_code == 401
    for kind in ("favorite", "watched"):
        assert (
            client.post(
                "/api/v1/collections", headers=member, json={"movie_id": first["id"], "kind": kind}
            ).status_code
            == 201
        )
    client.post(
        "/api/v1/collections", headers=other, json={"movie_id": second["id"], "kind": "favorite"}
    )
    loan = client.post("/api/v1/loans", headers=member, json={"movie_id": first["id"]}).json
    assert (
        client.post(
            "/api/v1/loans/" + loan["id"] + "/approve",
            headers={**manager, "If-Match": loan["_etag"]},
            json={"copy_id": copies[0]["id"], "due_at": 1700000010},
        ).status_code
        == 200
    )
    client.application.config["AUTH_CLOCK"] = lambda: 1700000020
    response = client.get("/api/v1/statistics", headers=member)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    result = response.json
    assert result["catalogue"]["movies"] == 3 and result["catalogue"]["copies"] == 3
    assert result["catalogue"]["available"] == 1 and result["catalogue"]["damaged"] == 1
    assert result["catalogue"]["by_genre"] == {"Drame": 2, "Comédie": 1}
    assert (
        result["personal"]["collection_entries"] == 2
        and result["personal"]["collection_movies"] == 1
    )
    assert result["personal"]["by_kind"]["favorite"] == 1 and result["personal"]["overdue"] == 1
    assert "operations" not in result
    assert client.get("/api/v1/statistics?scope=all", headers=member).status_code == 403
    global_ = client.get("/api/v1/statistics?scope=all", headers=manager).json
    assert global_["operations"]["loans"]["active"] == 1 and global_["operations"]["overdue"] == 1
    assert global_["operations"]["stock_by_support"]["blu-ray"] == {
        "total": 3,
        "on_loan": 1,
        "damaged": 1,
        "on_shelf": 1,
        "minimum": 1,
        "maximum": 1,
    }
    assert global_["personal"]["collection_entries"] == 0
    for params in ("owner_id=other", "scope=bad", "scope=mine&scope=all"):
        assert client.get("/api/v1/statistics?" + params, headers=manager).status_code == 422


def exercise_support_stock(backend):
    from uuid import uuid4

    from test_circulation_service import NOW, implementation, lending_fixture

    from app.services.insights import InsightsService

    actors, movie, original = lending_fixture(backend)
    member, other, admin = (actors[name][1] for name in ("owner", "other", "admin"))
    circulate = implementation()(backend)
    request = circulate.request_loan(member, {"movie_id": movie["id"]}, timestamp=NOW)
    assert request.status == 201
    approved = circulate.approve(
        admin,
        request.body["id"],
        {"copy_id": original["id"], "due_at": NOW + 60},
        if_match=request.headers["ETag"],
        timestamp=NOW,
    )
    assert approved.status == 200
    reserved = circulate.create_reservation(other, {"movie_id": movie["id"]}, timestamp=NOW + 1)
    assert reserved.status == 201

    def stock_fixture(work):
        work.catalogue.save_copy({**original, "condition": "damaged"})
        for support, condition in (("dvd", "good"), ("blu-ray", "good"), ("vhs", "damaged")):
            work.catalogue.insert_copy(
                {**original, "id": str(uuid4()), "support": support, "condition": condition}
            )

    backend.run(stock_fixture)
    insight = InsightsService(backend)
    filter_scope = [("scope", "all")]
    assert insight.statistics(member, filter_scope, timestamp=NOW + 2).status == 403
    assert "operations" not in insight.statistics(admin, [], timestamp=NOW + 2).body
    statistics = insight.statistics(admin, filter_scope, timestamp=NOW + 2).body
    assert statistics["catalogue"]["available"] == 1 and statistics["catalogue"]["damaged"] == 2
    grouped = statistics["operations"]["stock_by_support"]
    assert grouped["dvd"] == {
        "total": 2,
        "on_loan": 1,
        "damaged": 0,
        "on_shelf": 1,
        "minimum": 0,
        "maximum": 1,
    }
    assert grouped["blu-ray"] == {
        "total": 1,
        "on_loan": 0,
        "damaged": 0,
        "on_shelf": 1,
        "minimum": 0,
        "maximum": 1,
    }
    assert grouped["vhs"] == {
        "total": 1,
        "on_loan": 0,
        "damaged": 1,
        "on_shelf": 0,
        "minimum": 0,
        "maximum": 0,
    }
    assert grouped["numerique"] == dict.fromkeys(grouped["vhs"], 0)
    assert sum(row["maximum"] for row in grouped.values()) == 2
    expired = backend.query(
        lambda work: work.insights.statistics(actors["admin"][0], reserved.body["expires_at"], True)
    )
    assert expired["catalogue"]["available"] == 2
    assert expired["operations"]["stock_by_support"]["blu-ray"]["minimum"] == 1
    assert expired["operations"]["stock_by_support"]["dvd"]["minimum"] == 1
    return {
        "grouped_states": True,
        "shared_reservation": True,
        "expiry_boundary": True,
        "admin_scope_only": True,
    }


def test_studio_stock_capacity_is_not_additive_across_supports(tmp_path):
    from app.persistence.json import JsonPersistence
    from app.storage_v2 import V2Store

    path = tmp_path / "studio.json"
    V2Store(path).initialize()
    assert all(exercise_support_stock(JsonPersistence(path)).values())


def test_recommendation_uses_own_signals_explains_score_and_preferences(enterprise):
    client, path, manager, member, other, first, second, third, copies = context(enterprise)
    client.post(
        "/api/v1/collections", headers=member, json={"movie_id": first["id"], "kind": "favorite"}
    )
    client.post(
        "/api/v1/collections", headers=other, json={"movie_id": third["id"], "kind": "favorite"}
    )
    response = client.get("/api/v1/recommendations", headers=member)
    assert response.status_code == 200
    result = response.json
    assert result["personalized"] is True
    assert result["recommendations"][0]["movie"]["id"] == second["id"]
    assert all(r["movie"]["id"] != first["id"] for r in result["recommendations"])
    for item in result["recommendations"]:
        assert item["score"] == sum(reason["points"] for reason in item["reasons"])
        assert all(set(reason) == {"code", "label", "points"} for reason in item["reasons"])
    before = client.get("/api/v1/recommendations", headers=member).json
    client.post(
        "/api/v1/collections", headers=other, json={"movie_id": third["id"], "kind": "watched"}
    )
    assert client.get("/api/v1/recommendations", headers=member).json == before
    preferred = client.get("/api/v1/recommendations?genre=Comédie", headers=other).json
    assert preferred["personalized"]
    assert not any(
        r["code"] == "preferred_genre"
        for item in preferred["recommendations"]
        for r in item["reasons"]
    )  # favorite Gamma is excluded
    cold = client.get("/api/v1/recommendations", headers=manager).json
    assert cold["personalized"] is False and all(r["score"] == 0 for r in cold["recommendations"])
    selected = client.get("/api/v1/recommendations?genre=Comédie&limit=1", headers=manager).json
    assert selected["recommendations"][0]["movie"]["id"] == third["id"]
    assert selected["recommendations"][0]["reasons"][0]["code"] == "preferred_genre"
    for params in (
        "owner_id=other",
        "limit=25",
        "genre=" + ("x" * 81),
        "&".join(["genre=Drame"] * 11),
    ):
        assert client.get("/api/v1/recommendations?" + params, headers=member).status_code == 422


def test_empty_catalogue_statistics_and_recommendations(enterprise):
    client, path = enterprise
    _, auth = account(client, "emptyinsights")
    statistics = client.get("/api/v1/statistics", headers=auth).json
    assert (
        statistics["catalogue"]["movies"]
        == statistics["catalogue"]["copies"]
        == statistics["catalogue"]["available"]
        == 0
    )
    assert statistics["personal"]["collection_entries"] == statistics["personal"]["overdue"] == 0
    result = client.get("/api/v1/recommendations", headers=auth).json
    assert result["recommendations"] == [] and result["personalized"] is False


def test_insights_use_shared_persistence_without_document_route(enterprise):
    client, _ = enterprise
    _, auth = account(client, "sharedinsights")
    assert "enterprise_store" not in client.application.extensions
    assert client.get("/api/v1/statistics", headers=auth).json["catalogue"]["movies"] == 0
    assert client.get("/api/v1/recommendations", headers=auth).json["recommendations"] == []
    assert client.get("/api/v1/statistics?scope=all", headers=auth).status_code == 403
    assert client.get("/api/v1/recommendations?limit=99").status_code == 401


def test_mongo_recommendation_reads_stock_only_for_ranked_movies(monkeypatch):
    from uuid import UUID

    from app.persistence.mongo_insights import MongoInsights
    from app.persistence.mongo_model import encode_record

    actor = str(UUID(int=100))
    ranked = str(UUID(int=1))
    repo = MongoInsights(type("Scope", (), {"check": lambda self: None})())
    reads = []

    def find(name, selector=None, projection=None):
        reads.append((name, selector))
        if name == "movies":
            return [
                encode_record(
                    "movies",
                    {**MOVIE, "id": str(UUID(int=i)), "title": f"Film {i:02}", "genres": []},
                )
                for i in range(1, 31)
            ]
        return []

    def aggregate(name, pipeline):
        reads.append((name, pipeline[0]["$match"]))
        return []

    monkeypatch.setattr(repo, "_find", find)
    monkeypatch.setattr(repo, "_aggregate", aggregate)
    result = repo.recommendations(actor, 1700000000, (), 1)
    assert result["total"] == 30 and result["recommendations"][0]["movie"]["id"] == ranked
    assert ("collections", {"owner_id": actor}) in reads
    assert ("copies", {"movie_id": {"$in": [ranked]}}) in reads
    assert (
        "reservations",
        {"status": "waiting", "expires_at": {"$gt": 1700000000}, "movie_id": {"$in": [ranked]}},
    ) in reads


def test_queue_hold_expiration_and_returned_history_are_derived(enterprise):
    from app.insights import recommendations, statistics
    from app.storage_v2 import V2Store

    client, path, manager, member, other, first, second, third, copies = context(enterprise)
    loan = client.post("/api/v1/loans", headers=member, json={"movie_id": first["id"]}).json
    active = client.post(
        "/api/v1/loans/" + loan["id"] + "/approve",
        headers={**manager, "If-Match": loan["_etag"]},
        json={"copy_id": copies[0]["id"], "due_at": 1700000010},
    ).json
    reservation = client.post("/api/v1/reservations", headers=other, json={"movie_id": first["id"]})
    assert reservation.status_code == 201
    assert (
        client.post(
            "/api/v1/loans/" + loan["id"] + "/return",
            headers={**manager, "If-Match": active["_etag"]},
        ).status_code
        == 200
    )
    doc = V2Store(path).read()
    user_id = doc["loans"][0]["borrower_id"]
    result = statistics(doc, user_id, 1700000000)
    assert (
        result["catalogue"]["free"] == 2
        and result["catalogue"]["held_for_queue"] == 1
        and result["catalogue"]["available"] == 1
    )
    expired = statistics(doc, user_id, reservation.json["expires_at"])
    assert expired["catalogue"]["held_for_queue"] == 0 and expired["catalogue"]["available"] == 2
    ranked = recommendations(doc, user_id, 1700000000)["recommendations"]
    assert ranked[0]["movie"]["id"] == second["id"]
    assert any(
        reason["code"] == "similar_genre" and reason["points"] == 1
        for reason in ranked[0]["reasons"]
    )
    assert first["id"] not in [item["movie"]["id"] for item in ranked]


def test_collection_changes_update_scores_and_owned_support_counts(enterprise):
    client, path, manager, member, other, first, second, third, copies = context(enterprise)
    favorite = client.post(
        "/api/v1/collections", headers=member, json={"movie_id": first["id"], "kind": "favorite"}
    ).json
    client.post(
        "/api/v1/collections",
        headers=member,
        json={"movie_id": third["id"], "kind": "owned", "supports": ["dvd", "blu-ray"]},
    )
    result = client.get("/api/v1/recommendations", headers=member).json
    assert (
        len(result["recommendations"]) == 1
        and result["recommendations"][0]["movie"]["id"] == second["id"]
    )
    assert any(
        reason["points"] == 3 and reason["code"] == "similar_genre"
        for reason in result["recommendations"][0]["reasons"]
    )
    assert (
        client.delete(
            "/api/v1/collections/" + favorite["id"],
            headers={**member, "If-Match": favorite["_etag"]},
        ).status_code
        == 204
    )
    result = client.get("/api/v1/recommendations", headers=member).json
    assert result["personalized"] is False and all(
        item["score"] == 0 for item in result["recommendations"]
    )
    stats = client.get("/api/v1/statistics", headers=member).json
    assert (
        stats["personal"]["by_owned_support"]["dvd"]
        == stats["personal"]["by_owned_support"]["blu-ray"]
        == 1
    )
    assert stats["personal"]["collection_movies"] == 1


def test_insights_responses_match_documented_schemas(enterprise):
    import json
    from pathlib import Path

    from jsonschema import Draft202012Validator

    client, path, manager, member, other, first, second, third, copies = context(enterprise)
    api = json.loads(
        (Path(__file__).resolve().parents[1] / "docs/openapi-v1.json").read_text(encoding="utf-8")
    )
    for route, schema, headers in (
        ("/statistics", "Statistics", member),
        ("/statistics?scope=all", "Statistics", manager),
        ("/recommendations", "Recommendations", member),
    ):
        Draft202012Validator(
            {"$ref": "#/components/schemas/" + schema, "components": api["components"]}
        ).validate(client.get("/api/v1" + route, headers=headers).json)


def exercise_personal_due_soon(backend):
    from uuid import uuid4

    from test_circulation_service import NOW, implementation, lending_fixture

    from app.services.insights import InsightsService

    people, base, original = lending_fixture(backend)
    member, other, admin = (people[name][1] for name in ("owner", "other", "admin"))
    service = implementation()(backend)
    own_ids = []
    for counter, (actor, due) in enumerate(
        (
            (member, NOW + 120),
            (other, NOW + 30),
            (member, NOW + 60),
            (member, NOW + 60),
            (member, NOW + 240),
        )
    ):
        movie = {**base, "id": str(uuid4()), "title": f"Film échéance {counter}"}
        copy = {**original, "id": str(uuid4()), "movie_id": movie["id"]}
        backend.run(
            lambda work: (work.catalogue.insert_movie(movie), work.catalogue.insert_copy(copy))
        )
        loan = service.request_loan(actor, {"movie_id": movie["id"]}, timestamp=NOW)
        assert loan.status == 201
        assert (
            service.approve(
                admin,
                loan.body["id"],
                {"copy_id": copy["id"], "due_at": due},
                if_match=loan.headers["ETag"],
                timestamp=NOW,
            ).status
            == 200
        )
        if actor == member:
            own_ids.append((due, movie["id"], movie["title"]))
    read = InsightsService(backend)
    expected = [
        {"movie_id": ident, "title": title, "due_at": due, "overdue": due < NOW + 60}
        for due, ident, title in sorted(own_ids)[:3]
    ]
    personal = read.statistics(member, [], timestamp=NOW + 60).body["personal"]
    assert personal["due_soon"] == expected
    previous = read.statistics(member, [], timestamp=NOW + 61).body["personal"]["due_soon"]
    assert [row["overdue"] for row in previous] == [True, True, False]
    other_entries = read.statistics(other, [], timestamp=NOW + 61).body["personal"]["due_soon"]
    assert len(other_entries) == 1 and other_entries[0]["title"] == "Film échéance 1"
    assert (
        read.statistics(admin, [("scope", "all")], timestamp=NOW + 61).body["personal"]["due_soon"]
        == []
    )
    return {
        "ownership": True,
        "three_earliest": True,
        "exact_boundary": True,
        "stable_tie_order": True,
    }


def test_dashboard_due_soon_is_private_bounded_and_ordered(tmp_path):
    from app.persistence.json import JsonPersistence
    from app.storage_v2 import V2Store

    path = tmp_path / "deadlines.json"
    V2Store(path).initialize()
    assert all(exercise_personal_due_soon(JsonPersistence(path)).values())
