"""AniList anime (and manga) GraphQL crawler.

Paginates the full AniList catalog via their public GraphQL endpoint. No API
key required. Covers both ANIME and MANGA media types via ``--type``
(default ``ANIME``; ``ALL`` walks both, one after the other).

AniList pagination is GraphQL page/perPage with a ``pageInfo.hasNextPage``
end signal, and the engine's shared ``get_json`` is GET-only, so
:func:`post_graphql` posts the query. AniList answers no more than 5000 entries
of one query and answers HTTP 400 past them. A media type with more entries is
cut short: the run walks the other types, warns, and keeps its checkpoint open.
A type that fails does not stop the others, and the run raises at its end. The
cursor is ``{"type_idx": i, "page": P}``, walking ``self.media_types`` (set from
``--type`` in :meth:`configure`), with the types that are ``"done"``,
``"failed"`` (and their page) or ``"capped"``.

Run it::

    python -m harvestkit anilist_anime [--output DIR] [--limit N] [--delay SECS]
                                                 [--type {ANIME,MANGA,ALL}]
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from harvestkit.checkpoint import (dataset_size, default_output_dir,
                                   load_checkpoint, save_checkpoint)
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
        self._retry = True  # try the failed types of the checkpoint once
        self._open: Optional[Dict[str, Any]] = None  # an unfinished end of a walk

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
        retry, self._retry = self._retry, False
        type_idx = int(cursor.get("type_idx", 0))
        page = int(cursor.get("page", 1))
        done = list(cursor.get("done", []))
        failed = dict(cursor.get("failed", {}))
        capped = list(cursor.get("capped", []))
        if retry and failed and type_idx >= len(self.media_types):
            type_idx = next((i for i, t in enumerate(self.media_types) if t in failed),
                            type_idx)
            if type_idx < len(self.media_types):
                page = failed.pop(self.media_types[type_idx])

        rows: List[Dict[str, Any]] = []
        if type_idx < len(self.media_types):
            media_type = self.media_types[type_idx]
            try:
                data = post_graphql(
                    self, _QUERY, {"page": page, "perPage": PAGE_SIZE, "type": media_type},
                    f"{media_type} page {page}", endless=True)
            except Exception as exc:  # post_graphql gave up on this type
                if (isinstance(exc, requests.HTTPError)
                        and exc.response.status_code == 400
                        and "Page depth" in exc.response.text):
                    capped.append(media_type)
                else:
                    failed[media_type] = page
                more = False
            else:
                rows = [row for row in map(self.map_row, data["media"]) if row is not None]
                more = data["pageInfo"]["hasNextPage"]
                if not more and (failed or capped):
                    done.append(media_type)  # a later run skips it
            if more:
                page += 1
            else:
                type_idx += 1
                while (type_idx < len(self.media_types)
                       and self.media_types[type_idx] in done + capped):
                    type_idx += 1
                page = (failed.pop(self.media_types[type_idx], 1)
                        if type_idx < len(self.media_types) else 1)

        left = {key: value for key, value in (("failed", failed), ("capped", capped)) if value}
        state = {"type_idx": type_idx, "page": page, **({"done": done} if done else {}), **left}
        if type_idx < len(self.media_types):
            return rows, state
        self._open = state if left else None
        # the engine records them with the end: no stop leaves "complete"
        for media_type in (*failed, *capped):
            self.item_failed(media_type)
        return rows, None

    def _reopen(self, out_dir: Path) -> None:
        """Take up the failed types of the checkpoint."""
        ckpt = load_checkpoint(self.name, out_dir)
        if not ckpt.pop("failed", None):  # fetch() reports those that fail again
            return
        if ckpt.get("cursor") is None:  # a stop before run() wrote the open types
            ckpt.pop("cursor", None)  # walk again: known entries are not added twice
        save_checkpoint(self.name, ckpt, out_dir)

    def run(self, output_dir: Optional[Path] = None, *, limit: int = 0) -> int:
        """As :meth:`Source.run`. A harvest with a type that is cut short or
        failed keeps an open checkpoint; a failed type then raises."""
        out_dir = output_dir or default_output_dir()
        self._retry, self._open = True, None
        self._reopen(out_dir)
        total = super().run(out_dir, limit=limit)
        if not self._open:
            return total
        save_checkpoint(self.name, {**load_checkpoint(self.name, out_dir),
                                    "cursor": self._open, "total": total,
                                    "size": dataset_size(self.name, out_dir)}, out_dir)
        if self._open.get("capped"):
            LOG.warning("[%s] not complete: AniList answers no more than 5000 entries "
                        "of one type, so %s is cut short. Use anilist_crawl.",
                        self.name, ", ".join(self._open["capped"]))
        if self._open.get("failed"):
            raise RuntimeError(f"AniList failed for {', '.join(self._open['failed'])}; "
                               "the next run tries again")
        return total


def post_graphql(source: PaginatedJSONSource, query: str, variables: Dict[str, Any],
                 what: str, *, endless: bool = False) -> Dict[str, Any]:
    """The ``Page`` object that AniList answers for *query*.

    A network or HTTP error and an unreadable reply are counted apart. Each
    has ``source.max_retries`` attempts, and at least one. With *endless*, a
    network or HTTP error is tried until it passes. HTTP 429 is always tried
    until it passes. HTTP 400 is raised at once.
    """
    headers = {
        "User-Agent": source.user_agent,
        "Content-Type": "application/json",
        "Accept": source.accept,
    }
    payload = {"query": query, "variables": variables}
    no_answer = unreadable = 0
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
            if status == 200:
                unreadable += 1
                attempt, forever = unreadable, False
            else:
                no_answer += 1
                attempt, forever = no_answer, endless
            if status == 400 or (attempt >= source.max_retries and not forever):
                LOG.error("[%s] %s failed: %s", source.name, what, exc)
                raise
            wait = source.backoff_base * (1 if forever else attempt)
            LOG.warning("[%s] %s: %s (attempt %d), retrying in %.0fs", source.name,
                        what, exc, attempt, wait)
            time.sleep(wait)


if __name__ == "__main__":
    raise SystemExit(run_cli(AniListAnimeSource))
