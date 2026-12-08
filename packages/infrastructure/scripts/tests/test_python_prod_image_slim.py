"""The fangorn-python prod stage ships no curl or system GEOS/PROJ libraries.

shapely and pyproj bundle their own GEOS/PROJ in their wheels, and curl (with
libcurl) only widens the image's CVE surface, so the prod stage installs no
runtime apt packages and its HEALTHCHECK runs through the venv's Python.
"""

from pathlib import Path

import pytest

DOCKER_DIR = Path(__file__).resolve().parents[2] / "docker"
DOCKERFILE = DOCKER_DIR / "python" / "Dockerfile"


@pytest.fixture
def prod_stage() -> str:
    text = DOCKERFILE.read_text()
    start = text.index("AS prod")
    end = text.index("AS dev", start)
    return text[start:end]


class TestPythonProdImageSlim:
    @pytest.mark.parametrize("package", ["curl", "libproj25", "libgeos-c1v5"])
    def test_prod_stage_does_not_install(self, prod_stage: str, package: str) -> None:
        code = "\n".join(
            line
            for line in prod_stage.splitlines()
            if not line.lstrip().startswith("#")
        )
        assert package not in code

    def test_prod_stage_keeps_a_python_healthcheck(self, prod_stage: str) -> None:
        healthcheck = prod_stage[prod_stage.index("HEALTHCHECK --") :].split("\n\n")[0]
        assert 'CMD ["python", "-c"' in healthcheck
        assert "/health" in healthcheck
