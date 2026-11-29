"""Copy mutations and their creation receipts over shared persistence ports."""

import copy
import uuid

from ..edition_model import edition_supports, matches_edition
from ..receipt_storage import digest
from ..validation import ValidationError, is_unicode
from .authentication import authenticated, authenticated_query
from .catalogue import canonical_identity, missing, version_problem
from .catalogue_model import copy_data, etag, resource
from .receipts import RECEIPT_CAPACITY, RECEIPT_TTL, cached_problem, key_digest
from .results import ServiceResult, failure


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
