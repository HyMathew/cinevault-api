"""Catalogue resources; entity versions prevent silent stale replacements."""

from flask import Blueprint, current_app, request, url_for

from .catalogue_query import query_values
from .enterprise_auth import bearer, no_cache, now, payload, run_service
from .services.catalogue import CatalogueService
from .services.catalogue_model import COPY_FIELDS, COPY_OPTIONAL, copy_data, movie_data
from .services.catalogue_model import MOVIE_FIELDS as MOVIE_FIELDS
from .services.copies import CopyService
from .services.public_catalogue import PublicCatalogueService
from .validation import ValidationError

bp = Blueprint("enterprise_catalogue", __name__, url_prefix="/api/v1")
bp.after_request(no_cache)


def catalogue_service():
    return CatalogueService(current_app.extensions["enterprise_persistence"])


def copy_service():
    return CopyService(current_app.extensions["enterprise_persistence"])


def public_catalogue_service():
    return PublicCatalogueService(current_app.extensions["enterprise_persistence"])


def prepare_movie(optional, movie_id=None):
    gate = run_service(
        lambda: catalogue_service().authorize(
            bearer(), identity=movie_id, if_match=request.headers.get("If-Match"), timestamp=now()
        )
    )
    if gate.status_code != 204:
        return gate
    data = payload(MOVIE_FIELDS, optional)
    attributes = movie_data(data)
    initial = copy_data(data["initial_copy"]) if "initial_copy" in data else None
    if "external_id" in data:
        if data["external_id"] is None:
            attributes["external_source"] = None
        else:
            from .enterprise_metadata import load_detail, metadata_failure
            from .metadata import MetadataUnavailable

            try:
                film = load_detail(data["external_id"])["film"]
            except MetadataUnavailable as exc:
                return metadata_failure(exc)
            attributes["external_source"] = {
                "qid": film["id"],
                "revision": film["revision"],
                "retrieved_at": film["retrieved_at"],
            }
    return {"attributes": attributes, "initial_copy": initial}


@bp.get("/movies")
def list_movies():
    return run_service(
        lambda: public_catalogue_service().movies(
            list(request.args.items(multi=True)), timestamp=now()
        )
    )


@bp.get("/movies/<movie_id>")
def get_movie(movie_id):
    def selected_movie():
        if "include" not in request.args:
            return public_catalogue_service().movie(movie_id)
        values = query_values(list(request.args.items(multi=True)), {"include"})
        if values["include"] == "related":
            return public_catalogue_service().movie(movie_id, include_related=True)
        if values["include"] == "dossier":
            return public_catalogue_service().movie(movie_id, include_dossier=True, timestamp=now())
        raise ValidationError({"include": "Projection inconnue."})

    return run_service(selected_movie)


@bp.post("/movies")
def create_movie():
    prepared = prepare_movie(("genres", "initial_copy", "external_id", "editions"))
    if not isinstance(prepared, dict):
        return prepared
    response = run_service(
        lambda: catalogue_service().create(
            bearer(), prepared["attributes"], initial_copy=prepared["initial_copy"], timestamp=now()
        )
    )
    if response.status_code == 201:
        response.headers["Location"] = url_for(
            "enterprise_catalogue.get_movie", movie_id=response.get_json()["id"]
        )
    return response


@bp.put("/movies/<movie_id>")
def replace_movie(movie_id):
    prepared = prepare_movie(("genres", "external_id", "editions"), movie_id)
    if not isinstance(prepared, dict):
        return prepared
    return run_service(
        lambda: catalogue_service().replace(
            bearer(),
            movie_id,
            prepared["attributes"],
            if_match=request.headers.get("If-Match"),
            timestamp=now(),
        )
    )


@bp.delete("/movies/<movie_id>")
def delete_movie(movie_id):
    return run_service(
        lambda: catalogue_service().delete(
            bearer(), movie_id, if_match=request.headers.get("If-Match"), timestamp=now()
        )
    )


@bp.get("/copies")
def list_copies():
    return run_service(
        lambda: public_catalogue_service().copies(list(request.args.items(multi=True)))
    )


@bp.get("/inventory/movies/<movie_id>")
def inventory_work(movie_id):
    return run_service(
        lambda: copy_service().work_snapshot(
            bearer(), movie_id, list(request.args.items(multi=True)), timestamp=now()
        )
    )


@bp.get("/inventory/lookup")
def inventory_lookup():
    return run_service(
        lambda: copy_service().lookup(
            bearer(),
            list(request.args.items(multi=True)),
            timestamp=now(),
        )
    )


@bp.get("/copies/<copy_id>")
def get_copy(copy_id):
    return run_service(lambda: public_catalogue_service().copy(copy_id))


@bp.post("/copies")
def create_copy():
    gate = run_service(lambda: copy_service().authorize(bearer(), timestamp=now()))
    if gate.status_code != 204:
        return gate
    data = payload(("movie_id", *COPY_FIELDS), COPY_OPTIONAL)
    response = run_service(
        lambda: copy_service().create(
            bearer(), data, key=request.headers.get("Idempotency-Key"), timestamp=now()
        )
    )
    if response.status_code == 201:
        response.headers["Location"] = url_for(
            "enterprise_catalogue.get_copy", copy_id=response.get_json()["id"]
        )
    return response


@bp.put("/copies/<copy_id>")
def replace_copy(copy_id):
    gate = run_service(
        lambda: copy_service().authorize(
            bearer(), identity=copy_id, if_match=request.headers.get("If-Match"), timestamp=now()
        )
    )
    if gate.status_code != 204:
        return gate
    data = payload(COPY_FIELDS, COPY_OPTIONAL)
    return run_service(
        lambda: copy_service().replace(
            bearer(), copy_id, data, if_match=request.headers.get("If-Match"), timestamp=now()
        )
    )


@bp.delete("/copies/<copy_id>")
def delete_copy(copy_id):
    return run_service(
        lambda: copy_service().delete(
            bearer(), copy_id, if_match=request.headers.get("If-Match"), timestamp=now()
        )
    )
