# pyanilist documentation
<!-- agent-hint
covers: the reading order of the docs and one line for each page
source: docs/
generated: no
verify: diff <(ls docs/*.md | grep -v index.md | xargs -n1 basename | sort) <(grep -o '([a-z0-9-]*\.md)' docs/index.md | tr -d '()' | sort -u)
see: ../README.md
-->

pyanilist turns the AniList anime and manga catalogue into a JSONL file that you can resume.

To install it and make a first request, see the [quickstart](../README.md#quickstart).

## Pages

| Page | What you get there |
| :--- | :--- |
| [Run a harvest](harvest.md) | Commands, options, resume, rate limit, errors and publication |
| [Dataset fields](dataset.md) | The name, type and meaning of each field |
