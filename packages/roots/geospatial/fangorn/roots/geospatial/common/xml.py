"""XML text escaping, shared by every Roots producer that emits XML.

Two producers emit XML — the WFS filter and GetFeature documents, and the
geospatial SVG renderer — and both escape the same four characters for the same
reason. Keeping one implementation is what stops them drifting apart the first
time one of them needs to escape a fifth.
"""


def xml_escape(value: str) -> str:
    """Escape a value for either XML text or a double-quoted attribute."""
    return (
        value
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
