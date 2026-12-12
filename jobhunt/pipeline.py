"""One polling run: fetch every source, dedupe, filter, notify, and report on health."""

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, tzinfo

from jobhunt.db import Database
from jobhunt.filters import Filters, Verdict
from jobhunt.models import Job, Source
from jobhunt.notify import Console, Discord
from jobhunt.sources import ADAPTERS
from jobhunt.web import BlockedError

log = logging.getLogger(__name__)

WORKERS = 16
DETAIL_WORKERS = 8
MAX_NOTIFICATIONS_PER_RUN = 40  # a safety valve; the rest go out next run
ALERT_AFTER = timedelta(hours=3)
BLOCKED_RETRY_EVERY = timedelta(hours=2)  # back off anti-bot challenged sources instead of hammering them
FAILING_BACKOFF_AFTER = 3  # consecutive failures before backing off non-blocked failing sources
FAILING_RETRY_EVERY = timedelta(hours=1)
RECOVERY_SUCCESSES = 2  # consecutive successes before announcing recovery (stops flap spam)
SUMMARY_HOUR = 9  # local time of the daily summary


def run(db: Database, sources: list[Source], filters: Filters, notifier: Discord | Console, tz: tzinfo) -> bool:
    """Returns False if notifications couldn't be sent, so the caller can fail loudly (Discord can't alert about itself)."""
    due = [s for s in sources if _is_due(db, s)]
    results = _fetch_all(due)
    known_keys, known_urls = db.identities()
    recovered: list[str] = []
    # Sources are in ADAPTERS order, so direct ATS sources claim a job before a backfill feed sees it.
    for source in due:
        result = results[source]
        if isinstance(result, Exception):
            is_blocked = isinstance(result, BlockedError)
            log.warning("%s %s: %s", source.id, "blocked" if is_blocked else "failed", result)
            db.record_failure(source.id, f"{type(result).__name__}: {result}", blocked=is_blocked)
            continue
        try:
            _ingest(db, source, result, filters, known_keys, known_urls)
        except Exception as error:
            db.conn.rollback()
            log.exception("%s: processing failed", source.id)
            db.record_failure(source.id, f"{type(error).__name__}: {error}")
            continue
        if db.record_success(source.id, len(result), recovery_threshold=RECOVERY_SUCCESSES):
            recovered.append(source.id)

    if recovered:
        msg = (
            f"✅ {recovered[0]} is working again"
            if len(recovered) == 1
            else "\n".join(["✅ Working again:", *(f"- {s}" for s in recovered)])
        )
        _guard("sending recovery notice", notifier.send_text, msg)

    delivered = _notify_pending(db, notifier)
    _guard("checking source health", _alert_failures, db, sources, notifier)
    _guard("sending the daily summary", _daily_summary, db, sources, notifier, tz)
    return delivered


def _is_due(db: Database, source: Source) -> bool:
    state = db.source_state(source.id)
    if state is None:
        return True
    now = datetime.now(UTC)
    if state["consecutive_failures"] > 0 and state["last_attempt_at"]:
        last_attempt = datetime.fromisoformat(state["last_attempt_at"])
        if state["blocked"]:
            return last_attempt <= now - BLOCKED_RETRY_EVERY
        if state["consecutive_failures"] >= FAILING_BACKOFF_AFTER:
            return last_attempt <= now - FAILING_RETRY_EVERY
        return True
    every = getattr(ADAPTERS[source.kind], "POLL_EVERY", None)
    last = state["last_success_at"]
    return not (every and last and datetime.fromisoformat(last) > now - every)


def _fetch_all(sources: list[Source]) -> dict[Source, list[Job] | Exception]:
    def fetch(source: Source) -> list[Job] | Exception:
        try:
            return ADAPTERS[source.kind].fetch_jobs(source)
        except Exception as error:  # one broken source must not affect the others
            return error

    with ThreadPoolExecutor(WORKERS) as pool:
        return dict(zip(sources, pool.map(fetch, sources)))


def _ingest(
    db: Database, source: Source, jobs: list[Job], filters: Filters, known_keys: set[str], known_urls: set[str]
) -> None:
    # The first successful poll of a source only records what's already listed, so adding a
    # company (or starting from an empty database) doesn't flood you with old postings.
    seeding = db.last_success(source.id) is None
    already_known, fresh = [], []
    batch_keys, batch_urls = set(), set()
    for job in jobs:
        if job.key in known_keys or job.url in known_urls or job.key in batch_keys or job.url in batch_urls:
            already_known.append(job)
            continue
        batch_keys.add(job.key)
        batch_urls.add(job.url)
        fresh.append(job)

    relevant = 0
    if seeding:
        for job in fresh:
            db.add_job(job, source.id, "seen")
    else:
        for job, verdict in zip(fresh, _assess_batch(fresh, source, filters)):
            relevant += verdict.keep
            status = "pending" if verdict.keep else "filtered"
            db.add_job(job, source.id, status, verdict.reason or " · ".join(verdict.notes), verdict.early_career)

    db.touch(already_known)
    db.commit()
    known_keys.update(batch_keys)
    known_urls.update(batch_urls)
    log.info(
        "%s: %d listed, %d new%s",
        source.id,
        len(jobs),
        len(fresh),
        " (seeded)" if seeding else f", {relevant} relevant",
    )


def _assess_batch(jobs: list[Job], source: Source, filters: Filters) -> list[Verdict]:
    """Filter cheaply first, then fetch details in parallel only for jobs that survive title + location."""
    prelim: list[Verdict | None] = []
    to_load: list[Job] = []
    adapter = ADAPTERS[source.kind]
    has_details = hasattr(adapter, "load_details")

    for job in jobs:
        if reason := filters.title_reason(job.title, job.internship) or filters.location_reason(job.location, job.title):
            prelim.append(Verdict(False, reason))
        else:
            prelim.append(None)
            if job.description is None and has_details:
                to_load.append(job)

    if to_load:
        def load(job: Job) -> None:
            try:
                adapter.load_details(job)
            except Exception as error:  # keep the job; it just won't get experience/location refinements
                log.warning("Couldn't load details for %s: %s", job.url, error)

        with ThreadPoolExecutor(min(DETAIL_WORKERS, len(to_load))) as pool:
            list(pool.map(load, to_load))

    return [verdict if verdict is not None else filters.assess(job) for job, verdict in zip(jobs, prelim)]


def _notify_pending(db: Database, notifier: Discord | Console) -> bool:
    for job in db.pending()[:MAX_NOTIFICATIONS_PER_RUN]:
        try:
            notifier.send_job(job)
        except Exception:
            log.exception("Sending notification failed; will retry next run")
            return False
        db.mark_notified(job["id"])
    return True


def _alert_failures(db: Database, sources: list[Source], notifier: Discord | Console) -> None:
    configured = {s.id for s in sources}
    rows = [row for row in db.failures_to_alert(ALERT_AFTER) if row["id"] in configured]
    if not rows:
        return
    if len(rows) == 1:
        row = rows[0]
        notifier.send_text(f"⚠️ {row['id']} has been failing since {row['failing_since']}\n{row['last_error']}")
        return
    lines = [f"⚠️ {len(rows)} sources have been failing:"]
    for row in rows:
        err = (row["last_error"] or "").splitlines()[0][:140]
        lines.append(f"- {row['id']} (since {row['failing_since']}): {err}")
    notifier.send_text("\n".join(lines))


def _daily_summary(db: Database, sources: list[Source], notifier: Discord | Console, tz: tzinfo) -> None:
    local_now = datetime.now(tz)
    today = local_now.date().isoformat()
    if local_now.hour < SUMMARY_HOUR or db.get_meta("summary_date") == today:
        return
    stats = db.stats_since((datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="seconds"))
    configured = {s.id for s in sources}
    failing = [s for s in db.failing_sources() if s in configured]
    blocked = [s for s in db.blocked_sources() if s in configured]
    empty = [s for s in db.empty_sources() if s in configured]
    status = f"{len(failing)} failing" + (f", {len(blocked)} anti-bot blocked" if blocked else "")
    lines = [
        "📊 Daily summary",
        f"Sources monitored: {len(sources)} ({status})",
        f"Last 24h: {stats['new']} new jobs, {stats['notified']} relevant ones sent",
    ]
    if failing:
        lines.append("Failing: " + ", ".join(failing))
    if blocked:
        lines.append("Blocked by anti-bot challenge (Cloudflare; retrying every 2h): " + ", ".join(blocked))
    if empty:
        lines.append(
            "Listing 0 jobs (fine if seasonal; check with `jobhunt check` if it persists): " + ", ".join(empty)
        )
    notifier.send_text("\n".join(lines))
    db.set_meta("summary_date", today)
    log.info("Pruned %d old jobs", db.prune())


def _guard(what: str, func, *args) -> None:
    try:
        func(*args)
    except Exception:
        log.exception("Failed %s", what)
