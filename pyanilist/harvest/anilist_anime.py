"""AniList anime (and manga) GraphQL crawler.

Paginates the full AniList catalog via their public GraphQL endpoint. No API
key required. Covers both ANIME and MANGA media types via ``--type``
(default ``ANIME``; ``ALL`` walks both, one after the other).

AniList pagination is GraphQL page/perPage with a ``pageInfo.hasNextPage``
end signal, and the engine's shared ``get_json`` is GET-only, so
:func:`post_graphql` posts the query. AniList answers no more than 5000 entries
of one query and answers HTTP 400 past them. A media type with more entries is
cut short: the run walks the other types and then raises. The cursor is ``{"type_idx": i, "page": P}``,
walking ``self.media_types`` (set from ``--type`` in :meth:`configure`), with a
``"capped"`` list of the types that are cut short.

Run it::

    python -m harvestkit anilist_anime [--output DIR] [--limit N] [--delay SECS]
                                                 [--type {ANIME,MANGA,ALL}]
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

import requests
from harvestkit.engine import PaginatedJSONSource, register, run_cli

GRAPHQL_URL = "https://graphql.anilist.co"
PAGE_SIZE = 50  # AniList max is 50 per page
LOG = logging.getLogger("metadatarr.scrapers")

_QUERY = """
query ($page: Int, $perPage: Int, $type: MediaType) {
  Page(page: $page, perPage: $perPage) {
    pageInfo {
      hasNextPage
      currentPage
      lastPage
      total
    }
    media(type: $type, sort: ID) {
      id
      idMal
      title { romaji english native }
      type
      format
      status
      episodes
      duration
      chapters
      volumes
      countryOfOrigin
      source
      startDate { year month day }
      endDate { year month day }
      season
      seasonYear
      genres
      tags { name category isAdult }
      studios(isMain: true) { nodes { id name } }
      averageScore
      popularity
      favourites
      isAdult
    }
  }
}
"""


def _date_str(d: Optional[Dict]) -> Optional[str]:
    if not d:
        return None
    y, m, day = d.get("year"), d.get("month"), d.get("day")
    if y:
        parts = [str(y)]
        if m:
            parts.append(f"{m:02d}")
            if day:
                parts.append(f"{day:02d}")
        return "-".join(parts)
    return None


@register
class AniListAnimeSource(PaginatedJSONSource):
    name = "anilist_anime"
    id_field = "anilist_id"
    default_delay = 0.7

    base = GRAPHQL_URL
    accept = "application/json"

    def __init__(self, *, delay: Optional[float] = None) -> None:
        super().__init__(delay=delay)
        self.media_types: List[str] = ["ANIME"]

    @classmethod
    def add_cli_arguments(cls, parser) -> None:
        parser.add_argument("--type", choices=["ANIME", "MANGA", "ALL"], default="ANIME")

    def configure(self, args) -> None:
        mtype = getattr(args, "type", "ANIME")
        self.media_types = ["ANIME", "MANGA"] if mtype == "ALL" else [mtype]

    def initial_cursor(self) -> Dict[str, int]:
        return {"type_idx": 0, "page": 1}

    def map_row(self, m: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        title = m.get("title") or {}
        studios = m.get("studios") or {}
        studio_nodes = studios.get("nodes") or []
        tags = m.get("tags") or []
        return {
            "anilist_id": m.get("id"),
            "mal_id": m.get("idMal"),
            "title_romaji": title.get("romaji"),
            "title_english": title.get("english"),
            "title_native": title.get("native"),
            "type": m.get("type"),
            "format": m.get("format"),
            "status": m.get("status"),
            "episodes": m.get("episodes"),
            "duration": m.get("duration"),
            "chapters": m.get("chapters"),
            "volumes": m.get("volumes"),
            "country_of_origin": m.get("countryOfOrigin"),
            "source_material": m.get("source"),
            "start_date": _date_str(m.get("startDate")),
            "end_date": _date_str(m.get("endDate")),
            "season": m.get("season"),
            "season_year": m.get("seasonYear"),
            "genres": m.get("genres") or [],
            "tags": [t.get("name") for t in tags if not t.get("isAdult") and t.get("name")],
            "studios": [s.get("name") for s in studio_nodes if s.get("name")],
            "studio_ids": [s.get("id") for s in studio_nodes if s.get("id")],
            "average_score": m.get("averageScore"),
            "popularity": m.get("popularity"),
            "favourites": m.get("favourites"),
            "is_adult": m.get("isAdult", False),
        }

    def fetch(self, cursor: Dict[str, Any]):
        type_idx = int(cursor.get("type_idx", 0))
        page = int(cursor.get("page", 1))
        capped = list(cursor.get("capped", []))
        if type_idx >= len(self.media_types):
            if capped:
                raise RuntimeError(
                    f"AniList answers no more than 5000 entries of one type: "
                    f"{', '.join(capped)} is cut short. Use anilist_crawl.")
            return [], None
        media_type = self.media_types[type_idx]

        try:
            page_data = post_graphql(
                self, _QUERY, {"page": page, "perPage": PAGE_SIZE, "type": media_type},
                f"{media_type} page {page}", endless=True)
        except requests.HTTPError as exc:
            if exc.response.status_code != 400 or "Page depth" not in exc.response.text:
                raise
            LOG.warning("[%s] %s is cut short at 5000 entries", self.name, media_type)
            capped.append(media_type)
            page_data = {"media": [], "pageInfo": {"hasNextPage": False}}

        rows = []
        for m in page_data["media"]:
            row = self.map_row(m)
            if row is not None:
                rows.append(row)

        if page_data["pageInfo"]["hasNextPage"]:
            next_cursor = {"type_idx": type_idx, "page": page + 1}
        else:
            next_type_idx = type_idx + 1
            next_cursor = ({"type_idx": next_type_idx, "page": 1}
                           if next_type_idx < len(self.media_types) or capped else None)
        if next_cursor and capped:
            next_cursor["capped"] = capped
        return rows, next_cursor


def post_graphql(source: PaginatedJSONSource, query: str, variables: Dict[str, Any],
                 what: str, *, endless: bool = False) -> Dict[str, Any]:
    """The ``Page`` object that AniList answers for *query*.

    A failed request is tried ``source.max_retries`` times, then its error is
    raised. With *endless*, a network error or an HTTP error status is tried
    until it passes. HTTP 429 is always tried until it passes. HTTP 400 is
    raised at once.
    """
    headers = {
        "User-Agent": source.user_agent,
        "Content-Type": "application/json",
        "Accept": source.accept,
    }
    payload = {"query": query, "variables": variables}
    attempt = 0
    while True:
        source.throttle.wait()
        status = None
        try:
            resp = source.session().post(source.base, json=payload, headers=headers,
                                         timeout=source.timeout)
            status = resp.status_code
            if status == 429:
                retry_after = int(resp.headers.get("Retry-After", 60))
                LOG.warning("[%s] %s: HTTP 429, retrying in %ds", source.name, what,
                            retry_after)
                time.sleep(retry_after)
                continue
            resp.raise_for_status()
            data = resp.json()
            if data.get("errors"):
                raise RuntimeError(f"AniList GraphQL error at {what}: {data['errors']}")
            page = data["data"]["Page"]
            page["media"], page["pageInfo"]["hasNextPage"]  # a reply without them fails
            return page
        except Exception as exc:
            attempt += 1
            # no reply, or an error status
            forever = endless and status != 200
            if status == 400 or (attempt >= source.max_retries and not forever):
                LOG.error("[%s] %s failed: %s", source.name, what, exc)
                raise
            wait = source.backoff_base * (1 if forever else attempt)
            LOG.warning("[%s] %s: %s (attempt %d), retrying in %.0fs", source.name,
                        what, exc, attempt, wait)
            time.sleep(wait)


if __name__ == "__main__":
    raise SystemExit(run_cli(AniListAnimeSource))
