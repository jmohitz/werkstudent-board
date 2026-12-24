"""LinkedIn's public job pages, read without a login: one search page per term, then some job pages.

LinkedIn limits how much it answers, and the searches use up most of that. So jobs are saved
with what the search page shows (no description), and after all searches and a pause main.py asks for the
job pages of the most relevant new ones. A refusal pauses LinkedIn; it is never worked around.
"""
import logging
import re
import time

import pandas as pd
import requests

from .common import STUDENT_TITLE, WEB_HEADERS, job, text, utf8

logger = logging.getLogger("scrape")

SEARCH_URL = "https://www.linkedin.com/jobs/search"
# Job pages of these titles are read first
RELEVANT_TITLE = re.compile(
    r"data|daten|analytic|\b(ai|ki|ml|llm|nlp|bi|sql|python|java|devops|cloud)\b|machine learning|deep learning|"
    r"k[uü]nstliche intelligenz|software|entwickl|developer|engineer|informatik|backend|frontend|full.?stack|security", re.I)

# State of this run
_refusals = 0
_paused_until = 0.0
_last_request = 0.0


def paused(cfg: dict) -> bool:
    return _refusals >= cfg.get("linkedin_max_refusals", 2) or time.monotonic() < _paused_until


def _get(cfg: dict, url: str, **params) -> requests.Response | None:
    """The page, or None if LinkedIn refuses: 429, its own 999, 403, or a redirect to its login wall."""
    global _refusals, _paused_until, _last_request
    _last_request = time.monotonic()
    r = utf8(requests.get(url, params=params, headers=WEB_HEADERS, timeout=30))
    if r.status_code in (403, 429, 999) or re.search(r"linkedin\.com/(authwall|login|uas/|checkpoint)", r.url):
        _refusals += 1
        minutes = cfg.get("linkedin_pause_min", 30)
        _paused_until = time.monotonic() + minutes * 60
        logger.warning(f"[linkedin] refused a request ({r.status_code}); " + (
            f"asking again in {minutes} min" if _refusals < cfg.get("linkedin_max_refusals", 2)
            else "leaving it alone for the rest of this run"))
        return None
    return r


def parse_search(page: str) -> list[dict]:
    """The jobs on a search page, without descriptions."""
    rows = []
    for card in re.split(r'(?=data-entity-urn="urn:li:jobPosting:)', page)[1:]:
        def grab(pattern, card=card):
            m = re.search(pattern, card, re.S)
            return text(m[1]) if m else None

        title = grab(r'base-search-card__title[^>]*>(.*?)</h3>')
        if title:
            rows.append(job(title, grab(r'base-search-card__subtitle[^>]*>(.*?)</h4>'),
                            grab(r'job-search-card__location[^>]*>(.*?)</span>'), "linkedin",
                            grab(r'<time[^>]*datetime="([^"]+)"'),
                            f"https://www.linkedin.com/jobs/view/{grab(r'jobPosting:([0-9]+)')}", None))
    return rows


def parse_description(page: str) -> str:
    m = re.search(r'show-more-less-html__markup[^>]*>(.*?)</div>', page, re.S)
    return text(m[1]) if m else ""


def search(cfg: dict, term: str, skip_urls=frozenset()) -> pd.DataFrame:
    """New jobs with a student title from one search page (up to 60 jobs)."""
    if paused(cfg):
        return pd.DataFrame()
    hours = max(cfg.get("linkedin_hours_old") or 0, cfg["hours_old"])  # --hours-old can still widen it
    r = _get(cfg, SEARCH_URL, keywords=term, location=cfg["location"], f_TPR=f"r{hours * 3600}")
    if r is None:
        return pd.DataFrame()
    r.raise_for_status()
    found = parse_search(r.text)
    rows = [j for j in found if STUDENT_TITLE.search(j["title"]) and j["job_url"] not in skip_urls]
    logger.info(f"[linkedin] {len(found)} jobs on the page, {len(rows)} new with a student title")
    return pd.DataFrame(rows)


def with_descriptions(cfg: dict, rows: list[dict]):
    """Yields the jobs whose page could be read, with its description: up to `linkedin_max_pages`, the most
    relevant titles first, until LinkedIn refuses."""
    # sorted() is stable, so within each group the order of the searches stays
    queue = sorted(rows, key=lambda j: not RELEVANT_TITLE.search(j["title"]))
    read = 0
    for i, row in enumerate(queue[:cfg.get("linkedin_max_pages", 20)]):
        if paused(cfg):
            break
        if i == 0:  # a break between the searches and the job pages
            wait = cfg.get("linkedin_pages_wait_min", 10) * 60 - (time.monotonic() - _last_request)
            if wait > 0:
                logger.info(f"[linkedin] waiting {wait:.0f}s before reading job pages")
                time.sleep(wait)
        else:
            time.sleep(cfg.get("linkedin_page_gap_s", 15))
        try:
            r = _get(cfg, row["job_url"])
        except requests.RequestException as e:
            logger.warning(f"[linkedin] job page failed: {e}")
            continue
        if r is None:
            break
        description = parse_description(r.text) if r.ok else ""
        if description:
            read += 1
            yield {**row, "description": description}
    logger.info(f"[linkedin] read {read} of {len(rows)} job pages")
