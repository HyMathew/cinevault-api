"""Validation and reference matching for commercial editions owned by a film."""

import re
import uuid

from .validation import is_unicode

EDITION_SUPPORTS = ("dvd", "blu-ray", "vhs", "autre")
MAX_EDITIONS = 40
EAN_PAGE_SIZE = 10
EDITION_REQUIRED = {"id", "label", "support"}
EDITION_OPTIONAL = {"publisher", "publication_year", "ean"}


def edition_identity(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _edition_text(value):
    return (
        isinstance(value, str)
        and is_unicode(value)
        and 1 <= len(value) <= 160
        and value.strip() == value
    )


def valid_ean(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{13}", value) is None:
        return False
    return sum(int(digit) * (1 if i % 2 == 0 else 3) for i, digit in enumerate(value)) % 10 == 0


def valid_editions(items):
    if not isinstance(items, list) or len(items) > MAX_EDITIONS:
        return False
    identifiers = set()
    for edition in items:
        if (
            not isinstance(edition, dict)
            or not EDITION_REQUIRED.issubset(edition)
            or set(edition) - EDITION_REQUIRED - EDITION_OPTIONAL
            or not edition_identity(edition["id"])
            or edition["id"] in identifiers
            or not _edition_text(edition["label"])
            or edition["support"] not in EDITION_SUPPORTS
        ):
            return False
        if "publisher" in edition and not _edition_text(edition["publisher"]):
            return False
        if "publication_year" in edition and (
            type(edition["publication_year"]) is not int
            or not 1888 <= edition["publication_year"] <= 2100
        ):
            return False
        if "ean" in edition and not valid_ean(edition["ean"]):
            return False
        identifiers.add(edition["id"])
    return True


def edition_supports(editions):
    return {item["id"]: item["support"] for item in editions}


def matches_edition(supports, copy):
    identity = copy.get("edition_id")
    return identity is None or supports.get(identity) == copy["support"]
