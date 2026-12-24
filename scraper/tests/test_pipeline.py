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
from scrape import _sources_for  # noqa: E402
from sources import careers, linkedin  # noqa: E402

import db  # noqa: E402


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
    c.update(linkedin_page_gap_s=0, linkedin_pages_wait_min=0, reject_title_patterns=["senior"], site_gap_s={"linkedin": 0})
    return c


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    """Fakes for the database and classifier; returns what the pipeline saved and rejected."""
    out = {"saved": [], "rejected": [], "stats": [], "marked": [], "updated": {}, "deleted": []}
    monkeypatch.setattr(db, "save_jobs", lambda df: out["saved"].extend(df.to_dict("records")))
    monkeypatch.setattr(db, "save_term_stats", lambda *a: out["stats"].append(a))
    monkeypatch.setattr(db, "save_rejected", lambda df, why: out["rejected"].extend((t, why) for t in df["title"]))
    monkeypatch.setattr(db, "update_job", lambda df: out["updated"].update(zip(df["title"], df["description"])))
    monkeypatch.setattr(db, "delete_job", out["deleted"].append)
    monkeypatch.setattr(db, "mark_listed", lambda urls: out["marked"].append(set(urls)))
    monkeypatch.setattr(db, "delete_expired", lambda days: 0)
    monkeypatch.setattr(db, "prune_rejected", lambda: None)
    monkeypatch.setattr(db, "load_seen", lambda: pd.DataFrame(columns=["job_url", "title", "company"]))
    monkeypatch.setattr(main, "Classifier", FakeClassifier)
    monkeypatch.setattr(main, "BASE", tmp_path)
    monkeypatch.setattr(sys, "argv", ["main.py"])
    monkeypatch.setattr(linkedin, "_refusals", {"web": 0, "jobspy": 0})
    monkeypatch.setattr(linkedin, "_paused_until", {"web": 0.0, "jobspy": 0.0})
    monkeypatch.setattr(linkedin, "_current", None)
    monkeypatch.setattr(linkedin, "scrape_jobs", lambda **kw: pd.DataFrame())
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


# ---------- LinkedIn: saved right away, some descriptions added after all searches ----------
SEARCH_RESULTS = {
    "A": [row("linkedin", 1, "Only LinkedIn"), row("linkedin", 2, "Both sites"),
          row("indeed", 20, "Both sites", "indeed text"), row("linkedin", 3, "Senior Dev"),
          row("linkedin", 4, "Page is gone"), row("linkedin", 5, "Pflichtpraktikum Data")],
    "B": [row("linkedin", 1, "Only LinkedIn", term="B"), row("indeed", 21, "Elsewhere", "text", "B"),
          row("linkedin", 6, "Second term", term="B")],
}


@pytest.fixture
def two_searches(monkeypatch):
    monkeypatch.setattr(main, "scrape_term", lambda cfg, bucket, term, **kw: pd.DataFrame(SEARCH_RESULTS[term]))
    monkeypatch.setattr(main, "iter_searches", lambda cfg: [("b", "A", None), ("b", "B", None)])
    return fake_linkedin(monkeypatch, {"4": 404})


class Response:
    def __init__(self, url, status=200, body=""):
        self.url, self.status_code, self.text, self.ok, self.encoding = url, status, body, status < 400, "utf-8"

    def raise_for_status(self):
        assert self.ok


def fake_linkedin(monkeypatch, statuses):
    """Job pages answer 200 unless `statuses` says otherwise; returns the ids requested."""
    requested = []

    def get(url, **kwargs):
        job_id = url.rsplit("/", 1)[-1]
        requested.append(job_id)
        return Response(url, statuses.get(job_id, 200),
                        f'<div class="show-more-less-html__markup x"><p>page</p> {job_id}</div>')

    monkeypatch.setattr(linkedin.requests, "get", get)
    return requested


def test_linkedin_jobs_are_saved_at_once_and_described_later(cfg, pipeline, two_searches, tmp_path):
    run_main(cfg, tmp_path)
    saved = {r["title"]: None if pd.isna(r["description"]) else r["description"] for r in pipeline["saved"]}
    # the copy with a description wins within a search; title rules apply
    assert saved == {"Both sites": "indeed text", "Elsewhere": "text",
                     "Only LinkedIn": None, "Page is gone": None, "Second term": None}
    assert two_searches == ["1", "4", "6"]  # job pages of saved LinkedIn jobs only
    assert pipeline["updated"] == {"Only LinkedIn": "page 1", "Second term": "page 6"}
    assert pipeline["rejected"] == [("Senior Dev", "title"), ("Pflichtpraktikum Data", "classified")]
    assert pipeline["deleted"] == []


def test_linkedin_job_leaves_the_board_if_its_page_shows_it_does_not_fit(cfg, monkeypatch, pipeline, two_searches, tmp_path):
    def classify_many(self, rows):
        return [dict(category="full_time" if r[3] == "page 1" else "working_student", seniority="entry",
                     field="data_engineering", classified_by="test", internship_type="not_internship") for r in rows]

    monkeypatch.setattr(FakeClassifier, "classify_many", classify_many)
    run_main(cfg, tmp_path)
    assert pipeline["deleted"] == ["https://www.linkedin.com/jobs/view/1"]
    assert list(pipeline["updated"]) == ["Second term"]


def test_linkedin_pages_stop_when_it_refuses(cfg, monkeypatch, pipeline):
    requested = fake_linkedin(monkeypatch, {"102": 429})
    rows = [row("linkedin", 99, "Werkstudent Einkauf")] + [row("linkedin", n, "Werkstudent Data") for n in range(100, 104)]
    out = {r["job_url"].rsplit("/", 1)[-1]: r["description"] for r in linkedin.with_descriptions(cfg, rows)}
    # relevant titles first, nothing is sent after the refusal
    assert requested == ["100", "101", "102"]
    assert out == {"100": "page 100", "101": "page 101"}
    assert linkedin.paused(cfg, "web") and not linkedin.paused(cfg, "jobspy")


@pytest.fixture
def routes(cfg, monkeypatch, pipeline):
    """Both LinkedIn routes faked: `refuse` holds the blocked ones, `calls` the ones asked."""
    calls, refuse = [], set()

    def get(url, **kwargs):
        calls.append("web")
        card = '<div data-entity-urn="urn:li:jobPosting:1"><h3 class="base-search-card__title">Werkstudent Web</h3></div>'
        return Response(url, 429 if "web" in refuse else 200, card)

    def jobspy(**kwargs):
        calls.append("jobspy")
        if "jobspy" in refuse:
            logging.getLogger("jobspy.linkedin").error("response status code 429 (blocked: use a proxy)")
        return pd.DataFrame([row("linkedin", 2, "Werkstudent JobSpy")])

    monkeypatch.setattr(linkedin.requests, "get", get)
    monkeypatch.setattr(linkedin, "scrape_jobs", jobspy)
    return calls, refuse


@pytest.mark.parametrize("first, second", [("web", "jobspy"), ("jobspy", "web")])
def test_linkedin_switches_route_when_refused(cfg, routes, first, second):
    calls, refuse = routes
    cfg["linkedin_routes"] = [first, second]
    linkedin.search(cfg, "A")
    refuse.add(first)
    assert not linkedin.search(cfg, "B").empty  # the same term is searched by the other route
    refuse.clear()
    linkedin.search(cfg, "C")
    assert calls == [first, first, second, second]  # and stays there
    linkedin._paused_until[first] = 0.0  # the first route has rested
    refuse.add(second)
    linkedin.search(cfg, "D")
    assert calls[4:] == [second, first]


def test_linkedin_is_left_alone_when_both_routes_are_refused(cfg, routes):
    calls, refuse = routes
    refuse.update(["web", "jobspy"])
    assert list(linkedin.search(cfg, "A")["title"]) == ["Werkstudent JobSpy"]  # found before the refusal
    assert linkedin.search(cfg, "B").empty and calls == ["web", "jobspy"]
    for _ in range(3):
        linkedin._paused_until.update(web=0.0, jobspy=0.0)
        linkedin.search(cfg, "C")
    assert calls.count("web") == calls.count("jobspy") == cfg["linkedin_max_refusals"] == 2


def test_linkedin_page_limit(cfg, monkeypatch, pipeline):
    requested = fake_linkedin(monkeypatch, {})
    cfg["linkedin_max_pages"] = 2
    out = list(linkedin.with_descriptions(cfg, [row("linkedin", n, "t") for n in range(5)]))
    assert requested == ["0", "1"] and len(out) == 2


def test_linkedin_search_page(cfg, monkeypatch, pipeline):
    def card(n, title):
        return (f'<div class="base-search-card" data-entity-urn="urn:li:jobPosting:{n}" data-x="1"><h3 class="base-search-card__title">'
                f'\n {title} </h3><h4 class="base-search-card__subtitle"><a href="#"> A &amp; B </a></h4>'
                f'<span class="job-search-card__location"> Köln </span><time class="t" datetime="2026-12-23">x</time></div>')

    page = card(1, "Werkstudent:in Data") + card(2, "Key Account Manager") + card(3, "Praktikum KI")
    monkeypatch.setattr(linkedin.requests, "get", lambda url, **kw: Response(url, body=page))
    df = linkedin.search(cfg, "Werkstudent Data", {"https://www.linkedin.com/jobs/view/3"})
    assert df.drop(columns=["job_url_direct", "description"]).to_dict("records") == [
        {"title": "Werkstudent:in Data", "company": "A & B", "location": "Köln", "site": "linkedin",
         "date_posted": "2026-12-23", "job_url": "https://www.linkedin.com/jobs/view/1"}]


def test_linkedin_runs_only_when_asked_and_only_for_its_terms(cfg):
    cfg.update(linkedin_searches=["A"], extra_sites=[])
    assert "linkedin" not in _sources_for(cfg, "A", None, set())
    assert list(_sources_for(cfg, "A", ["linkedin"], set())) == ["linkedin"]
    assert not _sources_for(cfg, "B", ["linkedin"], set())
    cfg["extra_sites"] = ["linkedin"]
    assert "linkedin" in _sources_for(cfg, "A", None, set()) and "linkedin" not in _sources_for(cfg, "B", None, set())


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
