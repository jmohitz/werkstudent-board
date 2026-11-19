"""Scraping layer: one function per search term, so the pipeline can classify + save after every search."""
import base64
import html
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

import pandas as pd
import requests
from jobspy import scrape_jobs
from jobspy.linkedin import LinkedIn

logger = logging.getLogger("scrape")

# Sources fed once per run instead of once per term (their results don't depend on the term)
TERM_INDEPENDENT = {"company_boards", "berlinstartupjobs", "arbeitnow", "adzuna", "germantechjobs",
                    "maxplanck", "wearedevelopers", "efinancialcareers", "workingstudentjobs"}

_last_call: dict[str, float] = {}
_pace_lock = threading.Lock()


def _pace(cfg: dict, site: str):
    """Different sites are queried in parallel, but each site keeps its own pace: at least
    `site_gap_s[site]` (default `sleep_between_searches`) seconds between two searches on it."""
    gap = cfg.get("site_gap_s", {}).get(site, cfg.get("sleep_between_searches", 6))
    with _pace_lock:
        now = time.monotonic()
        start = max(now, _last_call.get(site, 0) + gap)
        _last_call[site] = start
    if start > now:
        time.sleep(start - now)

# Documented community API (https://github.com/bundesAPI/jobsuche-api) with its public client key.
# Search moved to /pc/v6 in 2026 (the old /pc/v4/jobs route now answers 403 "No match found")
# and renamed its fields; job details are still served by /pc/v4.
BA_BASE = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service"
BA_HEADERS = {"X-API-Key": "jobboerse-jobsuche"}


def iter_searches(cfg: dict):
    """(bucket, term, only_sources). Arbeitsagentur-only terms come last."""
    for bucket, terms in cfg["searches"].items():
        for term in terms:
            yield bucket, term, None
    ba = cfg.get("arbeitsagentur", {})
    if ba.get("enabled"):
        for term in ba.get("extra_searches", []):
            yield "arbeitsagentur", term, ["arbeitsagentur"]
    if cfg.get("company_boards"):
        yield "startups", "startup career pages", ["company_boards"]
    if cfg.get("berlinstartupjobs", True):
        yield "startups", "Berlin Startup Jobs feed", ["berlinstartupjobs"]
    if "arbeitnow" in cfg.get("extra_sites", []):
        yield "startups", "Arbeitnow newest jobs", ["arbeitnow"]
    for name, label in (("adzuna", "Adzuna"), ("germantechjobs", "GermanTechJobs feed"),
                        ("wearedevelopers", "WeAreDevelopers"), ("maxplanck", "Max Planck feed"),
                        ("efinancialcareers", "eFinancialCareers"),
                        ("workingstudentjobs", "workingstudentjobs.de")):
        if name in cfg.get("extra_sites", []):
            yield "boards", label, [name]


class _LinkedInGuard(logging.Handler):
    """Waits out LinkedIn's rate limit instead of hitting it again. JobSpy only logs a 429, so this
    listens to its logger. A blocked search, or 3 blocked job pages in a row, pauses LinkedIn for a
    while; the terms affected are searched again at the end of the run (see main.py)."""

    def __init__(self):
        super().__init__()
        self.pause_s = 300
        self.detail_gap_s = 1.5
        self.known = frozenset()  # job URLs not worth a request
        self.term = None
        self.paused_until = 0.0
        self.trips = 0
        self.strikes = 0
        self.failed = set()       # job pages that answered 429 (or were skipped during a pause)
        self.retry = {}           # terms to search again, in order

    @property
    def paused(self) -> bool:
        return time.monotonic() < self.paused_until

    def emit(self, record):
        m = re.search(r"status code 429(?: for job (\d+))?$", record.getMessage())
        if not m:
            return
        self.retry[self.term] = True
        if m[1]:
            self.failed.add(_linkedin_url(m[1]))
            self.strikes += 1
        if not m[1] or self.strikes >= 3:
            self.trip()

    def trip(self):
        self.strikes = 0
        if not self.paused:
            self.trips += 1
            self.paused_until = time.monotonic() + self.pause_s
            logger.warning(f"LinkedIn rate limit: pausing it for {self.pause_s}s")


def _linkedin_url(job_id: str) -> str:
    return f"https://www.linkedin.com/jobs/view/{job_id}"


linkedin_guard = _LinkedInGuard()
logging.getLogger("JobSpy:LinkedIn").addHandler(linkedin_guard)
_fetch_details = LinkedIn._fetch_details


def _guarded_details(self, job_id: str) -> dict:
    """JobSpy requests every result's page, even for jobs we already know. Skip those, keep a gap
    between the others, and send nothing during a pause."""
    guard = linkedin_guard
    url = _linkedin_url(job_id)
    if url in guard.known:
        return {}
    if guard.paused:
        guard.failed.add(url)
        guard.retry[guard.term] = True
        return {}
    time.sleep(guard.detail_gap_s)
    details = _fetch_details(self, job_id)
    if url not in guard.failed:
        guard.strikes = 0
    return details


LinkedIn._fetch_details = _guarded_details


def _jobspy(cfg: dict, term: str, sites: list[str], skip_urls: set = frozenset(), **extra) -> pd.DataFrame:
    guard = linkedin_guard
    if "linkedin" in sites:
        guard.pause_s = cfg.get("linkedin_pause_s", guard.pause_s)
        guard.detail_gap_s = cfg.get("linkedin_detail_gap_s", guard.detail_gap_s)
        guard.known, guard.term = skip_urls, term
        guard.failed.clear()
        if guard.paused:
            guard.retry[term] = True
            sites = [s for s in sites if s != "linkedin"]
            if not sites:
                return pd.DataFrame()
    def fetch(site_names, hours):
        return scrape_jobs(
            site_name=site_names,
            search_term=term,
            location=cfg["location"],
            results_wanted=cfg["results_per_search"],
            hours_old=hours,
            country_indeed=cfg["country_indeed"],
            linkedin_fetch_description=cfg.get("linkedin_fetch_description", False),
            **extra,
        )

    # LinkedIn can look back further than the other sites, so jobs missed while it was blocked are caught later
    li_hours = max(cfg.get("linkedin_hours_old") or 0, cfg["hours_old"])  # --hours-old can still widen it
    if "linkedin" in sites and li_hours != cfg["hours_old"]:
        others = [s for s in sites if s != "linkedin"]
        frames = [fetch(["linkedin"], li_hours)] + ([fetch(others, cfg["hours_old"])] if others else [])
        frames = [f for f in frames if not f.empty]
        df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    else:
        df = fetch(sites, cfg["hours_old"])
    # jobs whose page was blocked have no description to classify: leave them for the retry
    if "linkedin" in sites and guard.failed and not df.empty:
        df = df[~df["job_url"].isin(guard.failed)].reset_index(drop=True)
    return df


def _arbeitsagentur(cfg: dict, term: str, skip_urls: set = frozenset()) -> pd.DataFrame:
    ba = cfg.get("arbeitsagentur", {})
    # its own window: daily postings per search term are few, so look back further (default 7 days);
    # jobs already on the board are skipped before the extra details request
    days = ba.get("days") or max(1, round(cfg["hours_old"] / 24))
    r = requests.get(
        f"{BA_BASE}/pc/v6/jobs",
        params={"was": term, "wo": ba.get("location", "Deutschland"), "veroeffentlichtseit": days,
                "size": min(ba.get("size", cfg["results_per_search"]), 100), "page": 1},
        headers=BA_HEADERS, timeout=30,
    )
    r.raise_for_status()
    rows = []
    for j in r.json().get("ergebnisliste", []):
        ref = j.get("referenznummer")
        if not ref or f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{ref}" in skip_urls:
            continue
        desc, external = ", ".join(j.get("alleBerufe") or []), None
        if ba.get("fetch_details", True):
            try:
                enc = base64.b64encode(ref.encode()).decode()
                d = requests.get(f"{BA_BASE}/pc/v4/jobdetails/{enc}", headers=BA_HEADERS, timeout=30)
                d.raise_for_status()
                detail = d.json()
                desc = _text(detail.get("stellenangebotsBeschreibung")) or desc
                external = detail.get("externeURL")
            except Exception as e:
                logger.debug(f"BA details failed for {ref}: {e}")
        place = (j.get("stellenlokationen") or [{}])[0].get("adresse", {})
        rows.append({
            "title": j.get("stellenangebotsTitel"),
            "company": j.get("firma"),
            "location": place.get("ort"),  # e.g. "Augsburg, Bayern"
            "site": "arbeitsagentur",
            "date_posted": (j.get("veroeffentlichungszeitraum") or {}).get("von") or j.get("datumErsteVeroeffentlichung"),
            "job_url": f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{ref}",
            "job_url_direct": external,
            "description": desc,
        })
    return pd.DataFrame(rows)


# ---------- extra German job boards ----------
WEB_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}


def _text(s: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _arbeitnow(cfg: dict, skip_urls: set = frozenset()) -> pd.DataFrame:
    """Free public JSON API (https://www.arbeitnow.com/api/job-board-api). It ignores the search
    term and returns the newest jobs, so it's read once per run and filtered to student titles."""
    r = requests.get("https://www.arbeitnow.com/api/job-board-api", headers=WEB_HEADERS, timeout=30)
    r.raise_for_status()
    rows = []
    for j in r.json().get("data", []):
        if j.get("url") in skip_urls or not STUDENT_TITLE.search(j.get("title") or ""):
            continue
        rows.append({
            "title": j.get("title"), "company": j.get("company_name"),
            "location": j.get("location"), "site": "arbeitnow",
            "date_posted": datetime.fromtimestamp(j["created_at"], timezone.utc).date().isoformat()
            if j.get("created_at") else None,
            "job_url": j.get("url"), "job_url_direct": None, "description": _text(j.get("description")),
        })
    return pd.DataFrame(rows)


_jooble_calls = 0


def _adzuna(cfg: dict, skip_urls: set = frozenset()) -> pd.DataFrame:
    """Official Adzuna API (free key: https://developer.adzuna.com), ADZUNA_APP_ID and ADZUNA_APP_KEY
    in .env. Descriptions are short snippets. Read once per run for `adzuna_searches`."""
    app_id, key = os.environ.get("ADZUNA_APP_ID"), os.environ.get("ADZUNA_APP_KEY")
    if not (app_id and key):
        logger.warning("adzuna: ADZUNA_APP_ID / ADZUNA_APP_KEY not set, skipping")
        return pd.DataFrame()
    rows = []
    for term in cfg.get("adzuna_searches", []):
        r = requests.get("https://api.adzuna.com/v1/api/jobs/de/search/1", timeout=30, params={
            "app_id": app_id, "app_key": key, "what": term, "results_per_page": 50,
            "max_days_old": max(1, round(cfg["hours_old"] / 24)), "content-type": "application/json"})
        r.raise_for_status()
        for j in r.json().get("results", []):
            url = (j.get("redirect_url") or "").split("?")[0]
            if url in skip_urls or not STUDENT_TITLE.search(j.get("title") or ""):
                continue
            rows.append({
                "title": _text(j.get("title")), "company": (j.get("company") or {}).get("display_name"),
                "location": (j.get("location") or {}).get("display_name"), "site": "adzuna",
                "date_posted": (j.get("created") or "")[:10] or None,
                "job_url": url, "job_url_direct": None, "description": _text(j.get("description")),
            })
        time.sleep(1)
    return pd.DataFrame(rows)


def _germantechjobs(cfg: dict, skip_urls: set = frozenset()) -> pd.DataFrame:
    """The board's public XML job feed, filtered to student titles. Its dates are unreliable (years
    old on live jobs and would expire them at once), so the date found is used."""
    r = _utf8(requests.get("https://germantechjobs.de/job_feed.xml", headers=WEB_HEADERS, timeout=60))
    r.raise_for_status()
    rows = []
    for job in re.findall(r"<job .*?</job>", r.text, re.S):
        tag = lambda t: (re.search(rf"<{t}><!\[CDATA\[(.*?)\]\]></{t}>", job, re.S) or [None, ""])[1].strip()
        title, url = tag("title"), tag("url")
        if url in skip_urls or not STUDENT_TITLE.search(title):
            continue
        rows.append({
            "title": html.unescape(title), "company": tag("company"), "location": tag("city"),
            "site": "germantechjobs", "date_posted": None, "job_url": url, "job_url_direct": None,
            "description": _text(tag("description")),
        })
    return pd.DataFrame(rows)


def _maxplanck(cfg: dict, skip_urls: set = frozenset()) -> pd.DataFrame:
    """The Max Planck Society's official RSS feed of its newest positions, filtered to student titles."""
    r = requests.get("https://www.mpg.de/feeds/stellenangebote.rss", headers=WEB_HEADERS, timeout=30)
    r.raise_for_status()
    rows = []
    for item in re.findall(r"<item>(.*?)</item>", r.text, re.S):
        tag = lambda t: html.unescape((re.search(rf"<{t}>(.*?)</{t}>", item, re.S) or [None, ""])[1]).strip()
        title, url = tag("title"), tag("link")
        if url in skip_urls or not STUDENT_TITLE.search(title):
            continue
        rows.append({
            "title": title, "company": "Max-Planck-Gesellschaft", "location": None, "site": "maxplanck",
            "date_posted": pd.to_datetime(tag("pubDate"), errors="coerce", utc=True).date().isoformat()
            if tag("pubDate") else None,
            "job_url": url, "job_url_direct": None, "description": _text(tag("description")),
        })
    return pd.DataFrame(rows)


def _wearedevelopers(cfg: dict, skip_urls: set = frozenset()) -> pd.DataFrame:
    """The site's documented Markdown job search (wearedevelopers.com/agents.md). Job pages answered
    with a Cloudflare block in testing, so only the listing's fields are used."""
    cutoff = pd.Timestamp.now() - pd.Timedelta(days=cfg.get("expire_days", 7))
    rows = {}
    for term in cfg.get("wearedevelopers_searches", []):
        for page in range(1, cfg.get("wearedevelopers_max_pages", 2) + 1):
            time.sleep(1)
            r = requests.get("https://www.wearedevelopers.com/jobs.md", headers=WEB_HEADERS, timeout=30,
                             params={"country": "DE", "q": term, "page": page})
            r.raise_for_status()
            jobs = re.findall(r"^## (.+?)\n(.*?)(?=^## |\Z)", r.text, re.S | re.M)
            for title, body in jobs:
                field = lambda f: (re.search(rf"\*\*{f}:\*\* (.+)", body) or [None, None])[1]
                link = re.search(r"\[View job\]\((\S+?)\)", body)
                posted = pd.to_datetime(field("Published"), errors="coerce")
                if (not link or link[1] in skip_urls or not STUDENT_TITLE.search(title)
                        or pd.isna(posted) or posted < cutoff):
                    continue
                rows[link[1]] = {
                    "title": title.strip(), "company": field("Company"), "location": field("Location"),
                    "site": "wearedevelopers", "date_posted": posted.date().isoformat(), "job_url": link[1],
                    "job_url_direct": None,
                    "description": f"{field('Experience') or ''} {field('Contract') or ''}".strip(),
                }
            if not jobs:
                break
    return pd.DataFrame(list(rows.values()))


def _efinancialcareers(cfg: dict, skip_urls: set = frozenset()) -> pd.DataFrame:
    """eFinancialCareers search pages (/jobs/<term>/in-germany, allowed by its robots.txt; its /search
    and /v1 API are not). The listings are in the page's Angular state, 15 per page. Banks, insurers
    and fintechs: many roles are non-technical and are dropped by the classifier. robots.txt asks
    for 10 s between requests."""
    base = "https://www.efinancialcareers.de"
    cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=cfg.get("expire_days", 7))
    rows = {}

    def listings(node):
        if isinstance(node, dict):
            if "title" in node and "detailsPageUrl" in node:
                yield node
            for v in node.values():
                yield from listings(v)
        elif isinstance(node, list):
            for v in node:
                yield from listings(v)

    for slug in cfg.get("efinancialcareers_searches", []):
        for page in range(1, cfg.get("efinancialcareers_max_pages", 2) + 1):
            time.sleep(10)
            r = requests.get(f"{base}/jobs/{slug}/in-germany", headers=WEB_HEADERS, timeout=30,
                             params={"page": page} if page > 1 else None)
            r.raise_for_status()
            state = re.search(r'<script id="ng-state" type="application/json">(.*?)</script>', r.text, re.S)
            jobs = list(listings(json.loads(state[1]))) if state else []
            fresh = 0
            for j in jobs:
                url = base + j["detailsPageUrl"]
                posted = pd.to_datetime(j.get("postedDate"), errors="coerce", utc=True)
                if url in skip_urls or not STUDENT_TITLE.search(j["title"]) or pd.isna(posted) or posted < cutoff:
                    continue
                fresh += 1
                rows[url] = {
                    "title": j["title"].strip(), "company": j.get("companyName"), "location": j.get("jobLocation", {}).get("city")
                    if isinstance(j.get("jobLocation"), dict) else j.get("jobLocation"),
                    "site": "efinancialcareers", "date_posted": posted.date().isoformat(), "job_url": url,
                    "job_url_direct": None, "description": j.get("summary") or "",
                }
            if len(jobs) < 15 or not fresh:  # last page, or nothing new on this one
                break
    return pd.DataFrame(list(rows.values()))


def _workingstudentjobs(cfg: dict, skip_urls: set = frozenset()) -> pd.DataFrame:
    """Free, keyless Werkstudent/internship API for Germany (https://www.workingstudentjobs.de/developers).
    Terms: link each job, don't re-host the listings as a competing board, under 60 requests a minute.
    Read once per run for the configured fields, jobs first seen in the last `hours_old` hours. The
    feed has no ad text, so the description is built from its skills, languages and study details."""
    base = "https://www.workingstudentjobs.de/api/v1/jobs"
    since = (datetime.now(timezone.utc) - timedelta(hours=cfg["hours_old"])).date().isoformat()
    rows = []
    for field in cfg.get("workingstudentjobs_fields", ["tech", "engineering"]):
        url, params = base, {"since": since, "limit": 300, "field": field}
        for _ in range(cfg.get("workingstudentjobs_max_pages", 3)):
            r = requests.get(url, params=params, headers=WEB_HEADERS, timeout=30)
            r.raise_for_status()
            data = r.json()
            for j in data.get("data", []):
                if j.get("url") in skip_urls:
                    continue
                d, loc = j.get("details") or {}, j.get("location") or {}
                desc = "\n".join(x for x in (
                    f"Type: {', '.join(j.get('types') or [])}; field: {j.get('field')} / {j.get('sub_field')}",
                    f"Working mode: {j.get('working_mode')}",
                    f"Skills: {', '.join(j.get('skills') or [])}" if j.get("skills") else "",
                    f"Languages: {', '.join(f'{k} {v}' for k, v in (j.get('languages') or {}).items())}",
                    f"German level: {d['german_level'].get('cefr', '') if isinstance(d['german_level'], dict) else d['german_level']}" if d.get("german_level") else "",
                    f"Study fields: {', '.join(d.get('study_fields') or [])}" if d.get("study_fields") else "",
                    f"Hours per week: {'-'.join(str(v) for v in d['hours_per_week'].values() if v)}"
                    if isinstance(d.get("hours_per_week"), dict) and any(d["hours_per_week"].values()) else "",
                ) if x)
                rows.append({
                    "title": j.get("title"), "company": (j.get("company") or {}).get("name"),
                    "location": ("Remote, " if j.get("working_mode") == "remote" else "") + (loc.get("city") or "Germany"),
                    "site": "workingstudentjobs",
                    "date_posted": (j.get("posted_at") or j.get("first_seen_at") or "")[:10] or None,
                    "job_url": j.get("url"), "job_url_direct": j.get("apply_url"), "description": desc,
                })
            url, params = (data.get("links") or {}).get("next"), None
            if not url:
                break
            time.sleep(2)
    return pd.DataFrame(rows)


def _jooble(cfg: dict, term: str) -> pd.DataFrame:
    """Official Jooble REST API (free key: https://jooble.org/api/about), JOOBLE_API_KEY in .env.
    The website itself blocks scripts, so the API is the only route. The free key has 500
    requests in total, so each run uses at most `jooble_max_requests` of them."""
    global _jooble_calls
    key = os.environ.get("JOOBLE_API_KEY")
    if not key:
        logger.warning("jooble: JOOBLE_API_KEY not set, skipping")
        return pd.DataFrame()
    if _jooble_calls >= cfg.get("jooble_max_requests", 20):
        return pd.DataFrame()
    _jooble_calls += 1
    r = requests.post(f"https://jooble.org/api/{key}", timeout=30,
                      json={"keywords": term, "location": cfg["location"], "page": "1"})
    r.raise_for_status()
    rows = []
    for j in r.json().get("jobs", [])[: cfg["results_per_search"]]:
        rows.append({
            "title": _text(j.get("title")), "company": j.get("company") or None,
            "location": j.get("location"), "site": "jooble",
            "date_posted": (j.get("updated") or "")[:10] or None,
            "job_url": j.get("link"), "job_url_direct": None, "description": _text(j.get("snippet")),
        })
    return pd.DataFrame(rows)


def _stepstone(cfg: dict, term: str, skip_urls: set = frozenset()) -> pd.DataFrame:
    """StepStone's search page carries its results as JSON (title, company, location, date,
    snippet). Posting pages time out for scripts, so only search pages are read. The next page
    is read only while a page is full and mostly new (results are newest first)."""
    slug = re.sub(r"[^a-z0-9]+", "-", term.lower()).strip("-")
    marker = 'window.__PRELOADED_STATE__["app-unifiedResultlist"] ='
    items = []
    for page in range(1, cfg.get("stepstone_max_pages", 3) + 1):
        if page > 1:
            time.sleep(2)
        r = _utf8(requests.get(f"https://www.stepstone.de/jobs/{slug}", params={"page": page} if page > 1 else None,
                               headers=WEB_HEADERS, timeout=30))
        r.raise_for_status()
        if marker not in r.text:
            logger.warning("[stepstone] result JSON not found; the page layout changed")
            break
        state, _ = json.JSONDecoder().raw_decode(r.text.split(marker, 1)[1].lstrip())
        found = state.get("searchResults", {}).get("items", [])
        items += found
        new = sum((j.get("url") or "").split("?")[0] not in skip_urls for j in found)
        if len(found) < 25 or new < len(found) / 2:
            break
    rows = []
    for j in items:
        rows.append({
            "title": _text(j.get("title")), "company": j.get("companyName"),
            "location": j.get("location"), "site": "stepstone",
            "date_posted": (j.get("datePosted") or "")[:10] or None,
            "job_url": (j.get("url") or "").split("?")[0], "job_url_direct": None,
            "description": _text(j.get("textSnippet")),
        })
    return pd.DataFrame(rows)


def _iso_date(value) -> str | None:
    """datePosted as YYYY-MM-DD. Jobware sends 'Thu Oct 22 04:50:23 CEST 2026', which needs its zone name removed."""
    value = re.sub(r"\b[A-Z]{3,4}\b(?= \d{4}$)", "", str(value or "")).strip()
    parsed = pd.to_datetime(value, errors="coerce", utc=True, format="mixed") if value else pd.NaT
    return None if pd.isna(parsed) else parsed.date().isoformat()


def _jobposting(page: str) -> dict | None:
    for m in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(m)
        except ValueError:
            continue
        for item in (data if isinstance(data, list) else [data]):
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return None


def _microdata(page: str) -> dict | None:
    """SAP SuccessFactors career sites (e.g. Fraunhofer) use schema.org microdata, not JSON-LD."""
    def grab(prop: str, attr: bool = False) -> str | None:
        pat = rf'itemprop="{prop}"[^>]*?content="([^"]*)"' if attr else rf'itemprop="{prop}"[^>]*>(.*?)</(?:span|div)>'
        m = re.search(pat, page, re.S)
        return m.group(1) if m else None
    title = grab("title")
    if not title:
        return None
    desc = re.search(r'itemprop="description".*?<span class="jobdescription">(.*?)</span>\s*</span>', page, re.S)
    posted = grab("datePosted", attr=True) or ""
    return {
        "title": title,
        "description": desc.group(1) if desc else (grab("description") or ""),
        "hiringOrganization": {"name": grab("hiringOrganization", attr=True)},
        "jobLocation": {"address": {"addressLocality": grab("addressLocality", attr=True) or grab("addressLocality")}},
        "datePosted": "",
    }


# name -> (listing URL template, regex for posting links, URL prefix for relative links)
HTML_BOARDS = {
    "xing": ("https://www.xing.com/jobs/search?keywords={q}", r'href="(/jobs/[a-z0-9-]+-\d{6,}[^"#]*)"', "https://www.xing.com"),
    "fraunhofer": ("https://jobs.fraunhofer.de/search/?q={q}", r'href="(/job/[^"#]+)"', "https://jobs.fraunhofer.de"),
    "jobware": ("https://www.jobware.de/jobsuche?jw_jobname={q}", r'href="(/job/[^"#]+)"', "https://www.jobware.de"),
}


def _utf8(resp: requests.Response) -> requests.Response:
    # requests assumes ISO-8859-1 for text/html without a charset header; these sites send UTF-8,
    # so "Köster" would become "KÃ¶ster"
    if (resp.encoding or "").lower() in ("iso-8859-1", "latin-1"):
        resp.encoding = "utf-8"
    return resp


def _html_board(cfg: dict, name: str, term: str, skip_urls: set = frozenset()) -> pd.DataFrame:
    """Best-effort: read the search page, then each new posting's schema.org JobPosting JSON-LD.
    Known postings are skipped before their page is fetched."""
    tmpl, pattern, prefix = HTML_BOARDS[name]
    slug = re.sub(r"[^a-z0-9]+", "-", term.lower()).strip("-")
    r = _utf8(requests.get(tmpl.format(slug=slug, q=quote_plus(term)), headers=WEB_HEADERS, timeout=30))
    r.raise_for_status()
    links = list(dict.fromkeys(html.unescape(l) for l in re.findall(pattern, r.text)))
    new = [prefix + l for l in links if prefix + l not in skip_urls]
    rows = []
    for url in new[: cfg.get("html_board_max_jobs", 15)]:
        link = url[len(prefix):]
        time.sleep(1)
        try:
            p = _utf8(requests.get(url, headers=WEB_HEADERS, timeout=30))
            p.raise_for_status()
        except Exception as e:
            logger.debug(f"[{name}] detail failed {url}: {e}")
            continue
        jp = _jobposting(p.text) or _microdata(p.text)
        if not jp:
            continue
        org = jp.get("hiringOrganization") or {}
        loc = jp.get("jobLocation") or {}
        loc = loc[0] if isinstance(loc, list) and loc else loc
        addr = (loc or {}).get("address", {}) if isinstance(loc, dict) else {}
        rows.append({
            "title": _text(jp.get("title")), "company": org.get("name") if isinstance(org, dict) else None,
            "location": (addr.get("addressLocality") if isinstance(addr, dict) else None)
            or (link.split("/job/")[1].split("-")[0] if name == "fraunhofer" and "/job/" in link else None),
            "site": name, "date_posted": _iso_date(jp.get("datePosted")),
            "job_url": url, "job_url_direct": None, "description": _text(jp.get("description")),
        })
    return pd.DataFrame(rows)


# ---------- startup career pages (public applicant-tracking-system feeds) ----------
# Many startups post Werkstudent/intern roles only on their own career page, which is usually served
# by an ATS with an official public JSON/XML feed. Each feed lists ALL of a company's jobs, so only
# student-looking titles in Germany (or remote) are kept before the LLM sees them.
STUDENT_TITLE = re.compile(
    r"werkstudent|working student|studentische|hiwi|intern\b|internship|praktik|pflichtpraktikum|"
    r"praxissemester|thesis|abschlussarbeit|masterarbeit|bachelorarbeit|\bstudent\b", re.I)
GERMANY = re.compile(
    r"german|deutschland|\bde\b|berlin|m[uü]nchen|munich|hamburg|k[oö]ln|cologne|frankfurt|stuttgart|"
    r"d[uü]sseldorf|leipzig|dresden|hannover|n[uü]rnberg|nuremberg|karlsruhe|bremen|essen|dortmund|"
    r"bonn|mannheim|heidelberg|aachen|potsdam|ottobrunn|walldorf|remote", re.I)
ATS_TIMEOUT = 30


def _ats_greenhouse(slug):
    r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", timeout=ATS_TIMEOUT)
    r.raise_for_status()
    for j in r.json().get("jobs", []):
        yield j["title"], (j.get("location") or {}).get("name", ""), j["absolute_url"], html.unescape(j.get("content", ""))


def _ats_ashby(slug):
    r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=ATS_TIMEOUT)
    r.raise_for_status()
    for j in r.json().get("jobs", []):
        if j.get("isListed") is False:
            continue
        country = ((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry", "")
        where = " ".join(x for x in (j.get("location"), country, "remote" if j.get("isRemote") else "") if x)
        yield j["title"], where, j["jobUrl"], j.get("descriptionPlain") or ""


def _ats_lever(slug):
    r = requests.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout=ATS_TIMEOUT)
    r.raise_for_status()
    for j in r.json():
        where = f"{(j.get('categories') or {}).get('location', '')} {j.get('country', '')}"
        yield j["text"], where, j["hostedUrl"], j.get("descriptionPlain") or ""


def _ats_personio(slug):
    r = requests.get(f"https://{slug}.jobs.personio.de/xml", timeout=ATS_TIMEOUT)
    r.raise_for_status()
    for pos in re.findall(r"<position>(.*?)</position>", r.text, re.S):
        tag = lambda t: html.unescape((re.search(rf"<{t}>(.*?)</{t}>", pos, re.S) or [None, ""])[1]).strip()
        yield (tag("name"), tag("office"), f"https://{slug}.jobs.personio.de/job/{tag('id')}",
               _text(" ".join(re.findall(r"<value>(.*?)</value>", pos, re.S))))


def _ats_smartrecruiters(slug, skip_urls=frozenset()):
    """Companies here can list thousands of jobs, so ask for student roles in Germany only and fetch
    the description of new ones."""
    base = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    found = {}
    for q in ("werkstudent", "working student", "praktikum", "internship", "abschlussarbeit", "masterarbeit", "thesis"):
        r = requests.get(base, params={"country": "de", "q": q, "limit": 100}, timeout=ATS_TIMEOUT)
        r.raise_for_status()
        found.update((j["id"], j) for j in r.json().get("content", []))
    for job_id, j in found.items():
        url = f"https://jobs.smartrecruiters.com/{slug}/{job_id}"
        if url in skip_urls or not STUDENT_TITLE.search(j.get("name") or ""):
            continue
        time.sleep(0.5)
        d = requests.get(f"{base}/{job_id}", timeout=ATS_TIMEOUT)
        d.raise_for_status()
        sections = (d.json().get("jobAd") or {}).get("sections") or {}
        desc = " ".join((sections.get(k) or {}).get("text", "") for k in ("jobDescription", "qualifications"))
        yield j["name"], f"{(j.get('location') or {}).get('city', '')} Germany", url, desc


ATS = {"smartrecruiters": _ats_smartrecruiters, "greenhouse": _ats_greenhouse, "ashby": _ats_ashby, "lever": _ats_lever, "personio": _ats_personio}


def _company_boards(cfg: dict, skip_urls: set = frozenset()) -> pd.DataFrame:
    rows, failed = [], []
    for b in cfg.get("company_boards", []):
        try:
            feed = _ats_smartrecruiters(b["slug"], skip_urls) if b["ats"] == "smartrecruiters" else ATS[b["ats"]](b["slug"])
            for title, where, url, desc in feed:
                if url in skip_urls or not STUDENT_TITLE.search(title or ""):
                    continue
                if where and not GERMANY.search(where):
                    continue
                rows.append({
                    "title": html.unescape(title), "company": b["company"], "location": where,
                    "site": f"careers:{b['ats']}",
                    # career pages keep roles open for months and their publish dates would expire them
                    # at once; use the date found (an open role is simply found again after expiry)
                    "date_posted": None,
                    "job_url": url, "job_url_direct": url, "description": _text(desc),
                })
        except Exception as e:
            failed.append(f"{b['company']} ({e.__class__.__name__})")
        time.sleep(0.5)
    if failed:
        logger.warning(f"[company_boards] skipped: {', '.join(failed)}")
    return pd.DataFrame(rows)


def _berlinstartupjobs(cfg: dict) -> pd.DataFrame:
    """Official RSS feed of the engineering category. Mostly full-time roles; the LLM drops those."""
    r = requests.get("https://berlinstartupjobs.com/engineering/feed/", headers=WEB_HEADERS, timeout=30)
    r.raise_for_status()  # 403 = they refuse automated access right now: skipped, not worked around
    rows = []
    for item in re.findall(r"<item>(.*?)</item>", r.text, re.S):
        tag = lambda t: html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(rf"<{t}>(.*?)</{t}>", item, re.S) or [None, ""])[1])).strip()
        title = tag("title")  # "Role // Company"
        role, _, company = title.partition(" // ")
        rows.append({
            "title": role or title, "company": company or None, "location": "Berlin", "site": "berlinstartupjobs",
            "date_posted": pd.to_datetime(tag("pubDate"), errors="coerce").date().isoformat() if tag("pubDate") else None,
            "job_url": tag("link"), "job_url_direct": None, "description": _text(tag("description")),
        })
    return pd.DataFrame(rows)


def scrape_term(cfg: dict, bucket: str, term: str, only: list[str] | None = None,
                skip_urls: set = frozenset()) -> pd.DataFrame:
    """Run every configured source for one term (or just the sources in `only`).
    A failing source is logged and skipped. `skip_urls`: known jobs, so sources that need an
    extra request per job (Arbeitsagentur details) can skip them early."""
    frames = []
    sources = {}
    if cfg.get("sites"):
        sources["jobspy"] = lambda: _jobspy(cfg, term, cfg["sites"], skip_urls)
    if cfg.get("google", True):
        sources["google"] = lambda: _jobspy(
            cfg, term, ["google"], google_search_term=f"{term} jobs in {cfg['location']} since yesterday")
    if cfg.get("arbeitsagentur", {}).get("enabled", False):
        sources["arbeitsagentur"] = lambda: _arbeitsagentur(cfg, term, skip_urls)
    for board in cfg.get("extra_sites", []):
        if board in TERM_INDEPENDENT:
            continue
        elif board == "jooble":
            sources[board] = lambda: _jooble(cfg, term)
        elif board == "stepstone":
            sources[board] = lambda: _stepstone(cfg, term, skip_urls)
        elif board in HTML_BOARDS:
            sources[board] = lambda b=board: _html_board(cfg, b, term, skip_urls)
        else:
            logger.warning(f"unknown extra site '{board}'")
    if only:
        sources = {k: v for k, v in sources.items() if k in only}
        if "linkedin" in only:  # the end-of-run retry
            sources["linkedin"] = lambda: _jobspy(cfg, term, ["linkedin"], skip_urls)
        # term-independent sources: run once per scrape, only when asked for explicitly
        if "company_boards" in only and cfg.get("company_boards"):
            sources["company_boards"] = lambda: _company_boards(cfg, skip_urls)
        if "berlinstartupjobs" in only:
            sources["berlinstartupjobs"] = lambda: _berlinstartupjobs(cfg)
        if "arbeitnow" in only:
            sources["arbeitnow"] = lambda: _arbeitnow(cfg, skip_urls)
        for name, fn in (("adzuna", _adzuna), ("germantechjobs", _germantechjobs),
                         ("maxplanck", _maxplanck), ("wearedevelopers", _wearedevelopers),
                         ("efinancialcareers", _efinancialcareers),
                         ("workingstudentjobs", _workingstudentjobs)):
            if name in only:
                sources[name] = lambda fn=fn: fn(cfg, skip_urls)

    def run(name, fn):
        _pace(cfg, name)
        try:
            return fn()
        except Exception as e:
            logger.error(f"[{name}] failed for '{term}': {e}")
            return None

    # every source is a different site, so they can all run at once
    with ThreadPoolExecutor(max_workers=max(1, len(sources))) as pool:
        results = list(zip(sources, pool.map(lambda kv: run(*kv), sources.items())))

    for name, df in results:
        if df is not None and not df.empty:
            logger.info(f"[{name}] {len(df)} results for '{term}'")
            frames.append(df)
        else:
            logger.info(f"[{name}] no results for '{term}'")

    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df["search_bucket"] = bucket
    df["search_term"] = term
    return df


def dedupe(df: pd.DataFrame) -> pd.DataFrame:
    df = df.drop_duplicates(subset=["job_url"])
    # Same job often appears on several sites -> dedupe on title + company
    key = (
        df["title"].fillna("").str.lower().str.strip()
        + "|"
        + df["company"].fillna("").str.lower().str.strip()
    )
    return df.loc[~key.duplicated()].reset_index(drop=True)
