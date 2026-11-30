"""Canonical catalogue query values and Unicode keys shared by both adapters."""

from dataclasses import dataclass

from .validation import SUPPORTS, ValidationError, is_unicode

MOVIE_KEYS = frozenset({"search_key", "title_key", "director_key", "genre_keys"})
RELATED_MOVIE_LIMIT = 4
GENRE_FILTER_LENGTH = 80
DIRECTOR_FILTER_LENGTH = 320
CASEFOLD_EXPANSION = 3
type MovieKey = tuple[str, int, str]


def movie_identity_key(movie) -> MovieKey:
    return movie["title"].casefold(), movie["year"], movie["director"].casefold()


def movie_keys(movie):
    if (
        not isinstance(movie.get("title"), str)
        or not isinstance(movie.get("director"), str)
        or type(movie.get("actors")) is not list
        or type(movie.get("genres")) is not list
        or any(not isinstance(value, str) for value in [*movie["actors"], *movie["genres"]])
    ):
        raise ValueError("Movie keys require canonical text fields")
    return {
        "title_key": movie["title"].casefold(),
        "director_key": movie["director"].casefold(),
        "search_key": " ".join([movie["title"], movie["director"], *movie["actors"]]).casefold(),
        "genre_keys": [genre.casefold() for genre in movie["genres"]],
    }


@dataclass(frozen=True)
class MovieQuery:
    query: str = ""
    genre: str = ""
    year: int | None = None
    support: str = ""
    sort: str = "title"
    limit: int = 24
    offset: int = 0
    actor: str = ""
    director: str = ""
    decade: int | None = None

    def __post_init__(self):
        if (
            any(
                type(value) is not str or not is_unicode(value)
                for value in (
                    self.query,
                    self.genre,
                    self.support,
                    self.sort,
                    self.actor,
                    self.director,
                )
            )
            or self.query != self.query.strip().casefold()
            or self.genre != self.genre.strip().casefold()
            or len(self.query) > 200
            or len(self.genre) > GENRE_FILTER_LENGTH * CASEFOLD_EXPANSION
            or len(self.actor) > 160
            or self.actor != self.actor.strip()
            or len(self.director) > DIRECTOR_FILTER_LENGTH * CASEFOLD_EXPANSION
            or self.director != self.director.strip().casefold()
            or self.support not in ("", *SUPPORTS)
            or self.sort not in ("title", "-title", "year", "-year")
            or type(self.limit) is not int
            or not 1 <= self.limit <= 100
            or type(self.offset) is not int
            or not 0 <= self.offset <= 10000
            or (
                self.decade is not None
                and (
                    type(self.decade) is not int
                    or not 1880 <= self.decade <= 2100
                    or self.decade % 10
                )
            )
            or (
                self.year is not None
                and (type(self.year) is not int or not 1888 <= self.year <= 2100)
            )
        ):
            raise ValueError("Invalid canonical movie query")


def query_values(parameters, allowed):
    values = {}
    for name, value in parameters:
        if name not in allowed or name in values or type(value) is not str or not is_unicode(value):
            raise ValidationError({"query": "Paramètres invalides."})
        values[name] = value
    return values


def parse_movie_query(parameters):
    values = query_values(
        parameters,
        {
            "q",
            "genre",
            "year",
            "support",
            "sort",
            "limit",
            "offset",
            "include",
            "actor",
            "director",
            "decade",
        },
    )
    projection = values.get("include")
    if projection is not None and projection not in ("availability", "availability-by-support"):
        raise ValidationError({"include": "Projection inconnue."})

    def integer(name, default, lower, upper):
        try:
            value = int(values.get(name, default))
            if not lower <= value <= upper:
                raise ValueError()
            return value
        except ValueError:
            raise ValidationError({name: "Valeur invalide."}) from None

    limit, offset = integer("limit", 24, 1, 100), integer("offset", 0, 0, 10000)
    year = integer("year", 1888, 1888, 2100) if "year" in values else None
    decade = integer("decade", 1880, 1880, 2100) if "decade" in values else None
    genre = values.get("genre", "").strip()
    director = values.get("director", "").strip()
    try:
        if len(genre) > GENRE_FILTER_LENGTH or len(director) > DIRECTOR_FILTER_LENGTH:
            raise ValueError("Editorial filter exceeds the documented input size")
        query = MovieQuery(
            query=values.get("q", "").strip().casefold(),
            genre=genre.casefold(),
            year=year,
            support=values.get("support", ""),
            sort=values.get("sort", "title"),
            limit=limit,
            offset=offset,
            actor=values.get("actor", "").strip(),
            director=director.casefold(),
            decade=decade,
        )
    except ValueError:
        raise ValidationError({"query": "Filtre ou tri invalide."}) from None
    return query, projection
