"""Every config-derived executor parameter must be threaded by the factory.

`ChatExecutor.__init__` defaults each tunable to
`EntmootConfig.model_fields["<field>"].default`. That is the **static** default —
it does not see an env override. So `ENTMOOT_CHAT_WORKER_SUMMARY_TAIL=1234`
changes `config.chat_worker_summary_tail` but NOT the constructor default, and
the value only reaches the executor because `create_executor` passes
`config.<field>` explicitly.

The two layers therefore look redundant and are not: the constructor default is
test ergonomics, the factory pass-through is the deployment's only path in. Which
makes a specific mistake invisible — add a knob, wire it into the config and the
constructor, forget the factory, and every deployment override is silently
ignored while all tests pass (they run on the defaults) and ruff sees nothing
wrong.

This is a source-level test on purpose: proving the wiring behaviourally would
need a real gateway and sandbox, whereas the defect is entirely visible in the
two signatures.
"""

from __future__ import annotations

import ast
from pathlib import Path

from fangorn.entmoot.domain.models.agent_context import AgentContext


class _StaticAgentContext:
    """An agent context provider that always resolves the same context."""

    def __init__(self, context: AgentContext | None = None) -> None:
        self._context = context or AgentContext()

    async def effective(self, workspace_id: str) -> AgentContext:
        return self._context


_ENTMOOT = Path(__file__).resolve().parents[2] / "fangorn" / "entmoot"
_EXECUTOR = _ENTMOOT / "application/executors/chat/executor.py"
_FACTORY = _ENTMOOT / "application/executors/factory.py"


def _config_defaulted_params(path: Path, class_name: str) -> dict[str, str]:
    """Map ``param -> config field`` for defaults of the form
    ``EntmootConfig.model_fields["field"].default``."""
    tree = ast.parse(path.read_text())
    cls = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.ClassDef) and n.name == class_name
    )
    init = next(
        n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"
    )
    args = init.args
    # Defaults align to the TAIL of positional args, then kwonly pairs up 1:1.
    params = [a.arg for a in args.args][-len(args.defaults) :] if args.defaults else []
    pairs = list(zip(params, args.defaults, strict=True))
    pairs += [
        (a.arg, d)
        for a, d in zip(args.kwonlyargs, args.kw_defaults, strict=True)
        if d is not None
    ]

    found: dict[str, str] = {}
    for name, default in pairs:
        field = _model_fields_subscript(default)
        if field is not None:
            found[name] = field
    return found


def _model_fields_subscript(node: ast.expr) -> str | None:
    """The ``"field"`` in ``EntmootConfig.model_fields["field"].default``."""
    if not (isinstance(node, ast.Attribute) and node.attr == "default"):
        return None
    sub = node.value
    if not isinstance(sub, ast.Subscript):
        return None
    target = sub.value
    if not (isinstance(target, ast.Attribute) and target.attr == "model_fields"):
        return None
    key = sub.slice
    return key.value if isinstance(key, ast.Constant) else None


def _factory_threaded_params(path: Path, class_name: str) -> dict[str, str]:
    """Map ``param -> config field`` for ``param=config.field`` kwargs passed to
    ``class_name(...)`` inside the factory."""
    tree = ast.parse(path.read_text())
    threaded: dict[str, str] = {}
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == class_name
        ):
            continue
        for kw in node.keywords:
            if kw.arg is None:
                continue
            value = kw.value
            # ``config.field`` and ``list(config.field)``
            if isinstance(value, ast.Call) and value.args:
                value = value.args[0]
            if (
                isinstance(value, ast.Attribute)
                and isinstance(value.value, ast.Name)
                and value.value.id == "config"
            ):
                threaded[kw.arg] = value.attr
    return threaded


def test_every_config_defaulted_chat_param_is_threaded_by_the_factory():
    defaulted = _config_defaulted_params(_EXECUTOR, "ChatExecutor")
    threaded = _factory_threaded_params(_FACTORY, "ChatExecutor")
    assert defaulted, "parsed no config-defaulted params — update this test"
    assert threaded, "parsed no config-threaded kwargs — update this test"

    missing = sorted(set(defaulted) - set(threaded))
    assert not missing, (
        f"ChatExecutor params default from EntmootConfig but the factory never "
        f"passes the live value, so a deployment override of them is silently "
        f"ignored: {missing}. Add `{missing[0]}=config.{defaulted[missing[0]]}` "
        f"to create_executor's ChatExecutor(agent_context=_StaticAgentContext(), ...) call."
    )


def test_threaded_field_names_match_the_defaulted_field_names():
    """The factory must pass the SAME config field the default was taken from.

    Passing a neighbouring field type-checks, runs, and is wrong — the executor
    silently uses another knob's value.
    """
    defaulted = _config_defaulted_params(_EXECUTOR, "ChatExecutor")
    threaded = _factory_threaded_params(_FACTORY, "ChatExecutor")

    mismatched = {
        param: (field, threaded[param])
        for param, field in defaulted.items()
        if param in threaded and threaded[param] != field
    }
    assert not mismatched, (
        "factory passes a different config field than the constructor defaults "
        f"from (param: defaulted_from -> passed): {mismatched}"
    )
