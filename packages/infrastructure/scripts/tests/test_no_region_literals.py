"""No AWS region literal may be used as a fallback where a region is resolved.

A region literal in fallback position reads as a harmless default and is not
one: with nothing configured a deploy or client does not fail, it targets a
region nobody chose and reports success. This asserts that property across the
deploy scripts — see :mod:`_script_scan` for the file set — rather than a list
of known sites.

Only a region in *fallback* position counts — a shell default (``:-``/``:=``), a
``||``/``??``/``or``/``else`` fallback, a Helm/Pydantic ``default``, or an
``environ.get`` fallback argument. A plain assignment (``region: us-east-1`` in
a cluster config) is an operator naming one environment's region and is
permitted.
"""

from __future__ import annotations

import re

from packages.infrastructure.scripts.tests._script_scan import candidates, offenders

REGION = r"(?:us|eu|ap|sa|ca|me|af|il|cn)-[a-z]+-\d"
# Fallback position only; ``\s*`` spans newlines so a split ``||\n "us-east-1"``
# is caught. Plain ``=``/``:`` assignment is not matched — that is permitted.
IN_FALLBACK_POSITION = re.compile(
    rf"""(?:
          (?::-|:=|\|\||\?\?)\s*["']?{REGION}\b
        | \b(?:or|else)\s+["']?{REGION}\b
        | \bdefault[ (=]+\s*["']?{REGION}\b
        | (?:\.get|getenv)\([^,)]+,\s*["']{REGION}["']
    )""",
    re.VERBOSE,
)


def test_no_region_literal_in_fallback_position() -> None:
    names = {path.name for path in candidates()}
    assert {"_deploy-common.sh", "helm-deploy-fangorn.sh"} <= names, (
        "expected deploy scripts are missing from the scan — the walk root is "
        "wrong, so this test would pass without checking anything"
    )

    found = offenders(IN_FALLBACK_POSITION)
    assert not found, (
        "AWS region literal(s) used as a fallback. A region must come from "
        "configuration or the environment and fail when absent:\n  "
        + "\n  ".join(found)
    )


def test_the_pattern_can_actually_fail() -> None:
    """Guard the guard: a pattern that matches nothing would pass silently."""
    assert IN_FALLBACK_POSITION.search('AWS_REGION="${AWS_REGION:-us-east-1}"')
    assert IN_FALLBACK_POSITION.search('    default="eu-west-1",')
    assert IN_FALLBACK_POSITION.search('{{ .Values.region | default "us-east-1" }}')
    assert IN_FALLBACK_POSITION.search("region: process.env.AWS_REGION || 'us-east-1'")
    assert IN_FALLBACK_POSITION.search('overrides.region ?? "us-east-1"')
    assert IN_FALLBACK_POSITION.search('detected or "us-east-1"')
    assert IN_FALLBACK_POSITION.search('region if enabled else "us-east-1"')
    assert IN_FALLBACK_POSITION.search('os.environ.get("AWS_REGION", "us-west-2")')
    # A fallback split across lines still matches.
    assert IN_FALLBACK_POSITION.search(
        'process.env.CDK_DEFAULT_REGION ||\n  "us-east-1"'
    )
    # Permitted: fail-closed shell (region named only in the message), plain
    # assignment, hostname, keyed read with no fallback.
    assert not IN_FALLBACK_POSITION.search(
        'AWS_REGION="${AWS_REGION:?set it; there is no us-east-1 default}"'
    )
    assert not IN_FALLBACK_POSITION.search("region: us-east-1")
    assert not IN_FALLBACK_POSITION.search("s3.us-east-1.amazonaws.com is the format")
    assert not IN_FALLBACK_POSITION.search('os.environ.get("AWS_REGION")')
