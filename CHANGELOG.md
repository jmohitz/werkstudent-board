# Changelog

Notable changes, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- New sources: meinpraktikum.de, praktikum.info and stellenwerk.de, and company career pages on Workday
  and SAP SuccessFactors (Airbus, BMW, Volkswagen, Deutsche Bank, NVIDIA and others).
- GermanTechJobs jobs are checked before saving: the feed keeps jobs whose page is gone.
- Region filter on the board: jobs by German state (NRW, Berlin, Bavaria, ...), from the location text.
- Career-page jobs stay on the board while the company still lists them (`last_listed`, migration 006).
- LinkedIn job pages are read after all searches (`linkedin_details_after_scan`), and only for jobs no
  other source found; `--no-linkedin` leaves LinkedIn out of a run.
- Test suite (`scraper/tests`), ruff linting and GitHub Actions CI.
- MIT license, contributing guide, security policy, issue and pull request templates.

### Changed
- LinkedIn is off by default: it answered almost every run with 429. StepStone is paused, not hammered, when
  it shows its bot check, and reads one page per term.
- The scraper's sources moved out of one large `scrape.py` into the `scraper/sources/` package, one
  module per kind of source; `main.py` is split into steps.
- LinkedIn searches only the terms in `linkedin_searches`.
- Dependencies updated to their latest releases.

### Fixed
- Expired career-page jobs were never added again, even when the company still listed them.

## 2026-11-19
- Added workingstudentjobs.de and 50 more company career pages; the daily script starts Docker first.

## 2026-11-15
- LinkedIn searched over 72 hours; eFinancialCareers source (off by default); 14 search terms that
  kept nothing removed.

## 2026-11-04
- Chat panel that suggests jobs and leaves out postings already opened.
- Mandatory internships dropped by title; Jobware dates fixed; Google Jobs turned off; company boards added.

## 2026-11-03
- The classifier decides whether an internship is mandatory-only; those are left out.
- SmartRecruiters, GermanTechJobs, WeAreDevelopers, Max Planck and Adzuna sources.

## 2026-11-02
- Rejected jobs are skipped in later runs; LinkedIn rate limits are waited out.

## 2026-10-29 to 2026-10-30
- Sources scraped in parallel; dbt analytics and insights page; Jooble; daily script that scrapes
  and rebuilds dbt; the database container restarts automatically.

## 2026-10-26
- Resume matching, cover letters, resume tips and an application tracker.
- Broader scraper with Gemini classification; jobs expire after 7 days.
- README, documentation, screenshots and a read-only demo mode.

## 2026-10-24
- First version: Postgres storage with cross-site dedupe, job board API and the board frontend with a
  posted-date filter.
