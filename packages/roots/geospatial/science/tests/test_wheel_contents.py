"""What the wheel ships is a security boundary, not packaging tidiness.

The training Job and predictor images install this wheel to run
agent-authored capability code, so every module inside the installed package is
reachable by that code.
``_experiment`` holds research scaffolding — checkpointing and the Hu eval
protocol — with no consumer outside its own test, so it stays in the repo and
out of the wheel (#734).

One glob in ``[tool.setuptools.packages.find]`` is what enforces that, and until
now nothing pinned it. ``tests/test_experiment.py`` imports ``_experiment`` and
passes regardless, because this package sets ``pythonpath = ["."]`` and so
resolves it from the source tree; the absence only shows up in CI's
``--no-editable`` install, where no assertion looks for it. This test builds the
wheel and looks inside, so reshuffling the include/exclude globs cannot silently
reinclude the subpackage.
"""

from __future__ import annotations

import pathlib
import shutil
import zipfile

from setuptools import build_meta

_PACKAGE_DIR = pathlib.Path(__file__).resolve().parent.parent


def _wheel_members(tmp_path, monkeypatch) -> list[str]:
    """Build the wheel from a copy of the source tree and list its members.

    setuptools resolves the project from the working directory and writes
    ``build/`` and ``*.egg-info`` next to ``pyproject.toml``, so this builds a
    copy: pointing it at the checkout would leave artifacts behind and race any
    other build sharing the tree.
    """
    source = tmp_path / "src"
    source.mkdir()
    shutil.copytree(
        _PACKAGE_DIR / "fangorn",
        source / "fangorn",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copy(_PACKAGE_DIR / "pyproject.toml", source / "pyproject.toml")

    output = tmp_path / "dist"
    output.mkdir()
    monkeypatch.chdir(source)
    wheel = build_meta.build_wheel(str(output))

    with zipfile.ZipFile(output / wheel) as archive:
        return archive.namelist()


def test_the_wheel_does_not_ship_experiment(tmp_path, monkeypatch):
    """``_experiment`` must be absent from the built wheel, not merely unimported."""
    members = _wheel_members(tmp_path, monkeypatch)

    # A positive control: an empty or mis-globbed wheel would otherwise satisfy
    # the assertion below by shipping nothing at all.
    assert "fangorn/roots/geospatial/science/density/grid.py" in members, (
        f"the wheel is missing known API modules, so this test proves nothing "
        f"about _experiment; members were {sorted(members)}"
    )

    shipped = [name for name in members if "_experiment" in name]
    assert not shipped, (
        f"_experiment is in the wheel: {shipped}. The training and predictor "
        f"images run agent-authored code against this wheel, so shipping it makes "
        f"research scaffolding reachable by that code. Check the exclude glob in "
        f"[tool.setuptools.packages.find]."
    )
