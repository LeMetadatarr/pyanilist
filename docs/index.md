# pyanilist documentation
<!-- agent-hint
covers: the reading order of the docs and one line for each page
source: docs/
generated: no
verify: python docs/check_examples.py docs/index.md
see: ../README.md
-->

pyanilist turns the AniList anime and manga catalogue into a JSONL file that you can resume.

## Quickstart

```bash
git clone https://github.com/LeMetadatarr/pyanilist
cd pyanilist
uv venv
uv pip install --prerelease=allow .
```

```python
from pyanilist.harvest.anilist_crawl import AniListCrawlSource

source = AniListCrawlSource()
source.max_id = 1
rows, cursor = source.fetch(1)
print(rows[0]["anilist_id"], rows[0]["title_english"], rows[0]["episodes"])
print(cursor)
```

```text
1 Cowboy Bebop 26
None
```

## Pages

| Page | What you get there |
| :--- | :--- |
| [Run a harvest](harvest.md) | Commands, options, resume, rate limit, errors and publication |
| [Dataset fields](dataset.md) | The name, type and meaning of each field |
