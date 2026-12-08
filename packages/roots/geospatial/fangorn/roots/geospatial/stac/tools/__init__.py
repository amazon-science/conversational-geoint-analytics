"""STAC MCP server tools package.

Tool registration is handled in ``app.py`` lifespan based on ``tool_mode``:
- ``per-collection``: dynamic tools registered via ``tools/dynamic.py``
- ``discovery``: static tools from ``tools/collections.py`` and ``tools/items.py``

No auto-imports here — the lifespan controls which tools are active.
"""
