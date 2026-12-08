"""Auto-register static tool modules.

The dynamically-built OpenAPI operation tools are installed by
``fangorn.roots.connectors.openapi._dynamic.register_operations`` at lifespan startup, not
via decorator. Static introspection tools (e.g. ``ListOperations``)
live in this package and are picked up here.
"""

import importlib
import pkgutil

for _info in pkgutil.iter_modules(__path__):
    # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
    importlib.import_module(f"{__name__}.{_info.name}")
