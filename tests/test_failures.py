"""A failed request never reads as the end of the catalogue or as an empty batch."""
import json
import logging
import re

import pytest
import requests
from harvestkit import run_cli

from pyanilist.harvest.anilist_anime import AniListAnimeSource
from pyanilist.harvest.anilist_crawl import AniListCrawlSource


def reply(status=200, body=None, headers=None):
    resp = requests.Response()
    resp.headers.update(headers or {})
    resp.status_code = status
    resp._content = json.dumps(body or {}).encode()
    return resp


def body(ids, has_next):
    return {"data": {"Page": {"pageInfo": {"hasNextPage": has_next},
                              "media": [{"id": i} for i in ids]}}}


def page(ids, has_next):
    return reply(body=body(ids, has_next))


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


#: ids that AniList has: 120 in the first batch, one, 60 in one batch, one
ANIME = {*range(1, 121), 601, *range(700, 760), 1700}


class Stop(BaseException):
    """The process ends."""


def anilist(known=ANIME, broken=(), stop=(), vanish=(), limit=None):
    """AniList: the entries among the ids of a request, 50 to a page, by id.

    The entry *vanish* is removed after the first request for a batch.
    """
    known = set(known)

    def serve(variables):
        headers = {"X-RateLimit-Limit": str(limit)} if limit else {}
        if "ids" not in variables:
            return reply(body=body([max(known)], True), headers=headers)  # the highest id
        if variables.get("type") == "MANGA":
            return reply(body=body([9001] if 9001 in variables["ids"] else [], False))
        if variables["ids"][0] in stop:
            raise Stop
        if variables["ids"][0] in broken:
            return reply(body={"data": None})
        found = sorted(known & set(variables["ids"]))
        at = (variables["page"] - 1) * 50
        answer = body(found[at:at + 50], at + 50 < len(found))
        known.difference_update(vanish)
        return reply(body=answer, headers=headers)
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
    """The first id of each batch request."""
    return [v["ids"][0] for v in src._session.sent if "ids" in v]


def test_every_entry_of_a_type_is_read_by_id(tmp_path, caplog):
    src = anime(anilist())

    with caplog.at_level(logging.INFO):
        assert src.run(tmp_path) == len(ANIME)

    assert stored(tmp_path) == sorted(ANIME)
    assert saved(tmp_path, "anilist_anime") is None
    assert state(tmp_path) == "complete"
    # each request asks for the first page of the ids that are left
    assert firsts(src) == [1, 51, 101, 501, 749, 1001, 1501]
    assert {v["page"] for v in src._session.sent if "ids" in v} == {1}
    assert "reading the ids 1 to 1700, in 4 batches or more" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_each_batch_is_sorted_by_id(tmp_path):
    """The ids that are left start after the last answer, so no lower id may follow it."""
    src = anime(anilist())

    src.run(tmp_path)

    batches_sent = [q for v, q in zip(src._session.sent, src._session.queries) if "ids" in v]
    assert batches_sent
    assert all(re.search(r"media\([^)]*\bsort: ID\)", q) for q in batches_sent)


@pytest.mark.parametrize("cls", [AniListAnimeSource, AniListCrawlSource])
def test_an_entry_that_is_removed_between_two_requests_skips_no_other(tmp_path, cls):
    src = source(cls, anilist(vanish=(3,)))

    src.run(tmp_path)

    assert stored(tmp_path) == sorted(ANIME)  # 3 was read before it was removed
    assert state(tmp_path) == "complete"


def test_the_highest_id_is_asked_at_each_run(tmp_path):
    with pytest.raises(Stop):
        anime(anilist(stop=(1001,))).run(tmp_path)
    later = anime(anilist(ANIME | {2300}))

    later.run(tmp_path)

    assert firsts(later) == [1001, 1501, 2001]
    assert stored(tmp_path) == sorted(ANIME | {2300})


def test_a_stopped_harvest_goes_on_at_its_batch(tmp_path):
    with pytest.raises(Stop):
        anime(anilist(stop=(1001,))).run(tmp_path)
    src = anime(anilist())

    src.run(tmp_path)

    assert firsts(src) == [1001, 1501]
    assert len(src._session.sent) == 3  # the highest id, two batches
    assert stored(tmp_path) == sorted(ANIME)


def test_a_refresh_replaces_the_dataset(tmp_path, monkeypatch):
    anime(anilist()).run(tmp_path)
    fewer = Session(anilist(ANIME - {700}))
    monkeypatch.setattr(AniListAnimeSource, "session", lambda self: fewer)

    run_cli(AniListAnimeSource, ["--output", str(tmp_path), "--delay", "0", "--refresh"])

    assert stored(tmp_path) == sorted(ANIME - {700})
    assert stored(tmp_path, "anilist_anime.jsonl.kept-1") == sorted(ANIME)
    assert state(tmp_path) == "complete"
    assert not (tmp_path / "anilist_anime.refresh").exists()


def test_a_failed_batch_is_read_again_and_is_not_an_empty_one(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    src = anime(anilist(broken=(501,)))
    with pytest.raises(RuntimeError, match="ANIME"):
        src.run(tmp_path)
    assert state(tmp_path) == "partial"

    src = anime(anilist())
    assert src.run(tmp_path) == len(ANIME)

    assert firsts(src) == [501, 749, 1001, 1501]
    assert state(tmp_path) == "complete"


@pytest.mark.parametrize("cursor", [
    {"type_idx": 1, "page": 1, "capped": ["ANIME"]},  # 1.0.1a1 and older, at the limit
    {"type_idx": 0, "page": 3},  # an unfinished listing
    {"type_idx": 1, "page": 1, "failed": {"ANIME": 3}},
])
def test_a_checkpoint_of_a_listing_reads_the_ids_from_the_start(tmp_path, cursor):
    (tmp_path / "anilist_anime.jsonl").write_text(
        "".join(f'{{"anilist_id": {n}}}\n' for n in range(1, 101)))
    (tmp_path / "anilist_anime_checkpoint.json").write_text(json.dumps(
        {"cursor": cursor, "total": 100, "dataset": "anilist_anime"}))
    src = anime(anilist())

    assert src.run(tmp_path) == len(ANIME)

    assert firsts(src)[0] == 1
    assert stored(tmp_path) == sorted(ANIME)
    assert state(tmp_path) == "complete"


def test_the_default_delay_suits_30_requests_a_minute():
    for cls in (AniListAnimeSource, AniListCrawlSource):
        assert cls().throttle.min_delay == 2.0


@pytest.mark.parametrize("cls", [AniListAnimeSource, AniListCrawlSource])
@pytest.mark.parametrize("delay, limit, expected", [
    (None, 90, 60 / 90), (None, 30, 2.0), (None, None, 2.0), (5.0, 90, 5.0),
])
def test_the_delay_follows_the_limit_that_anilist_names(cls, delay, limit, expected):
    src = cls(delay=delay)
    src.throttle.wait = lambda: None
    src._session = Session(anilist(limit=limit))

    src.fetch(src.initial_cursor())

    assert src.throttle.min_delay == pytest.approx(expected)


def refresh_of_the_crawl(folder, monkeypatch, known, highest):
    serve = anilist(known)
    session = Session(lambda v: reply(body=body([highest], True)) if "ids" not in v else serve(v))
    monkeypatch.setattr(AniListCrawlSource, "session", lambda self: session)
    run_cli(AniListCrawlSource, ["--output", str(folder), "--delay", "0", "--refresh"])


def test_a_highest_id_below_the_dataset_is_not_trusted(tmp_path, monkeypatch, caplog):
    source(AniListCrawlSource, anilist()).run(tmp_path)

    refresh_of_the_crawl(tmp_path, monkeypatch, ANIME, highest=120)

    assert stored(tmp_path) == sorted(ANIME)
    assert "AniList names 120 as its highest id, and the dataset has 1700" in caplog.text


def test_a_resumed_crawl_does_not_trust_a_lower_highest_id(tmp_path):
    (tmp_path / "anilist_anime.jsonl").write_text('{"anilist_id": 1700}\n')
    src = source(AniListCrawlSource, lambda v: reply(body=body([120], True))
                 if "ids" not in v else anilist()(v))

    src.run(tmp_path)

    assert stored(tmp_path) == sorted(ANIME)


@pytest.mark.parametrize("cls", [AniListAnimeSource, AniListCrawlSource])
@pytest.mark.parametrize("limit, expected", [
    ("0", 2.0), ("-5", 2.0), ("abc", 2.0), ("90.0", 2.0), ("90, 90", 2.0), ("100000", 0.5),
])
def test_a_limit_that_is_no_usable_number_costs_no_reply(cls, limit, expected):
    src = cls()
    src.backoff_base = 0
    src.throttle.wait = lambda: None
    src._session = Session(anilist(limit=limit))

    rows_of_the_batch, _ = src.fetch(src.initial_cursor())

    assert rows_of_the_batch
    assert src.throttle.min_delay == pytest.approx(expected)


@pytest.mark.parametrize("cls", [AniListAnimeSource, AniListCrawlSource])
def test_an_empty_answer_that_names_a_next_page_ends_the_batch(cls, tmp_path, caplog):
    src = source(cls, lambda v: reply(body=body([1], True)) if "ids" not in v
                 else reply(body=body([], True)))

    assert src.run(tmp_path) == 0
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


ODD_ROWS = ('{"anilist_id": 1700, "type": "ANIME"}\n'
            '{"anilist_id": 17\n'
            '{"type": "ANIME"}\n'
            '{"anilist_id": null}\n'
            '{"anilist_id": "9999"}\n'
            '[1]\n')


def test_an_odd_row_of_the_dataset_does_not_stop_the_crawl(tmp_path):
    (tmp_path / "anilist_anime.jsonl").write_text(ODD_ROWS)
    src = source(AniListCrawlSource, lambda v: reply(body=body([120], True))
                 if "ids" not in v else anilist()(v))

    src.run(tmp_path)

    written = (tmp_path / "anilist_anime.jsonl").read_text()
    assert '"anilist_id": 601,' in written
    assert max(v["ids"][-1] for v in src._session.sent if "ids" in v) == 1700


def test_a_refresh_of_a_type_does_not_trust_a_highest_id_below_the_dataset(
        tmp_path, monkeypatch, caplog):
    serve = anilist()

    def typed(variables):
        answer = serve(variables)
        data = answer.json()
        for media in data["data"]["Page"]["media"]:
            media["type"] = "ANIME"
        return reply(body=data)

    anime(typed).run(tmp_path)
    # an id of the other type says nothing about the highest anime id
    with (tmp_path / "anilist_anime.jsonl").open("a") as lines:
        lines.write('{"anilist_id": 9001, "type": "MANGA"}\n')
    session = Session(lambda v: reply(body=body([120], True)) if "ids" not in v else typed(v))
    monkeypatch.setattr(AniListAnimeSource, "session", lambda self: session)

    run_cli(AniListAnimeSource, ["--output", str(tmp_path), "--delay", "0", "--refresh"])

    # 9001 is the row that the refresh did not collect, and so keeps
    assert stored(tmp_path) == sorted(ANIME) + [9001]
    assert "AniList names 120 as its highest ANIME id, and the dataset has 1700" in caplog.text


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
    assert saved(tmp_path, "anilist_anime")["failed"] == {"ANIME": {"after": 0}}
    broken.clear()
    src._session.sent.clear()
    assert src.run(tmp_path) == 2
    assert {v["type"] for v in src._session.sent} == {"ANIME"}
    assert saved(tmp_path, "anilist_anime") is None


@pytest.mark.parametrize("status", [429, 500])
def test_anime_waits_as_long_as_the_service_fails_and_logs_it(status, monkeypatch, caplog):
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    replies = [reply(status)] * 9 + [page([1], False), page([1], False)]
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
    src = crawler(lambda v: reply(500) if broken and v["ids"][0] == 2
                  else page([v["ids"][0]], v["ids"][0] == 1), 500)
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
