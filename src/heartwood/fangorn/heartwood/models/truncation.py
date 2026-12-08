"""The row-cap truncation wording, shared by Roots and the SDK handle."""

# What a result sitting on the cap means, and what to do about it. Quoted by the
# Roots cap notice, the SDK handle's repr and tool-parameter descriptions (e.g.
# OpenSearch ``max_results``), so the wording an agent reads in a tool schema
# cannot drift from the one it reads in the result. Narrowing the query is the
# only remedy offered: a tool's cap bounds its own parameter, so there is
# nothing for a caller to raise.
CAP_TRUNCATION_NOTICE = (
    "A result that lands exactly on the cap is a TRUNCATED slice, not the "
    "complete result: the source likely holds more rows than the slice does, so never "
    "report a count or other aggregate computed from it as the source's total, "
    "and a count that equals the cap proves nothing about the source. Narrow "
    "the query (a tighter location or filter) for a complete answer, or state "
    "that the figures are from a capped sample."
)


def cap_note(row_cap: int | None) -> str:
    """The one-line note a capped result carries, naming its cap when known."""
    cap = f" of {row_cap} rows" if row_cap else ""
    return f"NOTE: this hit the per-query cap{cap}. {CAP_TRUNCATION_NOTICE}"
