"""Sites searched through the JobSpy library: `sites` in config.yaml (Indeed, Glassdoor) and Google."""
import pandas as pd
from jobspy import scrape_jobs


def search(cfg: dict, term: str, sites: list[str], **extra) -> pd.DataFrame:
    return scrape_jobs(
        site_name=sites,
        search_term=term,
        location=cfg["location"],
        results_wanted=cfg["results_per_search"],
        hours_old=cfg["hours_old"],
        country_indeed=cfg["country_indeed"],
        **extra,
    )


def google(cfg: dict, term: str) -> pd.DataFrame:
    return search(cfg, term, ["google"], google_search_term=f"{term} jobs in {cfg['location']} since yesterday")
