"""Notifications: a Discord webhook when configured, otherwise printed to the console (handy locally)."""

import logging
import os
import re
import sqlite3
import time
from datetime import UTC, datetime

import requests

log = logging.getLogger(__name__)

SUPPRESS_EMBEDS = 1 << 2  # no link previews
MAX_MESSAGE_LEN = 2000


def from_env() -> "Discord | Console":
    if url := os.getenv("DISCORD_WEBHOOK_URL"):
        return Discord(url, status_webhook_url=os.getenv("DISCORD_STATUS_WEBHOOK_URL") or None)
    if os.getenv("GITHUB_ACTIONS"):
        # Printing in CI would mark jobs as notified without anyone seeing them.
        raise SystemExit("Set the DISCORD_WEBHOOK_URL repository secret.")
    log.info("DISCORD_WEBHOOK_URL not set; printing notifications instead")
    return Console()


def format_job(job: sqlite3.Row) -> str:
    """🟢 = early-career title, 🟡 = possible fit. Both notify; the icon is just a label."""
    icon = "🟢" if job["early_career"] else "🟡"
    lines = [f"{icon} **{_escape(job['company'])}** · [{_escape(job['title'])}](<{job['url']}>)"]
    details = []
    if job["location"]:
        details.append(f"📍 {_escape(_truncate(job['location'], 120))}")
    found_via = job["source"].split(":")[0]
    details.append(
        f"🕒 posted {_age(job['published_at'])} ago · {found_via}" if job["published_at"] else f"🕒 via {found_via}"
    )
    lines.append("  ".join(details))
    if job["reason"]:
        lines.append(f"📝 {_escape(job['reason'])}")
    return "\n".join(lines)


class Console:
    def send_job(self, job: sqlite3.Row) -> None:
        print(f"\n{format_job(job)}")

    def send_text(self, text: str) -> None:
        print(f"\n{text}")


class Discord:
    SEND_INTERVAL = 2.1  # webhooks allow about 30 messages a minute per channel

    def __init__(self, webhook_url: str, status_webhook_url: str | None = None):
        self.webhook_url = webhook_url
        self.status_webhook_url = status_webhook_url or webhook_url
        self._last_sent: dict[str, float] = {}

    def send_job(self, job: sqlite3.Row) -> None:
        self._post(self.webhook_url, format_job(job), SUPPRESS_EMBEDS)

    def send_text(self, text: str) -> None:
        for chunk in _split_chunks(text, MAX_MESSAGE_LEN):
            self._post(self.status_webhook_url, chunk, SUPPRESS_EMBEDS)

    def _post(self, url: str, content: str, flags: int) -> None:
        body = {"content": content[:MAX_MESSAGE_LEN], "flags": flags, "allowed_mentions": {"parse": []}}
        for _ in range(3):
            last_sent = self._last_sent.get(url)
            if last_sent is not None and self.SEND_INTERVAL > 0:
                if (wait := self.SEND_INTERVAL - (time.monotonic() - last_sent)) > 0:
                    time.sleep(wait)
            try:
                response = requests.post(url, json=body, timeout=30)
            except requests.RequestException as error:
                # Don't let the exception text (which includes the secret webhook URL) reach the logs.
                raise RuntimeError(f"Discord webhook failed: {type(error).__name__}") from None
            self._last_sent[url] = time.monotonic()
            if response.status_code == 429:
                try:
                    delay = float(response.json().get("retry_after", 5))
                except (ValueError, TypeError):
                    delay = 5.0
                time.sleep(delay)
                continue
            if response.ok:
                return
            raise RuntimeError(f"Discord webhook failed: HTTP {response.status_code} {response.text[:200]}")
        raise RuntimeError("Discord webhook failed: still rate limited")


def _split_chunks(text: str, limit: int) -> list[str]:
    """Split long notifications on line boundaries so Discord's 2000-char cap doesn't silently truncate them."""
    if len(text) <= limit:
        return [text]
    chunks, current = [], ""
    for line in text.splitlines():
        line = line[:limit]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def _escape(text: str) -> str:
    return re.sub(r"([\\*_~`|\[\]])", r"\\\1", text)


def _age(iso: str) -> str:
    minutes = int((datetime.now(UTC) - datetime.fromisoformat(iso)).total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 0)}m"
    if minutes < 48 * 60:
        return f"{minutes // 60}h"
    return f"{minutes // (24 * 60)}d"


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
