from types import SimpleNamespace

import pytest

from jobhunt import web


def _fake_response(status_code: int, headers: dict | None = None, payload: dict | None = None):
    def raise_for_status():
        if status_code >= 400:
            raise web.requests.HTTPError(f"HTTP {status_code}")

    return SimpleNamespace(
        status_code=status_code,
        headers=headers or {},
        json=lambda: payload or {},
        raise_for_status=raise_for_status,
    )


def test_cloudflare_challenge_fails_fast_without_retrying(monkeypatch):
    calls = 0

    def request(method, url, **kwargs):
        nonlocal calls
        calls += 1
        return _fake_response(429, headers={"Cf-Mitigated": "challenge"})

    monkeypatch.setattr(web, "_session", lambda: SimpleNamespace(request=request))
    with pytest.raises(web.BlockedError):
        web.post_json("https://cibc.wd3.myworkdayjobs.com/wday/cxs/cibc/search/jobs", {})
    assert calls == 1


def test_plain_rate_limit_retries_and_succeeds(monkeypatch):
    responses = [
        _fake_response(429, headers={"Retry-After": "0"}),
        _fake_response(200, payload={"ok": True}),
    ]
    monkeypatch.setattr(web, "_session", lambda: SimpleNamespace(request=lambda m, u, **kw: responses.pop(0)))
    assert web.get_json("https://example.com/jobs") == {"ok": True}
