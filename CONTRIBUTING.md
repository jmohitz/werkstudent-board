# Contributing

Thanks for your interest! Bug reports, new job sources and fixes are all welcome.

## Getting set up

Follow the [quick start](README.md#quick-start), then install the development tools:

```bash
cd scraper
.venv/bin/pip install -r requirements-dev.txt
```

## Before you open a pull request

```bash
ruff check .                                  # lint (from the repo root)
cd scraper && .venv/bin/python -m pytest tests  # tests: no network, database or API key needed
```

CI runs the same checks on every pull request.

- Keep changes focused: one fix or feature per pull request.
- Update the docs in `docs/` and the README when behaviour or settings change.
- Database changes go in a new numbered file in `db/migrations/` **and** in `db/init.sql`.
- Never commit `.env`, API keys, scraped data (`scraper/output/`, `*.csv`) or a CV.

## Adding a job source

Sources live in [`scraper/sources/`](scraper/sources/__init__.py), one module per kind:

| Kind | Where | Function signature | Register in |
|---|---|---|---|
| searched for every term | `boards.py` | `(cfg, term, skip_urls) -> DataFrame` | `boards.PER_TERM` |
| read once per run (feeds, APIs) | `feeds.py` | `(cfg, skip_urls) -> DataFrame` | `ONCE_PER_RUN` in `scrape.py` |
| a new career-page system (ATS) | `careers.py` | `(slug, skip_urls)` yielding `(title, where, url, description)` | `careers.ATS` |

Every source returns rows built with `common.job()`, so all sources share one set of columns. Then list
the source's name under `extra_sites` in `scraper/config.yaml` and add a row to the sources table in
[docs/architecture.md](docs/architecture.md#sources).

A source must use an official API, a public feed, or a public page that `robots.txt` allows. Sources that
block automated access or need a login are not worked around (no proxies, CAPTCHA solving or logins).

## Code style

- Python: [ruff](https://docs.astral.sh/ruff/) with the settings in `ruff.toml`.
- Frontend: plain HTML/CSS/JS, no build step and no framework.
- Comments explain *why*, not *what*.
