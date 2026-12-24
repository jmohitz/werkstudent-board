# Configuration

## Environment (`.env` in the repo root)

| Variable | Used by | Default |
|---|---|---|
| `GEMINI_API_KEY` | scraper, backend | required for Gemini; without it the scraper uses Ollama only |
| `DATABASE_URL` | scraper, backend | `postgresql://board:board@localhost:5432/board` |
| `JOOBLE_API_KEY` | scraper | optional; enables the Jooble source |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | scraper | optional; enable the Adzuna source |
| `GEN_MODELS` | backend | `gemini-3.8-flash,gemini-3.5-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite` (cover letters, tips, CV parsing) |
| `EMBED_MODEL` | backend | `gemini-embedding-001` |

Changing `EMBED_MODEL` makes old vectors incomparable: clear `job_embeddings` and re-upload the CV.

## `scraper/config.yaml`

### Scraping

| Key | Meaning |
|---|---|
| `location`, `country_indeed` | JobSpy location settings (Germany) |
| `sites` | JobSpy boards: `indeed`, `glassdoor` |
| `hours_old` | only postings from the last N hours (26 = daily run with some slack). `main.py --hours-old` overrides it for one run |
| `linkedin_hours_old` | LinkedIn only: look back this many hours instead (72), so jobs a run missed or left unread are picked up by a later one. Never shorter than `hours_old` |
| `linkedin_searches` | optional, not set: a list of terms, to search only these on LinkedIn (fewer requests). Without it LinkedIn searches every term |
| `results_per_search` | results per term per JobSpy site |
| `linkedin_max_pages` | LinkedIn job pages read for their description per run (20), after all searches; the other LinkedIn jobs stay without one |
| `linkedin_page_gap_s`, `linkedin_pages_wait_min` | seconds between two job pages (15); minutes between the last search and the first job page (10) |
| `linkedin_routes` | LinkedIn routes: `web` (public search page) and `jobspy`. The first one starts; when LinkedIn refuses it, the other takes over, and back. List only one to never switch |
| `linkedin_pause_min`, `linkedin_max_refusals` | a refused route (429) rests this long; after this many refusals it is not used again in the run (30, 2) |
| `jooble_max_requests` | Jooble API calls per run (20); the free key has 500 in total |
| `extra_sites` | `arbeitnow`, `jooble` (needs `JOOBLE_API_KEY`), `stepstone`, `xing`, `jobware`, `fraunhofer`, `linkedin` and others |
| `html_board_max_jobs` | new postings fetched per term per HTML board (35); known postings are skipped before fetching |
| `stepstone_max_pages` | StepStone reads the next page only while a page is full and mostly new (1) |
| `stepstone_pause_min`, `stepstone_max_checks` | after StepStone's bot check, wait this long before asking again; after this many checks, skip it for the run (30, 3) |
| `meinpraktikum_max_pages` | meinpraktikum.de search pages per term, 10 jobs each (2) |
| `praktikumsinfo_max_pages`, `praktikumsinfo_fields` | praktikum.info list pages to read, and which fields (IT fields) |
| `stellenwerk_cities` | stellenwerk.de city portals to read |
| `google` | Google Jobs via JobSpy |
| `sleep_between_searches` | default seconds between two searches on the same site (sources run in parallel within a term) |
| `site_gap_s` | per-site override of that gap, e.g. `jobspy: 10` |
| `searches` | search terms per bucket (`working_student`, `internship`, `thesis`); the bucket is only a hint, the LLM decides |

### Arbeitsagentur (`arbeitsagentur:`)

| Key | Meaning |
|---|---|
| `enabled` | on/off |
| `days` | its own posting window (7); few new postings per term per day |
| `size` | results per search (max 100) |
| `fetch_details` | one extra request per new job for the full description |
| `extra_searches` | Arbeitsagentur-only searches run after the main terms; broad German terms ("Werkstudent IT") work best there |

### Startup sources

| Key | Meaning |
|---|---|
| `company_boards` | list of `{company, ats, slug}`; `ats` is `greenhouse`, `ashby`, `lever` or `personio`. Only student titles in Germany/remote are kept. The file explains how to find a company's slug |
| `berlinstartupjobs` | Berlin Startup Jobs RSS feed on/off |

### Filtering

| Key | Meaning |
|---|---|
| `reject_title_patterns` | case-insensitive regexes on the title, rejected before the LLM (Senior, Lead, Ausbildung, mid-level, ...) |
| `drop_categories` | `full_time`, `other` |
| `drop_seniority` | `mid`, `senior` |
| `drop_fields` | `other` (non-technical) |
| mandatory internships | dropped when the title says so (`MANDATORY_TITLE` in `main.py`) or the LLM labels `internship_type` as `mandatory_only` from the posting; voluntary and unclear ones stay |
| `expire_days` | delete jobs posted more than this many days ago (7) at the start of each run; tracked jobs are kept. Career-page jobs stay while the company's feed still lists them, and expire this long after it last did |

### LLM

| Key | Meaning |
|---|---|
| `gemini.models` | tried best-first per job |
| `gemini.rpm` | requests/minute per model, just under the free-tier quota; raise if billing is enabled |
| `gemini.max_workers` | parallel requests |
| `gemini.spill_after_s` | if a model's next free slot is further away, use the next model |
| `gemini.cooldown_s` | how long to skip a rate-limited or overloaded model |
| `gemini.timeout_s`, `gemini.max_description_chars` | request timeout, description length sent |
| `ollama.host`, `ollama.model` | local fallback (`qwen3:4b`) |

Free-tier limits measured on our key (Oct 2026): 3.8-flash 20 requests/day, 3.5-flash 5/min,
3.5-flash-lite and 3.1-flash-lite 15/min, gemma-4-26b no limit hit at 30/min; embeddings
100 texts/min, 30,000 tokens/min, 1,000 requests/day.

## Backend constants

- `backend/matching.py`: `MATCH_LOW`, `MATCH_HIGH` map cosine similarity to the 0-100 match.
- `backend/ai.py`: the cover letter and tips prompts (`COVER_SYSTEM`, `TIPS_SYSTEM`).
