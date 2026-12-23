"""A failed request never reads as the end of the catalogue or as an empty batch."""
import json

import pytest
import requests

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


def capped_anime(variables):
    if variables["type"] == "MANGA":
        return page([9001], False)
    if variables["page"] > 100:
        return reply(400, {"errors": [{"message": "Page depth exceeds maximum"}]})
    return page([variables["page"]], True)


def saved(path, name):
    return json.loads((path / f"{name}_checkpoint.json").read_text())["cursor"]


def rows(path):
    return len((path / "anilist_anime.jsonl").read_text().splitlines())


def test_page_cap_ends_the_run_with_a_warning_and_an_open_checkpoint(tmp_path, caplog):
    src = source(AniListAnimeSource, capped_anime)
    src.media_types = ["ANIME", "MANGA"]
    assert src.run(tmp_path) == 101
    assert "5000" in caplog.text and "anilist_crawl" in caplog.text
    assert max(v["page"] for v in src._session.sent) == 101
    assert saved(tmp_path, "anilist_anime")["capped"] == ["ANIME"]
    src._session.sent.clear()
    caplog.clear()
    assert src.run(tmp_path) == 101
    assert src._session.sent == []
    assert "anilist_crawl" in caplog.text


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
