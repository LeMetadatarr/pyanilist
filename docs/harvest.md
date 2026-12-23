# Run a harvest
<!-- agent-hint
covers: how to harvest AniList, resume a run, set HTTP options and read errors
source: pyanilist/harvest/__init__.py:main, pyanilist/harvest/anilist_anime.py, pyanilist/harvest/anilist_crawl.py
generated: no
verify: python ../.github/scripts/check_examples.py
see: dataset.md
-->

This page gets AniList titles into a JSONL file, from the command line or from Python. No API key is necessary.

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
{"cursor": null, "total": 1, "size": 594, "dataset": "anilist_anime", "added": 1, "options": {"max_id": "1"}}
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

2. Harvest with `anilist_crawl`. It reads the IDs from 1 to the highest ID on AniList, 500 at a time, and returns anime and manga. With `--max-id`, it ends there. A complete harvest fetches nothing more: use `--refresh` to read the IDs that AniList added.

```bash
pyanilist-harvest anilist_crawl --output data
```

3. As an alternative, harvest one media type or both with `anilist_anime`.

```bash
pyanilist-harvest anilist_anime --type ALL --output data
```

Both write to `data/anilist_anime.jsonl`, and add no `anilist_id` a second time.

## How it reads

Both harvesters ask AniList for entries by id, 500 ids at a time, up to the highest id that AniList has. They ask for that id at each run. AniList answers 50 entries to a request. When more are left, the next request asks for the ids after the last answer. So an entry that AniList removes during the harvest moves no other entry out of the answers. A listing by page is not used: it can skip such a neighbour, and AniList ends it at 5000 entries.

One harvest takes at least one request for each 500 ids, and about one for each 50 entries where the ids are full. With a highest id of about 220,000, that is at least 440 requests for each harvester and each `--type`: 15 minutes or more at 30 requests a minute. A log line gives the range of ids, the number of batches and the time. A run that stops goes on at its batch.

The two harvesters also read the dataset: when AniList names a highest id below one that the file has, the harvester warns and reads up to the id of the file. `anilist_anime` compares the ids of each type by itself.

## Options

| Option | Default | Effect |
| :--- | :--- | :--- |
| `--output DIR` | `~/.cache/metadatarr/scrapers` | Directory of the data file and the checkpoint |
| `--delay SECONDS` | `2`, then the limit that AniList names | Minimum time between requests |
| `--limit N` | `0` (no limit) | Stop after the page that brings the file to `N` rows |
| `-v` | off | Debug log |
| `--type` | `ANIME` | `anilist_anime` only: `ANIME`, `MANGA` or `ALL` |
| `--max-id N` | the highest ID on AniList | `anilist_crawl` only: last ID to scan |

## Python calls

| Call | Returns |
| :--- | :--- |
| `source.run(output_dir, limit=0)` | The number of rows in the data file. `output_dir` is a `pathlib.Path`, and `limit` is keyword-only |
| `source.fetch(cursor)` | `(rows, next_cursor)` for one page or batch. `next_cursor` is `None` at the end |
| `source.initial_cursor()` | `{"type_idx": 0}` for `anilist_anime`, `1` for `anilist_crawl` |

Set `source.max_id` on the crawl, or `source.media_types` (for example `["MANGA"]`) on `anilist_anime`.

## Resume

The harvester saves a checkpoint, `<harvester>_checkpoint.json`, after each page. Run the same command again to continue.

- An `anilist_anime` checkpoint holds a position in the list of types. Do not change `--type` for the same `--output` directory.
- Without `--refresh`, a run after a complete harvest fetches nothing until you delete its checkpoint file, also with other options.
- `--refresh` collects all again and replaces the dataset. When rows of the old file are not in the new one, the old file stays as `anilist_anime.jsonl.kept-1`, or the next free number, with a warning. The exception is a dataset of `anilist_crawl` alone with the same `--max-id`: an entry that AniList removed is dropped and no old file stays. For a folder of harvestkit 0.1.4a1, or one with a failed part, the first `--refresh` can add the old rows to the new file and keep no copy, as the [run page of harvestkit](https://github.com/LeMetadatarr/harvestkit/blob/dev/docs/run.md) says.
- An unfinished `anilist_anime` checkpoint of pyanilist 1.0.1a1 or earlier starts its type again at id 1, and adds no entry a second time. A checkpoint of 1.0.2a1 or 1.0.3a1 goes on after its last id. With pyanilist 0.1.2a4 or earlier, such a run wrote a finished checkpoint: delete `anilist_anime_checkpoint.json`, or run with `--refresh`.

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

AniList [limits its API](https://github.com/AniList/docs/blob/HEAD/docs/guide/rate-limiting.md) to 90 requests per minute, and to 30 while the API is in a degraded state. The response header `X-RateLimit-Limit` gives the value that applies. Without `--delay`, the harvester keeps 2 seconds between requests until the header names a limit, and then the time that the header gives: 2 seconds at 30, and 0.7 seconds at 90. The time is never less than 0.5 seconds. `--delay` sets a fixed time.

## Errors

| Condition | `anilist_anime` | `anilist_crawl` |
| :--- | :--- | :--- |
| HTTP 429 | Waits for `Retry-After` (60 seconds if absent), then tries again, without limit | The same |
| HTTP 400 | Stops at once with `requests.HTTPError` | The same |
| Other HTTP error or network error | Tries again each 10 seconds, without limit | 4 attempts, after 10, 20 and 30 seconds |
| Unreadable reply or GraphQL `errors` | 4 attempts | The same |

Each failure goes to the log. Network and HTTP errors, and unreadable replies, have separate attempt counts.

`anilist_anime`: a type that fails after its attempts, or with HTTP 400, does not stop the other types. At the end the run raises `RuntimeError` with the names of the failed types. The next run reads them again from the failed batch.

`anilist_crawl`: a batch that fails after its attempts goes into the checkpoint, and the crawl continues. A warning at the end names the failed batches, and the next run fetches them again. After 3 failed batches in a row the crawl stops with the error of the last one. The number 3 is a choice of this harvester: it takes such a row to mean that the service is down.

An unknown harvester name gives exit code 2. To fill the gaps that a complete crawl leaves, delete `anilist_crawl_checkpoint.json` and run the crawl again. It starts at ID 1 and adds only the missing rows.

## Publish to Hugging Face

The `hf` extra installs the publisher of harvestkit. `--dry-run` builds the dataset and uploads nothing.

```bash
uv pip install --prerelease=allow ".[hf]"
python -m harvestkit.publish --name anilist_anime --output data --dry-run
```

An upload needs `--license`. The data label is CC BY-NC-SA 4.0. It is a label for the data, not for the code:

```bash
python -m harvestkit.publish --name anilist_anime --output data --license cc-by-nc-sa-4.0 --source-name AniList --source-url https://anilist.co
```

The command uploads a private dataset to `LeData/media-metadata-anilist-anime`.

---
[Home](index.md) · [Next →](dataset.md)
