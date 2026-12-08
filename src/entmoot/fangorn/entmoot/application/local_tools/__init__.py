"""The local tools section: verbs entmoot serves in-process, as composable suites.

Script and alert verbs reach their store or the job queue directly, because that
state lives in this process. They are dispatched from ``SDKToolInvoker`` at the one
point every sandbox call already funnels through, so the deny-list, thrash guards,
call log, and ToolCall/ToolReturn stream events all still apply — a local tool is
indistinguishable from a remote one to everything except the transport.

Layout:

* ``domain/local_tool_suites.py`` — the verb table: tool name paired with its SDK
  representation, read by BOTH these handlers and the sandbox SDK modules
* ``scripts.py`` / ``alerts.py`` / ``automl.py`` — one suite per SDK namespace,
  each the handler half of the matching ``infrastructure/sandbox/sdk`` module
* ``handler.py`` — composes the suites into one registry and owns what every local
  call shares: the trace span and error normalisation
* ``results.py`` — the result shapes, so no suite invents its own

Suites are split by what they are ALLOWED to do, not just by subject: the script
lifecycle verbs are denied to saved scripts (no recursion guard exists), while the
alert verbs are the one thing a scheduled script must be able to do.
"""

from fangorn.entmoot.application.local_tools.alerts import (
    MAX_DETAIL_BYTES,
    AlertToolSuite,
)
from fangorn.entmoot.application.local_tools.automl import AutomlToolSuite
from fangorn.entmoot.application.local_tools.handler import LocalToolHandler
from fangorn.entmoot.application.local_tools.results import err, ok
from fangorn.entmoot.application.local_tools.scripts import (
    DEFAULT_SDK_SCOPES,
    ScriptToolSuite,
)
from fangorn.entmoot.domain.local_tool_suites import LOCAL_TOOL_NAMES

__all__ = [
    "DEFAULT_SDK_SCOPES",
    "LOCAL_TOOL_NAMES",
    "MAX_DETAIL_BYTES",
    "AlertToolSuite",
    "AutomlToolSuite",
    "LocalToolHandler",
    "ScriptToolSuite",
    "err",
    "ok",
]
