"""Pipeline tests with every network call, the classifier and the database replaced by fakes.

Run from scraper/:  .venv/bin/python -m pytest tests
"""
import logging
import sys
from pathlib import Path

import pandas as pd
import pytest
import yaml

SCRAPER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRAPER))

import main  # noqa: E402
from sources import careers, jobspy_sites, linkedin  # noqa: E402

import db  # noqa: E402

LI_LOG = logging.getLogger("JobSpy:LinkedIn")


class FakeClassifier:
    stats = {}

    def __init__(self, cfg):
        pass

    def classify_many(self, rows):
        return [dict(category="working_student", seniority="entry", field="data_engineering",
                     classified_by="test", internship_type="not_internship") for _ in rows]


@pytest.fixture
def cfg():
    c = yaml.safe_load((SCRAPER / "config.yaml").read_text(encoding="utf-8"))
    c.update(linkedin_pause_s=0.2, linkedin_detail_gap_s=0, linkedin_retry_wait_s=0,
             reject_title_patterns=["senior"], site_gap_s={"linkedin": 0})
    return c


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    """Fakes for the database and classifier; returns what the pipeline saved and rejected."""
    out = {"saved": [], "rejected": [], "stats": [], "marked": []}
    monkeypatch.setattr(db, "save_jobs", lambda df: out["saved"].extend(df.to_dict("records")))
    monkeypatch.setattr(db, "save_term_stats", lambda *a: out["stats"].append(a))
    monkeypatch.setattr(db, "save_rejected", lambda df, why: out["rejected"].extend((t, why) for t in df["title"]))
    monkeypatch.setattr(db, "mark_listed", lambda urls: out["marked"].append(set(urls)))
    monkeypatch.setattr(db, "delete_expired", lambda days: 0)
    monkeypatch.setattr(db, "prune_rejected", lambda: None)
    monkeypatch.setattr(db, "load_seen", lambda: pd.DataFrame(columns=["job_url", "title", "company"]))
    monkeypatch.setattr(main, "Classifier", FakeClassifier)
    monkeypatch.setattr(main, "BASE", tmp_path)
    monkeypatch.setattr(sys, "argv", ["main.py"])
    linkedin.guard.retry.clear()
    linkedin.guard.paused_until = 0.0
    careers.listed_urls.clear()
    return out


def run_main(cfg, tmp_path):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    root = logging.getLogger()
    for h in root.handlers[:]:
        root.removeHandler(h)
    main.main()


def row(site, n, title, desc=None, term="A"):
    url = f"https://www.linkedin.com/jobs/view/{n}" if site == "linkedin" else f"https://x/{n}"
    return dict(site=site, job_url=url, title=title, company="C", location="Berlin", description=desc, search_term=term)


# ---------- LinkedIn: job pages read after all searches ----------
SEARCH_RESULTS = {
    "A": [row("linkedin", 1, "Only LinkedIn"), row("linkedin", 2, "Both sites"),
          row("indeed", 20, "Both sites", "indeed text"), row("linkedin", 3, "Senior Dev"),
          row("linkedin", 4, "Refused page"), row("linkedin", 5, "Later elsewhere")],
    "B": [row("linkedin", 1, "Only LinkedIn", term="B"), row("indeed", 21, "Later elsewhere", "text", "B"),
          row("linkedin", 6, "Second term", term="B")],
}


@pytest.fixture
def two_searches(monkeypatch):
    monkeypatch.setattr(main, "scrape_term", lambda cfg, bucket, term, **kw: pd.DataFrame(SEARCH_RESULTS[term]))
    monkeypatch.setattr(main, "iter_searches", lambda cfg: [("b", "A", None), ("b", "B", None)])
    requested = []

    def fake_page(self, job_id):
        requested.append(job_id)
        if job_id == "4":
            LI_LOG.warning(f"LinkedIn response status code 429 for job {job_id}")
            return {}
        return {"description": f"page {job_id}"}

    monkeypatch.setattr(linkedin, "_jobspy_fetch_details", fake_page)
    return requested


def test_linkedin_pages_are_read_last_and_only_when_needed(cfg, pipeline, two_searches, tmp_path):
    cfg["linkedin_details_after_scan"] = True
    run_main(cfg, tmp_path)
    saved = {r["title"]: r["description"] for r in pipeline["saved"]}
    # another source's copy wins; a refused page is left for a later run; title rules apply first
    assert saved == {"Both sites": "indeed text", "Later elsewhere": "text",
                     "Only LinkedIn": "page 1", "Second term": "page 6"}
    assert two_searches == ["1", "4", "6"]
    assert pipeline["rejected"] == [("Senior Dev", "title")]
    assert not linkedin.guard.retry  # reading pages never schedules a search retry


def test_linkedin_rows_processed_during_search_when_flag_off(cfg, pipeline, two_searches, tmp_path):
    cfg["linkedin_details_after_scan"] = False
    run_main(cfg, tmp_path)
    assert len(pipeline["saved"]) == 5 and two_searches == []


def test_pages_stop_after_too_many_pauses(cfg, monkeypatch):
    requested = []

    def refuse(self, job_id):
        requested.append(job_id)
        LI_LOG.warning(f"LinkedIn response status code 429 for job {job_id}")
        return {}

    monkeypatch.setattr(linkedin, "_jobspy_fetch_details", refuse)
    linkedin.guard.paused_until = 0.0
    out = list(linkedin.pages(cfg, [row("linkedin", n, "t") for n in range(100, 140)]))
    # 3 refusals per pause, (max_pauses + 1) pauses
    assert out == [] and len(requested) == 3 * (cfg.get("linkedin_detail_max_pauses", 3) + 1)


@pytest.mark.parametrize("after_scan, pages_during_search", [(True, False), (False, True)])
def test_search_asks_for_pages_only_when_not_read_later(cfg, monkeypatch, after_scan, pages_during_search):
    calls = []
    monkeypatch.setattr(jobspy_sites, "scrape_jobs",
                        lambda **kw: calls.append(kw["linkedin_fetch_description"]) or pd.DataFrame())
    cfg.update(linkedin_details_after_scan=after_scan, linkedin_fetch_description=True)
    linkedin.guard.paused_until = 0.0
    jobspy_sites.search(cfg, cfg["linkedin_searches"][0], ["linkedin"])
    assert calls == [pages_during_search]


# ---------- company career pages ----------
def test_career_feed_marks_known_jobs_as_listed(cfg, monkeypatch, pipeline):
    def feed(slug, skip_urls):
        for n, title, where in ((1, "Working Student A", "Berlin"), (2, "Working Student B", "Berlin"),
                                (3, "Senior Engineer", "Berlin"), (4, "Intern", "Boston")):
            yield title, where, f"https://c/{n}", "d"

    monkeypatch.setitem(careers.ATS, "greenhouse", feed)
    monkeypatch.setattr(careers.time, "sleep", lambda s: None)
    cfg["company_boards"] = [{"company": "C", "ats": "greenhouse", "slug": "c"}]
    df = careers.company_boards(cfg, {"https://c/1"})
    assert list(df.job_url) == ["https://c/2"]
    assert careers.listed_urls == {"https://c/1", "https://c/2"}


def test_expired_career_job_returns_but_expired_aggregator_job_does_not(cfg, monkeypatch, pipeline, tmp_path):
    def r(site, n, title):
        return dict(site=site, job_url=f"https://x/{n}", title=title, company="C", location="Berlin", description="d")

    skips = []
    monkeypatch.setattr(main, "scrape_term", lambda c, b, t, **kw: skips.append(set(kw["skip_urls"])) or pd.DataFrame(
        [r("careers:greenhouse", 1, "Expired career"), r("indeed", 2, "Expired indeed"), r("careers:ashby", 3, "On board")]))
    monkeypatch.setattr(main, "iter_searches", lambda c: [("startups", "startup career pages", ["company_boards"])])
    monkeypatch.setattr(db, "load_seen", lambda: pd.DataFrame([{"job_url": "https://x/3", "title": "On board", "company": "C"}]))
    careers.listed_urls.add("https://x/3")
    (tmp_path / "output").mkdir()
    pd.DataFrame([r("careers:greenhouse", 1, "Expired career"), r("indeed", 2, "Expired indeed")]).reindex(
        columns=main.COLUMNS).to_csv(tmp_path / "output/all_jobs.csv", index=False, encoding="utf-8-sig")
    run_main(cfg, tmp_path)
    assert [j["title"] for j in pipeline["saved"]] == ["Expired career"]
    assert pipeline["marked"] == [{"https://x/3"}] and skips[0] == {"https://x/3"}
