"""LinkedIn without a login, by two routes: its public search page (`web`, one request per term) and JobSpy
(`jobspy`, several requests per term).

One route is used until LinkedIn refuses it; then it rests for `linkedin_pause_min` and the other takes
over, and the other way round. When both rest, LinkedIn is left alone until one may be asked again.

Jobs are saved with what a search shows (no description). After all searches and a pause, main.py asks
for the job pages of the most relevant new ones.
"""
import logging
import re
import time

import pandas as pd
import requests
from jobspy import scrape_jobs

from .common import STUDENT_TITLE, WEB_HEADERS, job, text, utf8

logger = logging.getLogger("scrape")

SEARCH_URL = "https://www.linkedin.com/jobs/search"
# Job pages of these titles are read first
RELEVANT_TITLE = re.compile(
    r"data|daten|analytic|\b(ai|ki|ml|llm|nlp|bi|sql|python|java|devops|cloud)\b|machine learning|deep learning|"
    r"k[uü]nstliche intelligenz|software|entwickl|developer|engineer|informatik|backend|frontend|full.?stack|security", re.I)

ROUTES = ["web", "jobspy"]

# State of this run
_refusals = dict.fromkeys(ROUTES, 0)
_paused_until = dict.fromkeys(ROUTES, 0.0)
_current = None  # the route in use
_last_request = 0.0


def paused(cfg: dict, route: str) -> bool:
    return _refusals[route] >= cfg.get("linkedin_max_refusals", 2) or time.monotonic() < _paused_until[route]


def _refused(cfg: dict, route: str, why):
    _refusals[route] += 1
    minutes = cfg.get("linkedin_pause_min", 30)
    _paused_until[route] = time.monotonic() + minutes * 60
    logger.warning(f"[linkedin] refused a request by {route} ({why}); " + (
        f"this route rests for {minutes} min" if _refusals[route] < cfg.get("linkedin_max_refusals", 2)
        else "this route is not used again in this run"))


def _get(cfg: dict, url: str, **params) -> requests.Response | None:
    """The page, or None if LinkedIn refuses: 429, its own 999, 403, or a redirect to its login wall."""
    global _last_request
    _last_request = time.monotonic()
    r = utf8(requests.get(url, params=params, headers=WEB_HEADERS, timeout=30))
    if r.status_code in (403, 429, 999) or re.search(r"linkedin\.com/(authwall|login|uas/|checkpoint)", r.url):
        _refused(cfg, "web", r.status_code)
        return None
    return r


class _BlockWatch(logging.Handler):
    """JobSpy only logs a 429 and returns what it has so far."""
    blocked = False

    def emit(self, record):
        if "429" in record.getMessage():
            self.blocked = True


_watch = _BlockWatch()
logging.getLogger("jobspy.linkedin").addHandler(_watch)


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


def _hours(cfg: dict) -> int:
    return max(cfg.get("linkedin_hours_old") or 0, cfg["hours_old"])  # --hours-old can still widen it


def _search_web(cfg: dict, term: str) -> tuple[list[dict], bool]:
    """(jobs, refused), up to 60 jobs from one search page."""
    r = _get(cfg, SEARCH_URL, keywords=term, location=cfg["location"], f_TPR=f"r{_hours(cfg) * 3600}")
    if r is None:
        return [], True
    r.raise_for_status()
    return parse_search(r.text), False


def _search_jobspy(cfg: dict, term: str) -> tuple[list[dict], bool]:
    """(jobs, refused). When refused halfway, the jobs found until then are kept."""
    global _last_request
    _watch.blocked = False
    df = scrape_jobs(site_name=["linkedin"], search_term=term, location=cfg["location"],
                     results_wanted=cfg["results_per_search"], hours_old=_hours(cfg),
                     country_indeed=cfg["country_indeed"], linkedin_fetch_description=False)
    _last_request = time.monotonic()
    if _watch.blocked:
        _refused(cfg, "jobspy", 429)
    rows = [job(j["title"], j.get("company"), j.get("location"), "linkedin", j.get("date_posted"), j["job_url"], None)
            for j in df.to_dict("records")]
    return rows, _watch.blocked


def search(cfg: dict, term: str, skip_urls=frozenset()) -> pd.DataFrame:
    """New jobs with a student title. Stays on the route that worked last; if it is refused, the other one
    searches this term too."""
    global _current
    routes = cfg.get("linkedin_routes", ROUTES)
    found = {}
    for route in sorted(routes, key=lambda r: r != _current):
        if paused(cfg, route):
            continue
        _current = route
        rows, refused = {"web": _search_web, "jobspy": _search_jobspy}[route](cfg, term)
        for j in rows:
            found.setdefault(j["job_url"], j)
        if not refused:
            break
    rows = [j for url, j in found.items() if url not in skip_urls and STUDENT_TITLE.search(str(j["title"]))]
    if found:
        logger.info(f"[linkedin] {len(found)} jobs by {_current}, {len(rows)} new with a student title")
    return pd.DataFrame(rows)


def with_descriptions(cfg: dict, rows: list[dict]):
    """Yields the jobs whose page could be read, with its description: up to `linkedin_max_pages`, the most
    relevant titles first, until LinkedIn refuses."""
    # sorted() is stable, so within each group the order of the searches stays
    queue = sorted(rows, key=lambda j: not RELEVANT_TITLE.search(j["title"]))
    read = 0
    for i, row in enumerate(queue[:cfg.get("linkedin_max_pages", 20)]):
        if paused(cfg, "web"):  # job pages only have this route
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
