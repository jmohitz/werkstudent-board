"""Helpers shared by every source: HTTP headers, text cleanup, title filters and the row format."""
import html
import json
import re

import pandas as pd
import requests

WEB_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}

# Feeds that list every kind of job are cut down to these titles before the classifier sees them
STUDENT_TITLE = re.compile(
    r"werkstudent|working student|studentische|hiwi|intern\b|internship|praktik|pflichtpraktikum|"
    r"praxissemester|thesis|abschlussarbeit|masterarbeit|bachelorarbeit|\bstudent\b", re.I)
GERMANY = re.compile(
    r"german|deutschland|\bde\b|berlin|m[uü]nchen|munich|hamburg|k[oö]ln|cologne|frankfurt|stuttgart|"
    r"d[uü]sseldorf|leipzig|dresden|hannover|n[uü]rnberg|nuremberg|karlsruhe|bremen|essen|dortmund|"
    r"bonn|mannheim|heidelberg|aachen|potsdam|ottobrunn|walldorf|remote", re.I)


def job(title, company, location, site, date_posted, job_url, description, job_url_direct=None) -> dict:
    """One scraped job, in the columns every source returns."""
    return {"title": title, "company": company, "location": location, "site": site,
            "date_posted": date_posted, "job_url": job_url, "job_url_direct": job_url_direct,
            "description": description}


def text(s: str | None) -> str:
    """HTML to plain text on one line."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def xml_tag(block: str, tag: str) -> str:
    """Content of <tag>...</tag> in a feed item, CDATA removed and entities decoded."""
    m = re.search(rf"<{tag}>(.*?)</{tag}>", block, re.S)
    return html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m[1] if m else "")).strip()


def utf8(resp: requests.Response) -> requests.Response:
    """requests assumes ISO-8859-1 for text/html without a charset header; these sites send UTF-8,
    so "Köster" would become "KÃ¶ster"."""
    if (resp.encoding or "").lower() in ("iso-8859-1", "latin-1"):
        resp.encoding = "utf-8"
    return resp


def get(url: str, **kwargs) -> requests.Response:
    """GET with browser headers and a timeout; raises on an HTTP error."""
    kwargs.setdefault("headers", WEB_HEADERS)
    kwargs.setdefault("timeout", 30)
    r = utf8(requests.get(url, **kwargs))
    r.raise_for_status()
    return r


def iso_date(value) -> str | None:
    """Any date as YYYY-MM-DD. Jobware sends 'Thu Oct 22 04:50:23 CEST 2026', which needs its zone name removed."""
    value = re.sub(r"\b[A-Z]{3,4}\b(?= \d{4}$)", "", str(value or "")).strip()
    parsed = pd.to_datetime(value, errors="coerce", utc=True, format="mixed") if value else pd.NaT
    return None if pd.isna(parsed) else parsed.date().isoformat()


def slug(term: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", term.lower()).strip("-")


def json_ld_job(page: str) -> dict | None:
    """The schema.org JobPosting a job page embeds as JSON-LD."""
    for m in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(m)
        except ValueError:
            continue
        for item in (data if isinstance(data, list) else [data]):
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return None


def microdata_job(page: str) -> dict | None:
    """SAP SuccessFactors career sites (e.g. Fraunhofer) use schema.org microdata, not JSON-LD.
    Returned in the same shape as json_ld_job()."""
    def grab(prop: str, attr: bool = False) -> str | None:
        pat = rf'itemprop="{prop}"[^>]*?content="([^"]*)"' if attr else rf'itemprop="{prop}"[^>]*>(.*?)</(?:span|div)>'
        m = re.search(pat, page, re.S)
        return m.group(1) if m else None
    title = grab("title")
    if not title:
        return None
    desc = re.search(r'itemprop="description".*?<span class="jobdescription">(.*?)</span>\s*</span>', page, re.S)
    return {
        "title": title,
        "description": desc.group(1) if desc else (grab("description") or ""),
        "hiringOrganization": {"name": grab("hiringOrganization", attr=True)},
        "jobLocation": {"address": {"addressLocality": grab("addressLocality", attr=True) or grab("addressLocality")}},
        "datePosted": "",
    }
