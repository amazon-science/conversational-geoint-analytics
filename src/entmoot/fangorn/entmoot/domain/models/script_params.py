"""The value types a script parameter may hold.

Script parameters are LLM-generated input, so the value type is bounded rather
than ``Any``: ``Any`` accepts anything an agent emits — a nested object graph, a
callable, a numpy array — and the failure then surfaces later and further away
than the call that introduced it.

The bound is not arbitrary; it is what the two consumers can actually handle:

* ``substitute_parameters`` rewrites ``$params.<name>`` into a ``params[...]``
  lookup, so the value has to survive being read out of a plain mapping;
* the sandbox receives the mapping via ``set_variables({"params": params})``,
  which crosses a process boundary as JSON — so a value must be JSON-round-trippable
  or it is silently mangled or rejected there rather than here.

JSON scalars plus (recursively) lists and objects of them is exactly that set. It
is deliberately permissive about *shape* — a script legitimately takes a bbox
list or a nested filter object — and strict only about *kind*, which is where the
LLM-generated-input risk actually lives.

``None`` is included: an explicitly null parameter is meaningful (an unset
optional filter) and differs from an absent key, which ``substitute_parameters``
rejects outright as a missing required parameter.

Spelled with ``typing_extensions.TypeAliasType`` rather than a 3.12 ``type``
statement (``requires-python`` is >=3.11, so the ``type`` syntax will not parse)
or a plain string-forward-referenced ``Union`` (which pydantic cannot resolve —
it recurses until it blows the stack while building the core schema).
``TypeAliasType`` is pydantic's supported way to express a recursive alias.
"""

from __future__ import annotations

from typing_extensions import TypeAliasType

ScriptParamValue = TypeAliasType(
    "ScriptParamValue",
    "str | int | float | bool | None | list[ScriptParamValue] "
    "| dict[str, ScriptParamValue]",
)

__all__ = ["ScriptParamValue"]
