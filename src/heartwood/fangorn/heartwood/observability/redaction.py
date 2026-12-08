"""Credential scrubbing for everything the platform writes to its logs.

Log lines and spans carry text the platform does not author: a script's
traceback, an upstream's error body, a presigned URL an HTTP client echoes. Any
of these can hold a credential, so the log sinks and the span exporter
(:class:`~fangorn.heartwood.observability.redacting_exporter.RedactingSpanExporter`)
pass every line through :func:`redact` rather than trusting each call site to
leave secrets out.

The patterns are structural, not a list of known values: a JWT, an
``Authorization: Bearer`` value, an AWS access key id, and the value of any
secret-named key (``password=``, ``"api_key": ``, ``X-Amz-Signature=``...).
"""

import re
from typing import Any

REDACTED = "<redacted>"

_SECRET_KEY = (
    r"(?:password|passwd|secret|client[_-]?secret|api[_-]?key|apikey"
    r"|(?:access|refresh|id|session|auth|bearer)token|[_-]token|(?<![\w-])token"
    r"|authorization|cookie|set-cookie"
    r"|x-amz-security-token|x-amz-signature|x-amz-credential|signature"
    r"|awsaccesskeyid|secret[_-]?access[_-]?key|private[_-]?key)"
)

_SECRET_KEY_NAME = re.compile(rf"(?i)^[\w-]*{_SECRET_KEY}$")

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*"), REDACTED),
    (
        re.compile(
            r"(?i)((?<![\w-])(?:set-)?cookie[\"']?\s*[:=]\s*[\"']?)"
            r"(?!<redacted>)([^\r\n\"']+)"
        ),
        rf"\1{REDACTED}",
    ),
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), rf"\1 {REDACTED}"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), REDACTED),
    (
        re.compile(
            rf"(?i)({_SECRET_KEY}[\"']?\s*[:=]\s*[\"']?)"
            r"(?!<redacted>)([^\s\"'&,;}\]]+)"
        ),
        rf"\1{REDACTED}",
    ),
)


def redact(text: str) -> str:
    """Return ``text`` with every recognisable credential replaced.

    Args:
        text: A log message, rendered traceback, or any other loggable text.

    Returns:
        The text with credentials replaced by ``<redacted>``.
    """
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_value(value: Any) -> Any:
    """Redact every string inside a JSON-shaped value.

    Args:
        value: A string, or a dict/list/tuple nesting of strings and scalars.

    Returns:
        The same shape with each string passed through :func:`redact` and
        the value of every secret-named key replaced outright.
    """
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {
            key: REDACTED
            if isinstance(key, str) and _SECRET_KEY_NAME.match(key)
            else redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_value(item) for item in value]
    return value
