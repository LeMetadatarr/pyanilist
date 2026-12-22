# Dataset fields
<!-- agent-hint
covers: the fields of one row of anilist_anime.jsonl
source: pyanilist/harvest/anilist_anime.py:map_row, pyanilist/harvest/anilist_crawl.py:map_row
generated: no
verify: python ../.github/scripts/check_examples.py
see: harvest.md
-->

Both harvesters write one flat JSON object for each anime or manga title to `<output>/anilist_anime.jsonl`.

## Example

```python
import json
from pathlib import Path
from pyanilist.harvest.anilist_crawl import AniListCrawlSource

source = AniListCrawlSource()
source.max_id = 1
source.run(Path("out"))
row = json.loads(Path("out/anilist_anime.jsonl").read_text("utf-8"))
print(row["type"], row["format"], row["country_of_origin"], row["start_date"])
```

```text
ANIME TV JP 1998-04-03
```

## Fields

A field without a value in AniList is `null`. The list fields are empty lists.

| Field | Type | Description |
| :--- | :--- | :--- |
| `anilist_id` | integer | AniList ID, the key for duplicates |
| `mal_id` | integer | MyAnimeList ID |
| `title_romaji` | string | Romaji title |
| `title_english` | string | English title |
| `title_native` | string | Title in the original script |
| `type` | string | `ANIME` or `MANGA` |
| `format` | string | Format, for example `TV`, `MOVIE`, `MANGA` |
| `status` | string | Release status, for example `FINISHED` |
| `episodes` | integer | Number of episodes |
| `duration` | integer | Minutes per episode |
| `chapters` | integer | Number of chapters |
| `volumes` | integer | Number of volumes |
| `country_of_origin` | string | ISO country code |
| `source_material` | string | Source of the work, for example `ORIGINAL` |
| `start_date` | string | `YYYY-MM-DD`, `YYYY-MM` or `YYYY` |
| `end_date` | string | The same forms as `start_date` |
| `season` | string | Release season, for example `SPRING` |
| `season_year` | integer | Year of the release season |
| `genres` | list of strings | Genres |
| `tags` | list of strings | Tag names, without adult tags |
| `studios` | list of strings | Names of the main studios |
| `studio_ids` | list of integers | IDs of the main studios |
| `average_score` | integer | Average user score |
| `popularity` | integer | Popularity count |
| `favourites` | integer | Number of users with the title as a favourite |
| `is_adult` | boolean | Adult title. The harvesters keep adult titles |

The [publisher](harvest.md#publish-to-hugging-face) changes some types: `anilist_id`, `mal_id` and `studio_ids` become strings, and `is_adult` becomes an integer ([harvestkit issue 5](https://github.com/LeMetadatarr/harvestkit/issues/5)).

---
[← Run a harvest](harvest.md) · [Home](index.md)
