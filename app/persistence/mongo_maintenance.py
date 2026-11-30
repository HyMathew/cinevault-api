"""Explicit maintenance provisioning; never called by application startup."""

import copy

from bson import Int64
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure

from ..storage_v2 import COLLECTIONS
from .mongo_model import INT64_MAX, collection_indexes, collection_schemas

EDITION_VALIDATOR_FIELDS = {
    "movies": ("properties", "editions"),
    "copies": ("properties", "edition_id"),
}


def auxiliary_schemas():
    identity = copy.deepcopy(collection_schemas()["users"]["properties"]["_id"])
    return {
        "coordination": {
            "bsonType": "object",
            "additionalProperties": False,
            "required": ["_id", "revision"],
            "properties": {
                "_id": {"enum": ["business"]},
                "revision": {"bsonType": "long", "minimum": 0, "maximum": INT64_MAX},
            },
        },
        "entity_ids": {
            "bsonType": "object",
            "additionalProperties": False,
            "required": ["_id", "kind"],
            "properties": {
                "_id": identity,
                "kind": {"enum": [name for name in COLLECTIONS if name != "auth_attempts"]},
            },
        },
    }


def _check_options(options, schema):
    if (
        options.get("validator") != {"$jsonSchema": schema}
        or options.get("validationLevel", "strict") != "strict"
        or options.get("validationAction", "error") != "error"
        or options.get("capped", False)
        or options.get("collation", {"locale": "simple"}).get("locale") != "simple"
    ):
        raise ValueError("Existing MongoDB collection requires an explicit migration")


def _check_indexes(existing, required):
    by_name = {entry["name"]: entry for entry in existing}
    names = {entry["name"] for entry in required}
    for name, entry in by_name.items():
        if (
            name != "_id_"
            and name not in names
            and (entry.get("unique", False) or "expireAfterSeconds" in entry)
        ):
            raise ValueError("Unexpected constraining MongoDB index")
    for spec in required:
        previous = by_name.get(spec["name"])
        if previous and (
            list(previous["key"].items()) != spec["key"]
            or bool(previous.get("unique", False)) != bool(spec.get("unique", False))
            or previous.get("partialFilterExpression") != spec.get("partialFilterExpression")
            or "expireAfterSeconds" in previous
            or "collation" in previous
        ):
            raise ValueError("Existing MongoDB index requires an explicit migration")


def edition_validator_pairs():
    """Prior and expanded schemas for the three collection validators that gain fields."""
    schemas = collection_schemas()
    changes = []
    for name, path in EDITION_VALIDATOR_FIELDS.items():
        new = schemas[name]
        previous = copy.deepcopy(new)
        del previous[path[0]][path[1]]
        changes.append((name, previous, new))
    new = schemas["idempotency_records"]
    previous = copy.deepcopy(new)
    responses = [option["properties"]["response"] for option in previous["oneOf"]]
    matches = [response for response in responses if "edition_id" in response.get("properties", {})]
    if len(matches) != 1:
        raise ValueError("Expected one copy receipt validator")
    del matches[0]["properties"]["edition_id"]
    return [*changes, ("idempotency_records", previous, new)]


def expand_edition_validators(database):
    """Expand validators on a backed-up candidate with writers stopped.

    Check the three original specifications before changing one. A retry can
    resume from any combination of the original and expanded specifications.
    """
    return _expand_validators(database, edition_validator_pairs())


def expand_collection_name_validator(database):
    """Allow private shelf names without changing existing account documents."""
    new = collection_schemas()["users"]
    previous = copy.deepcopy(new)
    del previous["properties"]["collection_names"]
    return _expand_validators(database, [("users", previous, new)])


def _expand_validators(database, pairs):
    pending = []
    collection_names = set(database.list_collection_names())
    for name, previous, new in pairs:
        if name not in collection_names:
            raise ValueError("MongoDB collection is missing")
        options = database[name].options()
        if options.get("validator") == {"$jsonSchema": new}:
            _check_options(options, new)
        else:
            _check_options(options, previous)
            pending.append((name, new))
    for name, new in pending:
        database.command(
            "collMod",
            name,
            validator={"$jsonSchema": new},
            validationLevel="strict",
            validationAction="error",
        )
    for name, _previous, new in pairs:
        _check_options(database[name].options(), new)
    return {
        "status": "expanded" if pending else "already_expanded",
        "collections": [name for name, _ in pending],
    }


def provision(database):
    """Create missing specifications; never collMod, replace data or reset revision.

    This is for a new candidate or an already provisioned database. Importing a
    pre-existing uncoordinated dataset requires its separate migration tool.
    """
    schemas = {**collection_schemas(), **auxiliary_schemas()}
    indexes = collection_indexes()
    existing = {entry["name"]: entry for entry in database.list_collections()}
    for name, schema in schemas.items():
        if name in existing:
            if existing[name]["type"] != "collection":
                raise ValueError("Persistence name already belongs to a non-collection")
            _check_options(existing[name].get("options", {}), schema)
            _check_indexes(list(database[name].list_indexes()), indexes.get(name, []))
    coordinated = "coordination" in existing and "entity_ids" in existing
    if coordinated:
        coordinated = database.coordination.find_one({"_id": "business"}) is not None
    if not coordinated and any(
        database[name].find_one({}, {"_id": 1}) is not None
        for name in collection_schemas()
        if name in existing
    ):
        raise ValueError("Existing MongoDB data requires a coordinated migration")

    for name, schema in schemas.items():
        if name not in existing:
            try:
                database.create_collection(
                    name,
                    validator={"$jsonSchema": schema},
                    validationLevel="strict",
                    validationAction="error",
                )
            except CollectionInvalid:
                _check_options(database[name].options(), schema)
            except OperationFailure as exc:
                if exc.code != 48:
                    raise
                _check_options(database[name].options(), schema)
        for spec in indexes.get(name, []):
            options = {key: value for key, value in spec.items() if key != "key"}
            database[name].create_index(spec["key"], **options)
    try:
        database.coordination.insert_one({"_id": "business", "revision": Int64(0)})
    except DuplicateKeyError:
        pass
    coordinate = database.coordination.find_one({"_id": "business"})
    if (
        coordinate is None
        or set(coordinate) != {"_id", "revision"}
        or type(coordinate["revision"]) is not Int64
        or not 0 <= coordinate["revision"] <= INT64_MAX
    ):
        raise ValueError("Invalid existing MongoDB coordination state")
    return {"collections": len(schemas), "indexes": sum(map(len, indexes.values()))}
