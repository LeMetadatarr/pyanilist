"""AniList anime (and manga) GraphQL crawler.

Paginates the full AniList catalog via their public GraphQL endpoint. No API
key required. Covers both ANIME and MANGA media types via ``--type``
(default ``ANIME``; ``ALL`` walks both, one after the other).

The engine's shared ``get_json`` is GET-only, so :func:`post_graphql` posts the
query. Each type is read by id: from 1 to the highest id that AniList has for
it, :data:`BATCH_SIZE` ids at a time (:func:`of_ids`). A listing by page would
stop at 5000 entries, and would skip an entry when one before it is removed.
A type that fails does not stop the others, and the run raises at its end. The
cursor is ``{"type_idx": i, "after": id}``, walking ``self.media_types`` (set
from ``--type`` in :meth:`configure`), with the types that are ``"done"`` or
``"failed"`` (and the id to go on after).

Run it::

    python -m harvestkit anilist_anime [--output DIR] [--limit N] [--delay SECS]
                                                 [--type {ANIME,MANGA,ALL}]
"""
from __future__ import annotations

import json
import logging
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from harvestkit.checkpoint import (dataset_size, default_output_dir,
                                   load_checkpoint, save_checkpoint)
from harvestkit.engine import PaginatedJSONSource, register, run_cli

GRAPHQL_URL = "https://graphql.anilist.co"
PAGE_SIZE = 50  # AniList max is 50 per page
BATCH_SIZE = 500  # ids of one batch
MIN_DELAY = 0.5  # seconds, whatever limit the header names
LOG = logging.getLogger("metadatarr.scrapers")

_QUERY = """
query ($page: Int, $perPage: Int, $type: MediaType, $ids: [Int]) {
  Page(page: $page, perPage: $perPage) {
    pageInfo {
      hasNextPage
      currentPage
      lastPage
      total
    }
    media(type: $type, id_in: $ids, sort: ID) {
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


_TOP_QUERY = """
query ($type: MediaType) {
  Page(page: 1, perPage: 1) {
    pageInfo { hasNextPage }
    media(type: $type, sort: ID_DESC) { id }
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
    default_delay = 2.0  # 30 requests a minute, until AniList names its limit

    base = GRAPHQL_URL
    accept = "application/json"

    def __init__(self, *, delay: Optional[float] = None) -> None:
        super().__init__(delay=delay)
        self.follows_limit = delay is None
        self.media_types: List[str] = ["ANIME"]
        self._retry = True  # try the failed types of the checkpoint once
        self._open: Optional[Dict[str, Any]] = None  # an unfinished end of a walk
        self._tops: Dict[str, int] = {}  # the highest id of a type, asked each run
        self._output_dir: Optional[Path] = None  # set by the engine

    @classmethod
    def add_cli_arguments(cls, parser) -> None:
        parser.add_argument("--type", choices=["ANIME", "MANGA", "ALL"], default="ANIME")

    def configure(self, args) -> None:
        mtype = getattr(args, "type", "ANIME")
        self.media_types = ["ANIME", "MANGA"] if mtype == "ALL" else [mtype]

    def initial_cursor(self) -> Dict[str, int]:
        return {"type_idx": 0}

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

    def _top(self, media_type: str, after: int) -> int:
        """The highest id that AniList has for *media_type*."""
        if media_type not in self._tops:
            data = post_graphql(self, _TOP_QUERY, {"type": media_type},
                                f"highest {media_type} id", endless=True)
            top = data["media"][0]["id"]
            stored = highest_stored(self._output_dir, media_type)
            if stored > top:  # a wrong answer would drop the rows past it
                LOG.warning("[%s] AniList names %d as its highest %s id, and the dataset has "
                            "%d: reading up to %d", self.name, top, media_type, stored, stored)
                top = stored
            self._tops[media_type] = top
            batches = max(math.ceil((top - after) / BATCH_SIZE), 0)
            LOG.info("[%s] %s: reading the ids %d to %d, in %d batches or more, about "
                     "%d minutes or more at 30 requests a minute", self.name, media_type,
                     after + 1, top, batches, math.ceil(batches / 30))
        return self._tops[media_type]

    def fetch(self, cursor: Dict[str, Any]):
        retry, self._retry = self._retry, False
        type_idx = int(cursor.get("type_idx", 0))
        after = int(cursor.get("after", 0))
        done = list(cursor.get("done", []))
        failed = dict(cursor.get("failed", {}))
        if cursor.get("capped"):  # pyanilist 1.0.1a1 and older stopped at 5000 entries
            if type_idx < len(self.media_types):
                failed[self.media_types[type_idx]] = after
                type_idx = len(self.media_types)
            failed.update(dict.fromkeys(cursor["capped"], 0))
        if retry and failed and type_idx >= len(self.media_types):
            type_idx = next((i for i, t in enumerate(self.media_types) if t in failed),
                            type_idx)
            if type_idx < len(self.media_types):
                after = _after(failed.pop(self.media_types[type_idx]))

        rows: List[Dict[str, Any]] = []
        if type_idx < len(self.media_types):
            media_type = self.media_types[type_idx]
            media: List[Dict[str, Any]] = []
            more = True
            try:
                top = self._top(media_type, after)
                ids = list(range(after + 1, min(after + BATCH_SIZE, top) + 1))
                of_ids(self, _QUERY, {"perPage": PAGE_SIZE, "type": media_type}, ids,
                       media, media_type, endless=True)
                after += len(ids)
                more = after < top
            except Exception:  # post_graphql gave up on this type
                failed[media_type] = {"after": after}
                more = False
            rows = [row for row in map(self.map_row, media) if row is not None]
            if not more:
                if failed:
                    done.append(media_type)  # a later run skips it
                type_idx += 1
                while (type_idx < len(self.media_types)
                       and self.media_types[type_idx] in done):
                    type_idx += 1
                after = (_after(failed.pop(self.media_types[type_idx], 0))
                         if type_idx < len(self.media_types) else 0)

        left = {"failed": failed} if failed else {}
        state = {"type_idx": type_idx, **({"after": after} if after else {}),
                 **({"done": done} if done else {}), **left}
        if type_idx < len(self.media_types):
            return rows, state
        self._open = state if left else None
        # the engine records them with the end: no stop leaves "complete"
        for media_type in failed:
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
        """As :meth:`Source.run`. A harvest with a type that failed keeps an
        open checkpoint and raises."""
        out_dir = output_dir or default_output_dir()
        self._retry, self._open, self._tops = True, None, {}
        self._reopen(out_dir)
        total = super().run(out_dir, limit=limit)
        if not self._open:
            return total
        save_checkpoint(self.name, {**load_checkpoint(self.name, out_dir),
                                    "cursor": self._open, "total": total,
                                    "size": dataset_size(self.name, out_dir)}, out_dir)
        raise RuntimeError(f"AniList failed for {', '.join(self._open['failed'])}; "
                           "the next run tries again")


def _after(failed: Any) -> int:
    """The id to go on after. A page number is a listing of an older version,
    which is read again from the start."""
    return failed["after"] if isinstance(failed, dict) else 0


def highest_stored(folder: Optional[Path], media_type: Optional[str] = None) -> int:
    """The highest id of the ``anilist_anime`` dataset in *folder*, also of the one
    that a refresh replaces. A row without a numeric id does not count."""
    if folder is None:
        return 0
    if folder.name == "anilist_anime.refresh":
        folder = folder.parent
    path = folder / "anilist_anime.jsonl"
    highest = 0
    if path.exists():
        with path.open(encoding="utf-8") as lines:
            for line in lines:
                try:
                    row = json.loads(line)
                    ident = row["anilist_id"]
                    if isinstance(ident, int) and media_type in (None, row.get("type")):
                        highest = max(highest, ident)
                except (ValueError, KeyError, TypeError):
                    continue
    return highest


def of_ids(source: PaginatedJSONSource, query: str, variables: Dict[str, Any],
           ids: List[int], media: List[Dict[str, Any]], what: str, *,
           endless: bool = False) -> None:
    """Add to *media* the entries among *ids*.

    Each request asks for the first page of the ids after the last answer, so
    that an entry that AniList removes between two requests moves no other one
    out of the answers.
    """
    while ids:
        data = post_graphql(source, query, {**variables, "page": 1, "ids": ids},
                            f"{what} IDs {ids[0]}-{ids[-1]}", endless=endless)
        media += data["media"]
        if not data["media"] or not data["pageInfo"]["hasNextPage"]:
            return
        ids = [n for n in ids if n > data["media"][-1]["id"]]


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
            limit = resp.headers.get("X-RateLimit-Limit", "")
            if source.follows_limit and limit.isdecimal() and int(limit) > 0:
                source.throttle.min_delay = max(60 / int(limit), MIN_DELAY)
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
