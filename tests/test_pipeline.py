from datetime import UTC, timedelta
from types import SimpleNamespace

import pytest

from jobhunt import pipeline
from jobhunt.config import load_filters
from jobhunt.db import Database
from jobhunt.models import Job, Source
from jobhunt.web import BlockedError

ATS = Source("fake", "Acme", "acme")
FEED = Source("feed", "Feed", "feed")


class RecordingNotifier:
    def __init__(self):
        self.jobs, self.texts = [], []

    def send_job(self, job):
        self.jobs.append(job["title"])

    def send_text(self, text):
        self.texts.append(text)


@pytest.fixture
def world(monkeypatch):
    """Two fake adapters whose listings each test controls."""
    listings = {ATS: [], FEED: []}
    fake = SimpleNamespace(fetch_jobs=lambda source: list(listings[source]))
    monkeypatch.setattr(pipeline, "ADAPTERS", {"fake": fake, "feed": fake})
    monkeypatch.setattr(pipeline, "SUMMARY_HOUR", 24)  # never send the daily summary in tests
    db, notifier = Database(":memory:"), RecordingNotifier()

    def run():
        pipeline.run(db, [ATS, FEED], load_filters(), notifier, UTC)

    return SimpleNamespace(listings=listings, db=db, notifier=notifier, run=run)


def posting(n: int, title: str = "Software Engineer Intern", url: str | None = None) -> Job:
    return Job(
        key=f"fake:{n}",
        url=url or f"https://jobs.example.com/{n}",
        company="Acme",
        title=title,
        location="Toronto, ON",
        description="",
    )


def test_first_poll_seeds_without_notifying(world):
    world.listings[ATS] = [posting(1), posting(2)]
    world.run()
    assert world.notifier.jobs == []


def test_new_relevant_job_notifies_once(world):
    world.listings[ATS] = [posting(1)]
    world.run()
    world.listings[ATS] = [posting(1), posting(2, "Software Developer Co-op"), posting(3, "Software Engineer, New Grad")]
    world.run()
    world.run()
    assert world.notifier.jobs == ["Software Developer Co-op"]


def test_same_job_from_backfill_is_not_renotified(world):
    world.run()  # seed both sources while empty
    world.listings[ATS] = [posting(1, url="https://job-boards.greenhouse.io/acme/jobs/1")]
    world.run()
    # The backfill finds the same posting later under a different key; the URL still matches.
    world.listings[FEED] = [posting(99, url="https://job-boards.greenhouse.io/acme/jobs/1")]
    world.run()
    assert world.notifier.jobs == ["Software Engineer Intern"]


def test_failing_source_does_not_block_others(world, monkeypatch):
    def fetch(source):
        if source is ATS:
            raise ConnectionError("down")
        return list(world.listings[source])

    monkeypatch.setattr(
        pipeline, "ADAPTERS", {"fake": SimpleNamespace(fetch_jobs=fetch), "feed": SimpleNamespace(fetch_jobs=fetch)}
    )
    world.run()
    world.listings[FEED] = [posting(5)]
    world.run()
    assert world.notifier.jobs == ["Software Engineer Intern"]
    assert world.db.failing_sources() == [ATS.id]


def test_failed_notification_is_retried(world):
    world.run()
    world.listings[ATS] = [posting(1)]
    sent = world.notifier.send_job
    world.notifier.send_job = lambda job: (_ for _ in ()).throw(RuntimeError("discord down"))
    world.run()
    world.notifier.send_job = sent
    world.run()
    assert world.notifier.jobs == ["Software Engineer Intern"]


def test_undeliverable_notifications_fail_the_run(world):
    world.run()
    world.listings[ATS] = [posting(1)]
    world.notifier.send_job = lambda job: (_ for _ in ()).throw(RuntimeError("webhook deleted"))
    assert pipeline.run(world.db, [ATS, FEED], load_filters(), world.notifier, UTC) is False


def test_empty_boards_are_reported(world):
    world.listings[FEED] = [posting(1)]
    world.run()
    assert world.db.empty_sources() == [ATS.id]


def test_slow_sources_wait_between_polls(world, monkeypatch):
    calls = []
    slow = SimpleNamespace(POLL_EVERY=timedelta(minutes=15), fetch_jobs=lambda source: calls.append(source) or [])
    monkeypatch.setattr(pipeline, "ADAPTERS", {"fake": slow, "feed": slow})
    world.run()
    world.run()
    assert calls == [ATS, FEED]  # the second run was within 15 minutes, so nothing was fetched


def test_blocked_sources_back_off_and_skip_outage_alerts(world, monkeypatch):
    calls = []

    def fetch(source):
        calls.append(source)
        if source is ATS:
            raise BlockedError("Blocked by Cloudflare anti-bot challenge (HTTP 429)")
        return []

    monkeypatch.setattr(pipeline, "ADAPTERS", {"fake": SimpleNamespace(fetch_jobs=fetch), "feed": SimpleNamespace(fetch_jobs=fetch)})
    monkeypatch.setattr(pipeline, "ALERT_AFTER", timedelta(seconds=-1))
    world.run()
    world.run()  # ATS should be backed off and not polled again immediately
    assert calls.count(ATS) == 1
    assert world.db.blocked_sources() == [ATS.id]
    assert world.db.failing_sources() == []
    assert world.notifier.texts == []


def test_recovery_requires_consecutive_successes_and_still_notifies_jobs(world, monkeypatch):
    failing = True

    def fetch(source):
        if source is ATS and failing:
            raise ConnectionError("down")
        return list(world.listings[source])

    monkeypatch.setattr(pipeline, "ADAPTERS", {"fake": SimpleNamespace(fetch_jobs=fetch), "feed": SimpleNamespace(fetch_jobs=fetch)})
    monkeypatch.setattr(pipeline, "ALERT_AFTER", timedelta(seconds=-1))
    world.run()  # seed FEED, fail & alert ATS
    assert len(world.notifier.texts) == 1 and "⚠️" in world.notifier.texts[0]

    # One lucky success ingests/seeds ATS without prematurely announcing recovery.
    failing = False
    world.listings[ATS] = [posting(1)]
    world.run()
    assert len(world.notifier.texts) == 1

    # Second consecutive success delivers new jobs AND announces recovery.
    world.listings[ATS] = [posting(1), posting(2, "Backend Engineer Intern")]
    world.run()
    assert world.notifier.jobs == ["Backend Engineer Intern"]
    assert any("✅" in t and ATS.id in t for t in world.notifier.texts)


def test_location_filter_skips_unnecessary_detail_fetches(world, monkeypatch):
    loaded = []
    adapter = SimpleNamespace(
        fetch_jobs=lambda source: list(world.listings[source]),
        load_details=lambda job: loaded.append(job.key),
    )
    monkeypatch.setattr(pipeline, "ADAPTERS", {"fake": adapter, "feed": adapter})
    world.run()  # seed
    world.listings[ATS] = [
        Job(key="fake:1", url="https://jobs.example.com/1", company="Acme", title="Software Engineer Intern", location="London, UK"),
        Job(key="fake:2", url="https://jobs.example.com/2", company="Acme", title="Software Engineer Intern", location="Toronto, ON"),
    ]
    world.run()
    assert loaded == ["fake:2"]
