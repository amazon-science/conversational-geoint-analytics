"""The built docs site ships the stylesheets and scripts its pages load.

`mkdocs build --strict` checks links between pages, not the theme's own assets, so
an `exclude_docs` pattern that strips the theme's `assets/` directory passes it.

Run with:
    uv run pytest packages/tests/docs/test_site_build.py -v
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

ASSET_REF_RE = re.compile(
    r'<(?:link[^>]*\bhref|script[^>]*\bsrc)="([^"]+\.(?:css|js))"'
)
DECK_SUFFIXES = (".pptx", ".drawio")
SITE_URL_RE = re.compile(r"^site_url:\s*(\S+)", re.MULTILINE)


def _site_path_prefix() -> str:
    """Path part of `site_url`; 404.html links assets root-absolute under it."""
    config = (REPO_ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    match = SITE_URL_RE.search(config)
    if not match:
        return "/"
    return "/" + re.sub(r"^https?://[^/]+/?", "", match.group(1)).rstrip("/") + "/"


@pytest.fixture(scope="module")
def site_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the site once into a temporary directory."""
    out = tmp_path_factory.mktemp("site")
    subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--site-dir", str(out), "--quiet"],
        cwd=REPO_ROOT,
        check=True,
    )
    return out


class TestBuiltSite:
    def test_every_local_stylesheet_and_script_exists(self, site_dir: Path) -> None:
        prefix = _site_path_prefix()
        missing: list[str] = []
        checked = 0
        for page in site_dir.rglob("*.html"):
            for ref in ASSET_REF_RE.findall(page.read_text(encoding="utf-8")):
                if re.match(r"^(https?:)?//", ref):
                    continue
                checked += 1
                ref_path = ref.split("?")[0]
                if ref_path.startswith(prefix):
                    target = site_dir / ref_path.removeprefix(prefix)
                else:
                    target = page.parent / ref_path
                if not target.resolve().is_file():
                    missing.append(f"{page.relative_to(site_dir)} -> {ref}")
        assert checked, "no stylesheet or script references found in the built site"
        assert not missing, "pages reference assets the build did not ship:\n" + (
            "\n".join(sorted(missing)[:20])
        )

    def test_deck_material_stays_out_of_the_site(self, site_dir: Path) -> None:
        shipped = [
            str(p.relative_to(site_dir))
            for p in site_dir.rglob("*")
            if p.suffix.lower() in DECK_SUFFIXES
        ]
        # Deck outlines are Markdown, so they would render as pages under assets/;
        # the theme itself puts no HTML there.
        shipped += [
            str(p.relative_to(site_dir)) for p in (site_dir / "assets").rglob("*.html")
        ]
        assert not shipped, f"deck source material published: {shipped}"
