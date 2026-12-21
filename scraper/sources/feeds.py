"""Feeds and APIs whose results don't depend on the search term, so each is read once per run.
Each function takes (cfg, skip_urls) and returns a DataFrame of jobs (see common.job). Feeds that list
every kind of job are cut down to student titles here."""
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

from .common import STUDENT_TITLE, get, job, json_ld_job, text, xml_tag

logger = logging.getLogger("scrape")


def _wanted(title, url, skip_urls) -> bool:
    return url not in skip_urls and bool(STUDENT_TITLE.search(title or ""))


def _cutoff(cfg: dict, utc=False) -> pd.Timestamp:
    """Postings older than `expire_days` would be deleted on the next run, so they aren't added."""
    return pd.Timestamp.now(tz="UTC" if utc else None) - pd.Timedelta(days=cfg.get("expire_days", 7))


def arbeitnow(cfg: dict, skip_urls=frozenset()) -> pd.DataFrame:
    """Free public JSON API (https://www.arbeitnow.com/api/job-board-api). It ignores the search
    term and returns the newest jobs."""
    rows = []
    for j in get("https://www.arbeitnow.com/api/job-board-api").json().get("data", []):
        if not _wanted(j.get("title"), j.get("url"), skip_urls):
            continue
        posted = datetime.fromtimestamp(j["created_at"], timezone.utc).date().isoformat() if j.get("created_at") else None
        rows.append(job(j.get("title"), j.get("company_name"), j.get("location"), "arbeitnow", posted,
                        j.get("url"), text(j.get("description"))))
    return pd.DataFrame(rows)


def adzuna(cfg: dict, skip_urls=frozenset()) -> pd.DataFrame:
    """Official Adzuna API (free key: https://developer.adzuna.com), ADZUNA_APP_ID and ADZUNA_APP_KEY
    in .env. Descriptions are short snippets. Searched for each of `adzuna_searches`."""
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
            if _wanted(j.get("title"), url, skip_urls):
                rows.append(job(text(j.get("title")), (j.get("company") or {}).get("display_name"),
                                (j.get("location") or {}).get("display_name"), "adzuna",
                                (j.get("created") or "")[:10] or None, url, text(j.get("description"))))
        time.sleep(1)
    return pd.DataFrame(rows)


def germantechjobs(cfg: dict, skip_urls=frozenset()) -> pd.DataFrame:
    """The board's public XML job feed. Its dates are unreliable (years old on live jobs, which would
    expire them at once), so the date found is used."""
    r = get("https://germantechjobs.de/job_feed.xml", timeout=60)
    rows = []
    for item in re.findall(r"<job .*?</job>", r.text, re.S):
        title, url = xml_tag(item, "title"), xml_tag(item, "url")
        if _wanted(title, url, skip_urls) and _germantechjobs_live(url):
            rows.append(job(title, xml_tag(item, "company"), xml_tag(item, "city"), "germantechjobs", None,
                            url, text(xml_tag(item, "description"))))
    return pd.DataFrame(rows)


def _germantechjobs_live(url: str) -> bool:
    """The feed keeps jobs whose page was taken down; such a page redirects to a category list."""
    try:
        return get(url, timeout=20).url.rstrip("/") == url.rstrip("/")
    except requests.RequestException:
        return False


def praktikumsinfo(cfg: dict, skip_urls=frozenset()) -> pd.DataFrame:
    """praktikum.info: newest internships in the IT fields. The list has no details, so each new
    job's page is read for its JobPosting data."""
    fields = cfg.get("praktikumsinfo_fields", ["it", "softwareentwicklung", "datenbanken", "webentwicklung",
                                               "wirtschaftsinformatik", "systemadministration", "mobile-development"])
    cutoff = _cutoff(cfg).date().isoformat()
    rows = []
    for page in range(1, cfg.get("praktikumsinfo_max_pages", 3) + 1):
        r = get("https://www.praktikum.info/stellenangebote", params={"fields[]": fields, "page": page})
        paths = list(dict.fromkeys(re.findall(r'href="(/stellenangebote/\d+-[^"?#]+)"', r.text)))
        new = [f"https://www.praktikum.info{p}" for p in paths if f"https://www.praktikum.info{p}" not in skip_urls]
        for url in new:
            time.sleep(1)
            d = json_ld_job(get(url).text)
            if not d or (d.get("datePosted") or "9999") < cutoff:
                continue
            places = d.get("jobLocation") or []
            places = places if isinstance(places, list) else [places]
            where = ", ".join(((p.get("address") or {}).get("addressLocality") or "") for p in places)
            rows.append(job(text(d.get("title")), text((d.get("hiringOrganization") or {}).get("name")), where, "praktikumsinfo",
                            d.get("datePosted"), url, text(d.get("description"))))
        if len(paths) < 20 or len(new) < len(paths) / 2:
            break  # newest first: a page of mostly known jobs means the rest are known too
        time.sleep(1)
    return pd.DataFrame(rows)


def _devalue(nodes: list, i: int):
    """SvelteKit's __data.json packs values as indexes into one list; this unpacks one."""
    if i < 0:
        return None
    v = nodes[i]
    if isinstance(v, dict):
        return {k: _devalue(nodes, j) for k, j in v.items()}
    if isinstance(v, list):
        return v[1] if v and v[0] == "Date" else [_devalue(nodes, j) for j in v]
    return v


def stellenwerk(cfg: dict, skip_urls=frozenset()) -> pd.DataFrame:
    """stellenwerk.de: student jobs run with universities, one portal per city. Each portal's page
    data lists its 10 newest jobs, which is about a day's worth."""
    cutoff = _cutoff(cfg, utc=True)
    rows = []
    for city in cfg.get("stellenwerk_cities", []):
        try:
            data = get(f"https://www.stellenwerk.de/{city}/__data.json").json()
        except requests.RequestException as e:
            logger.warning(f"[stellenwerk] {city}: {e.__class__.__name__}")
            continue
        for node in data.get("nodes") or []:
            nodes = (node or {}).get("data")
            if not nodes or not isinstance(nodes[0], dict) or "jobs" not in nodes[0]:
                continue
            for j in _devalue(nodes, 0)["jobs"] or []:
                url = f"https://www.stellenwerk.de/{city}/{j.get('slug')}"
                released = pd.to_datetime(j.get("releasedAt"), utc=True, errors="coerce")
                if not _wanted(j.get("title"), url, skip_urls) or pd.isna(released) or released < cutoff:
                    continue
                places = j.get("placeOfEmployment") or {}
                where = ", ".join(p.get("city") or "" for p in places.values()) if isinstance(places, dict) else city
                rows.append(job(j.get("title"), (j.get("companyProfile") or {}).get("name") or j.get("companyName"),
                                where or city, "stellenwerk", released.date().isoformat(), url, text(j.get("description"))))
        time.sleep(1)
    return pd.DataFrame(rows)


def _rss(url: str):
    """(item xml, title, link, pubDate as YYYY-MM-DD or None) for each item of an RSS feed."""
    for item in re.findall(r"<item>(.*?)</item>", get(url).text, re.S):
        posted = pd.to_datetime(xml_tag(item, "pubDate"), errors="coerce", utc=True)
        yield item, xml_tag(item, "title"), xml_tag(item, "link"), None if pd.isna(posted) else posted.date().isoformat()


def maxplanck(cfg: dict, skip_urls=frozenset()) -> pd.DataFrame:
    """The Max Planck Society's official RSS feed of its newest positions."""
    return pd.DataFrame([
        job(title, "Max-Planck-Gesellschaft", None, "maxplanck", posted, url, text(xml_tag(item, "description")))
        for item, title, url, posted in _rss("https://www.mpg.de/feeds/stellenangebote.rss")
        if _wanted(title, url, skip_urls)])


def berlinstartupjobs(cfg: dict, skip_urls=frozenset()) -> pd.DataFrame:
    """Official RSS feed of the engineering category. Mostly full-time roles; the classifier drops those.
    A 403 means they refuse automated access right now: the source is skipped, not worked around."""
    rows = []
    for item, title, url, posted in _rss("https://berlinstartupjobs.com/engineering/feed/"):
        role, _, company = title.partition(" // ")  # "Role // Company"
        if url not in skip_urls:
            rows.append(job(role or title, company or None, "Berlin", "berlinstartupjobs", posted, url,
                            text(xml_tag(item, "description"))))
    return pd.DataFrame(rows)


def wearedevelopers(cfg: dict, skip_urls=frozenset()) -> pd.DataFrame:
    """The site's documented Markdown job search (wearedevelopers.com/agents.md). Job pages answered
    with a Cloudflare block in testing, so only the listing's fields are used."""
    cutoff, rows = _cutoff(cfg), {}
    for term in cfg.get("wearedevelopers_searches", []):
        for page in range(1, cfg.get("wearedevelopers_max_pages", 2) + 1):
            time.sleep(1)
            r = get("https://www.wearedevelopers.com/jobs.md", params={"country": "DE", "q": term, "page": page})
            jobs = re.findall(r"^## (.+?)\n(.*?)(?=^## |\Z)", r.text, re.S | re.M)
            for title, body in jobs:
                def field(name, body=body):
                    m = re.search(rf"\*\*{name}:\*\* (.+)", body)
                    return m[1] if m else None
                link = re.search(r"\[View job\]\((\S+?)\)", body)
                posted = pd.to_datetime(field("Published"), errors="coerce")
                if not link or not _wanted(title, link[1], skip_urls) or pd.isna(posted) or posted < cutoff:
                    continue
                rows[link[1]] = job(title.strip(), field("Company"), field("Location"), "wearedevelopers",
                                    posted.date().isoformat(), link[1],
                                    f"{field('Experience') or ''} {field('Contract') or ''}".strip())
            if not jobs:
                break
    return pd.DataFrame(list(rows.values()))


def efinancialcareers(cfg: dict, skip_urls=frozenset()) -> pd.DataFrame:
    """eFinancialCareers search pages (/jobs/<term>/in-germany, allowed by its robots.txt; its /search
    and /v1 API are not). The listings are in the page's Angular state, 15 per page. Banks, insurers
    and fintechs: many roles are non-technical and are dropped by the classifier. robots.txt asks
    for 10 s between requests."""
    base = "https://www.efinancialcareers.de"
    cutoff, rows = _cutoff(cfg, utc=True), {}

    def listings(node):
        if isinstance(node, dict):
            if "title" in node and "detailsPageUrl" in node:
                yield node
            for v in node.values():
                yield from listings(v)
        elif isinstance(node, list):
            for v in node:
                yield from listings(v)

    for term_slug in cfg.get("efinancialcareers_searches", []):
        for page in range(1, cfg.get("efinancialcareers_max_pages", 2) + 1):
            time.sleep(10)
            r = get(f"{base}/jobs/{term_slug}/in-germany", params={"page": page} if page > 1 else None)
            state = re.search(r'<script id="ng-state" type="application/json">(.*?)</script>', r.text, re.S)
            jobs = list(listings(json.loads(state[1]))) if state else []
            fresh = 0
            for j in jobs:
                url = base + j["detailsPageUrl"]
                posted = pd.to_datetime(j.get("postedDate"), errors="coerce", utc=True)
                if not _wanted(j["title"], url, skip_urls) or pd.isna(posted) or posted < cutoff:
                    continue
                fresh += 1
                place = j.get("jobLocation")
                rows[url] = job(j["title"].strip(), j.get("companyName"),
                                place.get("city") if isinstance(place, dict) else place, "efinancialcareers",
                                posted.date().isoformat(), url, j.get("summary") or "")
            if len(jobs) < 15 or not fresh:  # last page, or nothing new on this one
                break
    return pd.DataFrame(list(rows.values()))


def _workingstudentjobs_description(j: dict) -> str:
    """The feed has no ad text, so the description is built from its skills, languages and study details."""
    d = j.get("details") or {}
    german = d.get("german_level")
    hours = d.get("hours_per_week")
    lines = [
        f"Type: {', '.join(j.get('types') or [])}; field: {j.get('field')} / {j.get('sub_field')}",
        f"Working mode: {j.get('working_mode')}",
        f"Skills: {', '.join(j['skills'])}" if j.get("skills") else "",
        f"Languages: {', '.join(f'{k} {v}' for k, v in (j.get('languages') or {}).items())}",
        f"German level: {german.get('cefr', '') if isinstance(german, dict) else german}" if german else "",
        f"Study fields: {', '.join(d['study_fields'])}" if d.get("study_fields") else "",
        f"Hours per week: {'-'.join(str(v) for v in hours.values() if v)}"
        if isinstance(hours, dict) and any(hours.values()) else "",
    ]
    return "\n".join(line for line in lines if line)


def workingstudentjobs(cfg: dict, skip_urls=frozenset()) -> pd.DataFrame:
    """Free, keyless Werkstudent/internship API for Germany (https://www.workingstudentjobs.de/developers).
    Terms: link each job, don't re-host the listings as a competing board, under 60 requests a minute.
    Read for the configured fields, jobs first seen in the last `hours_old` hours."""
    since = (datetime.now(timezone.utc) - timedelta(hours=cfg["hours_old"])).date().isoformat()
    rows = []
    for field in cfg.get("workingstudentjobs_fields", ["tech", "engineering"]):
        url, params = "https://www.workingstudentjobs.de/api/v1/jobs", {"since": since, "limit": 300, "field": field}
        for _ in range(cfg.get("workingstudentjobs_max_pages", 3)):
            data = get(url, params=params).json()
            for j in data.get("data", []):
                if j.get("url") in skip_urls:
                    continue
                city = (j.get("location") or {}).get("city") or "Germany"
                rows.append(job(j.get("title"), (j.get("company") or {}).get("name"),
                                ("Remote, " if j.get("working_mode") == "remote" else "") + city, "workingstudentjobs",
                                (j.get("posted_at") or j.get("first_seen_at") or "")[:10] or None, j.get("url"),
                                _workingstudentjobs_description(j), job_url_direct=j.get("apply_url")))
            url, params = (data.get("links") or {}).get("next"), None
            if not url:
                break
            time.sleep(2)
    return pd.DataFrame(rows)
