"""HTTP request node for calling external APIs."""
from __future__ import annotations

import asyncio
import json
import math
from typing import Any

import httpx

from app.config import settings
from app.services.egress import BlockedRequestError, checked_addresses
from app.services.template import resolve_header, resolve_url
from app.services.template import resolve_template as _resolve_template


class ResponseRefusedError(Exception):
    """The response is larger than the cap, or compressed so its size cannot be trusted."""


def _timeout(requested: Any) -> float:
    """Return the requested timeout in seconds, never above the configured maximum."""
    maximum = settings.http_max_timeout_seconds
    if isinstance(requested, (int, float)) and math.isfinite(requested) and requested > 0:
        return min(float(requested), maximum)
    return maximum


async def _read_capped(response: httpx.Response) -> bytes:
    limit = settings.http_max_response_bytes
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise ResponseRefusedError("Refused a compressed response (identity was requested)")
    content = bytearray()
    async for chunk in response.aiter_bytes():
        content += chunk
        if len(content) > limit:
            raise ResponseRefusedError(f"Response is larger than {limit} bytes")
    return bytes(content)


def _decode(response: httpx.Response, content: bytes) -> Any:
    try:
        return json.loads(content)  # detects UTF-8, UTF-16 and UTF-32, with or without a BOM
    except ValueError:
        pass
    try:
        text = content.decode(response.charset_encoding or "utf-8", errors="replace")
    except LookupError:  # the server named a charset Python does not know
        text = content.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except ValueError:
        return text


async def _send(
    client: httpx.AsyncClient,
    method: str,
    url: httpx.URL,
    addresses: list[str] | None,
    headers: dict[str, str],
    timeout: float,
    deadline: float,
    **request_options: Any,
) -> httpx.Response:
    """Send to one of the checked addresses, so a second DNS lookup cannot swap the target.

    The original hostname is kept for the Host header and for TLS verification.
    """
    targets: list[str | None] = [*addresses] if addresses else [None]
    for index, address in enumerate(targets):
        target, extensions, sent_headers = url, {}, dict(headers)
        if address is not None:
            target = url.copy_with(host=address)
            sent_headers["Host"] = url.netloc.decode("ascii")
            extensions["sni_hostname"] = url.raw_host.decode("ascii")
        # An address that is not the last gets half of the time left to connect, so one
        # that never answers leaves time for the next, and a slow host still connects
        # however many addresses it has. The caller's deadline bounds the total.
        connect = timeout
        if index < len(targets) - 1:
            connect = max(deadline - asyncio.get_running_loop().time(), 0.0) / 2
        request = client.build_request(
            method=method,
            url=target,
            headers=sent_headers,
            extensions=extensions,
            timeout=httpx.Timeout(timeout, connect=connect),
            **request_options,
        )
        try:
            # Redirects are never followed: a 3xx is handed back to the workflow.
            return await client.send(request, stream=True, follow_redirects=False)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if index == len(targets) - 1:
                raise
    raise AssertionError("unreachable: targets is never empty")


class HTTPNode:
    """Makes HTTP requests to external APIs."""

    node_type = "http"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def execute(self, config: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        """Execute an HTTP request.

        Config keys:
            url: target URL (supports template placeholders)
            method: HTTP method (default: GET)
            headers: optional headers dict
            body: optional request body (supports template placeholders)
            timeout: seconds, capped at HTTP_MAX_TIMEOUT_SECONDS

        Returns dict with 'status_code', 'body', 'headers'. A connection error or
        timeout gives status_code 0. A blocked URL or a refused response raises,
        which fails the step.
        """
        try:
            url = httpx.URL(resolve_url(config.get("url", ""), context))
        except httpx.InvalidURL as e:
            raise BlockedRequestError(f"Blocked: invalid URL ({e})") from e
        method = config.get("method", "GET").upper()
        body = config.get("body")
        timeout = _timeout(config.get("timeout"))

        if isinstance(body, str):
            body = _resolve_template(body, context)

        headers = {
            k: resolve_header(str(v), context)
            for k, v in config.get("headers", {}).items()
            if k.lower() not in ("host", "accept-encoding")
        }
        headers["Accept-Encoding"] = "identity"

        # trust_env=False: a proxy would resolve names itself and skip the address check.
        client = self._client or httpx.AsyncClient(trust_env=False)
        should_close = self._client is None

        try:
            deadline = asyncio.get_running_loop().time() + timeout
            async with asyncio.timeout_at(deadline):
                addresses = await checked_addresses(url)
                response = await _send(
                    client,
                    method,
                    url,
                    addresses,
                    headers,
                    timeout,
                    deadline,
                    content=body if isinstance(body, str) else None,
                    json=body if isinstance(body, dict) else None,
                )
                try:
                    content = await _read_capped(response)
                finally:
                    await response.aclose()

            return {
                "status_code": response.status_code,
                "body": _decode(response, content),
                "headers": dict(response.headers),
            }
        except TimeoutError:
            return _failed(f"Request timed out after {timeout:g} seconds")
        except (httpx.HTTPError, OSError) as e:
            return _failed(str(e))
        finally:
            if should_close:
                await client.aclose()


def _failed(error: str) -> dict[str, Any]:
    return {"status_code": 0, "body": "", "error": error, "headers": {}}
