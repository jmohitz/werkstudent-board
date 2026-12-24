"""Daily pipeline: expire old jobs, then for each search term:
scrape -> skip already-seen -> title rules -> classify -> filter -> save (Postgres + CSV backup).
With `linkedin_details_after_scan`, LinkedIn job pages are read after all searches, and only for jobs
no other source had.

Outputs (in output_dir, a backup of what goes to the database):
  jobs_YYYY-MM-DD.csv  today's new, categorised jobs
  all_jobs.csv         running history
"""
import argparse
import logging
import re
import time
from datetime import date
from itertools import groupby
from pathlib import Path

import pandas as pd
import yaml
from classify import Classifier
from dotenv import load_dotenv
from scrape import ONCE_PER_RUN, dedupe, iter_searches, job_key, scrape_term
from sources import careers, linkedin

import db

BASE = Path(__file__).parent
COLUMNS = [
    "date_found", "category", "seniority", "field", "german_required", "work_mode", "title",
    "company", "location", "city", "site", "date_posted", "job_url", "job_url_direct",
    "stack", "hours_per_week", "summary", "search_term", "classified_by", "description",
]
load_dotenv(BASE.parent / ".env")  # GEMINI_API_KEY
# "Pflichtpraktikum oder freiwilliges Praktikum" is open to both, so it stays
MANDATORY_TITLE = r"(?i)^(?!.*(?:freiwillig|voluntary)).*(?:pflicht-?praktikum|(?:mandatory|compulsory) internship)"

logger = logging.getLogger("main")


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hours-old", type=int,
                        help="only jobs posted within this many hours (overrides config.yaml for this run)")
    parser.add_argument("--only", metavar="TEXT",
                        help="only run search terms containing TEXT (case-insensitive), e.g. --only thesis")
    parser.add_argument("--sources", metavar="LIST",
                        help="only these sources, comma-separated, e.g. --sources stepstone,xing "
                             "(names: jobspy, google, arbeitsagentur, extra_sites entries, company_boards, "
                             "berlinstartupjobs)")
    parser.add_argument("--no-linkedin", action="store_true",
                        help="leave LinkedIn out, e.g. for an extra run on a day the scheduled run already searched it")
    return parser.parse_args()


def load_config(args) -> dict:
    cfg = yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))
    if args.hours_old:
        cfg["hours_old"] = args.hours_old
    if args.no_linkedin:
        cfg["sites"] = [s for s in cfg.get("sites", []) if s != "linkedin"]
    return cfg


def plan_searches(cfg: dict, args) -> list[tuple]:
    """(bucket, term, only_sources) for this run, narrowed by --only and --sources."""
    searches = [(b, t, o) for b, t, o in iter_searches(cfg)
                if not args.only or args.only.lower() in f"{b} {t}".lower()]
    if args.sources:
        wanted = [s.strip() for s in args.sources.split(",") if s.strip()]
        # per-term searches never run the once-per-run sources (they have their own search)
        per_term = [s for s in wanted if s not in ONCE_PER_RUN]
        searches = [(b, t, [s for s in o if s in wanted] if o else per_term) for b, t, o in searches]
        searches = [(b, t, o) for b, t, o in searches if o]
    return searches


def try_or_warn(what: str, fn, *args):
    """Database bookkeeping must never stop a run."""
    try:
        return fn(*args)
    except Exception as e:
        logger.warning(f"Could not {what}: {e}")


def from_career_page(df: pd.DataFrame) -> pd.Series:
    return df["site"].fillna("").astype(str).str.startswith("careers:")


class Run:
    def __init__(self, cfg: dict, out_dir: Path):
        self.cfg = cfg
        self.all_path = out_dir / "all_jobs.csv"
        self.today_path = out_dir / f"jobs_{date.today().isoformat()}.csv"
        for path in (self.all_path, self.today_path):
            _rotate_if_old_format(path)
        self.clf = Classifier(cfg)
        self.reject = [re.compile(p, re.I) for p in cfg.get("reject_title_patterns", [])]
        self.total = 0
        self.pages_later = bool(cfg.get("linkedin_fetch_description") and cfg.get("linkedin_details_after_scan"))
        self.linkedin_waiting: dict[str, dict] = {}  # title|company -> LinkedIn job whose page isn't read yet
        self._load_known_jobs()

    # ---------- known jobs ----------
    def _load_known_jobs(self):
        """seen_*: on the board or rejected (database). old_*: jobs the CSVs remember that have
        expired since; they aren't added again, except career-page jobs the company still lists."""
        self.seen_urls, self.seen_keys = set(), set()
        self.old_urls, self.old_keys = set(), set()
        csvs = [pd.read_csv(p, usecols=["job_url", "title", "company", "site"])
                for p in (self.all_path, self.today_path) if p.exists()]
        for old in csvs:
            old = old[~from_career_page(old)]
            self.old_urls |= set(old["job_url"])
            self.old_keys |= set(job_key(old))
        try:
            known = [db.load_seen()]
        except Exception as e:
            logger.warning(f"Could not read seen jobs from DB, using CSVs only: {e}")
            known = csvs  # without the database, skip everything the CSVs know
        for df in known:
            self.seen_urls |= set(df["job_url"])
            self.seen_keys |= set(job_key(df))
        logger.info(f"{len(self.seen_urls | self.old_urls)} known jobs will be skipped")

    def _remember(self, df: pd.DataFrame):
        self.seen_urls.update(df["job_url"])
        self.seen_keys.update(job_key(df))

    def _only_new(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df[~df["job_url"].isin(self.seen_urls) & ~job_key(df).isin(self.seen_keys)]
        expired = df["job_url"].isin(self.old_urls) | job_key(df).isin(self.old_keys)
        return df[~(expired & ~from_career_page(df))]

    # ---------- one batch of new jobs ----------
    def rejected_title(self, titles: pd.Series) -> pd.Series:
        return titles.fillna("").map(lambda t: any(p.search(t) for p in self.reject)).astype(bool)

    def _drop_reasons(self, df: pd.DataFrame) -> dict[str, pd.Series]:
        cfg = self.cfg
        return {
            "category": df["category"].isin(cfg.get("drop_categories", [])),
            "seniority": df["seniority"].isin(cfg.get("drop_seniority", [])),
            # non-tech roles; keyword-fallback rows have no real field, so don't judge them by it
            "field": df["field"].isin(cfg.get("drop_fields", [])) & (df["classified_by"] != "keyword"),
            # only internships a degree requires; voluntary or unclear ones stay. The title rule applies
            # whatever the category, since a model sometimes calls a Pflichtpraktikum a working-student job.
            "mandatory": df["title"].str.contains(MANDATORY_TITLE, na=False)
            | ((df["category"] == "internship") & (df["internship_type"] == "mandatory_only")),
        }

    def process(self, term: str, df: pd.DataFrame) -> int:
        """Title rules, classify, filter and save new jobs; returns how many were kept."""
        df = df.reset_index(drop=True)
        bad = self.rejected_title(df["title"])
        if bad.any():
            logger.info(f"hard-rejected {int(bad.sum())} by title rules: {df.loc[bad, 'title'].head(5).tolist()}")
            self._remember(df[bad])  # don't reconsider them in later searches
            try_or_warn("save rejected jobs", db.save_rejected, df[bad], "title")
            df = df[~bad].reset_index(drop=True)  # labels are concatenated by position
        if df.empty:
            return 0

        t0 = time.monotonic()
        labels = self.clf.classify_many([(r.title, r.company, r.location, r.description) for r in df.itertuples()])
        logger.info(f"classified {len(df)} jobs in {time.monotonic() - t0:.0f}s ({self.clf.stats})")
        df = pd.concat([df, pd.DataFrame(labels)], axis=1)
        df["date_found"] = date.today().isoformat()
        self._remember(df)

        reasons = self._drop_reasons(df)
        dropped = pd.concat(reasons.values(), axis=1).any(axis=1)
        if dropped.any():
            why = ", ".join(f"{k} {int(v.sum())}" for k, v in reasons.items() if v.any())
            logger.info(f"dropped {int(dropped.sum())} ({why}; categories: "
                        f"{df.loc[dropped, 'category'].value_counts().to_dict()})")
            # a keyword-fallback guess isn't reliable enough to rule a job out for weeks
            try_or_warn("save rejected jobs", db.save_rejected, df[dropped & (df["classified_by"] != "keyword")], "classified")
        df = df[~dropped].reindex(columns=COLUMNS)
        self._save(term, df)
        return len(df)

    def _save(self, term: str, df: pd.DataFrame):
        """Saved right away: a crash or rate limit later never loses finished searches."""
        for path in (self.today_path, self.all_path):
            df.to_csv(path, mode="a", header=not path.exists(), index=False, encoding="utf-8-sig")
        try:
            db.save_jobs(df)
        except Exception as e:
            logger.error(f"DB save failed for '{term}' (CSV still written): {e}")
        self.total += len(df)
        logger.info(f"saved {len(df)} jobs from '{term}' (run total {self.total})")

    # ---------- searches ----------
    def _set_aside_linkedin(self, df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
        """LinkedIn jobs wait for their page until the end. Done before dedupe, so another source's
        copy (which has a description) wins. Returns the other jobs and how many LinkedIn jobs were added."""
        waiting = (df["site"] == "linkedin") & ~self.rejected_title(df["title"])
        before = len(self.linkedin_waiting)
        for key, row in zip(job_key(df[waiting]), df[waiting].to_dict("records")):
            self.linkedin_waiting.setdefault(key, row)
        return df[~waiting], len(self.linkedin_waiting) - before

    def search(self, bucket: str, term: str, only: list[str] | None):
        """Scrape one term and process what's new."""
        logger.info(f"Searching: {bucket:16s} | term: {term}")
        career_pages = only == ["company_boards"]
        scraped, new, kept = 0, 0, 0
        try:
            # career pages may list an expired job again, so only the database counts for them
            skip = self.seen_urls if career_pages else self.seen_urls | self.old_urls
            df = scrape_term(self.cfg, bucket, term, only=only, skip_urls=skip)
            if df.empty:
                return
            scraped = len(df)
            df = self._only_new(df)
            if self.pages_later and not df.empty:
                df, new = self._set_aside_linkedin(df)
            df = dedupe(df)
            new += len(df)
            if df.empty:
                logger.info(f"{new} LinkedIn jobs wait for their page" if new else "nothing new for this term")
                return
            kept = self.process(term, df)
        except Exception as e:
            logger.error(f"Search '{term}' failed, continuing: {e}")
        finally:
            if career_pages and careers.listed_urls:  # after saving, so new ones are marked too
                try_or_warn("mark career-page jobs as still listed", db.mark_listed, careers.listed_urls)
            try_or_warn("save term stats", db.save_term_stats, term, scraped, new, kept)

    def retry_linkedin(self):
        """Terms LinkedIn blocked get one more try after a cooldown. Another 429 ends it: the next run
        searches every term again anyway."""
        retry = list(linkedin.guard.retry)
        if not retry:
            return
        wait = self.cfg.get("linkedin_retry_wait_s", 1200)
        logger.info(f"LinkedIn blocked {len(retry)} terms; retrying them in {wait}s")
        time.sleep(wait)
        linkedin.guard.paused_until = 0.0
        trips = linkedin.guard.trips
        for i, term in enumerate(retry):
            self.search("linkedin_retry", term, ["linkedin"])
            if linkedin.guard.trips > trips:
                logger.warning(f"LinkedIn still rate-limited; {len(retry) - i - 1} retries left for the next run")
                return

    def read_linkedin_pages(self):
        """Job pages last, so they can't use up LinkedIn's limit before the searches are done."""
        rows = [r for key, r in self.linkedin_waiting.items()
                if key not in self.seen_keys and r["job_url"] not in self.seen_urls]
        if not rows:
            return
        logger.info(f"LinkedIn: reading {len(rows)} job pages ({len(self.linkedin_waiting) - len(rows)} more "
                    f"jobs came from another source)")
        for term, group in groupby(linkedin.pages(self.cfg, rows), key=lambda r: r["search_term"]):
            kept = 0
            try:
                kept = self.process(term, pd.DataFrame(list(group)))
            except Exception as e:
                logger.error(f"LinkedIn jobs of '{term}' failed, continuing: {e}")
            try_or_warn("save term stats", db.save_term_stats, term, 0, 0, kept)


def main():
    args = parse_args()
    cfg = load_config(args)
    out_dir = BASE / cfg["output_dir"]
    out_dir.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.FileHandler(out_dir / "run.log", encoding="utf-8"), logging.StreamHandler()],
    )
    logger.info(f"Starting job scraper pipeline (jobs from the last {cfg['hours_old']}h)...")

    expire_days = cfg.get("expire_days", 20)
    removed = try_or_warn("expire old jobs", db.delete_expired, expire_days)
    if removed is not None:
        logger.info(f"Expired {removed} jobs older than {expire_days} days")
    try_or_warn("prune rejected jobs", db.prune_rejected)

    run = Run(cfg, out_dir)
    searches = plan_searches(cfg, args)
    logger.info(f"{len(searches)} search terms")
    for bucket, term, only in searches:
        run.search(bucket, term, only)
    run.retry_linkedin()
    run.read_linkedin_pages()
    logger.info(f"Pipeline finished: {run.total} new jobs -> {run.today_path}")


def _rotate_if_old_format(path: Path):
    """The CSV columns changed with the profile-free classifier; appending new rows under the old
    header would misalign them, so an old-format file is renamed and a fresh one started."""
    if not path.exists():
        return
    header = path.open(encoding="utf-8-sig").readline().strip().split(",")
    if header != COLUMNS:
        path.rename(path.with_name(f"{path.stem}.old-format{path.suffix}"))


if __name__ == "__main__":
    main()
