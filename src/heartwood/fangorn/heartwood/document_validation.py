"""Structural validation for agent-authored document artifacts.

The agent authors artifact content itself (report HTML, SVG, markdown, code) and
persists it via ``SaveArtifact``. Nothing re-generates the content if it is
malformed, so we validate the bytes at the persist boundary and return the
findings rather than silently storing broken markup.

HTML uses stdlib ``html.parser`` (no lxml/bs4 dependency). SVG is XML and this
runs on the shared xylem service over agent-authored (ultimately
user-influenced) markup, so it is parsed with ``defusedxml`` — the same secure
XML shim roots already standardizes on — to block entity-expansion ("billion
laughs") and external-entity (XXE) attacks.

Severity by type:

* **HTML** — lenient. Browsers render tag soup, so recoverable issues (a tag left
  open) are *warnings*, never blocking; only genuinely empty content or a
  persisted markdown code fence leaking into the document is an *error*.
* **SVG** — strict. SVG is XML and a browser refuses to render malformed XML, so
  a well-formedness failure is a blocking *error*.
* **markdown / code** — no structural grammar; only the empty-content guard.

Pure module (no MCP/ctx) — unit-testable without standing up the server.
"""

from __future__ import annotations

from html.parser import HTMLParser
from xml.parsers.expat import ExpatError

from defusedxml import DefusedXmlException
from defusedxml.minidom import parseString
from pydantic import BaseModel, Field

# Void elements are excluded from tag-balance accounting so an unclosed
# <br>/<img> isn't reported as a dangling open tag.
_VOID_HTML_TAGS = frozenset({
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
})

# A persisted enclosing markdown fence is the most common corruption: a model
# wraps its HTML in ```html … ``` and it reaches the iframe verbatim. The caller
# strips a genuine enclosing fence before validating; if a fence marker still
# opens the content, stripping missed it and the document is broken.
_FENCE_MARKER = "```"

# Upper bound on authored artifact bytes. Artifacts render in a sandboxed iframe;
# Anthropic's own Artifacts cap rendered size (16 MiB), and an unbounded persist
# is a cheap DoS / runaway-generation footgun. 10 MiB is generous for a
# self-contained report yet bounds the blast radius. Measured on UTF-8 bytes.
MAX_ARTIFACT_BYTES = 10 * 1024 * 1024

# A DOCTYPE / custom ENTITY declaration is the vector for entity-expansion
# ("billion laughs") and external-entity (XXE) attacks against the Expat-backed
# stdlib parser. Legitimate inline SVG for an artifact never needs either, so we
# reject them up front (stdlib-only; equivalent to what `defusedxml` guards).
_XML_DOCTYPE_MARKER = "<!DOCTYPE"
_XML_ENTITY_MARKER = "<!ENTITY"


class DocumentValidation(BaseModel):
    """Result of validating artifact content before persistence."""

    ok: bool = Field(
        description="True when the content has no blocking errors (warnings are OK)"
    )
    errors: list[str] = Field(
        default_factory=list,
        description="Blocking problems — the content should be fixed before use",
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="Non-blocking issues worth fixing (e.g. recoverable HTML)",
    )

    def summary(self) -> str:
        """One-line human/agent-facing summary of the outcome."""
        if self.errors:
            n_e, n_w = len(self.errors), len(self.warnings)
            return f"invalid: {n_e} error(s), {n_w} warning(s)"
        if self.warnings:
            return f"valid with {len(self.warnings)} warning(s)"
        return "valid"


class _TagBalanceParser(HTMLParser):
    """Track unclosed / stray-closed tags for lenient HTML warnings."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.warnings: list[str] = []

    def handle_starttag(self, tag: str, attrs: object) -> None:
        if tag not in _VOID_HTML_TAGS:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID_HTML_TAGS:
            return
        if tag in self.stack:
            # Close down to the matching tag (tolerate misnesting).
            while self.stack and self.stack.pop() != tag:
                pass
        else:
            self.warnings.append(f"stray closing </{tag}> with no open tag")


def validate_document(content: str, artifact_type: str) -> DocumentValidation:
    """Validate artifact content for its type.

    Args:
        content: The finished artifact bytes the agent authored.
        artifact_type: "html", "svg", "markdown", or "code".

    Returns:
        A :class:`DocumentValidation`. ``ok`` is False only for blocking errors;
        recoverable issues are warnings and leave ``ok`` True.
    """
    if not content.strip():
        return DocumentValidation(ok=False, errors=["Content is empty"])

    n_bytes = len(content.encode("utf-8"))
    if n_bytes > MAX_ARTIFACT_BYTES:
        mib = MAX_ARTIFACT_BYTES / (1024 * 1024)
        return DocumentValidation(
            ok=False,
            errors=[
                f"Content is {n_bytes / (1024 * 1024):.1f} MiB, over the "
                f"{mib:.0f} MiB artifact limit — reduce the content (e.g. put "
                "bulk data in a workspace dataset, not inline in the artifact)."
            ],
        )

    if artifact_type == "html":
        return _validate_html(content)
    if artifact_type == "svg":
        return _validate_svg(content)
    # markdown / code / anything else: only the empty + size guards above apply.
    return DocumentValidation(ok=True)


def _validate_html(content: str) -> DocumentValidation:
    """Lenient HTML check — a stray enclosing fence is the only blocking error."""
    errors: list[str] = []
    warnings: list[str] = []

    if content.lstrip().startswith(_FENCE_MARKER):
        errors.append(
            "Content starts with a ``` markdown code fence — remove the fence; "
            "persist raw HTML, not a fenced code block."
        )

    parser = _TagBalanceParser()
    try:
        parser.feed(content)
        parser.close()
    except Exception as exc:  # noqa: BLE001 - html.parser is very tolerant; report oddities
        warnings.append(f"HTML parser reported: {exc}")
    else:
        warnings.extend(parser.warnings)
        if parser.stack:
            warnings.append(
                "unclosed tag(s): " + ", ".join(f"<{t}>" for t in parser.stack[:5])
            )

    return DocumentValidation(ok=not errors, errors=errors, warnings=warnings)


def _validate_svg(content: str) -> DocumentValidation:
    """Strict SVG check — SVG is XML; a browser won't render malformed XML.

    Rejects DOCTYPE/ENTITY declarations before parsing: the Expat-backed stdlib
    parser expands internal entities, so a few lines of nested entities can
    exhaust memory/CPU ("billion laughs"), and a DOCTYPE can pull external
    entities (XXE). Inline artifact SVG needs neither, so refusing them closes
    the vector without adding a dependency.
    """
    # Explicit reject with an actionable message; defusedxml is the backstop.
    upper = content.upper()
    if _XML_DOCTYPE_MARKER in upper or _XML_ENTITY_MARKER in upper:
        return DocumentValidation(
            ok=False,
            errors=[
                "SVG must not contain a DOCTYPE or ENTITY declaration "
                "(blocked to prevent entity-expansion / external-entity attacks)."
            ],
        )
    try:
        parseString(content)
    except DefusedXmlException:
        return DocumentValidation(
            ok=False,
            errors=[
                "SVG contains forbidden XML constructs (entities / external "
                "references) — remove them; use plain SVG elements only."
            ],
        )
    except (ExpatError, ValueError) as exc:
        return DocumentValidation(
            ok=False, errors=[f"SVG is not well-formed XML: {exc}"]
        )
    return DocumentValidation(ok=True)


def strip_enclosing_fence(text: str, artifact_type: str) -> str:
    """Remove a single markdown code fence wrapping the entire payload.

    Models frequently wrap authored content in ```html … ``` despite being told
    to emit raw content. Persisted verbatim, the fence reaches every renderer —
    an HTML artifact displays a literal ``` line above the document. Only an
    OUTERMOST fence is wrapper noise; fenced blocks inside a report are content
    and must survive.

    For markdown artifacts, a leading bare/foreign-language fence is likely a
    REAL code block opening the report (with its closing fence coincidentally
    last) — strip only when the fence is tagged markdown/md. For html/svg/code
    the payload never legitimately starts with a fence, so any enclosing fence
    is wrapper noise.
    """
    stripped = text.strip()
    if not stripped.startswith(_FENCE_MARKER):
        return text
    lines = stripped.splitlines()
    if len(lines) < 2 or lines[-1].strip() != _FENCE_MARKER:
        return text
    fence_lang = lines[0][3:].strip().lower()
    if artifact_type == "markdown" and fence_lang not in ("markdown", "md"):
        return text
    return "\n".join(lines[1:-1])


def normalize_and_validate(
    content: str, artifact_type: str
) -> tuple[str, DocumentValidation]:
    """Strip an enclosing fence, then validate — the single normalize path.

    SaveArtifact runs this on write and rejects content whose result is not
    ``ok`` — validation is inline, not a separate verb. Returns the normalized
    content (what would actually be persisted) and its validation result.
    """
    cleaned = strip_enclosing_fence(content, artifact_type)
    return cleaned, validate_document(cleaned, artifact_type)
