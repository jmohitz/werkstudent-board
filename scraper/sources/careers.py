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


ATS = {"smartrecruiters": smartrecruiters, "greenhouse": greenhouse, "ashby": ashby, "lever": lever, "personio": personio}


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
