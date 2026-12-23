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

    def post(self, url, json=None, headers=None, timeout=None):
        self.sent.append(json["variables"])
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


def test_page_cap_is_an_error_and_the_other_type_is_read(tmp_path):
    src = source(AniListAnimeSource, capped_anime)
    src.media_types = ["ANIME", "MANGA"]
    with pytest.raises(RuntimeError, match="5000 entries of one type: ANIME is cut short"):
        src.run(tmp_path)
    assert len((tmp_path / "anilist_anime.jsonl").read_text().splitlines()) == 101
    assert max(v["page"] for v in src._session.sent) == 101
    saved = json.loads((tmp_path / "anilist_anime_checkpoint.json").read_text())
    assert saved["cursor"] == {"type_idx": 2, "page": 1, "capped": ["ANIME"]}
    with pytest.raises(RuntimeError, match="ANIME is cut short"):
        src.run(tmp_path)


def test_http_400_is_an_error_without_a_retry():
    src = source(AniListAnimeSource, lambda v: reply(400))
    with pytest.raises(requests.HTTPError):
        src.fetch(src.initial_cursor())
    assert len(src._session.sent) == 1


BAD_REPLIES = [
    (lambda v: reply(body={"errors": [{"message": "x"}]}), RuntimeError),
    (lambda v: reply(body={"data": None}), TypeError),
]
NO_ANSWER = [(down, requests.ConnectionError), (lambda v: reply(500), requests.HTTPError)]


@pytest.mark.parametrize("cls, answer, error", [
    *[(AniListAnimeSource, a, e) for a, e in BAD_REPLIES],
    *[(AniListCrawlSource, a, e) for a, e in BAD_REPLIES + NO_ANSWER],
])
def test_lasting_failure_stops_after_max_retries(cls, answer, error, monkeypatch, caplog):
    monkeypatch.setattr("time.sleep", lambda s: None)
    src = source(cls, answer)
    with pytest.raises(error):
        src.fetch(src.initial_cursor())
    assert len(src._session.sent) == 4
    assert "attempt 3" in caplog.text


@pytest.mark.parametrize("status", [429, 500])
def test_anime_waits_as_long_as_the_service_fails_and_logs_it(status, monkeypatch, caplog):
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    replies = [reply(status)] * 9 + [page([1], False)]
    src = source(AniListAnimeSource, lambda v: replies.pop(0))
    src.backoff_base = 10
    rows, cursor = src.fetch(src.initial_cursor())
    assert [r["anilist_id"] for r in rows] == [1] and cursor is None
    assert [w for w in waits if w >= 10] == [60 if status == 429 else 10] * 9
    assert str(status) in caplog.text


def test_crawl_continues_at_the_failed_batch(tmp_path):
    broken = True

    def answer(variables):
        first = variables["ids"][0]
        if first == 501 and broken:
            return reply(500)
        return page([first], False)

    src = source(AniListCrawlSource, answer)
    src.max_id = 600
    with pytest.raises(requests.HTTPError):
        src.run(tmp_path)
    saved = json.loads((tmp_path / "anilist_crawl_checkpoint.json").read_text())
    assert saved["cursor"] == 501
    broken = False
    assert src.run(tmp_path) == 2
