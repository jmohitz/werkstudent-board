<div align="center">

# Werkstudent Board

**A self-hosted job board for Werkstudent, internship and thesis roles in Germany, in software, data and AI/ML.**

[![CI](https://github.com/jmohitz/werkstudent-board/actions/workflows/ci.yml/badge.svg)](https://github.com/jmohitz/werkstudent-board/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![dbt](https://img.shields.io/badge/dbt-FF694B?logo=dbt&logoColor=white)

[Features](#features) · [Quick start](#quick-start) · [How it works](#how-it-works) · [Documentation](#documentation) · [Contributing](#contributing)

![The board: filters on the left, a dense list of student jobs with tags, summary and stack](docs/img/board.jpg)

</div>

Student jobs in Germany are spread over dozens of job boards and hundreds of company career pages, and
most search results are full-time or senior roles. Werkstudent Board searches them all once a day, has an
LLM describe every posting, keeps only the student roles in tech, and lets you rank them against your CV.

| Ranked against your CV | Cover letter from the job panel |
|---|---|
| ![Best match sort with match percentages](docs/img/best-match.jpg) | ![Job detail panel with a tailored cover letter](docs/img/cover-letter.jpg) |

<sub>Screenshots use a sample CV ("Alex Example").</sub>

## Features

- **Many sources, one list.** About 140 searches a day across LinkedIn, Indeed, Glassdoor, StepStone, XING, Jobware,
  the Arbeitsagentur, meinpraktikum.de, praktikum.info, stellenwerk.de, workingstudentjobs.de, Arbeitnow,
  GermanTechJobs, WeAreDevelopers, Jooble, Fraunhofer and Max Planck, plus 90+ company
  career pages (Greenhouse, Ashby, Lever, Personio, SmartRecruiters, Workday, SAP SuccessFactors).
- **Only what fits.** Gemini (with local Ollama as fallback) labels each posting with its job type, field,
  seniority, German requirement, work mode, hours and tech stack. Full-time, senior, non-technical and
  mandatory-only internship roles are dropped.
- **Fast and polite.** Sources run in parallel, each site at its own pace; known postings are skipped
  before they are fetched or classified; rate limits are waited out (LinkedIn has a second route while one rests).
- **A board built for scanning.** Dense dark UI with filters for type, posting date, field, region (state),
  source, work mode and German requirement, plus full-text search.
- **CV matching.** Upload your CV to get a match % per job and a "Best match" sort.
- **Help with applying.** Per-job CV tips and a tailored cover letter in English or German, a chat that
  suggests jobs, and an application tracker (saved → applied → interview → offer).
- **Analytics.** A dbt project with tested models and a snapshot that keeps history past the 7-day expiry,
  shown on an insights page: jobs per day, skills in demand, top companies, source quality.

## Quick start

**You need:** Docker, Python 3.12+, a free [Gemini API key](https://aistudio.google.com/apikey), and
optionally [Ollama](https://ollama.com) as a local fallback.

```bash
git clone https://github.com/jmohitz/werkstudent-board.git
cd werkstudent-board

make setup     # virtual environments + dependencies, creates .env
# put your GEMINI_API_KEY in .env

make db        # Postgres in Docker
make scrape    # first run takes a few hours; later runs only fetch what's new
make board     # http://localhost:8000
```

Then upload your CV in the sidebar and switch the sort to **Best match**. Run `make` to see every task.

<details>
<summary>Without make</summary>

```bash
docker compose up -d
cp .env.example .env                       # then add your key

cd scraper
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
ollama pull qwen3:4b                       # optional fallback model
.venv/bin/python main.py
cd ..

python3 -m venv backend/.venv && backend/.venv/bin/pip install -r backend/requirements.txt
backend/.venv/bin/uvicorn app:app --app-dir backend --port 8000
```

</details>

<details>
<summary>Analytics (optional)</summary>

```bash
cd analytics && uv venv -p 3.12 .venv && uv pip install -p .venv dbt-postgres
cd .. && make analytics
```

The insights page is at <http://localhost:8000/insights.html>.

</details>

To run the scraper every morning, see [daily schedule](docs/operations.md#daily-schedule-macos-launchd).

## How it works

```mermaid
flowchart LR
    A[Job boards & APIs] --> S
    B[Arbeitsagentur] --> S
    C[Company career pages] --> S
    S["Scraper<br/>(daily, parallel)"] --> L["Classifier<br/>Gemini → Ollama"]
    L --> P[(PostgreSQL)]
    P --> F["FastAPI<br/>matching · cover letters"]
    F --> W[Web board]
    P --> D["dbt models"] --> W
```

For each search the scraper queries every source in parallel, skips jobs it already knows, drops titles
that clearly don't fit, classifies the rest and saves them straight away, so an interrupted run loses
nothing. Details in [Architecture](docs/architecture.md).

### Project layout

```
scraper/        daily pipeline: scrape → classify → save
  main.py         entry point and pipeline steps
  scrape.py       which sources run for each search; dedupe
  sources/        one module per kind of source (boards, feeds, career pages, LinkedIn, ...)
  classify.py     Gemini / Ollama classification
  db.py           database writes and expiry
  config.yaml     search terms, sources, models, filters
  tests/          pipeline tests (no network or database needed)
backend/        FastAPI app: API, CV matching, cover letters; serves the frontend
frontend/       plain HTML/CSS/JS board and insights page, no build step
analytics/      dbt project: staging, marts, snapshot, tests
db/             schema (init.sql) and migrations
scripts/        daily.sh (scrape + dbt), demo_data.py (sample data for a demo)
docs/           architecture, configuration, API, operations
```

## Documentation

| Guide | What's in it |
|---|---|
| [Architecture](docs/architecture.md) | how the pipeline, sources, database, matching and AI features fit together |
| [Configuration](docs/configuration.md) | every setting in `scraper/config.yaml` and `.env` |
| [Operations](docs/operations.md) | daily runs, command-line options, quotas, migrations, troubleshooting |
| [API](docs/api.md) | the HTTP endpoints the frontend uses |
| [Analytics](analytics/README.md) | the dbt project behind the insights page |

## Public demo

Run the backend with `DEMO_MODE=1` for a read-only board: browsing and filters work, while CV upload,
matching, cover letters, tips and the tracker are off (no API key needed). `scripts/demo_data.py` loads a
sample of recent jobs **without** their scraped descriptions. See [operations](docs/operations.md#public-demo).

## Responsible use

- **Personal use.** Postings come from public pages and official or public APIs and feeds. Sources that
  block automated access are not worked around. HTML scrapers are best-effort and can break when a site
  changes. Check each site's terms before relying on it.
- **Privacy.** Your CV and job postings are sent to Google Gemini; on the free tier Google may use this
  data to improve its products. API keys live in the git-ignored `.env`.
- **AI output is a draft.** Read and edit cover letters and tips before you use them.
- **Don't expose the full board to the internet.** It has no login; see [SECURITY.md](SECURITY.md).

## Contributing

Bug reports, new job sources and fixes are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for setup,
checks and how to add a source, and [CHANGELOG.md](CHANGELOG.md) for what changed recently.

## Acknowledgements

- [JobSpy](https://github.com/speedyapply/JobSpy) for the Indeed and Glassdoor scrapers
- [bundesAPI/jobsuche-api](https://github.com/bundesAPI/jobsuche-api) for documenting the Arbeitsagentur API
- [workingstudentjobs.de](https://www.workingstudentjobs.de/developers), [Arbeitnow](https://www.arbeitnow.com/api/job-board-api) and the other boards with public APIs and feeds

## License

[MIT](LICENSE) © 2026 Mohit Jain
