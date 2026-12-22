# pyanilist

Bulk harvesters for the AniList anime and manga catalogue, on the harvestkit engine. The only interface to AniList is its GraphQL API.

## Map

| Path | Holds |
| :--- | :--- |
| `pyanilist/harvest/anilist_anime.py` | Harvester by media type and page |
| `pyanilist/harvest/anilist_crawl.py` | Harvester by ID batch |
| `pyanilist/harvest/__init__.py` | The `pyanilist-harvest` command |
| `tests/test_harvest_schemas.py` | Row schema and cursor tests, offline |
| `docs/check_examples.py` | Runs the examples of the docs on `docs/fixtures/responses.json` |

## Commands

```bash
uv venv
uv pip install --prerelease=allow -e ".[test]"
pytest tests/ -q
python docs/check_examples.py README.md docs/*.md
```

## Rules

- Tests and docs checks send no request to AniList.
- The two harvesters write the same row fields. `tests/test_harvest_schemas.py` asserts them. Change `map_row` in both files, and the table in `docs/dataset.md`.
- A harvester registers itself with `@register`, and `pyanilist/harvest/__init__.py` imports its module.
- Never edit `pyanilist/version.py` or `CHANGELOG.md`. The release workflows write them.
- Do not install or publish the PyPI name `pyanilist`. It belongs to another project.
