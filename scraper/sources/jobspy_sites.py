"""Sites searched through the JobSpy library: `sites` in config.yaml (Indeed, LinkedIn...) and Google."""
import pandas as pd
from jobspy import scrape_jobs

from . import linkedin


def search(cfg: dict, term: str, sites: list[str], skip_urls=frozenset(), **extra) -> pd.DataFrame:
    guard = linkedin.guard
    # LinkedIn only searches the terms in linkedin_searches (if set); every other site gets all of them
    if "linkedin" in sites and cfg.get("linkedin_searches") and term not in cfg["linkedin_searches"]:
        sites = [s for s in sites if s != "linkedin"]
    if "linkedin" in sites:
        guard.configure(cfg, term, skip_urls)
        if guard.paused:
            guard.retry[term] = True
            sites = [s for s in sites if s != "linkedin"]
    if not sites:
        return pd.DataFrame()
    # either each LinkedIn job page is read during the search, or later by linkedin.pages()
    with_pages = cfg.get("linkedin_fetch_description", False) and not cfg.get("linkedin_details_after_scan")

    def fetch(site_names, hours):
        return scrape_jobs(
            site_name=site_names,
            search_term=term,
            location=cfg["location"],
            results_wanted=cfg["results_per_search"],
            hours_old=hours,
            country_indeed=cfg["country_indeed"],
            linkedin_fetch_description=with_pages,
            **extra,
        )

    # LinkedIn gets its own call when it searches a wider window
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


def google(cfg: dict, term: str, skip_urls=frozenset()) -> pd.DataFrame:
    return search(cfg, term, ["google"], google_search_term=f"{term} jobs in {cfg['location']} since yesterday")
