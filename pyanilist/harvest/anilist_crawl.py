"""AniList sequential ID scan of the complete catalog.

AniList's GraphQL endpoint caps paginated queries at page 50 (2500 results
max per media type). This scraper bypasses that entirely by using the
``id_in`` filter: query arbitrary batches of IDs directly, no pagination
needed. IDs are sequential integers starting at 1. Without ``--max-id``, each
run asks AniList for its highest id and scans up to it.

Strategy:
  1. Walk the full ID range in ``BATCH_SIZE`` chunks using ``id_in``.
  2. Each request returns only the IDs that actually exist (possibly across
     several GraphQL pages if a chunk matches >50 titles); no wasted rows.
  3. Global dedup (by ``anilist_id``, via the engine) skips ids already
     harvested — including by :mod:`pyanilist.harvest.anilist_anime`,
     *if* run against the same output directory, since both scrapers key
     rows the same way.

Like the original, this ID scan tops up the shared ``anilist_anime`` dataset:
``dataset_name = "anilist_anime"`` routes rows into that JSONL while the
checkpoint stays under this scraper's own ``anilist_crawl`` name. Dedup reads
the shared file, so it never re-adds anime the paginated crawler already got.

Run it::

    python -m harvestkit anilist_crawl [--output DIR] [--delay SECS]
                                                 [--max-id N]
"""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

from harvestkit.checkpoint import (dataset_size, default_output_dir,
                                   load_checkpoint, save_checkpoint)
from harvestkit.engine import PaginatedJSONSource, register, run_cli

from pyanilist.harvest.anilist_anime import of_ids, post_graphql

LOG = logging.getLogger("metadatarr.scrapers")

GRAPHQL_URL = "https://graphql.anilist.co"
BATCH_SIZE = 500  # ids per request (well above perPage=50 — AniList returns whichever exist)
MAX_FAILED_BATCHES = 3  # so many in a row mean that the service is down

_BATCH_QUERY = """
query($ids: [Int], $page: Int) {
  Page(page: $page, perPage: 50) {
    pageInfo { hasNextPage }
    media(id_in: $ids, sort: ID) {
      id idMal
      title { romaji english native }
      type format status
      episodes duration chapters volumes
      countryOfOrigin source
      startDate { year month day }
      endDate { year month day }
      season seasonYear
      genres
      tags { name isAdult }
      studios(isMain: true) { nodes { id name } }
      averageScore popularity favourites isAdult
    }
  }
}
"""


_TOP_QUERY = """
query {
  Page(page: 1, perPage: 1) {
    pageInfo { hasNextPage }
    media(sort: ID_DESC) { id }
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
class AniListCrawlSource(PaginatedJSONSource):
    name = "anilist_crawl"
    # Tops up the shared anilist_anime dataset (identical row schema) while
    # keeping its own checkpoint — matches the original, which appended into
    # anilist_anime.jsonl. Dedup reads that shared file, so it won't re-add
    # anime the primary scraper already captured.
    dataset_name = "anilist_anime"
    id_field = "anilist_id"
    row_options = ("max_id",)
    default_delay = 2.0  # 30 requests a minute, until AniList names its limit

    base = GRAPHQL_URL
    accept = "application/json"

    def __init__(self, *, delay: Optional[float] = None) -> None:
        super().__init__(delay=delay)
        self.follows_limit = delay is None
        self.max_id: Optional[int] = None  # None: the highest id of AniList
        self._reset()

    def _reset(self) -> None:
        self._retry = True  # fetch the failed batches of the checkpoint once
        self._in_a_row = 0
        self._stop: Optional[Exception] = None
        self._open: Optional[Dict[str, Any]] = None  # failed batches at the end
        self._end: Optional[int] = None  # the last id of this run
        self._output_dir: Optional[Path] = None  # set by the engine

    @classmethod
    def add_cli_arguments(cls, parser) -> None:
        parser.add_argument("--max-id", type=int,
                            help="Last ID to scan (default: the highest ID on AniList)")

    def configure(self, args) -> None:
        self.max_id = getattr(args, "max_id", None)

    def initial_cursor(self) -> int:
        return 1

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

    def _last_id(self, start: int) -> int:
        """``max_id``, or else the highest id that AniList has."""
        if self.max_id is not None:
            return self.max_id
        data = post_graphql(self, _TOP_QUERY, {}, "highest id")
        end = data["media"][0]["id"]
        stored = self._highest_stored()
        if stored > end:  # a wrong answer would drop the rows past it
            LOG.warning("[%s] AniList names %d as its highest id, and the dataset has "
                        "%d: reading up to %d", self.name, end, stored, stored)
            end = stored
        batches = max(math.ceil((end - start + 1) / BATCH_SIZE), 0)
        LOG.info("[%s] reading the ids %d to %d, in %d batches, about %d minutes or "
                 "more at 30 requests a minute", self.name, start, end, batches,
                 math.ceil(batches / 30))
        return end

    def _highest_stored(self) -> int:
        """The highest id of the dataset, also of the one that a refresh replaces."""
        folder = self._output_dir
        if folder is None:
            return 0
        if folder.name == f"{self.dataset_name}.refresh":
            folder = folder.parent
        path = folder / f"{self.dataset_name}.jsonl"
        if not path.exists():
            return 0
        with path.open(encoding="utf-8") as lines:
            return max((json.loads(line)["anilist_id"] for line in lines if line.strip()),
                       default=0)

    def _batch(self, start: int, rows: List[Dict[str, Any]]) -> None:
        """Add the rows of one batch to *rows*, also those before a failed page."""
        ids = list(range(start, min(start + BATCH_SIZE - 1, self._end) + 1))
        media: List[Dict[str, Any]] = []
        try:
            of_ids(self, _BATCH_QUERY, {}, ids, media, "crawl")
        finally:
            rows.extend(row for row in map(self.map_row, media) if row is not None)

    def fetch(self, cursor):
        """One batch. The cursor is the next ID, or ``{"next": ..., "failed": [...]}``
        when batches failed."""
        if self._stop:
            raise self._stop
        if isinstance(cursor, dict):
            start, failed = cursor["next"], list(cursor["failed"])
        else:
            start, failed = int(cursor or 1), []
        if self._end is None:
            self._end = self._last_id(start or 1)
        rows: List[Dict[str, Any]] = []
        if self._retry:
            self._retry = False
            old, failed = failed, []
            for first in old:
                try:
                    self._batch(first, rows)
                except Exception:  # post_graphql logged it
                    failed.append(first)

        next_start = None
        if start is not None and start <= self._end:
            try:
                self._batch(start, rows)
                self._in_a_row = 0
            except Exception as exc:  # post_graphql logged it
                failed.append(start)
                self._in_a_row += 1
                if self._in_a_row >= MAX_FAILED_BATCHES:
                    self._stop = exc  # raised after the engine wrote these rows
                    return rows, {"next": start + BATCH_SIZE, "failed": failed}
            if start + BATCH_SIZE <= self._end:
                next_start = start + BATCH_SIZE

        if next_start is not None:
            return rows, {"next": next_start, "failed": failed} if failed else next_start
        self._open = {"next": None, "failed": failed} if failed else None
        # the engine records them with the end: no stop leaves "complete"
        for first in failed:
            self.item_failed(first)
        return rows, None

    def _reopen(self, out_dir: Path) -> None:
        """Make the failed batches of the checkpoint the work of this run."""
        ckpt = load_checkpoint(self.name, out_dir)
        lost = ckpt.get("failed")
        if not lost:
            return
        if ckpt.get("cursor") is None:  # a stop before run() wrote the open batches
            ckpt["cursor"] = {"next": None, "failed": [int(n) for n in lost["ids"]]}
            if lost["count"] > len(lost["ids"]):  # batches the engine did not keep
                save_checkpoint(self.name, ckpt, out_dir)
                return
        del ckpt["failed"]  # fetch() reports those that fail again
        save_checkpoint(self.name, ckpt, out_dir)

    def run(self, output_dir: Optional[Path] = None, *, limit: int = 0) -> int:
        """As :meth:`Source.run`, with the failed batches kept in the checkpoint."""
        out_dir = output_dir or default_output_dir()
        self._reset()
        self._reopen(out_dir)
        total = super().run(out_dir, limit=limit)
        if self._stop:
            raise self._stop
        if self._open:
            save_checkpoint(self.name, {**load_checkpoint(self.name, out_dir),
                                        "cursor": self._open, "total": total,
                                        "size": dataset_size(self.dataset_name, out_dir)},
                            out_dir)
            LOG.warning("[%s] not complete, failed batches start at IDs: %s. The next "
                        "run fetches them again.", self.name,
                        ", ".join(map(str, self._open["failed"])))
        return total


if __name__ == "__main__":
    raise SystemExit(run_cli(AniListCrawlSource))
