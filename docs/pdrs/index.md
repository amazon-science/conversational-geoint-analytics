# Product Decision Records

Product decisions that resolve ambiguity about what Fangorn does and doesn't do. These are not technical architecture (see [ADRs](../adrs/index.md)) — they capture product intent, scoping boundaries, and design principles that inform engineering but aren't derivable from the code.

Write a PDR when:

- The team is confused about intended behavior (not a bug, a missing decision)
- A feature request requires saying "no" or "not yet" to a reasonable ask
- Two product goals are in tension and you're picking a side

## Status definitions

| Status | Meaning |
|--------|---------|
| **Proposed** | Written, needs team review |
| **Decided** | Accepted as product direction |
| **Revisiting** | Triggered by new context, under re-evaluation |
| **Superseded** | Replaced by a newer decision |

## By quarter

- [2026 Q2](2026/q2/index.md) — Workspace isolation, tool scoping
- [2026 Q3](2026/q3/index.md) — MCP registry CRUD surface, tool curation
