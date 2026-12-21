"""Job boards searched once per search term: Arbeitsagentur, StepStone, Jooble, XING, Fraunhofer, Jobware.
Each function takes (cfg, term, skip_urls) and returns a DataFrame of jobs (see common.job)."""
import base64
import html
import json
import logging
import os
import re
import time
from urllib.parse import quote_plus

import pandas as pd
import requests

from .common import WEB_HEADERS, get, iso_date, job, json_ld_job, microdata_job, slug, text

logger = logging.getLogger("scrape")

# Documented community API (https://github.com/bundesAPI/jobsuche-api) with its public client key.
# Search moved to /pc/v6 in 2026 (the old /pc/v4/jobs route now answers 403 "No match found")
# and renamed its fields; job details are still served by /pc/v4.
BA_BASE = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service"
BA_HEADERS = {"X-API-Key": "jobboerse-jobsuche"}


def arbeitsagentur(cfg: dict, term: str, skip_urls=frozenset()) -> pd.DataFrame:
    ba = cfg.get("arbeitsagentur", {})
    # its own window: daily postings per search term are few, so look back further (default 7 days);
    # jobs already on the board are skipped before the extra details request
    days = ba.get("days") or max(1, round(cfg["hours_old"] / 24))
    r = get(f"{BA_BASE}/pc/v6/jobs", headers=BA_HEADERS, params={
        "was": term, "wo": ba.get("location", "Deutschland"), "veroeffentlichtseit": days,
        "size": min(ba.get("size", cfg["results_per_search"]), 100), "page": 1})
    rows = []
    for j in r.json().get("ergebnisliste", []):
        ref = j.get("referenznummer")
        url = f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{ref}"
        if not ref or url in skip_urls:
            continue
        desc, external = ", ".join(j.get("alleBerufe") or []), None
        if ba.get("fetch_details", True):
            try:
                enc = base64.b64encode(ref.encode()).decode()
                detail = get(f"{BA_BASE}/pc/v4/jobdetails/{enc}", headers=BA_HEADERS).json()
                desc = text(detail.get("stellenangebotsBeschreibung")) or desc
                external = detail.get("externeURL")
            except Exception as e:
                logger.debug(f"BA details failed for {ref}: {e}")
        place = (j.get("stellenlokationen") or [{}])[0].get("adresse", {})
        posted = (j.get("veroeffentlichungszeitraum") or {}).get("von") or j.get("datumErsteVeroeffentlichung")
        rows.append(job(j.get("stellenangebotsTitel"), j.get("firma"), place.get("ort"),  # ort: "Augsburg, Bayern"
                        "arbeitsagentur", posted, url, desc, job_url_direct=external))
    return pd.DataFrame(rows)


_stepstone_paused_until = 0.0  # StepStone showed its bot check: wait until then
_stepstone_checks = 0          # bot checks this run


def stepstone(cfg: dict, term: str, skip_urls=frozenset()) -> pd.DataFrame:
    """StepStone's search page carries its results as JSON (title, company, location, date,
    snippet). Posting pages time out for scripts, so only search pages are read. The next page
    is read only while a page is full and mostly new (results are newest first)."""
    global _stepstone_paused_until, _stepstone_checks
    if time.monotonic() < _stepstone_paused_until or _stepstone_checks >= cfg.get("stepstone_max_checks", 3):
        return pd.DataFrame()
    marker = 'window.__PRELOADED_STATE__["app-unifiedResultlist"] ='
    items = []
    for page in range(1, cfg.get("stepstone_max_pages", 3) + 1):
        if page > 1:
            time.sleep(2)
        r = get(f"https://www.stepstone.de/jobs/{slug(term)}", params={"page": page} if page > 1 else None)
        if "<title>Challenge Validation" in r.text:
            # its bot check: not something to get around. StepStone is left alone for a while and asked
            # again later in the run; after `stepstone_max_checks` checks it is left alone for the whole run.
            _stepstone_checks += 1
            pause_min = cfg.get("stepstone_pause_min", 30)
            _stepstone_paused_until = time.monotonic() + pause_min * 60
            if _stepstone_checks >= cfg.get("stepstone_max_checks", 3):
                logger.warning("[stepstone] answered with its bot check again; skipping StepStone for the rest of this run")
            else:
                logger.warning(f"[stepstone] answered with its bot check; asking again in {pause_min} min")
            break
        if marker not in r.text:
            logger.warning("[stepstone] result JSON not found; the page layout changed")
            break
        state, _ = json.JSONDecoder().raw_decode(r.text.split(marker, 1)[1].lstrip())
        found = state.get("searchResults", {}).get("items", [])
        items += found
        new = sum((j.get("url") or "").split("?")[0] not in skip_urls for j in found)
        if len(found) < 25 or new < len(found) / 2:
            break
    return pd.DataFrame([
        job(text(j.get("title")), j.get("companyName"), j.get("location"), "stepstone",
            (j.get("datePosted") or "")[:10] or None, (j.get("url") or "").split("?")[0], text(j.get("textSnippet")))
        for j in items])


_jooble_calls = 0


def jooble(cfg: dict, term: str, skip_urls=frozenset()) -> pd.DataFrame:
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
    return pd.DataFrame([
        job(text(j.get("title")), j.get("company") or None, j.get("location"), "jooble",
            (j.get("updated") or "")[:10] or None, j.get("link"), text(j.get("snippet")))
        for j in r.json().get("jobs", [])[: cfg["results_per_search"]]])


# Boards without an API: read the search page for posting links, then each new posting's
# schema.org JobPosting. name -> (search URL template, regex for posting links, prefix for relative links)
HTML_BOARDS = {
    "xing": ("https://www.xing.com/jobs/search?keywords={q}", r'href="(/jobs/[a-z0-9-]+-\d{6,}[^"#]*)"', "https://www.xing.com"),
    "fraunhofer": ("https://jobs.fraunhofer.de/search/?q={q}", r'href="(/job/[^"#]+)"', "https://jobs.fraunhofer.de"),
    "jobware": ("https://www.jobware.de/jobsuche?jw_jobname={q}", r'href="(/job/[^"#]+)"', "https://www.jobware.de"),
}


def html_board(name: str, cfg: dict, term: str, skip_urls=frozenset()) -> pd.DataFrame:
    """Best-effort; known postings are skipped before their page is fetched."""
    template, pattern, prefix = HTML_BOARDS[name]
    r = get(template.format(q=quote_plus(term)))
    links = dict.fromkeys(prefix + html.unescape(link) for link in re.findall(pattern, r.text))
    new = [url for url in links if url not in skip_urls]
    rows = []
    for url in new[: cfg.get("html_board_max_jobs", 15)]:
        time.sleep(1)
        try:
            page = get(url).text
        except Exception as e:
            logger.debug(f"[{name}] detail failed {url}: {e}")
            continue
        jp = json_ld_job(page) or microdata_job(page)
        if not jp:
            continue
        org = jp.get("hiringOrganization") or {}
        loc = jp.get("jobLocation") or {}
        loc = loc[0] if isinstance(loc, list) and loc else loc
        addr = (loc or {}).get("address", {}) if isinstance(loc, dict) else {}
        city = addr.get("addressLocality") if isinstance(addr, dict) else None
        if not city and name == "fraunhofer" and "/job/" in url:  # Fraunhofer URLs start with the city
            city = url.split("/job/")[1].split("-")[0]
        rows.append(job(text(jp.get("title")), org.get("name") if isinstance(org, dict) else None, city,
                        name, iso_date(jp.get("datePosted")), url, text(jp.get("description"))))
    return pd.DataFrame(rows)


def meinpraktikum(cfg: dict, term: str, skip_urls=frozenset()) -> pd.DataFrame:
    """meinpraktikum.de: internships, working-student jobs and theses only. Its website searches
    through this public endpoint; results come by relevance, so only recent postings are kept."""
    cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=max(cfg["hours_old"], 24))
    rows = []
    for page in range(1, cfg.get("meinpraktikum_max_pages", 2) + 1):
        r = requests.post("https://rest.meinpraktikum.de/api/v1/search/read/jobposting/search", timeout=30,
                          json={"what": term, "page": page, "portal_type": "mp"},
                          headers={**WEB_HEADERS, "Origin": "https://www.meinpraktikum.de"})
        r.raise_for_status()
        hits = [h["_source"] for h in r.json()["body"]["hits"]["hits"]]
        for j in hits:
            created = pd.to_datetime(j.get("createdAt"), utc=True, errors="coerce")
            vacancy = (j.get("vacancies") or [{}])[0]
            if j.get("is_stale") or pd.isna(created) or created < cutoff or not vacancy.get("slug"):
                continue
            rows.append(job(j.get("title"), j.get("companyDisplayName") or j.get("companyName"),
                            ", ".join(j.get("vacancies_city") or [vacancy.get("city") or ""])[:200], "meinpraktikum",
                            created.date().isoformat(), f"https://www.meinpraktikum.de/stellen/{vacancy['slug']}",
                            text(j.get("description"))))
        if len(hits) < 10:
            break
        time.sleep(1)
    return pd.DataFrame(rows)


# name -> function(cfg, term, skip_urls); used for the `extra_sites` that search per term
PER_TERM = {
    "stepstone": stepstone,
    "jooble": jooble,
    "meinpraktikum": meinpraktikum,
    **{name: (lambda cfg, term, skip_urls=frozenset(), name=name: html_board(name, cfg, term, skip_urls))
       for name in HTML_BOARDS},
}
