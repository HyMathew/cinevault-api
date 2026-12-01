"""Copy mutations and their creation receipts over shared persistence ports."""

import copy
import uuid

from ..catalogue_query import query_values
from ..circulation_model import available_after_reservations
from ..edition_model import EAN_PAGE_SIZE, edition_supports, matches_edition, valid_ean
from ..receipt_storage import digest
from ..validation import ValidationError, is_unicode
from .authentication import authenticated, authenticated_query
from .catalogue import canonical_identity, missing, version_problem
from .catalogue_model import copy_data, etag, resource
from .receipts import RECEIPT_CAPACITY, RECEIPT_TTL, cached_problem, key_digest
from .results import ServiceResult, failure

COPY_CODE_PREFIX = "CINEVAULT:COPY:"


def catalogue_title(movie):
    return {key: movie[key] for key in ("id", "title", "year")}


def lookup_edition(work, ean, after):
    films = work.catalogue.movies_by_ean(ean, after)
    rows = films[:EAN_PAGE_SIZE]
    return ServiceResult(
        200,
        body={
            "kind": "edition",
            "matches": [
                {"movie": catalogue_title(movie), "edition": edition}
                for movie in rows
                for edition in movie["editions"]
                if edition.get("ean") == ean
            ],
            "next_after": rows[-1]["id"] if len(films) > EAN_PAGE_SIZE else None,
        },
    )


def lookup_copy(work, identity, timestamp):
    item = work.catalogue.copy(identity)
    if item is None:
        return missing()
    movie_id = item["movie_id"]
    movie = work.catalogue.movie(movie_id)
    edition = next(
        (
            edition
            for edition in movie.get("editions", ())
            if edition["id"] == item.get("edition_id")
        ),
        None,
    )
    active_loan_id = work.circulation.active_loan_id(identity)
    waiting = work.circulation.queue_facts(movie_id, timestamp)["total"]
    free = work.circulation.inventory_counts(movie_id)["free"]
    state = (
        "on_loan" if active_loan_id else "damaged" if item["condition"] == "damaged" else "on_shelf"
    )
    return ServiceResult(
        200,
        body={
            "kind": "copy",
            "copy": resource(item),
            "movie": catalogue_title(movie),
            "edition": edition,
            "state": state,
            "active_loan_id": active_loan_id,
            "work_waiting": waiting,
            "work_available": available_after_reservations(free, waiting),
        },
    )


class CopyService:
    def __init__(self, persistence):
        self._persistence = persistence

    def _manage(self, token, timestamp, operation, *, read_only=False):
        def authorized(work, user, session):
            if user["role"] not in ("manager", "admin"):
                return failure(403, "forbidden", "Accès interdit.")
            return operation(work, user)

        execute = authenticated_query if read_only else authenticated
        return execute(self._persistence, token, timestamp, authorized)

    @staticmethod
    def _current(work, identity, if_match):
        if not canonical_identity(identity):
            return None, missing()
        entity = work.catalogue.copy(identity)
        if entity is None:
            return None, missing()
        return entity, version_problem(entity, if_match)

    def authorize(self, token, *, identity=None, if_match=None, timestamp):
        def authorize(work, user):
            if identity is not None:
                _, problem = self._current(work, identity, if_match)
                if problem is not None:
                    return problem
            return ServiceResult(204)

        return self._manage(token, timestamp, authorize, read_only=True)

    def work_snapshot(self, token, identity, parameters=(), *, timestamp):
        def read(work, user):
            query_values(parameters, set())
            movie = work.catalogue.movie(identity) if canonical_identity(identity) else None
            if movie is None:
                return missing()
            records = sorted(work.catalogue.copies_for_movie(identity), key=lambda row: row["id"])
            active = work.circulation.active_copy_ids(identity)
            free = sorted(
                row["id"]
                for row in records
                if row["id"] not in active and row["condition"] != "damaged"
            )
            waiting = work.circulation.queue_facts(identity, timestamp)["total"]
            return ServiceResult(
                200,
                body={
                    "movie": resource(movie),
                    "copies": [resource(row) for row in records],
                    "stock": {
                        "total": len(records),
                        "loaned": len(active),
                        "free": len(free),
                        "reserved": waiting,
                        "available": available_after_reservations(len(free), waiting),
                        "free_copy_ids": free,
                        "loaned_copy_ids": sorted(active),
                    },
                },
            )

        return self._manage(token, timestamp, read, read_only=True)

    def lookup(self, token, parameters, *, timestamp):
        def lookup(work, user):
            values = query_values(parameters, {"code", "after"})
            code = values.get("code", "")
            after = values.get("after")
            if not code.isascii() or not 1 <= len(code) <= len(COPY_CODE_PREFIX) + 36:
                raise ValidationError(
                    {"code": "Saisissez un identifiant de copie ou un EAN-13 valide."}
                )
            if valid_ean(code) and (after is None or canonical_identity(after)):
                return lookup_edition(work, code, after)
            identity = code.upper().removeprefix(COPY_CODE_PREFIX).lower()
            if after is None and canonical_identity(identity):
                return lookup_copy(work, identity, timestamp)
            raise ValidationError(
                {"code": "Saisissez un identifiant de copie ou un EAN-13 valide."}
            )

        return self._manage(token, timestamp, lookup, read_only=True)

    def create(self, token, data, *, key=None, timestamp):
        data = copy.deepcopy(data)
        copy_id, receipt_id = str(uuid.uuid4()), str(uuid.uuid4())

        def create(work, user):
            if type(data) is not dict or "movie_id" not in data:
                raise ValidationError({"body": "Champs invalides."})
            movie_id = data["movie_id"]
            if not isinstance(movie_id, str) or not is_unicode(movie_id):
                raise ValidationError({"movie_id": "Identifiant de film invalide."})
            attributes = copy_data(
                {name: value for name, value in data.items() if name != "movie_id"},
                allow_editions=True,
            )
            if attributes.get("edition_id") is None:
                attributes.pop("edition_id", None)
            key_hash = key_digest(key)
            request_hash = (
                digest({"movie_id": movie_id, **attributes}) if key_hash is not None else None
            )
            if key_hash is not None:
                work.receipts.prune_expired(timestamp)
                cached = work.receipts.get(user["id"], key_hash)
                if cached is not None:
                    problem = cached_problem(cached, "copy.create", request_hash, timestamp)
                    if problem is not None:
                        return problem
                    return ServiceResult(
                        201,
                        body=cached["response"],
                        headers={
                            "ETag": cached["response"]["_etag"],
                            "Idempotency-Replayed": "true",
                        },
                    )
                if work.receipts.count() >= RECEIPT_CAPACITY:
                    return failure(503, "receipt_capacity", "Capacité d’opérations atteinte.")
            movie = work.catalogue.movie(movie_id) if canonical_identity(movie_id) else None
            if movie is None:
                return missing()
            if not matches_edition(edition_supports(movie.get("editions", [])), attributes):
                return failure(
                    422,
                    "edition_mismatch",
                    "Cette édition ne correspond pas à l’œuvre et au support.",
                )
            entity = {"id": copy_id, "movie_id": movie_id, **attributes}
            work.catalogue.insert_copy(entity)
            body = resource(entity)
            if key_hash is not None:
                work.receipts.insert(
                    {
                        "id": receipt_id,
                        "actor_id": user["id"],
                        "key_hash": key_hash,
                        "request_hash": request_hash,
                        "operation": "copy.create",
                        "created_at": timestamp,
                        "expires_at": timestamp + RECEIPT_TTL,
                        "response": body,
                    }
                )
            return ServiceResult(201, body=body, headers={"ETag": etag(entity)})

        return self._manage(token, timestamp, create)

    def replace(self, token, identity, attributes, *, if_match, timestamp):
        attributes = copy.deepcopy(attributes)

        def replace(work, user):
            entity, problem = self._current(work, identity, if_match)
            if problem is not None:
                return problem
            replacement = {**entity, **copy_data(attributes, allow_editions=True)}
            if replacement.get("edition_id") is None:
                replacement.pop("edition_id", None)
            else:
                movie = work.catalogue.movie(replacement["movie_id"])
                if not matches_edition(edition_supports(movie.get("editions", [])), replacement):
                    return failure(
                        422,
                        "edition_mismatch",
                        "Cette édition ne correspond pas à l’œuvre et au support.",
                    )
            work.catalogue.save_copy(replacement)
            return ServiceResult(
                200, body=resource(replacement), headers={"ETag": etag(replacement)}
            )

        return self._manage(token, timestamp, replace)

    def delete(self, token, identity, *, if_match, timestamp):
        def delete(work, user):
            entity, problem = self._current(work, identity, if_match)
            if problem is not None:
                return problem
            if work.catalogue.has_copy_history(identity):
                return failure(409, "referenced", "Un historique de prêt référence cet exemplaire.")
            work.catalogue.delete_copy(identity)
            return ServiceResult(204)

        return self._manage(token, timestamp, delete)
