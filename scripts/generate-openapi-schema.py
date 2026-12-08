"""Generate OpenAPI JSON schema from Xylem FastAPI app (no cluster needed).

Usage:
    uv run python scripts/generate-openapi-schema.py
"""

from __future__ import annotations

import json
from pathlib import Path

from fangorn.xylem.api.rest.main import create_app

app = create_app()
spec = app.openapi()

out = (
    Path(__file__).resolve().parent.parent
    / "packages"
    / "ui"
    / "core"
    / "openapi"
    / "xylem.json"
)
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(spec, indent=2) + "\n")
print(f"wrote {out}")
