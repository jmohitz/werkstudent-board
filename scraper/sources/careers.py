"""Company career pages (`company_boards` in config.yaml), read through their applicant tracking
system's official public feed. Many startups post Werkstudent/intern roles only there.

Each feed lists ALL of a company's jobs, so only student titles in Germany (or remote) are kept.
Career pages keep roles open for months, so these jobs count from the date found, and stay on the
board for as long as the feed still lists them (`listed_urls`, saved as last_listed by main.py).
"""
import html
import logging
import re
import time

import pandas as pd
import requests

from .common import GERMANY, STUDENT_TITLE, job, text, xml_tag

logger = logging.getLogger("scrape")
TIMEOUT = 30

# Student roles in Germany the career feeds listed in this run, known ones included
listed_urls: set[str] = set()


def _json(url: str, **params):
    r = requests.get(url, params=params or None, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


# Each feed reader yields (title, where, url, description) for every job, known ones included.
def greenhouse(slug, skip_urls):
    for j in _json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true").get("jobs", []):
        yield j["title"], (j.get("location") or {}).get("name", ""), j["absolute_url"], html.unescape(j.get("content", ""))


def ashby(slug, skip_urls):
    for j in _json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}").get("jobs", []):
        if j.get("isListed") is False:
            continue
        country = ((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry", "")
        where = " ".join(x for x in (j.get("location"), country, "remote" if j.get("isRemote") else "") if x)
        yield j["title"], where, j["jobUrl"], j.get("descriptionPlain") or ""


def lever(slug, skip_urls):
    for j in _json(f"https://api.lever.co/v0/postings/{slug}?mode=json"):
        where = f"{(j.get('categories') or {}).get('location', '')} {j.get('country', '')}"
        yield j["text"], where, j["hostedUrl"], j.get("descriptionPlain") or ""


def personio(slug, skip_urls):
    r = requests.get(f"https://{slug}.jobs.personio.de/xml", timeout=TIMEOUT)
    r.raise_for_status()
    for pos in re.findall(r"<position>(.*?)</position>", r.text, re.S):
        yield (xml_tag(pos, "name"), xml_tag(pos, "office"), f"https://{slug}.jobs.personio.de/job/{xml_tag(pos, 'id')}",
               text(" ".join(re.findall(r"<value>(.*?)</value>", pos, re.S))))


def smartrecruiters(slug, skip_urls):
    """Companies here can list thousands of jobs, so ask for student roles in Germany only. The
    description needs one more request per job, so it's fetched for new jobs only."""
    base = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    found = {}
    for q in ("werkstudent", "working student", "praktikum", "internship", "abschlussarbeit", "masterarbeit", "thesis"):
        found.update((j["id"], j) for j in _json(base, country="de", q=q, limit=100).get("content", []))
    for job_id, j in found.items():
        url = f"https://jobs.smartrecruiters.com/{slug}/{job_id}"
        where = f"{(j.get('location') or {}).get('city', '')} Germany"
        if not STUDENT_TITLE.search(j.get("name") or ""):
            continue
        if url in skip_urls:
            yield j["name"], where, url, ""
            continue
        time.sleep(0.5)
        sections = (_json(f"{base}/{job_id}").get("jobAd") or {}).get("sections") or {}
        yield j["name"], where, url, " ".join((sections.get(k) or {}).get("text", "") for k in ("jobDescription", "qualifications"))


STUDENT_QUERIES = ("werkstudent", "working student", "praktikum", "internship", "abschlussarbeit", "masterarbeit", "thesis")


def _workday_post(url: str, body: dict) -> dict:
    """Workday answers bursts with 429: wait and ask again, a few times."""
    for wait in (10, 30, 60, None):
        r = requests.post(url, json=body, timeout=TIMEOUT, headers={"Accept": "application/json"})
        if r.status_code != 429 or wait is None:
            r.raise_for_status()
            return r.json()
        time.sleep(wait)


def _workday_get(url: str) -> dict:
    for wait in (10, 30, 60, None):
        r = requests.get(url, timeout=TIMEOUT, headers={"Accept": "application/json"})
        if r.status_code != 429 or wait is None:
            r.raise_for_status()
            return r.json()
        time.sleep(wait)


def workday(slug, skip_urls):
    """Workday career sites (slug "tenant.wdN/site", from the site's address
    https://tenant.wdN.myworkdayjobs.com/site). Their public job search is searched for student
    roles; the description and country need one more request per job, so only for new jobs."""
    host, site = slug.split("/", 1)
    tenant = host.split(".")[0]
    api = f"https://{host}.myworkdayjobs.com/wday/cxs/{tenant}/{site}"
    found = {}
    for q in ("werkstudent", "working student", "praktikum", "internship", "thesis"):
        for offset in (0, 20, 40):
            page = _workday_post(f"{api}/jobs", {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": q})
            posts = page.get("jobPostings") or []
            found.update((p["externalPath"], p) for p in posts if p.get("externalPath"))
            time.sleep(1.5)
            if len(posts) < 20:
                break
    for path, p in found.items():
        if not STUDENT_TITLE.search(p.get("title") or ""):
            continue
        url = f"https://{host}.myworkdayjobs.com/{site}{path}"
        listed = p.get("locationsText") or ""
        if listed and not GERMANY.search(listed) and "Locations" not in listed:
            continue  # clearly abroad: not worth a request
        if url in skip_urls:
            yield p["title"], p.get("locationsText") or "", url, ""
            continue
        time.sleep(1.5)
        info = _workday_get(f"{api}{path}").get("jobPostingInfo") or {}
        where = " ".join(x for x in (info.get("location") or p.get("locationsText") or "",
                                     (info.get("country") or {}).get("descriptor", "")) if x)
        yield p["title"], where, url, info.get("jobDescription") or ""


def successfactors(slug, skip_urls):
    """SAP SuccessFactors career sites (slug = the site's host, e.g. jobs.bmwgroup.com) publish an
    RSS feed per search with the full description. Titles end in "(City, State, DE, zip)"."""
    found = {}
    for q in STUDENT_QUERIES:
        r = requests.get(f"https://{slug}/services/rss/job/", params={"locale": "de_DE", "keywords": q},
                         timeout=TIMEOUT, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        for item in re.findall(r"<item>(.*?)</item>", r.text, re.S):
            found.setdefault(xml_tag(item, "link"), item)
        time.sleep(1)
    for url, item in found.items():
        title = xml_tag(item, "title")
        m = re.search(r"\s*\(([^()]*)\)\s*$", title)
        where = m[1] if m else ""
        yield (title[:m.start()] if m else title), where, url, xml_tag(item, "description")


ATS = {"smartrecruiters": smartrecruiters, "greenhouse": greenhouse, "ashby": ashby, "lever": lever, "personio": personio,
       "workday": workday, "successfactors": successfactors}


def company_boards(cfg: dict, skip_urls=frozenset()) -> pd.DataFrame:
    rows, failed = [], []
    for board in cfg.get("company_boards", []):
        try:
            for title, where, url, desc in ATS[board["ats"]](board["slug"], skip_urls):
                if not STUDENT_TITLE.search(title or "") or (where and not GERMANY.search(where)):
                    continue
                listed_urls.add(url)
                if url not in skip_urls:
                    rows.append(job(html.unescape(title), board["company"], where, f"careers:{board['ats']}",
                                    None, url, text(desc), job_url_direct=url))
        except Exception as e:
            failed.append(f"{board['company']} ({e.__class__.__name__})")
        time.sleep(0.5)
    if failed:
        logger.warning(f"[company_boards] skipped: {', '.join(failed)}")
    return pd.DataFrame(rows)
