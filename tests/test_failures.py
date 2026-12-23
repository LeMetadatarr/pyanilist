"""A failed request never reads as the end of the catalogue or as an empty batch."""
import json
import re

import pytest
import requests
from harvestkit import run_cli

from pyanilist.harvest.anilist_anime import AniListAnimeSource
from pyanilist.harvest.anilist_crawl import AniListCrawlSource


def reply(status=200, body=None):
    resp = requests.Response()
    resp.status_code = status
    resp._content = json.dumps(body or {}).encode()
    return resp


def page(ids, has_next):
    return reply(body={"data": {"Page": {"pageInfo": {"hasNextPage": has_next},
                                         "media": [{"id": i} for i in ids]}}})


class Session:
    def __init__(self, answer):
        self.answer = answer
        self.sent = []
        self.queries = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.sent.append(json["variables"])
        self.queries.append(json["query"])
        if len(self.sent) > 200:
            pytest.fail("retries without a limit")  # not an Exception: it ends a retry loop
        return self.answer(json["variables"])


def source(cls, answer):
    src = cls(delay=0)
    src.backoff_base = 0
    src._session = Session(answer)
    return src


def down(variables):
    raise requests.ConnectionError("no network")


def saved(path, name):
    return json.loads((path / f"{name}_checkpoint.json").read_text())["cursor"]


def rows(path):
    return len((path / "anilist_anime.jsonl").read_text().splitlines())


#: the 100 entries that AniList lists, and those past its limit, 60 in one batch
ANIME = {*range(1, 101), 601, *range(700, 760), 1700}


class Stop(BaseException):
    """The process ends."""


def limited(known=ANIME, broken=(), stop=()):
    """AniList: 100 pages of one entry each, then HTTP 400; any id on request."""
    def serve(variables):
        if "ids" in variables:
            if variables["ids"][0] in stop:
                raise Stop
            if variables["ids"][0] in broken:
                return reply(body={"data": None})
            found = sorted(known & set(variables["ids"]))
            at = (variables["page"] - 1) * 50
            return page(found[at:at + 50], at + 50 < len(found))
        if "page" not in variables:
            return page([max(known)], True)  # the highest id
        if variables["type"] == "MANGA":
            return page([9001], False)
        if variables["page"] > 100:
            return reply(400, {"errors": [{"message": "Page depth exceeds maximum"}]})
        return page([variables["page"]], True)
    return serve


def anime(answer, *types):
    src = source(AniListAnimeSource, answer)
    src.media_types = list(types or ["ANIME"])
    return src


def stored(path, name="anilist_anime.jsonl"):
    return sorted(json.loads(line)["anilist_id"] for line in (path / name).read_text().splitlines())


def state(path):
    return json.loads((path / "anilist_anime_manifest.json").read_text())["state"]


def firsts(src):
    """The first id of each batch that was asked for."""
    return [v["ids"][0] for v in src._session.sent if "ids" in v]


def test_past_the_page_limit_the_ids_are_read(tmp_path, caplog):
    src = anime(limited(), "ANIME", "MANGA")

    assert src.run(tmp_path) == len(ANIME) + 1

    assert stored(tmp_path) == sorted(ANIME | {9001})
    assert saved(tmp_path, "anilist_anime") is None
    assert state(tmp_path) == "complete"
    assert firsts(src) == [101, 601, 601, 1101, 1601]  # 601: two pages
    assert [v for v in src._session.sent if "ids" in v][-1]["ids"][-1] == 1700
    assert "reading the ids 101 to 1700, in 4 batches or more" in caplog.text


def test_the_listing_is_sorted_by_id(tmp_path):
    """The scan starts after the last listed id, so no lower id may follow it."""
    src = anime(limited())

    src.run(tmp_path)

    listing = [q for v, q in zip(src._session.sent, src._session.queries)
               if "ids" not in v and "page" in v]
    assert len(listing) == 101
    assert all(re.search(r"media\([^)]*\bsort: ID\)", q) for q in listing)


def test_the_highest_id_is_asked_at_each_run(tmp_path):
    with pytest.raises(Stop):
        anime(limited(stop=(1101,))).run(tmp_path)
    later = anime(limited(ANIME | {2300}))

    later.run(tmp_path)

    assert firsts(later) == [1101, 1601, 2101]
    assert stored(tmp_path) == sorted(ANIME | {2300})


def test_a_stopped_scan_goes_on_at_its_batch(tmp_path):
    with pytest.raises(Stop):
        anime(limited(stop=(1101,))).run(tmp_path)
    src = anime(limited())

    src.run(tmp_path)

    assert firsts(src) == [1101, 1601]
    assert len(src._session.sent) == 3  # the highest id, two batches
    assert stored(tmp_path) == sorted(ANIME)


def test_below_the_page_limit_no_extra_request_is_made(tmp_path):
    src = anime(lambda v: page([v["page"]], v["page"] < 3))

    assert src.run(tmp_path) == 3

    assert [(v["page"], "ids" in v) for v in src._session.sent] == [
        (1, False), (2, False), (3, False)]


def test_a_refresh_past_the_page_limit_replaces_the_dataset(tmp_path, monkeypatch):
    anime(limited()).run(tmp_path)
    fewer = Session(limited(ANIME - {700}))
    monkeypatch.setattr(AniListAnimeSource, "session", lambda self: fewer)

    run_cli(AniListAnimeSource, ["--output", str(tmp_path), "--delay", "0", "--refresh"])

    assert stored(tmp_path) == sorted(ANIME - {700})
    assert stored(tmp_path, "anilist_anime.jsonl.kept-1") == sorted(ANIME)
    assert state(tmp_path) == "complete"
    assert not (tmp_path / "anilist_anime.refresh").exists()


def test_a_failed_batch_is_read_again_and_is_not_an_empty_one(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    src = anime(limited(broken=(601,)))
    with pytest.raises(RuntimeError, match="ANIME"):
        src.run(tmp_path)
    assert state(tmp_path) == "partial"

    src = anime(limited())
    assert src.run(tmp_path) == len(ANIME)

    assert firsts(src) == [601, 601, 1101, 1601]
    assert state(tmp_path) == "complete"


def test_a_checkpoint_of_a_cut_type_goes_on(tmp_path):
    (tmp_path / "anilist_anime.jsonl").write_text(
        "".join(f'{{"anilist_id": {n}}}\n' for n in range(1, 101)))
    (tmp_path / "anilist_anime_checkpoint.json").write_text(json.dumps(
        {"cursor": {"type_idx": 1, "page": 1, "capped": ["ANIME"]}, "total": 100,
         "dataset": "anilist_anime"}))

    assert anime(limited()).run(tmp_path) == len(ANIME)

    assert stored(tmp_path) == sorted(ANIME)
    assert state(tmp_path) == "complete"


@pytest.mark.parametrize("bad", [
    reply(400), reply(body={"errors": [{"message": "x"}]}), reply(body={"data": None}),
])
def test_a_failed_type_does_not_cost_the_other_type(bad, tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    broken = [True]
    src = source(AniListAnimeSource, lambda v: bad if broken and v["type"] == "ANIME"
                 else page([1 if v["type"] == "ANIME" else 2], False))
    src.media_types = ["ANIME", "MANGA"]
    with pytest.raises(RuntimeError, match="ANIME"):
        src.run(tmp_path)
    assert rows(tmp_path) == 1
    assert saved(tmp_path, "anilist_anime")["failed"] == {"ANIME": 1}
    broken.clear()
    src._session.sent.clear()
    assert src.run(tmp_path) == 2
    assert [v["type"] for v in src._session.sent] == ["ANIME"]
    assert saved(tmp_path, "anilist_anime") is None


@pytest.mark.parametrize("status", [429, 500])
def test_anime_waits_as_long_as_the_service_fails_and_logs_it(status, monkeypatch, caplog):
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    replies = [reply(status)] * 9 + [page([1], False)]
    src = source(AniListAnimeSource, lambda v: replies.pop(0))
    src.backoff_base = 10
    found, cursor = src.fetch(src.initial_cursor())
    assert [r["anilist_id"] for r in found] == [1] and cursor is None
    assert [w for w in waits if w >= 10] == [60 if status == 429 else 10] * 9
    assert str(status) in caplog.text


def batches(*broken, answer=None):
    """A crawl service that fails the batches that start at an ID in *broken*."""
    def serve(variables):
        first = variables["ids"][0]
        return (answer or reply(500)) if first in broken else page([first], False)
    return serve


def crawler(serve, max_id):
    src = source(AniListCrawlSource, serve)
    src.max_id = max_id
    return src


def test_a_failed_batch_is_named_and_fetched_again(tmp_path, caplog):
    src = crawler(batches(501), 1500)
    assert src.run(tmp_path) == 2
    assert "501" in caplog.text
    assert saved(tmp_path, "anilist_crawl") == {"next": None, "failed": [501]}
    src._session = Session(batches())
    assert src.run(tmp_path) == 3
    assert [v["ids"][0] for v in src._session.sent] == [501]
    assert saved(tmp_path, "anilist_crawl") is None


def test_three_failed_batches_in_a_row_stop_the_crawl(tmp_path):
    src = crawler(batches(501, 1001, 1501, 2001), 5000)
    with pytest.raises(requests.HTTPError):
        src.run(tmp_path)
    assert rows(tmp_path) == 1
    assert saved(tmp_path, "anilist_crawl") == {"next": 2001, "failed": [501, 1001, 1501]}


def test_a_good_batch_ends_the_row_of_failures(tmp_path):
    assert crawler(batches(1, 501, 1501, 2001), 3000).run(tmp_path) == 2


def test_network_failures_and_unreadable_replies_are_counted_apart(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    replies = [reply(500)] * 3 + [reply(body={"data": None})] * 3 + [page([1], False)]
    src = crawler(lambda v: replies.pop(0), 500)
    assert [r["anilist_id"] for r in src.fetch(1)[0]] == [1]


@pytest.mark.parametrize("answer", [reply(500), reply(body={"data": None})])
def test_no_retries_still_means_one_attempt(answer):
    src = crawler(lambda v: answer, 1000)
    src.max_retries = 0
    assert src.fetch(1)[1] == {"next": 501, "failed": [1]}
    assert len(src._session.sent) == 1


def test_a_failed_second_page_keeps_the_rows_of_the_first(tmp_path):
    broken = [True]
    src = crawler(lambda v: reply(500) if broken and v["page"] == 2
                  else page([v["page"]], v["page"] == 1), 500)
    assert src.run(tmp_path) == 1
    assert saved(tmp_path, "anilist_crawl") == {"next": None, "failed": [1]}
    broken.clear()
    assert src.run(tmp_path) == 2
    assert rows(tmp_path) == 2
    assert saved(tmp_path, "anilist_crawl") is None


def catalogue(top):
    """AniList with the ids 1 to *top*; it answers one entry of each batch."""
    def serve(variables):
        if "ids" not in variables:
            return page([top], True)  # the highest id
        return page([variables["ids"][0]], False)
    return serve


class Stop(BaseException):
    """The process ends."""


def test_without_max_id_the_crawl_ends_at_the_highest_id_of_anilist(tmp_path):
    src = source(AniListCrawlSource, catalogue(201_200))
    src.run(tmp_path, limit=2)
    assert src._session.queries[0].count("sort: ID_DESC") == 1
    assert src._session.sent[1]["ids"][0] == 1

    src = source(AniListCrawlSource, catalogue(1200))
    src.run(tmp_path)  # goes on at 1001, and asks the highest id again

    assert [v.get("ids", [None])[0] for v in src._session.sent] == [None, 1001]
    assert src._session.sent[-1]["ids"][-1] == 1200
    assert saved(tmp_path, "anilist_crawl") is None


def test_a_failed_request_for_the_highest_id_does_not_end_the_crawl(tmp_path):
    src = source(AniListCrawlSource, lambda v: reply(400))

    with pytest.raises(requests.HTTPError):
        src.run(tmp_path)

    assert not (tmp_path / "anilist_crawl_checkpoint.json").exists() or "cursor" not in json.loads(
        (tmp_path / "anilist_crawl_checkpoint.json").read_text())


def test_max_id_needs_no_request_for_the_highest_id(tmp_path):
    src = crawler(catalogue(9999), 700)

    src.run(tmp_path)

    assert [v["ids"][-1] for v in src._session.sent] == [500, 700]
