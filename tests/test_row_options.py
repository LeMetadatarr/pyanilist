"""A refresh of other options keeps the old file; of the same options, none."""
import json

import pytest
from harvestkit import run_cli

from pyanilist.harvest import anilist_anime, anilist_crawl

SOURCES = [
    (anilist_anime, anilist_anime.AniListAnimeSource, ("--type", "ANIME"), ("--type", "MANGA")),
    (anilist_crawl, anilist_crawl.AniListCrawlSource, ("--max-id", "3"), ("--max-id", "2")),
]


def harvest(monkeypatch, module, source, folder, *args, ids=(1, 2, 3), fail=False):
    def reply(*_, **__):
        if fail:
            raise RuntimeError("no reply")
        return {"media": [{"id": n} for n in ids], "pageInfo": {"hasNextPage": False}}

    monkeypatch.setattr(module, "post_graphql", reply)
    run_cli(source, ["--output", str(folder), "--delay", "0", *args])


def rows(folder, name="anilist_anime.jsonl"):
    return sorted(json.loads(line)["anilist_id"]
                  for line in (folder / name).read_text().splitlines())


@pytest.mark.parametrize("module, source, options, other", SOURCES)
def test_the_same_options_drop_a_removed_entry_and_keep_no_file(
        tmp_path, monkeypatch, module, source, options, other):
    harvest(monkeypatch, module, source, tmp_path, *options)
    harvest(monkeypatch, module, source, tmp_path, *options, "--refresh", ids=(1, 3))

    assert rows(tmp_path) == [1, 3]
    assert not list(tmp_path.glob("*.kept-*"))


@pytest.mark.parametrize("module, source, options, other", SOURCES)
def test_an_entry_that_failed_once_does_not_lose_the_options(
        tmp_path, monkeypatch, module, source, options, other):
    try:
        harvest(monkeypatch, module, source, tmp_path, *options, fail=True)
    except RuntimeError:  # anilist_anime says so
        pass
    harvest(monkeypatch, module, source, tmp_path, *options)
    harvest(monkeypatch, module, source, tmp_path, *options, "--refresh", ids=(1, 2))

    assert rows(tmp_path) == [1, 2]
    assert not list(tmp_path.glob("*.kept-*"))


@pytest.mark.parametrize("module, source, options, other", SOURCES)
def test_other_options_keep_the_old_file(tmp_path, monkeypatch, module, source, options, other):
    harvest(monkeypatch, module, source, tmp_path, *options)
    harvest(monkeypatch, module, source, tmp_path, *other, "--refresh", ids=(1,))

    assert rows(tmp_path, "anilist_anime.jsonl.kept-1") == [1, 2, 3]
