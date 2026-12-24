"""LinkedIn through JobSpy: rate-limit guard and reading job pages after the scan.

LinkedIn answers too many requests with a 429. JobSpy only logs that, so `guard` listens to its
logger: a blocked search, or 3 blocked job pages in a row, pauses LinkedIn for a while, and the terms
affected are searched again at the end of the run (see main.py).
"""
import logging
import re
import time

from jobspy.linkedin import LinkedIn
from jobspy.linkedin.constant import headers as LINKEDIN_HEADERS
from jobspy.model import DescriptionFormat, ScraperInput
from jobspy.util import RequestsRotating, create_session

logger = logging.getLogger("scrape")


def job_url(job_id: str) -> str:
    return f"https://www.linkedin.com/jobs/view/{job_id}"


class Guard(logging.Handler):
    def __init__(self):
        super().__init__()
        self.pause_s = 300
        self.detail_gap_s = 1.5
        self.known = frozenset()  # job URLs not worth a request
        self.term = None          # the search running now; None while only job pages are read
        self.paused_until = 0.0
        self.trips = 0            # how many pauses this run
        self.strikes = 0          # blocked job pages in a row
        self.failed = set()       # job pages that answered 429 (or were skipped during a pause)
        self.retry = {}           # terms to search again, in order

    @property
    def paused(self) -> bool:
        return time.monotonic() < self.paused_until

    def configure(self, cfg: dict, term: str | None, known=frozenset()):
        """Called before each LinkedIn search (or the page reading) with the settings from config.yaml."""
        self.pause_s = cfg.get("linkedin_pause_s", self.pause_s)
        self.detail_gap_s = cfg.get("linkedin_detail_gap_s", self.detail_gap_s)
        self.known, self.term = known, term
        self.failed.clear()

    def blocked_term(self):
        if self.term is not None:
            self.retry[self.term] = True

    def emit(self, record):
        msg = record.getMessage()
        if "status code 429" not in msg:
            return
        m = re.search(r"\bjob (\d+):", msg) or re.search(r"for job (\d+)$", msg)
        self.blocked_term()
        if m:
            self.failed.add(job_url(m[1]))
            self.strikes += 1
        if not m or self.strikes >= 3:
            self.trip()

    def trip(self):
        self.strikes = 0
        if not self.paused:
            self.trips += 1
            self.paused_until = time.monotonic() + self.pause_s
            logger.warning(f"LinkedIn rate limit: pausing it for {self.pause_s}s")


guard = Guard()
for _name in ("jobspy.linkedin", "JobSpy:LinkedIn"):
    logging.getLogger(_name).addHandler(guard)


# JobSpy requests every result's page, even for jobs we already know. This replaces its page fetch:
# known jobs are skipped, the others get a gap between them, and nothing is sent during a pause.
_jobspy_fetch_details = LinkedIn._fetch_details


def _guarded_fetch_details(self, job_id: str) -> dict:
    url = job_url(job_id)
    if url in guard.known:
        return {}
    if guard.paused:
        guard.failed.add(url)
        guard.blocked_term()
        return {}
    time.sleep(guard.detail_gap_s)
    details = _jobspy_fetch_details(self, job_id)
    if url not in guard.failed:
        guard.strikes = 0
    return details


LinkedIn._fetch_details = _guarded_fetch_details


# ---------- job pages after the scan ----------
def pages(cfg: dict, rows: list[dict]):
    """For `linkedin_details_after_scan`: yields each job a search found, with the description from its
    page. A refused page is left out, so a later run finds the job again. Waits out the guard's pauses
    and stops once there were more than `linkedin_detail_max_pauses` of them."""
    guard.configure(cfg, term=None)
    scraper_input = ScraperInput(
        site_name=["linkedin"],
        country_indeed=cfg.get("country_indeed", "germany"),
        description_format=DescriptionFormat.MARKDOWN,
    )
    client = LinkedIn()
    client.scraper_input = scraper_input
    client.session = create_session(RequestsRotating(None, clear_cookies=True),
                                    scraper_input, LINKEDIN_HEADERS)
    trips, limit = guard.trips, cfg.get("linkedin_detail_max_pauses", 3)
    for i, row in enumerate(rows):
        if guard.paused:
            if guard.trips - trips > limit:
                logger.warning(f"LinkedIn still rate-limited; {len(rows) - i} job pages left for the next run")
                return
            time.sleep(max(0.0, guard.paused_until - time.monotonic()))
        url = row["job_url"]
        details = client._fetch_details(url.rsplit("/", 1)[-1])
        if url not in guard.failed:
            yield {**row, "description": details.get("description")}
