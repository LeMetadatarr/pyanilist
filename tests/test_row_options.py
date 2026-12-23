"""What a refresh keeps, and what a failed or stopped run remembers."""
import json

import pytest
from harvestkit import run_cli

from pyanilist.harvest import anilist_anime, anilist_crawl

ANIME = anilist_anime.AniListAnimeSource
CRAWL = anilist_crawl.AniListCrawlSource


def harvest(monkeypatch, module, source, folder, *args, known=(1, 2, 3, 501), fail=()):
    """*known* are the ids that AniList has; *fail* the types or batch starts."""
    def reply(_, query, variables, *__, **___):
        if variables.get("type") in fail or variables.get("ids", [None])[0] in fail:
            raise RuntimeError("no reply")
        # the manga of anilist_anime have ids of their own
        here = [n + 1000 for n in known] if variables.get("type") == "MANGA" else list(known)
        ids = variables.get("ids")
        ids = [max(here)] if ids is None else [n for n in ids if n in here]
        return {"media": [{"id": n} for n in ids], "pageInfo": {"hasNextPage": False}}

    monkeypatch.setattr(module, "post_graphql", reply)
    monkeypatch.setattr(anilist_anime, "post_graphql", reply)  # reads the batches
    run_cli(source, ["--output", str(folder), "--delay", "0", *args])


def rows(folder, name="anilist_anime.jsonl"):
    return sorted(json.loads(line)["anilist_id"]
                  for line in (folder / name).read_text().splitlines())


def state(folder):
    return json.loads((folder / "anilist_anime_manifest.json").read_text())["state"]


class Stop(BaseException):
    """The process stops; no ``except Exception`` catches it."""


def stopped(monkeypatch, module, *args, **kwargs):
    """A harvest that stops where run() writes the open checkpoint."""
    def stop(*_):
        raise Stop

    with monkeypatch.context() as patch:
        patch.setattr(module, "save_checkpoint", stop)
        with pytest.raises(Stop):
            harvest(patch, module, *args, **kwargs)


CASES = [(anilist_anime, ANIME, ("--type", "ALL"), "MANGA", [1, 2, 3, 501, 1001, 1002, 1003, 1501]),
         (anilist_crawl, CRAWL, ("--max-id", "1000"), 501, [1, 2, 3, 501])]


@pytest.mark.parametrize("module, source, options, part, whole", CASES)
def test_a_stop_of_a_run_does_not_forget_the_failed_part(
        tmp_path, monkeypatch, module, source, options, part, whole):
    stopped(monkeypatch, module, source, tmp_path, *options, fail=(part,))
    assert state(tmp_path) == "partial"

    harvest(monkeypatch, module, source, tmp_path, *options)
    assert rows(tmp_path) == whole
    assert state(tmp_path) == "complete"


@pytest.mark.parametrize("module, source, options, part, whole", CASES)
def test_a_stop_of_a_refresh_with_a_failed_part_loses_nothing(
        tmp_path, monkeypatch, module, source, options, part, whole):
    harvest(monkeypatch, module, source, tmp_path, *options)
    stopped(monkeypatch, module, source, tmp_path, *options, "--refresh", fail=(part,))

    assert rows(tmp_path) == whole
    harvest(monkeypatch, module, source, tmp_path, *options, "--refresh")
    assert rows(tmp_path) == whole
    assert not list(tmp_path.glob("*.kept-*"))


def test_the_crawl_drops_a_removed_id_and_keeps_no_file(tmp_path, monkeypatch):
    options = ("--max-id", "3")
    harvest(monkeypatch, anilist_crawl, CRAWL, tmp_path, *options, fail=(1,))
    harvest(monkeypatch, anilist_crawl, CRAWL, tmp_path, *options)
    harvest(monkeypatch, anilist_crawl, CRAWL, tmp_path, *options, "--refresh", known=(1, 2))

    assert rows(tmp_path) == [1, 2]
    assert not list(tmp_path.glob("*.kept-*"))


def test_the_crawl_of_a_lower_max_id_keeps_the_old_file(tmp_path, monkeypatch):
    harvest(monkeypatch, anilist_crawl, CRAWL, tmp_path, "--max-id", "3")
    harvest(monkeypatch, anilist_crawl, CRAWL, tmp_path, "--max-id", "2", "--refresh")

    assert rows(tmp_path, "anilist_anime.jsonl.kept-1") == [1, 2, 3]


def test_a_walk_by_type_keeps_the_old_file_for_a_missing_entry(tmp_path, monkeypatch):
    # its pages can skip an entry, so a missing one can be a fault of the walk
    harvest(monkeypatch, anilist_anime, ANIME, tmp_path)
    harvest(monkeypatch, anilist_anime, ANIME, tmp_path, "--refresh", known=(1, 2))

    assert rows(tmp_path, "anilist_anime.jsonl.kept-1") == [1, 2, 3, 501]
