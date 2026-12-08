"""Label ESRI- and OGC-gated failures with whether the public upstream was reachable.

The roots-geospatial-esri-* and roots-geospatial-ogc-* connectors proxy public ArcGIS, NOAA and USGS
hosts we don't own. When a test gated on ``require_roots_geospatial_esri_*`` or
``require_ogc_*`` fails, the conftest hook calls ``describe_upstream`` and
attaches the result to the failure report, so triage can tell "NOAA is down"
from "we broke something" at a glance.

This NEVER changes the outcome: the test stays red either way (Prime
Directive, AGENTS.md). It only adds a report section.

The probe runs from inside the connector pod (``kubectl exec``), against the
pod's own endpoint env (``ROOTS_ESRI_SERVICES_ENDPOINT`` for ESRI,
``ROOTS_OGC_WFS_URL`` for OGC), so it sees the same network path
and URL the connector does — not the CI runner's. Results are cached for a
short TTL only, so a transient blip doesn't label every later failure.

Fixture-free on purpose (see the note in fixtures/services.py about
pytest-asyncio misresolving plain helpers next to fixtures).
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404
import time

# require_* gate fixture -> components.yaml / Deployment suffix.
ESRI_GATES: dict[str, str] = {
    "require_roots_geospatial_esri_1": "roots-geospatial-esri-1",
    "require_roots_geospatial_esri_2": "roots-geospatial-esri-2",
}
OGC_GATES: dict[str, str] = {
    "require_ogc_usgs": "roots-geospatial-ogc-usgs",
    "require_ogc_noaa": "roots-geospatial-ogc-noaa",
}

# Report-section title per connector family.
ESRI_TITLE = "ESRI upstream (probed from connector pod)"
OGC_TITLE = "OGC upstream (probed from connector pod)"

_NAMESPACE = os.getenv("FANGORN_PLATFORM_NAMESPACE", "fangorn-platform")
_DEPLOYMENT_PREFIX = os.getenv("FANGORN_DEPLOYMENT_PREFIX", "fangorn")
_CACHE_TTL_SECONDS = 60.0
_EXEC_TIMEOUT_SECONDS = 30


def _probe_script(env_var: str, query: str, down_from: int) -> str:
    """Script run inside the connector pod. Prints one line: the verdict.

    ``query`` is appended to the endpoint with ``?`` or ``&``, whichever the
    URL needs, to make a cheap read request the upstream answers. An HTTP status
    of ``down_from`` or above counts as UNREACHABLE: 500 for ESRI, whose bare
    probe may be refused with a 4xx by a healthy host; 400 for OGC, whose fixed
    GetCapabilities request any working WFS answers with 200 (the USGS govunits
    outage of 2026-06-26 presented as HTTP 400).
    """
    return f"""
import os, urllib.request, urllib.error
url = os.environ.get("{env_var}", "")
if not url:
    print("no {env_var} in pod env")
    raise SystemExit
probe = url + ("&" if "?" in url else "?") + "{query}"
try:
    with urllib.request.urlopen(probe, timeout=10) as r:
        print(f"REACHABLE {{url}} (HTTP {{r.status}})")
except urllib.error.HTTPError as e:
    tag = "UNREACHABLE" if e.code >= {down_from} else "REACHABLE"
    print(f"{{tag}} {{url}} (HTTP {{e.code}})")
except Exception as e:
    print(f"UNREACHABLE {{url}} ({{type(e).__name__}}: {{e}})")
"""


_ESRI_PROBE_SCRIPT = _probe_script("ROOTS_ESRI_SERVICES_ENDPOINT", "f=json", 500)
_OGC_PROBE_SCRIPT = _probe_script(
    "ROOTS_OGC_WFS_URL", "service=WFS&request=GetCapabilities", 400
)

_cache: dict[str, tuple[float, str]] = {}


# One row per connector family: report-section title, gates, in-pod probe script.
_FAMILIES = (
    (ESRI_TITLE, ESRI_GATES, _ESRI_PROBE_SCRIPT),
    (OGC_TITLE, OGC_GATES, _OGC_PROBE_SCRIPT),
)


def _probe(component: str, script: str) -> str:
    now = time.monotonic()
    hit = _cache.get(component)
    if hit and now - hit[0] < _CACHE_TTL_SECONDS:
        return hit[1]
    if shutil.which("kubectl") is None:
        verdict = "probe not run: kubectl not installed"
    else:
        try:
            result = subprocess.run(  # nosec B603 B607
                [
                    "kubectl",
                    "exec",
                    "-n",
                    _NAMESPACE,
                    f"deploy/{_DEPLOYMENT_PREFIX}-{component}",
                    "--",
                    "python",
                    "-c",
                    script,
                ],
                capture_output=True,
                text=True,
                timeout=_EXEC_TIMEOUT_SECONDS,
            )
            verdict = result.stdout.strip() or (
                f"probe failed: {result.stderr.strip() or 'no output'}"
            )
        except (subprocess.SubprocessError, OSError) as exc:
            verdict = f"probe failed: {type(exc).__name__}: {exc}"
    _cache[component] = (now, verdict)
    return verdict


def describe_upstream(fixturenames: list[str]) -> list[tuple[str, str]]:
    """``(section title, one line per connector)`` for each family the test uses."""
    sections = []
    for title, gates, script in _FAMILIES:
        lines = [
            f"{component}: {_probe(component, script)}"
            for gate, component in gates.items()
            if gate in fixturenames
        ]
        if lines:
            sections.append((title, "\n".join(lines)))
    return sections


# nodeid -> upstream description, for failures whose upstream was UNREACHABLE.
unreachable_failures: dict[str, str] = {}


def annotate_report(item, report) -> None:
    """Attach the upstream probe to a failed ESRI/OGC-gated report. Outcome untouched."""
    if not report.failed or report.when not in ("setup", "call"):
        return
    sections = describe_upstream(getattr(item, "fixturenames", []))
    report.sections.extend(sections)
    unreachable = [text for _, text in sections if "UNREACHABLE" in text]
    if unreachable:
        unreachable_failures[item.nodeid] = "\n".join(unreachable)


def write_summary(terminalreporter) -> None:
    """List failures that coincided with an unreachable upstream. Still failures.

    ``annotate_report`` runs before pytest-rerunfailures marks a report as a
    rerun, so a test that failed once and then passed on rerun is still in
    ``unreachable_failures``. Only tests whose final outcome is failed or error
    are listed.
    """
    still_red = {
        report.nodeid
        for key in ("failed", "error")
        for report in terminalreporter.stats.get(key, [])
    }
    listed = {
        nodeid: description
        for nodeid, description in unreachable_failures.items()
        if nodeid in still_red
    }
    if not listed:
        return
    terminalreporter.write_sep(
        "=",
        f"{len(listed)} ESRI/OGC-gated FAILURE(S) while the public "
        "upstream was unreachable — likely an outage, but still red",
        yellow=True,
        bold=True,
    )
    for nodeid, description in listed.items():
        terminalreporter.write_line(f"  {nodeid}")
        for line in description.splitlines():
            terminalreporter.write_line(f"      {line}")
