"""Which sources run for which search, run them in parallel, and merge their results.

The sources themselves are in the `sources` package. main.py calls scrape_term() once per search, so
it can classify and save after every search.
"""
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
from sources import boards, careers, feeds, jobspy_sites, linkedin

logger = logging.getLogger("scrape")

# Sources whose results don't depend on the search term: each gets one search of its own per run.
# name -> (bucket, label shown as the search term, function(cfg, skip_urls))
ONCE_PER_RUN = {
    "company_boards": ("startups", "startup career pages", careers.company_boards),
    "berlinstartupjobs": ("startups", "Berlin Startup Jobs feed", feeds.berlinstartupjobs),
    "arbeitnow": ("startups", "Arbeitnow newest jobs", feeds.arbeitnow),
    "adzuna": ("boards", "Adzuna", feeds.adzuna),
    "germantechjobs": ("boards", "GermanTechJobs feed", feeds.germantechjobs),
    "wearedevelopers": ("boards", "WeAreDevelopers", feeds.wearedevelopers),
    "maxplanck": ("boards", "Max Planck feed", feeds.maxplanck),
    "efinancialcareers": ("boards", "eFinancialCareers", feeds.efinancialcareers),
    "workingstudentjobs": ("boards", "workingstudentjobs.de", feeds.workingstudentjobs),
    "praktikumsinfo": ("boards", "praktikum.info", feeds.praktikumsinfo),
    "stellenwerk": ("boards", "stellenwerk.de", feeds.stellenwerk),
}


def _once_per_run_enabled(cfg: dict, name: str) -> bool:
    if name == "company_boards":
        return bool(cfg.get("company_boards"))
    if name == "berlinstartupjobs":
        return cfg.get("berlinstartupjobs", True)
    return name in cfg.get("extra_sites", [])


def iter_searches(cfg: dict):
    """Every search of a run as (bucket, term, only_sources); only_sources None = all per-term sources.
    Arbeitsagentur-only terms and the once-per-run sources come last."""
    for bucket, terms in cfg["searches"].items():
        for term in terms:
            yield bucket, term, None
    ba = cfg.get("arbeitsagentur", {})
    if ba.get("enabled"):
        for term in ba.get("extra_searches", []):
            yield "arbeitsagentur", term, ["arbeitsagentur"]
    for name, (bucket, label, _) in ONCE_PER_RUN.items():
        if _once_per_run_enabled(cfg, name):
            yield bucket, label, [name]


def _sources_for(cfg: dict, term: str, only: list[str] | None, skip_urls) -> dict:
    """name -> function() for one search."""
    sources = {}
    if cfg.get("sites"):
        sources["jobspy"] = lambda: jobspy_sites.search(cfg, term, cfg["sites"])
    if cfg.get("google", True):
        sources["google"] = lambda: jobspy_sites.google(cfg, term)
    if cfg.get("arbeitsagentur", {}).get("enabled", False):
        sources["arbeitsagentur"] = lambda: boards.arbeitsagentur(cfg, term, skip_urls)
    for name in cfg.get("extra_sites", []):
        if name in boards.PER_TERM:
            sources[name] = lambda fn=boards.PER_TERM[name]: fn(cfg, term, skip_urls)
        elif name != "linkedin" and name not in ONCE_PER_RUN:
            logger.warning(f"unknown extra site '{name}'")
    # LinkedIn only searches linkedin_searches (if set); other terms get no request and no wait
    if "linkedin" in (only or cfg.get("extra_sites", [])) and term in cfg.get("linkedin_searches", [term]):
        sources["linkedin"] = lambda: linkedin.search(cfg, term, skip_urls)
    if not only:
        return sources

    sources = {k: v for k, v in sources.items() if k in only}
    for name, (_, _, fn) in ONCE_PER_RUN.items():
        if name in only:
            sources[name] = lambda fn=fn: fn(cfg, skip_urls)
    return sources


# ---------- pacing: sites run in parallel, but each keeps its own gap between searches ----------
_last_call: dict[str, float] = {}
_pace_lock = threading.Lock()


def _pace(cfg: dict, site: str):
    """Wait until `site_gap_s[site]` (default `sleep_between_searches`) seconds have passed since the
    last search on this site."""
    gap = cfg.get("site_gap_s", {}).get(site, cfg.get("sleep_between_searches", 6))
    with _pace_lock:
        now = time.monotonic()
        start = max(now, _last_call.get(site, 0) + gap)
        _last_call[site] = start
    if start > now:
        time.sleep(start - now)


def scrape_term(cfg: dict, bucket: str, term: str, only: list[str] | None = None,
                skip_urls=frozenset()) -> pd.DataFrame:
    """Run every configured source for one term (or just the sources in `only`).
    A failing source is logged and skipped. `skip_urls`: known jobs, so sources that need an
    extra request per job can skip them early."""
    sources = _sources_for(cfg, term, only, skip_urls)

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

    frames = []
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


def job_key(df: pd.DataFrame) -> pd.Series:
    """title|company, lower-case: the same job posted on several sites."""
    return df["title"].fillna("").str.lower().str.strip() + "|" + df["company"].fillna("").str.lower().str.strip()


def dedupe(df: pd.DataFrame) -> pd.DataFrame:
    df = df.drop_duplicates(subset=["job_url"])
    return df.loc[~job_key(df).duplicated()].reset_index(drop=True)
