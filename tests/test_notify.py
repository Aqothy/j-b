from types import SimpleNamespace

from jobhunt import notify
from jobhunt.db import Database
from jobhunt.models import Job


def pending_job(title="Software Engineer, New Grad", company="Acme", early_career=True):
    db = Database(":memory:")
    job = Job(key="k", url="https://jobs.example.com/1", company=company, title=title, location="Toronto, ON")
    db.add_job(job, "greenhouse:acme", "pending", "🇨🇦", early_career=early_career)
    return db.pending()[0]


def test_format_job():
    text = notify.format_job(pending_job())
    assert text.startswith("🟢 **Acme** · [Software Engineer, New Grad](<https://jobs.example.com/1>)")
    assert "📍 Toronto, ON" in text and "📝 🇨🇦" in text


def test_format_job_escapes_markdown():
    text = notify.format_job(pending_job(title="Engineer [C++] *Remote*", company="R_D"))
    assert "**R\\_D**" in text and "[Engineer \\[C++\\] \\*Remote\\*]" in text


def test_every_job_notifies_and_rate_limits_are_retried(monkeypatch):
    responses = [
        SimpleNamespace(status_code=429, ok=False, json=lambda: {"retry_after": 0}),
        SimpleNamespace(status_code=204, ok=True),
    ]
    sent = []

    def post(url, json, timeout):
        sent.append(json)
        return responses.pop(0)

    monkeypatch.setattr(notify.requests, "post", post)
    monkeypatch.setattr(notify.Discord, "SEND_INTERVAL", 0)
    notify.Discord("https://discord.test/webhook").send_job(pending_job(early_career=False))
    assert len(sent) == 2
    assert sent[-1]["flags"] == notify.SUPPRESS_EMBEDS  # possible fits notify too
    assert sent[-1]["allowed_mentions"] == {"parse": []}


def test_long_text_is_split_on_newlines(monkeypatch):
    sent = []
    monkeypatch.setattr(notify.requests, "post", lambda url, json, timeout: sent.append(json["content"]) or SimpleNamespace(status_code=204, ok=True))
    monkeypatch.setattr(notify.Discord, "SEND_INTERVAL", 0)
    lines = [f"- source-{i:03d}: " + "x" * 90 for i in range(30)]
    notify.Discord("https://discord.test/webhook").send_text("\n".join(lines))
    assert len(sent) == 2
    assert all(len(chunk) <= notify.MAX_MESSAGE_LEN for chunk in sent)
    assert "\n".join(sent) == "\n".join(lines)


def test_status_webhook_routes_text_separately(monkeypatch):
    urls = []
    monkeypatch.setattr(
        notify.requests,
        "post",
        lambda url, json, timeout: urls.append(url) or SimpleNamespace(status_code=204, ok=True),
    )
    monkeypatch.setattr(notify.Discord, "SEND_INTERVAL", 0)
    notifier = notify.Discord("https://discord.test/jobs", status_webhook_url="https://discord.test/status")
    notifier.send_job(pending_job())
    notifier.send_text("📊 Daily summary")
    assert urls == ["https://discord.test/jobs", "https://discord.test/status"]


def test_from_env_uses_status_webhook_when_set(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.test/jobs")
    monkeypatch.setenv("DISCORD_STATUS_WEBHOOK_URL", "https://discord.test/status")
    notifier = notify.from_env()
    assert isinstance(notifier, notify.Discord)
    assert notifier.webhook_url == "https://discord.test/jobs"
    assert notifier.status_webhook_url == "https://discord.test/status"

    monkeypatch.setenv("DISCORD_STATUS_WEBHOOK_URL", "")
    fallback = notify.from_env()
    assert isinstance(fallback, notify.Discord)
    assert fallback.status_webhook_url == "https://discord.test/jobs"
