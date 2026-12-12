"""Ashby job boards. Config ident: the board name, e.g. `wealthsimple` from jobs.ashbyhq.com/wealthsimple."""

import re

from jobhunt.identity import normalize_url
from jobhunt.models import Job, Source
from jobhunt.web import get_json, parse_time

_NEW_GRAD = re.compile(r"\bnew grad", re.I)


def fetch_jobs(source: Source) -> list[Job]:
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{source.ident}")
    jobs = []
    for job in data["jobs"]:
        if not job.get("isListed", True):
            continue
        title = job["title"].strip()
        is_intern = (job.get("employmentType") or "").lower() == "intern" and not _NEW_GRAD.search(title)
        jobs.append(
            Job(
                key=f"ashby:{job['id']}",
                url=normalize_url(job["jobUrl"]),
                company=source.name,
                title=title,
                location=_location(job),
                published_at=parse_time(job.get("publishedAt")),
                description=job.get("descriptionPlain", ""),
                internship=is_intern,
            )
        )
    return jobs


def _location(job: dict) -> str:
    # Names like "Toronto Headquarters" are free text, so append the structured country when present.
    country = ((job.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
    names = [job.get("location") or "", *(s.get("location", "") for s in job.get("secondaryLocations", []))]
    location = "; ".join(filter(None, names))
    if country and country.lower() not in location.lower():
        location += f" ({country})"
    if job.get("isRemote") and "remote" not in location.lower():
        location += " · Remote"
    return location
