"""Workday career sites (most banks and large companies, especially in Canada).

Config ident: the career site URL as it appears in your browser, with or without https:// and
the locale, e.g. `td.wd3.myworkdayjobs.com/TD_Bank_Careers`. Filters in the URL are applied:
`?q=software` sets the search text, and any other parameter (e.g. `jobFamilyGroup=<id>`, which
Workday adds when you tick a filter on the site) is passed through as a facet. Large sites
should be narrowed this way, because every matching job is paged through on each poll.
"""

import re
import threading
import time
from collections import defaultdict
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

from jobhunt.identity import normalize_url
from jobhunt.models import Job, Source
from jobhunt.web import get_json, html_to_text, parse_time, post_json

POLL_EVERY = timedelta(minutes=15)  # guarantees every 30-min cron tick runs without double-hitting on fallback
PAGE_SIZE = 20  # Workday rejects anything larger
MAX_PAGES = 100  # Workday caps results at 2000 anyway
PAGE_DELAY = 0.2  # polite pacing between paginated requests on the same host

_locks_guard = threading.Lock()
_host_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)


def _host_lock(host: str) -> threading.Lock:
    """Serialize requests to the same Workday host so multi-board tenants aren't hammered concurrently."""
    with _locks_guard:
        return _host_locks[host]


def fetch_jobs(source: Source) -> list[Job]:
    host, tenant, site, search, facets = parse_ident(source.ident)
    api = f"https://{host}/wday/cxs/{tenant}/{site}"
    jobs: dict[str, Job] = {}
    # Results aren't reliably sorted by date, so page through all matches instead of stopping early.
    total = 0
    with _host_lock(host):
        for page in range(MAX_PAGES):
            if page > 0 and PAGE_DELAY > 0:
                time.sleep(PAGE_DELAY)
            body = {"appliedFacets": facets, "limit": PAGE_SIZE, "offset": page * PAGE_SIZE, "searchText": search}
            data = post_json(f"{api}/jobs", body)
            if page == 0:
                total = data.get("total", 0)  # only the first page reports the real total
            postings = data.get("jobPostings") or []
            for posting in postings:
                path = posting["externalPath"]
                key = f"workday:{tenant}:{path.rsplit('/', 1)[-1]}".lower()
                jobs[key] = Job(
                    key=key,
                    url=normalize_url(f"https://{host}/{site}{path}"),
                    company=source.name,
                    title=posting["title"].strip(),
                    location=posting.get("locationsText", ""),  # e.g. "3 Locations"; load_details() resolves it
                    details_url=f"{api}{path}",
                )
            if not postings or (page + 1) * PAGE_SIZE >= total:
                break
    return list(jobs.values())


def load_details(job: Job) -> None:
    host = urlsplit(job.details_url).netloc.lower()
    with _host_lock(host):
        info = get_json(job.details_url)["jobPostingInfo"]
    job.description = html_to_text(info.get("jobDescription", ""))
    locations = [info.get("location"), *info.get("additionalLocations", [])]
    location = "; ".join(filter(None, locations)) or job.location
    country = info.get("country")
    country_name = country.get("descriptor", "") if isinstance(country, dict) else str(country or "")
    if country_name and country_name.lower() not in location.lower():
        location = f"{location} ({country_name})" if location else country_name
    if "remote" in str(info.get("remoteType") or "").lower() and "remote" not in location.lower():
        location = f"{location} · Remote" if location else "Remote"
    job.location = location
    if start_date := info.get("startDate"):
        job.published_at = parse_time(start_date)


def parse_ident(ident: str) -> tuple[str, str, str, str, dict[str, list[str]]]:
    url = urlsplit(ident if "://" in ident else f"https://{ident}")
    host = url.netloc.lower()
    segments = [s for s in url.path.split("/") if s and not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", s)]
    facets = parse_qs(url.query)
    search = " ".join(facets.pop("q", []))
    return host, host.split(".")[0], segments[0], search, facets
