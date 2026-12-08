"""Every npm install in the dev image waits out the project's release age.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

The root ``.npmrc`` sets ``min-release-age``, so ``npm ci`` never takes a
package younger than that. ``npm install -g`` and ``npx`` do not read a project
``.npmrc``, which left renovate, claude-code, opencode and codex taking fresh
releases. One of them pulled an ``@aws-sdk/core`` published 30 seconds earlier
and the build failed with ETARGET. The dev image makes the same file npm's
global config before the first of those installs, so the value lives in one
place and covers them all.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[4]
_DOCKERFILE = _ROOT / "packages/infrastructure/docker/dev/Dockerfile"
_NPMRC = _ROOT / ".npmrc"

_GLOBAL_INSTALL = re.compile(r"^RUN\b.*\b(npm install -g|npx)\b", re.M)


def _dockerfile() -> str:
    return _DOCKERFILE.read_text()


class TestGlobalInstallsHonourTheReleaseAge:
    def test_the_project_npmrc_sets_a_release_age(self) -> None:
        assert re.search(r"^min-release-age=\d+$", _NPMRC.read_text(), re.M)

    def test_the_project_npmrc_is_npms_global_config(self) -> None:
        text = _dockerfile()
        env = re.search(r"^ENV NPM_CONFIG_GLOBALCONFIG=(\S+)$", text, re.M)

        assert env, "the dev image does not set npm's global config"
        assert re.search(rf"^COPY \.npmrc {re.escape(env[1])}$", text, re.M)

    def test_it_is_in_place_before_the_first_global_install(self) -> None:
        text = _dockerfile()
        first_install = _GLOBAL_INSTALL.search(text)

        assert first_install, "no global npm install found"
        assert text.index("ENV NPM_CONFIG_GLOBALCONFIG=") < first_install.start()
        assert text.index("COPY .npmrc ") < first_install.start()

    def test_the_value_lives_only_in_the_npmrc(self) -> None:
        assert not re.search(r"min[-_]release[-_]age\s*=", _dockerfile(), re.I)
