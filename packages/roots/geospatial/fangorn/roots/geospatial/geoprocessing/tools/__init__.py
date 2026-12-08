"""Auto-register all tool modules in this package.

Every ``.py`` file in this directory (except ``__init__.py``) defines
one or more ``@app.tool`` handlers. Importing this package triggers
their registration against the ``app`` instance in ``fangorn.roots.geospatial.geoprocessing.app``.

To add a new tool: create a new ``.py`` file in this directory. No
other changes needed — it's discovered automatically.
"""

import importlib
import pkgutil

for _info in pkgutil.iter_modules(__path__):
    # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
    importlib.import_module(f"{__name__}.{_info.name}")
