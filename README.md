# pyanilist
<!-- agent-hint
covers: what pyanilist is, how to install it and one first request
source: pyanilist/harvest/anilist_anime.py, pyproject.toml
generated: no
verify: python ../.github/scripts/check_examples.py
see: docs/index.md
-->

pyanilist harvests the anime and manga catalogue of [AniList](https://anilist.co) into a JSONL file. It uses the public GraphQL API, which needs no key. It is an unofficial tool for AniList. It runs on the [harvestkit](https://github.com/LeMetadatarr/harvestkit) engine, which resumes an interrupted harvest.

It has no search or lookup client: it only harvests. The `pyanilist` package on PyPI, by another author, is a wrapper for the API.

## Terms

The [AniList terms of use](https://github.com/AniList/docs/blob/HEAD/docs/guide/terms-of-use.md) say:

- "Free for non-commercial usage." Commercial use below 150 USD of revenue per month needs no permission.
- "Using the AniList API as a backup or data storage service is strictly prohibited."
- "**Hoarding** or mass collection of data from the AniList API is strictly prohibited."
- "Use of the AniList API within competing, non-complementary services of the same nature is prohibited."

The terms have no clause on AI use. Read them before you harvest.

## Install

You need Python 3.11 or later. Install from a clone. Do not install `pyanilist` from PyPI: that is the other project.

```bash
git clone https://github.com/LeMetadatarr/pyanilist
cd pyanilist
uv venv
source .venv/bin/activate
uv pip install --prerelease=allow .
```

## Quickstart

```python
from pyanilist.harvest.anilist_anime import AniListAnimeSource

source = AniListAnimeSource()
rows, cursor = source.fetch(source.initial_cursor())
print(rows[0]["title_romaji"], rows[0]["start_date"], rows[0]["studios"])
print(cursor)
```

```text
Cowboy Bebop 1998-04-03 ['Sunrise']
{'type_idx': 0, 'page': 2}
```

## Documentation

| Page | What you get there |
| :--- | :--- |
| [Documentation index](docs/index.md) | The reading order |
| [Run a harvest](docs/harvest.md) | Commands, options, resume, rate limit, errors |
| [Dataset fields](docs/dataset.md) | The fields of each row |

## License

Apache-2.0
