"""Lever job boards. Config ident: the company slug, e.g. `palantir` from jobs.lever.co/palantir."""

import re

from jobhunt.identity import normalize_url
from jobhunt.models import Job, Source
from jobhunt.web import get_json, html_to_text, parse_time

_INTERN_COMMITMENT = re.compile(r"\b(intern(ship)?|co[- ]?op)\b", re.I)
_NEW_GRAD = re.compile(r"\bnew grad", re.I)
_COUNTRY_NAMES = {"CA": "Canada", "US": "United States", "GB": "United Kingdom", "UK": "United Kingdom"}


def fetch_jobs(source: Source) -> list[Job]:
    postings = get_json(f"https://api.lever.co/v0/postings/{source.ident}", mode="json")
    jobs = []
    for posting in postings:
        categories = posting.get("categories") or {}
        title = posting["text"].strip()
        commitment = categories.get("commitment") or ""
        is_intern = bool(_INTERN_COMMITMENT.search(commitment)) and not _NEW_GRAD.search(title)
        # Requirements usually live in "lists" rather than the main description.
        sections = [f"{s.get('text', '')}\n{html_to_text(s.get('content', ''))}" for s in posting.get("lists", [])]
        jobs.append(
            Job(
                key=f"lever:{posting['id']}",
                url=normalize_url(posting["hostedUrl"]),
                company=source.name,
                title=title,
                location=_location(posting, categories),
                published_at=parse_time(posting.get("createdAt")),
                description="\n".join(
                    [posting.get("descriptionPlain", ""), *sections, posting.get("additionalPlain", "")]
                ),
                internship=is_intern,
            )
        )
    return jobs


def _location(posting: dict, categories: dict) -> str:
    locations = categories.get("allLocations") or [categories.get("location")]
    location = "; ".join(filter(None, locations))
    country = (posting.get("country") or "").strip().upper()
    country_name = _COUNTRY_NAMES.get(country, "")
    if country_name and country_name.lower() not in location.lower():
        location = f"{location} ({country_name})" if location else country_name
    if (posting.get("workplaceType") or "").lower() == "remote" and "remote" not in location.lower():
        location = f"{location} · Remote" if location else "Remote"
    return location
