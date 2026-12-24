"""Shared template resolution for workflow nodes."""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from app.services.egress import BlockedRequestError


def resolve_template(
    template: str,
    context: dict[str, Any],
    transform: Callable[[str, re.Match[str]], str] | None = None,
) -> str:
    """Resolve {dotted.path} placeholders in a template string.

    Supports arbitrary nesting depth: {trigger.body.url}, {step1.parsed.score}, etc.
    `transform` is applied to each substituted value, never to the template itself.
    """

    def _resolve(match: re.Match[str]) -> str:
        path = match.group(1)
        parts = path.split(".")
        current: Any = context
        for part in parts:
            if isinstance(current, dict):
                current = current.get(part)
            else:
                return match.group(0)  # Can't resolve, leave placeholder
        if current is None:
            return match.group(0)
        value = str(current)
        return transform(value, match) if transform else value

    return re.sub(r"\{([a-zA-Z_][a-zA-Z0-9_.]*)\}", _resolve, template)


def _encode_url_value(value: str, match: re.Match[str]) -> str:
    # A placeholder at the very start supplies the base URL; the egress check covers it.
    if match.start() == 0:
        return value
    if value in (".", ".."):
        raise BlockedRequestError("Blocked: a URL placeholder resolved to a dot segment")
    return quote(value, safe="")


def resolve_url(template: str, context: dict[str, Any]) -> str:
    """Resolve a URL template. Values after the start are percent-encoded."""
    return resolve_template(template, context, _encode_url_value)


def _check_header_value(value: str, match: re.Match[str]) -> str:
    if any(c in value for c in "\r\n\0"):
        raise BlockedRequestError("Blocked: a header placeholder contains a line break or NUL")
    return value


def resolve_header(template: str, context: dict[str, Any]) -> str:
    """Resolve a header value template, refusing values that could start a new header."""
    return resolve_template(template, context, _check_header_value)
