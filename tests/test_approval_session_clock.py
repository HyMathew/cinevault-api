"""Reproduce out-of-order scheduling of ordinary, authorized circulation requests."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event, current_thread
from uuid import uuid4

import pytest
from test_circulation_service import NOW, implementation, lending_fixture

from app import create_app
from app.services.authentication import IDLE_TTL, token_digest
from app.storage_v2 import V2Store


@pytest.fixture
def application(tmp_path):
    store = tmp_path / "enterprise.json"
    V2Store(store).initialize()
    return create_app(
        {
            "TESTING": True,
            "DATA_FILE": str(tmp_path / "legacy.json"),
            "ENTERPRISE_ENABLED": True,
            "ENTERPRISE_DATA_FILE": str(store),
            "AUTH_THROTTLE_KEY": b"v" * 32,
        }
    )


def exercise_approval_session_clock(application, backend, monkeypatch, route, race):
    """Run at the HTTP route boundary, with the supplied real storage transaction."""
    monkeypatch.setitem(application.extensions, "enterprise_persistence", backend)
    service = implementation()(backend)
    actors, movie, copy = lending_fixture(backend)
    manager = actors["admin"][1]
    copy_a = copy["id"]
    copy_b = copy_a
    if race == "two-copies":
        copy_b = str(uuid4())
        backend.run(lambda work: work.catalogue.insert_copy({**copy, "id": copy_b}))
    old_loan, new_loan = [
        service.request_loan(actors[key][1], {"movie_id": movie["id"]}, timestamp=NOW)
        for key in ("owner", "other")
    ]
    assert old_loan.status == new_loan.status == 201
    clock = [NOW + 1]
    monkeypatch.setitem(application.config, "AUTH_CLOCK", lambda: clock[0])
    entered, resume = Event(), Event()
    original_run = backend.run

    def delayed_run(command):
        if current_thread().name.startswith("delayed-circulation"):
            entered.set()
            if not resume.wait(10):
                raise TimeoutError("Transaction barrier was not released")
        return original_run(command)

    monkeypatch.setattr(backend, "run", delayed_run)
    headers = {"Authorization": f"Bearer {manager}"}
    old_path = f"/api/v1/loans/{old_loan.body['id']}"
    new_path = f"/api/v1/loans/{new_loan.body['id']}"

    def approve(client, path, copy_id, loan):
        return client.post(
            path + "/approve",
            headers={**headers, "If-Match": loan.headers["ETag"]},
            json={"copy_id": copy_id, "due_at": NOW + 100},
        )

    def old_request():
        with application.test_client() as client:
            if route == "approve":
                return approve(client, old_path, copy_a, old_loan)
            path = (
                "/api/v1/me"
                if route == "me"
                else old_path + ("/options" if route == "options" else "")
            )
            return client.get(path, headers=headers)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="delayed-circulation") as executor:
        waiting = executor.submit(old_request)
        try:
            assert entered.wait(10), "The first authorized request did not reach the barrier"
            clock[0] = NOW + 2
            with application.test_client() as client:
                winner = approve(client, new_path, copy_b, new_loan)
                assert winner.status_code == 200 and winner.json["copy_id"] == copy_b
                if race == "revoked":
                    revoked = client.post("/api/v1/auth/logout", headers=headers)
                    assert revoked.status_code == 204
                elif race == "rollback":
                    clock[0] = NOW
                elif race == "expired":
                    clock[0] += IDLE_TTL
        finally:
            resume.set()
        observed = waiting.result(timeout=10)

    expected = 200
    if race in {"revoked", "rollback", "expired"}:
        expected = 401
    elif route == "approve" and race != "two-copies":
        expected = 409
    assert observed.status_code == expected, (route, race, observed.status_code, observed.json)
    if expected == 409:
        assert observed.json["error"]["code"] == "copy_unavailable"
    if expected == 401:
        assert observed.json["error"]["code"] == "unauthorized"
    final_loan = backend.query(lambda work: work.circulation.loan(old_loan.body["id"]))
    accepted = expected == 200 and route == "approve"
    assert final_loan["status"] == ("active" if accepted else "pending")
    if accepted:
        assert final_loan["copy_id"] == copy_a and final_loan["approved_at"] == NOW + 2
    session = backend.query(lambda work: work.sessions.by_token_hash(token_digest(manager)))
    if race == "revoked":
        assert session is None
    else:
        assert session["last_seen"] == NOW + 2


CASES = (
    ("me", "one-copy"),
    ("loan", "one-copy"),
    ("options", "one-copy"),
    ("approve", "one-copy"),
    ("approve", "two-copies"),
    ("approve", "revoked"),
    ("approve", "rollback"),
    ("approve", "expired"),
)


@pytest.mark.parametrize(("route", "race"), CASES)
def test_approval_session_clock_json(application, monkeypatch, route, race):
    exercise_approval_session_clock(
        application,
        application.extensions["enterprise_persistence"],
        monkeypatch,
        route,
        race,
    )


def test_approval_session_clock_mongodb(application, monkeypatch):
    uri = os.environ.get("MONGODB_TEST_URI")
    if not uri:
        pytest.skip("MONGODB_TEST_URI absent: native transaction has not been exercised")
    from pymongo import MongoClient

    from app.persistence.mongo import MongoPersistence
    from app.persistence.mongo_maintenance import provision

    with MongoClient(uri, serverSelectionTimeoutMS=5000) as client:
        for route, race in CASES:
            name = "cinevault_approval_clock_" + uuid4().hex
            database = client[name]
            try:
                provision(database)
                with monkeypatch.context() as scoped:
                    exercise_approval_session_clock(
                        application,
                        MongoPersistence(database),
                        scoped,
                        route,
                        race,
                    )
            finally:
                client.drop_database(name)
