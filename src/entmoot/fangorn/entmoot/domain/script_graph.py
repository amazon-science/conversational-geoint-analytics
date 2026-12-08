"""Deterministic domain projection of a script's code.

This pure domain service derives a readable summary and dataflow graph from the
script AST. It has no HTTP or persistence concerns.

The summary is intentionally lossy: it names the SDK operations that DO
something observable (fetch a source, run SQL, build a report, persist, deploy a
model, schedule) and skips pure-Python glue. An unrecognized call falls back to a
generic "Call <ns>.<verb>" so the list never silently drops a step.

Two projections of the same walk:

* :func:`summarize_steps` — the flat ordered label list ("what this does").
* :func:`summarize_graph` — the same steps as a **dataflow graph**: each step
  keeps the variable it assigns and the variables it reads, so an edge is drawn
  wherever one step's output feeds another. The viewport renders that graph
  directly; it never parses Python or infers structure client-side.
"""

from __future__ import annotations

import ast
import re

from pydantic import BaseModel, Field

# A parameterized script stores `$params.<name>` placeholders verbatim; the
# ScriptExecutor substitutes them with token-aware ``params[...]`` lookups only
# at run time. That text is not valid Python, so parsing the stored code raw
# raises SyntaxError and both projections silently degrade to empty — the
# viewport then shows no steps and no Flow diagram for exactly the scripts that
# take parameters. Swap each placeholder for a plain identifier first: the call
# graph is what we're after, and the substituted value never changes its shape.
_PARAM_PLACEHOLDER_RE = re.compile(r"\$params\.(\w+)")

# Top-level SDK namespaces. A call whose root name is one of these is an SDK
# operation worth describing. This must equal the sandbox's NAMESPACE_REGISTRY plus
# ``reports``; it cannot import it, because domain must not depend on
# infrastructure, so the equality is asserted in
# tests/domain/test_script_graph_namespaces.py instead. Keeping the two in sync by
# hand had already failed: ``alerts`` and ``ui`` were missing, and every saved
# script is granted ``alerts``, so a script whose whole purpose was
# ``alerts.alarm(...)`` produced no step and no graph node.
_SDK_NAMESPACES = {
    "alerts",
    "analytics",
    "automl",
    "builds",
    "capabilities",
    "data",
    "documents",
    "geo",
    "artifacts",
    "ml",
    # ``reports`` is the pre-rename name of ``artifacts``. Kept because a graph is
    # derived from a script's STORED code at read time, so scripts saved before
    # the rename still contain ``reports.create`` and must keep rendering.
    "reports",
    "scripts",
    "spatial",
    "tools",
    "ui",
    "workspace",
}

# Phrase templates for the common SDK verbs, keyed by "<namespace>.<attr-chain>"
# or a suffix match. Kept small and readable — an unmatched call gets a generic
# phrase, so this table only needs the verbs analysts actually see.
_PHRASES: dict[str, str] = {
    "data.sources": "Fetch data from {last}",
    "data.get": "Load dataset {arg0}",
    "analytics.sql": "Run a SQL query",
    "analytics.aggregate": "Aggregate the data",
    "geo.buffer": "Buffer geometries",
    "geo.correlate": "Spatially correlate datasets",
    "spatial.join": "Spatially join datasets",
    "artifacts.write": "Build an artifact",
    "artifacts.update": "Update an artifact",
    "reports.create": "Build an artifact",  # legacy name, see _SDK_NAMESPACES
    "capabilities": "Run the {last} model",
    "workspace.save": "Save the result",
    "ml.train": "Train a model",
    "ml.deploy": "Deploy a model",
    "alerts.alarm": "Raise the alert",
    "alerts.ok": "Clear the alert",
}

# Coarse step KIND per SDK namespace — the diagram colors/icons a node by this,
# so the UI never has to infer meaning from the label text. Anything unmapped is
# "other".
_KIND_BY_NAMESPACE: dict[str, str] = {
    "data": "source",
    "analytics": "transform",
    "geo": "transform",
    "spatial": "transform",
    "capabilities": "model",
    "ml": "model",
    "automl": "model",
    "builds": "model",
    "artifacts": "report",
    "reports": "report",  # legacy name, see _SDK_NAMESPACES
    "workspace": "persist",
    "scripts": "script",
    "alerts": "alert",
    "ui": "other",
    "documents": "other",
    "tools": "other",
}


class ScriptGraphNode(BaseModel):
    """One step in the dataflow graph."""

    id: str = Field(description="Stable per-graph node id (e.g. 'n1').")
    label: str = Field(description="Plain-English label, same text as steps[].")
    kind: str = Field(
        description="Coarse category for styling: source/transform/model/report/"
        "persist/script/other."
    )
    call: str = Field(description="The dotted SDK call, e.g. 'analytics.sql'.")
    line: int = Field(description="1-indexed line in the script's code.")


class ScriptGraphEdge(BaseModel):
    """A dataflow dependency: ``source``'s output is read by ``target``."""

    source: str = Field(description="Producing node id.")
    target: str = Field(description="Consuming node id.")


class ScriptGraph(BaseModel):
    """Dataflow graph of a script's SDK steps (server-derived, UI just renders)."""

    nodes: list[ScriptGraphNode] = Field(default_factory=list)
    edges: list[ScriptGraphEdge] = Field(default_factory=list)


def _attr_chain(node: ast.AST) -> list[str]:
    """Dotted name parts of an attribute/name expression, root first.

    ``data.sources.usa_wildfires`` -> ``["data", "sources", "usa_wildfires"]``.
    Returns [] for anything that isn't a plain name/attribute chain.
    """
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    else:
        return []
    parts.reverse()
    return parts


def _first_str_arg(call: ast.Call) -> str | None:
    """The first positional string/constant arg, if any (for 'Load dataset X')."""
    for arg in call.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    return None


def _describe_call(call: ast.Call) -> str | None:
    """Plain-English phrase for one SDK call, or None if it's not one.

    A chainable-handle call (``fires.sql(...)`` — root is a local var, attr is a
    known verb like ``sql``) is described too, since that's the fluent idiom.
    """
    chain = _attr_chain(call.func)
    if not chain:
        return None
    root, *rest = chain
    if not rest:
        return None  # a bare name() call — local helper, not an SDK op
    verb = rest[-1]

    # An SDK-rooted call (data.*, analytics.*, ...).
    if root in _SDK_NAMESPACES:
        # Try longest-prefix phrase match: "data.sources", then "data".
        for depth in range(len(chain), 0, -1):
            key = ".".join(chain[:depth])
            if key in _PHRASES:
                return (
                    _PHRASES[key]
                    .format(last=chain[-1], arg0=_first_str_arg(call) or "")
                    .strip()
                )
        # Known namespace, unknown verb → generic but still informative.
        return f"Call {root}.{verb}"

    # Chainable handle: a local variable's fluent method (e.g. fires.sql(...)).
    if verb == "sql":
        return "Query the result with SQL"
    if verb in {"head", "sample", "describe"}:
        return f"Inspect the result ({verb})"

    return None


def _kind_for(call: ast.Call) -> str:
    """Coarse category for a described call, for node styling."""
    chain = _attr_chain(call.func)
    if not chain:
        return "other"
    root, *rest = chain
    if root in _SDK_NAMESPACES:
        return _KIND_BY_NAMESPACE.get(root, "other")
    # Fluent handle method (fires.sql(...)) reads as a transform of that handle.
    if rest and rest[-1] in {"sql", "head", "sample", "describe"}:
        return "transform"
    return "other"


def _call_name(call: ast.Call) -> str:
    """Dotted call text for display, e.g. ``analytics.sql`` (empty if not one)."""
    chain = _attr_chain(call.func)
    if not chain:
        return ""
    # An SDK call shows namespace.verb; a fluent handle call shows <var>.verb.
    return ".".join(chain[:2]) if len(chain) >= 2 else chain[0]


class _Step:
    """One described SDK call plus its dataflow (assigned + consumed vars)."""

    __slots__ = (
        "node",
        "label",
        "kind",
        "call",
        "line",
        "produces",
        "consumes",
        "dependencies",
    )

    def __init__(
        self,
        node: ast.Call,
        label: str,
        kind: str,
        call: str,
        line: int,
        produces: str | None,
        consumes: set[str],
        dependencies: set[ast.Call],
    ) -> None:
        self.node = node
        self.label = label
        self.kind = kind
        self.call = call
        self.line = line
        self.produces = produces
        self.consumes = consumes
        self.dependencies = dependencies


def _calls_in_evaluation_order(tree: ast.AST) -> list[ast.Call]:
    """Collect calls after their child expressions, preserving source order."""
    calls: list[ast.Call] = []

    class _Visitor(ast.NodeVisitor):
        def visit_Call(self, node: ast.Call) -> None:
            self.generic_visit(node)
            calls.append(node)

    _Visitor().visit(tree)
    return calls


def _expression_inputs(
    node: ast.AST,
    described_calls: set[ast.Call],
) -> tuple[set[str], set[ast.Call]]:
    """Return direct variable and nested-step inputs for an expression.

    A described nested call is one direct dependency. Its own inputs belong to
    that nested step, so traversal stops there instead of adding transitive
    variable edges to the outer call.
    """
    if isinstance(node, ast.Call) and node in described_calls:
        return set(), {node}
    if isinstance(node, ast.Name):
        return {node.id}, set()

    names: set[str] = set()
    dependencies: set[ast.Call] = set()
    for child in ast.iter_child_nodes(node):
        child_names, child_dependencies = _expression_inputs(
            child,
            described_calls,
        )
        names |= child_names
        dependencies |= child_dependencies
    return names, dependencies


def _walk_steps(code: str) -> list[_Step]:
    """The single AST pass both projections share.

    Returns the described SDK calls in run order, each carrying the variable it
    assigns (``produces``) and the variables its arguments read (``consumes``) —
    the raw material for both the flat label list and the dataflow graph. Never
    raises: empty/unparseable code yields [].
    """
    if not code or not code.strip():
        return []
    try:
        tree = ast.parse(_PARAM_PLACEHOLDER_RE.sub("__param__", code))
    except SyntaxError:
        return []

    # Map each Call node -> the variable name it's assigned to (if any), so a
    # later step reading that name becomes a dataflow edge.
    assigned: dict[ast.Call, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigned[node.value] = target.id
                    break

    calls = _calls_in_evaluation_order(tree)
    labels = {node: _describe_call(node) for node in calls}
    described_calls = {node for node, label in labels.items() if label is not None}

    steps: list[_Step] = []
    for node in calls:
        label = labels[node]
        if label is None:
            continue
        # Consumed names = everything read in the args plus the receiver of a
        # fluent call (``fires.sql(...)`` consumes ``fires``). A nested SDK call
        # is a direct step dependency instead of recursively leaking all of its
        # inputs into this outer step.
        consumes: set[str] = set()
        dependencies: set[ast.Call] = set()
        for arg in [*node.args, *(kw.value for kw in node.keywords)]:
            names, nested = _expression_inputs(arg, described_calls)
            consumes |= names
            dependencies |= nested
        chain = _attr_chain(node.func)
        if chain and chain[0] not in _SDK_NAMESPACES:
            consumes.add(chain[0])
        steps.append(
            _Step(
                node=node,
                label=label,
                kind=_kind_for(node),
                call=_call_name(node),
                line=getattr(node, "lineno", 0),
                produces=assigned.get(node),
                consumes=consumes,
                dependencies=dependencies,
            )
        )
    return steps


def summarize_steps(code: str, *, limit: int = 40) -> list[str]:
    """Ordered plain-English steps a script performs, from its code.

    Walks every call in the body in source order and keeps the ones that map to
    an observable SDK operation. Deterministic and side-effect-free. Returns []
    for empty/unparseable code (never raises) — the UI simply shows no steps.
    """
    return [s.label for s in _walk_steps(code)][:limit]


def summarize_graph(code: str, *, limit: int = 40) -> ScriptGraph:
    """The script's steps as a dataflow graph (nodes + edges).

    Same steps as :func:`summarize_steps`, but each keeps its produced/consumed
    variables so an edge is emitted wherever one step's output feeds another. The
    viewport renders this directly — it never parses Python. Deterministic and
    side-effect-free; empty/unparseable code yields an empty graph.
    """
    steps = _walk_steps(code)[:limit]
    nodes = [
        ScriptGraphNode(
            id=f"n{i + 1}",
            label=s.label,
            kind=s.kind,
            call=s.call,
            line=s.line,
        )
        for i, s in enumerate(steps)
    ]

    # producer var -> node id, taking the LATEST producer at the time of read so
    # a reassigned variable links to the step that most recently wrote it.
    edges: list[ScriptGraphEdge] = []
    seen: set[tuple[str, str]] = set()
    producer: dict[str, str] = {}
    node_id_by_call = {
        step.node: node.id for node, step in zip(nodes, steps, strict=True)
    }
    call_order = {step.node: index for index, step in enumerate(steps)}
    for node_model, step in zip(nodes, steps, strict=True):
        for name in sorted(step.consumes):
            src = producer.get(name)
            if src and src != node_model.id:
                key = (src, node_model.id)
                if key not in seen:
                    seen.add(key)
                    edges.append(ScriptGraphEdge(source=src, target=node_model.id))
        for dependency in sorted(
            step.dependencies,
            key=call_order.__getitem__,
        ):
            src = node_id_by_call.get(dependency)
            if src and src != node_model.id:
                key = (src, node_model.id)
                if key not in seen:
                    seen.add(key)
                    edges.append(ScriptGraphEdge(source=src, target=node_model.id))
        if step.produces:
            producer[step.produces] = node_model.id

    return ScriptGraph(nodes=nodes, edges=edges)
