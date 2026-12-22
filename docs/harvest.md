# Run a harvest
<!-- agent-hint
covers: how to harvest AniList, resume a run, set HTTP options and read errors
source: pyanilist/harvest/__init__.py:main, pyanilist/harvest/anilist_anime.py, pyanilist/harvest/anilist_crawl.py
generated: no
verify: python ../.github/scripts/check_examples.py
see: dataset.md
-->

This page gets AniList titles into a JSONL file, from the command line or from Python. No API key is necessary.

## Terms

The [AniList terms of use](https://github.com/AniList/docs/blob/HEAD/docs/guide/terms-of-use.md) say:

- "Free for non-commercial usage." Commercial use below 150 USD of revenue per month needs no permission.
- "Using the AniList API as a backup or data storage service is strictly prohibited."
- "**Hoarding** or mass collection of data from the AniList API is strictly prohibited."
- "Use of the AniList API within competing, non-complementary services of the same nature is prohibited."

The terms have no clause on AI use. Read them before you harvest.

## Example

This run scans one ID. Remove the `max_id` line to scan all IDs.

```python
from pathlib import Path
from pyanilist.harvest.anilist_crawl import AniListCrawlSource

source = AniListCrawlSource()
source.max_id = 1
total = source.run(Path("out"))
print(total)
print(Path("out/anilist_crawl_checkpoint.json").read_text())
```

```text
1
{"cursor": null, "total": 1}
```

## Steps

1. List the harvesters.

```bash
pyanilist-harvest --list
```

```text
anilist_anime
anilist_crawl
```

2. Harvest with `anilist_crawl`. It reads the IDs from 1 to `--max-id` in batches of 500, and returns anime and manga.

```bash
pyanilist-harvest anilist_crawl --output data --delay 2
```

3. As an alternative, harvest by media type with `anilist_anime`. AniList answers no more than 5000 entries for each type this way, and the harvester then reports success ([issue 3](https://github.com/LeMetadatarr/pyanilist/issues/3)).

```bash
pyanilist-harvest anilist_anime --type ALL --output data --delay 2
```

Both write to `data/anilist_anime.jsonl`, and add no `anilist_id` a second time.

## Options

| Option | Default | Effect |
| :--- | :--- | :--- |
| `--output DIR` | `~/.cache/metadatarr/scrapers` | Directory of the data file and the checkpoint |
| `--delay SECONDS` | `0.7` | Minimum time between requests |
| `--limit N` | `0` (no limit) | Stop after the page that brings the file to `N` rows |
| `-v` | off | Debug log |
| `--type` | `ANIME` | `anilist_anime` only: `ANIME`, `MANGA` or `ALL` |
| `--max-id N` | `200000` | `anilist_crawl` only: last ID to scan |

## Python calls

| Call | Returns |
| :--- | :--- |
| `source.run(output_dir, limit=0)` | The number of rows in the data file. `output_dir` is a `pathlib.Path`, and `limit` is keyword-only |
| `source.fetch(cursor)` | `(rows, next_cursor)` for one page or batch. `next_cursor` is `None` at the end |
| `source.initial_cursor()` | `{"type_idx": 0, "page": 1}` for `anilist_anime`, `1` for `anilist_crawl` |

Set `source.max_id` on the crawl, or `source.media_types` (for example `["MANGA"]`) on `anilist_anime`.

## Resume

The harvester saves a checkpoint, `<harvester>_checkpoint.json`, after each page. Run the same command again to continue.

- An `anilist_anime` checkpoint holds a position in the list of types. Do not change `--type` for the same `--output` directory.
- After a complete `anilist_anime` run, the next run stops with `AttributeError` ([harvestkit issue 4](https://github.com/LeMetadatarr/harvestkit/issues/4)). Delete the checkpoint file to start again.

## Timeout, proxy and user agent

```python
from pyanilist.harvest.anilist_anime import AniListAnimeSource

source = AniListAnimeSource(delay=2.0)
source.timeout = 60  # seconds, default 30
source.user_agent = "my-app/1.0"
source.session().proxies.update({"https": "http://127.0.0.1:3128"})
```

`source.session()` returns the `requests.Session` that sends each request.

## Rate limit

AniList [limits its API](https://github.com/AniList/docs/blob/HEAD/docs/guide/rate-limiting.md) to 90 requests per minute, and to 30 while the API is in a degraded state. The response header `X-RateLimit-Limit` gives the value that applies. The default delay of 0.7 seconds is faster than 30 per minute, so use `--delay 2`.

## Errors

| Condition | `anilist_anime` | `anilist_crawl` |
| :--- | :--- | :--- |
| HTTP 429 | Waits for `Retry-After` (60 seconds if absent), then retries | The same |
| HTTP 400 | Ends the media type | Skips the rest of the batch |
| Other HTTP error or network error | Retries each 10 seconds, without limit and without a log line ([issue 5](https://github.com/LeMetadatarr/pyanilist/issues/5)) | Skips the rest of the batch ([issue 4](https://github.com/LeMetadatarr/pyanilist/issues/4)) |
| GraphQL `errors` in the response | Goes to the next media type | Skips the rest of the batch |

An unknown harvester name gives exit code 2. To fill the gaps that a complete crawl leaves, run the crawl again. It starts at ID 1 and adds only the missing rows.

## Publish to Hugging Face

The `hf` extra installs the publisher of harvestkit. `--dry-run` builds the dataset and uploads nothing.

```bash
uv pip install --prerelease=allow ".[hf]"
python -m harvestkit.publish --name anilist_anime --output data --dry-run
```

Without `--dry-run`, it uploads a private dataset to `LeData/media-metadata-anilist-anime`. `--repo` sets another repository, and `--public` makes it public. An upload is a copy of AniList data: see [Terms](#terms).

The dataset card that the command uploads states `license: cc0-1.0`. harvestkit writes this value for each source. AniList grants no such licence. Correct the `license` field on the card after the upload, and do not use `--public` before you do.

---
[Home](index.md) · [Next →](dataset.md)
