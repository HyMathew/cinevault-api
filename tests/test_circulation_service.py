"""The same circulation policy over real JSON and an explicitly supplied native DB."""

import hashlib
import importlib
import importlib.util
import tempfile
import unittest
import uuid

from app.persistence.json import JsonPersistence
from app.storage_v2 import V2Store
from app.validation import ValidationError

NOW = 1000


def seed(backend):
    actors = {}
    for label, role in (("owner", "member"), ("other", "member"), ("admin", "admin")):
        identity, token = str(uuid.uuid4()), uuid.uuid4().hex * 2
        account = {
            "id": identity,
            "username": "circulation_" + uuid.uuid4().hex[:12],
            "display_name": "Membre fictif",
            "role": role,
            "enabled": True,
            "password_hash": "$argon2id$fixture",
            "created_at": 0,
        }
        session = {
            "id": str(uuid.uuid4()),
            "user_id": identity,
            "token_hash": hashlib.sha256(token.encode()).hexdigest(),
            "created_at": NOW,
            "last_seen": NOW,
            "expires_at": NOW + 28800,
        }
        backend.run(lambda work: (work.accounts.insert(account), work.sessions.insert(session)))
        actors[label] = (identity, token)
    movie = {
        "id": str(uuid.uuid4()),
        "title": "Circulation " + uuid.uuid4().hex[:12],
        "year": 2026,
        "director": "Auteur",
        "actors": [],
        "genres": [],
        "synopsis": "",
    }
    backend.run(lambda work: work.catalogue.insert_movie(movie))
    return actors, movie


def implementation():
    assert importlib.util.find_spec("app.services.circulation") is not None, (
        "Shared circulation service and repository ports are required"
    )
    return importlib.import_module("app.services.circulation").CirculationService


def lending_fixture(backend):
    actors, movie = seed(backend)
    item = {
        "id": str(uuid.uuid4()),
        "movie_id": movie["id"],
        "support": "dvd",
        "condition": "good",
        "location": "A",
    }
    backend.run(lambda work: work.catalogue.insert_copy(item))
    return actors, movie, item


def exercise_circulation_commands(backend, *, observer=None):
    service = implementation()(backend)
    actors, movie, item = lending_fixture(backend)
    owner, other, admin = (actors[name][1] for name in ("owner", "other", "admin"))
    if observer is not None:
        observer.clear()
    before = backend.query(lambda work: work.revision)
    assert service.request_loan("invalid", {}, timestamp=NOW).status == 401
    assert backend.query(lambda work: work.revision) == before
    data = {"movie_id": movie["id"]}
    created = service.request_loan(owner, data, key="circulation-loan-key-001", timestamp=NOW)
    assert created.status == 201 and created.body["borrower_id"] == actors["owner"][0]
    again = service.request_loan(owner, data, key="circulation-loan-key-001", timestamp=NOW)
    assert again.status == 201 and again.body == created.body
    assert again.headers["Idempotency-Replayed"] == "true"
    identity, version = created.body["id"], created.headers["ETag"]
    assert service.loan(other, identity, timestamp=NOW).status == 404
    assert service.loans(other, [], timestamp=NOW).body["total"] == 0
    assert service.request_loan(owner, data, timestamp=NOW).error["code"] == "open_loan"
    approval = {"copy_id": item["id"], "due_at": NOW + 60}
    assert service.approve(owner, identity, approval, if_match=version, timestamp=NOW).status == 403
    assert service.approve(admin, identity, approval, if_match=None, timestamp=NOW).status == 428
    active = service.approve(admin, identity, approval, if_match=version, timestamp=NOW)
    assert active.status == 200 and active.body["copy_id"] == item["id"]
    waiting = service.create_reservation(
        other, data, key="circulation-reservation-key-001", timestamp=NOW
    )
    assert waiting.status == 201
    later = service.create_reservation(admin, data, timestamp=NOW)
    assert later.status == 201 and later.body["sequence"] > waiting.body["sequence"]
    returned = service.return_loan(
        admin, identity, if_match=active.headers["ETag"], timestamp=NOW + 1
    )
    assert returned.status == 200 and returned.body["status"] == "returned"
    available = service.availability([("movie_id", movie["id"])], timestamp=NOW + 1)
    assert available.body == {
        "movie_id": movie["id"],
        "total": 1,
        "loaned": 0,
        "free": 1,
        "reserved": 2,
        "available": 0,
    }
    pending = service.request_loan(other, data, timestamp=NOW + 1)
    third = service.request_loan(admin, data, timestamp=NOW + 1)
    assert service.options(admin, third.body["id"], timestamp=NOW + 1).body["copies"] == []
    refused = service.approve(
        admin, third.body["id"], approval, if_match=third.headers["ETag"], timestamp=NOW + 1
    )
    assert refused.status == 409 and refused.error["code"] == "reservation_priority"
    listing = service.reservations(other, [], timestamp=NOW + 1).body
    assert listing["positions"] == {waiting.body["id"]: 1}
    assert listing["ready_ids"] == [waiting.body["id"]]
    assert listing["open_loan_ids"] == {waiting.body["id"]: pending.body["id"]}
    approved = service.approve(
        admin, pending.body["id"], approval, if_match=pending.headers["ETag"], timestamp=NOW + 1
    )
    assert approved.status == 200
    fulfilled = service.reservation(other, waiting.body["id"], timestamp=NOW + 1)
    assert (
        fulfilled.body["status"] == "fulfilled" and fulfilled.body["loan_id"] == pending.body["id"]
    )
    assert (
        service.create_reservation(
            other, data, key="circulation-reservation-key-001", timestamp=NOW + 1
        ).body
        == waiting.body
    )
    assert (
        service.request_loan(owner, data, key="circulation-loan-key-001", timestamp=NOW + 1).body
        == created.body
    )
    cancelled = service.cancel_reservation(
        admin, later.body["id"], if_match=later.headers["ETag"], timestamp=NOW + 1
    )
    assert cancelled.status == 200 and cancelled.body["status"] == "cancelled"
    assert service.loans(other, [("movie_id", "not-an-id")], timestamp=NOW + 1).body["total"] == 0
    events, _ = backend.query(lambda work: work.events.page(100, 0))
    actions = [event["action"] for event in reversed(events)]
    assert actions.index("reservation.fulfilled") < actions.index(
        "loan.approved", actions.index("reservation.fulfilled")
    )
    assert all(
        set(event) == {"id", "actor_id", "entity_type", "entity_id", "action", "timestamp"}
        for event in events
    )
    return {"circulation_service": "passed", "fifo_and_receipts": True}


def _add_copy(backend, movie_id, *, support, condition="good", location):
    item = {
        "id": str(uuid.uuid4()),
        "movie_id": movie_id,
        "support": support,
        "condition": condition,
        "location": location,
    }
    backend.run(lambda work: work.catalogue.insert_copy(item))
    return item


def _open_active_loan(service, admin_token, borrower_token, movie_id, copy_id, *, timestamp=NOW):
    req = service.request_loan(borrower_token, {"movie_id": movie_id}, timestamp=timestamp)
    assert req.status == 201
    body = {"copy_id": copy_id, "due_at": timestamp + 60}
    active = service.approve(
        admin_token, req.body["id"], body, if_match=req.headers["ETag"], timestamp=timestamp
    )
    assert active.status == 200 and active.body["copy_id"] == copy_id
    return active


def exercise_return_surplus_fifo_stability(backend):
    service = implementation()(backend)
    actors, movie, dvd = lending_fixture(backend)
    borrower_a, borrower_b, admin = (actors[name] for name in ("owner", "other", "admin"))
    extra, _ = seed(backend)
    borrower_c, waiter_1, waiter_2 = (extra[name] for name in ("owner", "other", "admin"))
    movie_id, data = movie["id"], {"movie_id": movie["id"]}
    bluray = _add_copy(backend, movie_id, support="blu-ray", location="B")
    vhs = _add_copy(backend, movie_id, support="vhs", location="C")
    _add_copy(backend, movie_id, support="autre", condition="damaged", location="D")

    def approve(loan, copy_id, ts):
        body = {"copy_id": copy_id, "due_at": NOW + 60}
        return service.approve(
            admin[1], loan.body["id"], body, if_match=loan.headers["ETag"], timestamp=ts
        )

    def return_copy(loan, ts):
        return service.return_loan(
            admin[1], loan.body["id"], if_match=loan.headers["ETag"], timestamp=ts
        )

    active_a = _open_active_loan(service, admin[1], borrower_a[1], movie_id, dvd["id"])
    active_b = _open_active_loan(service, admin[1], borrower_b[1], movie_id, bluray["id"])
    active_c = _open_active_loan(service, admin[1], borrower_c[1], movie_id, vhs["id"])
    r1 = service.create_reservation(waiter_1[1], data, timestamp=NOW)
    r2 = service.create_reservation(waiter_2[1], data, timestamp=NOW)
    r1_id, r2_id = r1.body["id"], r2.body["id"]
    assert r1.status == r2.status == 201 and r1.body["sequence"] < r2.body["sequence"]

    # Returns with free <= reserved keep former borrower A blocked behind the FIFO queue.
    ret_a = return_copy(active_a, NOW + 1)
    assert ret_a.status == 200 and ret_a.body["status"] == "returned"
    resume_a = service.request_loan(borrower_a[1], data, timestamp=NOW + 1)
    assert resume_a.status == 201 and resume_a.body["id"] != active_a.body["id"]
    assert approve(resume_a, dvd["id"], NOW + 1).error["code"] == "reservation_priority"
    assert return_copy(active_b, NOW + 2).status == 200
    assert approve(resume_a, dvd["id"], NOW + 2).error["code"] == "reservation_priority"

    # Third return opens real surplus (free=3 > reserved=2); damaged excluded, rank 2 blocked.
    assert return_copy(active_c, NOW + 3).status == 200
    stock = service.availability(
        [("movie_id", movie_id), ("include", "copy-stock")], timestamp=NOW + 3
    ).body
    assert (stock["free"], stock["reserved"], stock["available"]) == (3, 2, 1)
    assert stock["free_copy_ids"] == sorted([dvd["id"], bluray["id"], vhs["id"]])
    blocked = service.create_reservation(borrower_b[1], data, timestamp=NOW + 3)
    assert blocked.status == 409 and blocked.error["code"] == "copy_available"
    loan_w2 = service.request_loan(waiter_2[1], data, timestamp=NOW + 3)
    assert loan_w2.status == 201
    assert service.options(admin[1], loan_w2.body["id"], timestamp=NOW + 3).body["copies"] == []
    assert approve(loan_w2, vhs["id"], NOW + 3).error["code"] == "reservation_priority"

    # Non-queued borrower A consumes surplus on vhs without altering FIFO order or identities.
    opts_a = service.options(admin[1], resume_a.body["id"], timestamp=NOW + 4).body["copies"]
    assert {row["id"] for row in opts_a} == {dvd["id"], bluray["id"], vhs["id"]}
    approved_a = approve(resume_a, vhs["id"], NOW + 4)
    assert approved_a.status == 200 and approved_a.body["copy_id"] == vhs["id"]
    listing = service.reservations(admin[1], [("movie_id", movie_id)], timestamp=NOW + 4).body
    assert listing["positions"] == {r1_id: 1, r2_id: 2} and listing["ready_ids"] == [r1_id]
    assert service.availability([("movie_id", movie_id)], timestamp=NOW + 4).body["available"] == 0

    # Remaining free copies fulfill FIFO heads in strict sequence order.
    loan_w1 = service.request_loan(waiter_1[1], data, timestamp=NOW + 5)
    assert approve(loan_w1, dvd["id"], NOW + 5).body["copy_id"] == dvd["id"]
    opts_w2 = service.options(admin[1], loan_w2.body["id"], timestamp=NOW + 5).body["copies"]
    assert [row["id"] for row in opts_w2] == [bluray["id"]]
    assert approve(loan_w2, bluray["id"], NOW + 6).body["copy_id"] == bluray["id"]
    for token, res, loan in ((waiter_1[1], r1, loan_w1), (waiter_2[1], r2, loan_w2)):
        done = service.reservation(token, res.body["id"], timestamp=NOW + 6).body
        assert done["status"] == "fulfilled" and done["loan_id"] == loan.body["id"]
        assert done["sequence"] == res.body["sequence"]
    return {"return_surplus_fifo_stability": "passed"}


def exercise_return_expired_head_fifo_promotion(backend):
    service = implementation()(backend)
    actors, movie, dvd = lending_fixture(backend)
    borrower_a, waiter_1, admin = (actors[name] for name in ("owner", "other", "admin"))
    extra, _ = seed(backend)
    borrower_b, waiter_2 = extra["owner"], extra["other"]
    movie_id, data = movie["id"], {"movie_id": movie["id"]}
    bluray = _add_copy(backend, movie_id, support="blu-ray", location="B")
    active_a = _open_active_loan(service, admin[1], borrower_a[1], movie_id, dvd["id"])
    _open_active_loan(service, admin[1], borrower_b[1], movie_id, bluray["id"])

    def seed_waiting(user_id, expires_at):
        entry = {
            "id": str(uuid.uuid4()),
            "movie_id": movie_id,
            "user_id": user_id,
            "status": "waiting",
            "sequence": 0,
            "created_at": NOW,
            "expires_at": expires_at,
            "closed_at": None,
            "loan_id": None,
        }
        backend.run(
            lambda work: (
                entry.update(sequence=work.revision),
                work.circulation.insert_reservation(entry),
            )
        )
        return entry

    r1, r2 = seed_waiting(waiter_1[0], NOW + 10), seed_waiting(waiter_2[0], NOW + 50)
    r1_id, r2_id = r1["id"], r2["id"]
    assert r1["sequence"] < r2["sequence"]

    # At r1's expiration instant, return, availability and request_loan do not mutate storage.
    ret_a = service.return_loan(
        admin[1], active_a.body["id"], if_match=active_a.headers["ETag"], timestamp=NOW + 10
    )
    assert ret_a.status == 200 and ret_a.body["status"] == "returned"
    stock = service.availability(
        [("movie_id", movie_id), ("include", "copy-stock")], timestamp=NOW + 10
    ).body
    assert (stock["free"], stock["reserved"], stock["available"]) == (1, 1, 0)
    assert stock["free_copy_ids"] == [dvd["id"]]
    loan_w2 = service.request_loan(waiter_2[1], data, timestamp=NOW + 10)
    assert loan_w2.status == 201
    assert backend.query(lambda work: work.circulation.reservation(r1_id))["status"] == "waiting"

    # options expires r1, promotes r2 to FIFO head, and exposes dvd for approval.
    opts_w2 = service.options(admin[1], loan_w2.body["id"], timestamp=NOW + 10)
    assert opts_w2.status == 200 and [row["id"] for row in opts_w2.body["copies"]] == [dvd["id"]]
    r1_exp = backend.query(lambda work: work.circulation.reservation(r1_id))
    assert (r1_exp["status"], r1_exp["closed_at"], r1_exp["loan_id"], r1_exp["sequence"]) == (
        "expired",
        NOW + 10,
        None,
        r1["sequence"],
    )
    listing = service.reservations(admin[1], [("movie_id", movie_id)], timestamp=NOW + 10).body
    assert listing["positions"] == {r2_id: 1} and listing["ready_ids"] == [r2_id]
    approved = service.approve(
        admin[1],
        loan_w2.body["id"],
        {"copy_id": dvd["id"], "due_at": NOW + 60},
        if_match=loan_w2.headers["ETag"],
        timestamp=NOW + 10,
    )
    assert approved.status == 200 and approved.body["copy_id"] == dvd["id"]
    r2_done = service.reservation(waiter_2[1], r2_id, timestamp=NOW + 10).body
    assert (r2_done["status"], r2_done["loan_id"], r2_done["closed_at"], r2_done["sequence"]) == (
        "fulfilled",
        loan_w2.body["id"],
        NOW + 10,
        r2["sequence"],
    )
    return {"return_expired_head_fifo_promotion": "passed"}


class CirculationServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = __import__("pathlib").Path(self.temp.name) / "store.json"
        V2Store(self.path).initialize()
        self.backend = JsonPersistence(self.path)

    def test_shared_contract_on_real_json_file(self):
        self.assertEqual(
            exercise_circulation_commands(self.backend)["circulation_service"], "passed"
        )

    def test_return_surplus_preserves_fifo_priority_on_real_json_file(self):
        result = exercise_return_surplus_fifo_stability(self.backend)
        self.assertEqual(result["return_surplus_fifo_stability"], "passed")

    def test_return_expired_head_promotes_next_waiter_on_real_json_file(self):
        result = exercise_return_expired_head_fifo_promotion(self.backend)
        self.assertEqual(result["return_expired_head_fifo_promotion"], "passed")

    def test_expiration_commits_with_normal_refusal_but_rolls_back_with_payload_exception(self):
        service = implementation()(self.backend)
        actors, movie, _ = lending_fixture(self.backend)
        entry = {
            "id": str(uuid.uuid4()),
            "movie_id": movie["id"],
            "user_id": actors["other"][0],
            "status": "waiting",
            "sequence": 0,
            "created_at": NOW,
            "expires_at": NOW + 10,
            "closed_at": None,
            "loan_id": None,
        }

        def insert(work):
            entry["sequence"] = work.revision
            work.circulation.insert_reservation(entry)

        self.backend.run(insert)
        before = self.path.read_bytes()
        with self.assertRaises(ValidationError):
            service.cancel_reservation(
                actors["other"][1], entry["id"], body=b"{}", if_match='"old"', timestamp=NOW + 10
            )
        self.assertEqual(self.path.read_bytes(), before)
        result = service.cancel_reservation(
            actors["other"][1], entry["id"], if_match='"old"', timestamp=NOW + 10
        )
        self.assertEqual(result.status, 412)
        doc = V2Store(self.path).read()
        self.assertEqual(doc["reservations"][0]["status"], "expired")
        self.assertEqual(doc["audit_events"][-1]["actor_id"], None)


def verify_circulation_trace(events):
    if events is None:
        return 0
    assert events, "Circulation trace is empty"
    for command, collection, owner, movie, identity, ids_count, pairs, limit, expiration in events:
        assert collection in {
            "users",
            "sessions",
            "coordination",
            "entity_ids",
            "movies",
            "copies",
            "loans",
            "reservations",
            "audit_events",
            "idempotency_records",
        }
        if collection in ("loans", "reservations") and command in ("find", "aggregate"):
            assert (
                owner or movie or identity or pairs is not None or limit is not None or expiration
            ), "Circulation query lacks a business filter or bounded authorized page"
        if collection in ("movies", "users") and command == "find":
            assert identity or ids_count is not None and ids_count <= 100, (
                "Circulation page loaded unrelated parents"
            )
        if pairs is not None:
            assert 1 <= pairs <= 100, "Circulation page pairs exceed their bound"
        if limit is not None and limit != "count":
            assert type(limit) is int and 1 <= limit <= 100, "Unbounded circulation page"
    return len(events)


def exercise_circulation_service(database, *, observer=None, process_config=None):
    from circulation_native import (
        exercise_native_commit_uncertainty,
        exercise_native_expiration_batches,
        exercise_native_query_plans,
    )
    from test_circulation_atomicity import exercise_circulation_atomicity
    from test_circulation_concurrency import exercise_circulation_races
    from test_circulation_constraints import exercise_circulation_constraints
    from test_circulation_integrity import (
        exercise_collision_integrity,
        exercise_expiration_integrity,
        exercise_receipt_integrity,
        exercise_reference_integrity,
        exercise_retry_integrity,
        exercise_surplus_rules,
    )

    from app.persistence.mongo import MongoPersistence

    backend = MongoPersistence(database)
    result = exercise_circulation_commands(backend, observer=observer)
    result["native_targeted_trace"] = {
        "checked": observer is not None,
        "commands": verify_circulation_trace(observer),
    }
    for exercise in (
        exercise_return_surplus_fifo_stability,
        exercise_return_expired_head_fifo_promotion,
        exercise_expiration_integrity,
        exercise_receipt_integrity,
        exercise_reference_integrity,
        exercise_retry_integrity,
        exercise_collision_integrity,
        exercise_circulation_constraints,
        exercise_surplus_rules,
    ):
        result.update(exercise(backend))
    result.update(exercise_native_commit_uncertainty(database))
    result.update(
        exercise_circulation_atomicity(
            backend,
            registry_count=lambda: database.entity_ids.count_documents({}),
        )
    )
    expiration_start = len(observer) if observer is not None else 0
    result.update(exercise_native_expiration_batches(database))
    if observer is not None:
        expiration_commands = observer[expiration_start:]
        reservation_counts = sum(
            command == "aggregate" and collection == "reservations"
            for command, collection, *_ in expiration_commands
        )
        # At most one quota check for each of 51 members and seven result page counts.
        assert reservation_counts <= 58, "Expiration repeatedly checked the same member quota"
        audit_writes = sum(
            command == "insert" and collection == "audit_events"
            for command, collection, *_ in expiration_commands
        )
        # The fixture is prepared directly. The service writes 501 audit events in two batches.
        assert audit_writes == 2, "Expiration sent individual journal insertions"
        result["expiration_reservation_count_queries"] = reservation_counts
        result["expiration_audit_insert_commands"] = audit_writes
    result.update(exercise_native_query_plans(database))
    if process_config is None:
        result["native_process_races"] = {"checked": False, "reason": "process_config absent"}
    else:
        result["native_process_races"] = {
            "checked": True,
            **exercise_circulation_races(backend, process_config),
        }
    return result
