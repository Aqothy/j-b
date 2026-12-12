"""Deterministic relevance rules, driven by config/filters.yaml."""

import re
from dataclasses import dataclass, field

from jobhunt.models import Job

_NUMBER_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
_NUMBER = r"(\d{1,2}|" + "|".join(_NUMBER_WORDS) + ")"
# "5+ years of experience", "3-5 years' relevant experience", "at least two years of professional experience"
_YEARS = re.compile(
    rf"(?<![\d.]){_NUMBER}\s*(?:\+|plus)?\s*(?:(?:-|–|to|or more)\s*\d{{0,2}}\s*)?\+?\s*years?(?:'s|')?(?=[^.;\n]{{0,60}}\bexperience)",
    re.I,
)
_MAX_PLAUSIBLE_YEARS = 15  # anything above this is company boilerplate ("40 years of experience serving...")
_UNDERGRAD_DEGREE = re.compile(r"(?<!\w)(?:b\.?s\.?|b\.?a\.?|bachelor'?s?|undergrad(?:uate)?s?)(?!\w)", re.I)
_EXPLICIT_INTERN = re.compile(
    r"(?<!\w)(?:intern(?:ship)?s?|co[- ]?op|students?|stagiaire|(?-i:PEY)|undergrad(?:uate)?s?|practicum|work[- ]?terms?|placements?|extern(?:ship)?s?)(?!\w)",
    re.I,
)


def _any_of(patterns: list[str]) -> re.Pattern | None:
    if not patterns:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(f"(?:{p})" for p in patterns) + r")(?!\w)", re.I)


def _search(pattern: re.Pattern | None, text: str) -> str | None:
    match = pattern.search(text) if pattern else None
    return match.group(0) if match else None


def min_years_experience(description: str) -> int | None:
    years = []
    for match in _YEARS.finditer(description):
        word = match.group(1).lower()
        value = int(word) if word.isdigit() else _NUMBER_WORDS.index(word)
        if value <= _MAX_PLAUSIBLE_YEARS:
            years.append(value)
    return min(years) if years else None


@dataclass
class Verdict:
    keep: bool
    reason: str = ""  # why it was dropped
    early_career: bool = False
    notes: list[str] = field(default_factory=list)  # shown on the notification


class Filters:
    def __init__(self, config: dict):
        title, location, description = config["title"], config["location"], config["description"]
        self.title_include = _any_of(title["include"])
        self.title_require = _any_of(title.get("require") or [])
        self.title_exclude = _any_of(title["exclude"])
        self.senior = _any_of(title["senior"])
        self.other_disciplines = _any_of(title["other_disciplines"])
        self.clearly_software = _any_of(title["clearly_software"])
        self.early_career = _any_of(title["early_career"])
        self.canada = _any_of(location["canada"])
        self.us = _any_of(location["us"])
        self.elsewhere = _any_of(location["elsewhere"])
        self.description_exclude = _any_of(description["exclude"])
        self.flags = [(_any_of([pattern]), note) for pattern, note in description.get("flags", {}).items()]
        self.drop_at_years = description["drop_at_years"]

    def is_early_career(self, title: str, internship: bool = False) -> bool:
        return internship or bool(_search(self.early_career, title) or _search(self.title_require, title))

    def title_reason(self, title: str, internship: bool = False) -> str | None:
        """Why this title is irrelevant, or None if it should be kept. Cheap: runs before fetching details.

        `internship` means the job is known to be one, so the `require` check is skipped."""
        if excluded := _search(self.title_exclude, title):
            # Allow multi-degree titles like "Software Engineer Intern (BS/MS/PhD)" when undergrad is listed too.
            if not (excluded.lower() == "phd" and _UNDERGRAD_DEGREE.search(title)):
                return f"title has '{excluded}'"
        if (senior := _search(self.senior, title)) and not self.is_early_career(title, internship):
            return f"title has '{senior}'"
        if (other := _search(self.other_disciplines, title)) and not _search(self.clearly_software, title):
            return f"title has '{other}'"
        if not _search(self.title_include, title):
            return "title isn't software-related"
        if self.title_require and not internship and not _search(self.title_require, title):
            return "title isn't an internship"
        return None

    def location_reason(self, location: str, title: str = "") -> str | None:
        """Why this location rules the job out, or None. Only clearly non-Canada/US locations are ruled out.

        Falls back to `title` when `location` is vague (e.g. "In-Office", "Remote", "").
        """
        for text in (location, title):
            if not text:
                continue
            if _search(self.canada, text) or _search(self.us, text):
                return None
            if place := _search(self.elsewhere, text):
                return f"located outside Canada/US ({place})"
        return None

    def assess(self, job: Job) -> Verdict:
        if reason := self.title_reason(job.title, job.internship):
            return Verdict(False, reason)
        if reason := self.location_reason(job.location, job.title):
            return Verdict(False, reason)

        in_canada = bool(_search(self.canada, job.location)) or (
            not _search(self.us, job.location) and bool(_search(self.canada, job.title))
        )
        notes = ["🇨🇦"] if in_canada else []

        description = job.description or ""
        if excluded := _search(self.description_exclude, description):
            return Verdict(False, f"description has '{excluded}'")
        years = min_years_experience(description)
        if years is not None and years >= self.drop_at_years:
            if not (job.internship or _EXPLICIT_INTERN.search(job.title)):
                return Verdict(False, f"asks {years}+ years of experience")
            notes.append(f"mentions {years}+ yrs")
        elif years:
            notes.append(f"asks {years}+ yrs")
        notes += [note for pattern, note in self.flags if _search(pattern, description)]

        early = self.is_early_career(job.title, job.internship) or (years is not None and years <= 1)
        return Verdict(True, early_career=early, notes=notes)
