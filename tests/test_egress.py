"""The http node only reaches public addresses or hosts the operator allowlisted."""
from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app.config import settings
from app.services.nodes.http import HTTPNode


class Recorder:
    """Mock transport handler that remembers every request it was asked to send."""

    def __init__(self, respond=lambda request: httpx.Response(200, json={})) -> None:
        self.requests: list[httpx.Request] = []
        self._respond = respond

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._respond(request)


async def run(recorder, config, context=None, **client_options):
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder), **client_options)
    return await HTTPNode(client=client).execute(config, context or {})


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/x",
        "gopher://example.com/x",
        "example.com/no-scheme",
        "http://127.0.0.1/",
        "http://10.0.0.5/",
        "http://172.16.3.4/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/",
        "http://168.63.129.16/",
        "http://0.0.0.0/",
        "http://224.0.0.1/",
        "http://240.0.0.1/",
        "http://[::1]/",
        "http://[fe80::1]/",
        "http://[fd00:ec2::254]/",
        "http://[fec0::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[64:ff9b::a9fe:a9fe]/",
        "http://[2002:7f00:1::]/",
    ],
)
async def test_blocked_targets_are_never_requested(dns, url):
    recorder = Recorder()
    with pytest.raises(Exception, match="(?i)blocked"):
        await run(recorder, {"url": url})
    assert recorder.requests == []


@pytest.mark.parametrize("addresses", [["127.0.0.1"], ["93.184.215.14", "10.0.0.1"]])
async def test_hostname_resolving_to_a_private_address_is_blocked(dns, addresses):
    dns["sneaky.test"] = addresses
    recorder = Recorder()
    with pytest.raises(Exception, match="(?i)blocked"):
        await run(recorder, {"url": "http://sneaky.test/"})
    assert recorder.requests == []


async def test_connects_to_the_address_that_was_checked(dns):
    recorder = Recorder()
    await run(recorder, {"url": "https://example.com:8443/a?b=1", "headers": {"Host": "evil.test"}})
    request = recorder.requests[0]
    assert str(request.url) == "https://93.184.215.14:8443/a?b=1"
    assert request.headers["host"] == "example.com:8443"
    assert request.extensions["sni_hostname"] == "example.com"


async def test_next_checked_address_is_tried_when_one_refuses(dns):
    dns["two.test"] = ["93.184.215.14", "93.184.215.15"]

    def respond(request):
        if request.url.host == "93.184.215.14":
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={})

    assert (await run(Recorder(respond), {"url": "http://two.test/"}))["status_code"] == 200


@pytest.mark.parametrize("dead", [1, 2])
async def test_next_checked_address_is_tried_when_one_never_answers(dns, dead):
    addresses = [f"93.184.215.{n}" for n in range(14, 15 + dead)]
    dns["silent.test"] = addresses

    async def respond(request):
        if request.url.host != addresses[-1]:
            await asyncio.sleep(request.extensions["timeout"]["connect"])
            raise httpx.ConnectTimeout("no answer")
        return httpx.Response(200, json={})

    result = await run(respond, {"url": "http://silent.test/", "timeout": 0.6})
    assert result["status_code"] == 200


async def test_a_single_address_gets_the_whole_timeout_to_connect(dns):
    recorder = Recorder()
    await run(recorder, {"url": "http://example.com/", "timeout": 7})
    assert recorder.requests[0].extensions["timeout"]["connect"] == 7


async def test_a_slow_host_with_many_addresses_still_connects(dns):
    dns["slow.test"] = [f"93.184.215.{n}" for n in range(14, 22)]
    needed = 0.2  # seconds to connect: more than an eighth of the timeout, under half

    async def respond(request):
        allowed = request.extensions["timeout"]["connect"]
        await asyncio.sleep(min(allowed, needed))
        if allowed < needed:
            raise httpx.ConnectTimeout("too slow")
        return httpx.Response(200, json={})

    result = await run(respond, {"url": "http://slow.test/", "timeout": 1})
    assert result["status_code"] == 200


async def test_addresses_that_never_answer_stay_within_the_timeout(dns):
    dns["dead.test"] = [f"93.184.215.{n}" for n in range(14, 22)]

    async def respond(request):
        await asyncio.sleep(request.extensions["timeout"]["connect"])
        raise httpx.ConnectTimeout("no answer")

    started = time.monotonic()
    result = await run(respond, {"url": "http://dead.test/", "timeout": 0.4})
    assert result["status_code"] == 0
    assert time.monotonic() - started < 1.0


@pytest.mark.parametrize("entry", ["localhost:8000", "localhost"])
async def test_allowlisted_host_is_reached(dns, monkeypatch, entry):
    monkeypatch.setattr(settings, "http_allowed_hosts", [entry])
    recorder = Recorder()
    result = await run(recorder, {"url": "http://localhost:8000/health"})
    assert result["status_code"] == 200
    assert recorder.requests[0].url.host == "localhost"


async def test_allowlist_port_is_exact(dns, monkeypatch):
    monkeypatch.setattr(settings, "http_allowed_hosts", ["localhost:8000"])
    dns["localhost"] = ["127.0.0.1"]
    with pytest.raises(Exception, match="(?i)blocked"):
        await run(Recorder(), {"url": "http://localhost:6379/"})


async def test_redirects_are_returned_not_followed(dns):
    recorder = Recorder(
        lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/"})
    )
    result = await run(recorder, {"url": "http://example.com/"}, follow_redirects=True)
    assert result["status_code"] == 302
    assert len(recorder.requests) == 1


@pytest.mark.parametrize(
    ("encoding", "content_type"),
    [
        ("utf-8", "application/json"),
        ("utf-8-sig", "application/json"),
        ("utf-16", "application/json"),
        ("utf-8", "application/json; charset=iso-8859-1"),
        ("iso-8859-1", "application/json; charset=iso-8859-1"),
        ("utf-8", "application/json; charset=not-a-charset"),
    ],
)
async def test_json_is_parsed_whatever_its_encoding(dns, encoding, content_type):
    content = '{"score": 9, "name": "Zoë"}'.encode(encoding)
    recorder = Recorder(
        lambda r: httpx.Response(200, content=content, headers={"content-type": content_type})
    )
    result = await run(recorder, {"url": "http://example.com/"})
    assert result["body"] == {"score": 9, "name": "Zoë"}


async def test_text_that_is_not_json_uses_the_declared_charset(dns):
    recorder = Recorder(
        lambda r: httpx.Response(
            200,
            content="Zoë".encode("iso-8859-1"),
            headers={"content-type": "text/plain; charset=iso-8859-1"},
        )
    )
    assert (await run(recorder, {"url": "http://example.com/"}))["body"] == "Zoë"


async def test_oversized_response_fails_the_step(dns, monkeypatch):
    monkeypatch.setattr(settings, "http_max_response_bytes", 10)
    recorder = Recorder(lambda r: httpx.Response(200, content=b"x" * 11))
    with pytest.raises(Exception, match="10 bytes"):
        await run(recorder, {"url": "http://example.com/"})


async def test_compressed_response_is_refused(dns):
    recorder = Recorder(
        lambda r: httpx.Response(
            200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"\x1f\x8b")
        )
    )
    with pytest.raises(Exception, match="(?i)compressed"):
        await run(recorder, {"url": "http://example.com/"})
    assert recorder.requests[0].headers["accept-encoding"] == "identity"


@pytest.mark.parametrize("requested", [600, None, 0, -1, "soon"])
async def test_timeout_is_capped(dns, monkeypatch, requested):
    monkeypatch.setattr(settings, "http_max_timeout_seconds", 7.0)
    recorder = Recorder()
    await run(recorder, {"url": "http://example.com/", "timeout": requested})
    assert recorder.requests[0].extensions["timeout"]["read"] == 7.0


async def test_slow_response_hits_the_total_deadline(dns, monkeypatch):
    monkeypatch.setattr(settings, "http_max_timeout_seconds", 0.05)

    async def slow(request):
        await asyncio.sleep(5)
        return httpx.Response(200)

    result = await run(slow, {"url": "http://example.com/"})
    assert result["status_code"] == 0
    assert "timed out" in result["error"]


async def test_placeholder_cannot_change_host_path_or_query(dns):
    recorder = Recorder()
    await run(
        recorder,
        {"url": "http://example.com/users/{trigger.body.id}?limit=1"},
        {"trigger": {"body": {"id": "../admin?all=1#@evil.test/"}}},
    )
    assert recorder.requests[0].url.raw_path == (
        b"/users/..%2Fadmin%3Fall%3D1%23%40evil.test%2F?limit=1"
    )


async def test_dot_segment_placeholder_is_rejected(dns):
    with pytest.raises(Exception, match="(?i)blocked"):
        await run(
            Recorder(),
            {"url": "http://example.com/users/{trigger.body.id}/keys"},
            {"trigger": {"body": {"id": ".."}}},
        )


@pytest.mark.parametrize("value", ["a\r\nX-Admin: 1", "a\nb", "a\x00b"])
async def test_placeholder_cannot_inject_a_header(dns, value):
    recorder = Recorder()
    with pytest.raises(Exception, match="(?i)header"):
        await run(
            recorder,
            {"url": "http://example.com/", "headers": {"X-Name": "{trigger.body.name}"}},
            {"trigger": {"body": {"name": value}}},
        )
    assert recorder.requests == []
