# Investigation: Does raising return volume improve answer quality?

**Date**: 2026-09-24
**Subsystem**: `roots-ogc` / `roots-esri` (row caps), `entmoot` (agent behaviour)
**Status**: Resolved — volume is not the driver; the win is the truncation notice, and the caps stay as they are
**Tickets**: `upstream#989` (row-cap truncation notice)
**Source**: the `benchmark` eval sweep (sonnet-4.6, `--mode chat --live --judge llm`, one real k3s cluster, re-measured after each change)

## Question

Raising the OGC/ESRI row caps was proposed (1000 → 5000, with a 20000 ceiling a
caller could request up to). That prompted a fair question during review: is
"increasing return volumes leads to better answers" a platform generalization worth
tuning for? If so, the caps would be a performance lever operators should reach
for.

## What the sweep showed

The sweep took the agent from **20% pass / 2.0 mean** to **100% pass / 4.85 mean**,
one trace-driven fix at a time. The gains that moved the pass rate were not about
volume:

- **Context framing.** Framework telemetry was landing in a semantically meaningful
  message slot, and the model answered as if the user's message were empty. Fixing
  it flipped answer-collapse from **6/6 to 0/6** and recovered three scenarios that
  had scored 0.0.
- **Filter correctness.** A silently discarded spatial filter returns `HTTP 200`
  with plausible-but-wrong rows. Negotiating the filter instead of trusting the
  capabilities document cut one query from **5000 rows to 28**; SRID-tagging the
  filter geometry took another from **0 matched to 63,453**.

The row-cap change was a **modest** lever by comparison, and its value was narrow and
specific. A result truncated at the old hardcoded cap of 1000 reported only
"Retrieved 1000 features," indistinguishable from a complete result, so the agent
re-fetched sibling layers hunting for the rest. Making a capped result **declare
itself truncated** removed on the order of 15 redundant layer fetches in the sweep.

## Conclusion

Raising the raw return volume is **not** a general driver of answer quality. The
durable win is the notice, which makes the remaining truncation cases
self-correcting at any cap — so **the caps were left at 1000**. Raising them would
have put more load on third-party services for an effect this ablation did not
measure, and the notice removes the behaviour that made the old cap hurt. The caps
remain per-connector config, so a deployment whose sources are its own can raise
one deliberately; this record is the pointer for when that question comes up again.
Operator-facing guidance lives in
[Performance tuning](../deployment/performance-tuning.md).
