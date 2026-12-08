"""No AWS partition literal may be used as a fallback where one is resolved.

The partition (``aws``, ``aws-us-gov``, ``aws-iso``, ...) is derived from the
region (see ``_deploy-common.sh``) and names every IAM role ARN and ECR
registry. A partition literal in fallback position is the same silent-default
trap as a region literal; this is the sibling of :mod:`test_no_region_literals`
and shares its walk over the deploy scripts (:mod:`_script_scan`).

Only a partition in *fallback* position counts — defaulting ``AWS_PARTITION`` in
the shell, a ``||``/``??`` fallback to a non-commercial partition, an
``or``/``else`` fallback (the ``... if region else "aws"`` shape), a
Helm/Pydantic ``default``, or an ``environ.get`` fallback. The region->partition
``case`` table's plain assignments and an explicit ARN naming a specific
commercial-partition resource are permitted.
"""

from __future__ import annotations

import re

from packages.infrastructure.scripts.tests._script_scan import candidates, offenders

# ``aws`` is generic, so it is matched only where the shape makes "partition"
# certain: defaulting AWS_PARTITION, a ternary ``else`` (the ``if region else
# "aws"`` shape this MR removed), a Helm/Pydantic default, or an environ.get
# fallback. A bare ``||``/``??`` fallback is matched only for the non-commercial
# partitions, which are never anything else. ``or "aws"`` is deliberately NOT
# matched: ``aws`` is an ordinary word, so a mode list like ``'local' or 'aws'``
# would false-positive.
PARTITION = r"aws(?:-us-gov|-cn|-iso(?:-[bef])?)?"
NON_COMMERCIAL = r"aws-us-gov|aws-cn|aws-iso(?:-[bef])?"
IN_FALLBACK_POSITION = re.compile(
    rf"""(?:
          \bAWS_PARTITION:[-=]\s*["']?{PARTITION}\b
        | (?:\|\||\?\?)\s*["']?(?:{NON_COMMERCIAL})\b
        | \belse\s+["']{PARTITION}["']
        | \bdefault[ (=]+\s*["']?{PARTITION}\b
        | (?:\.get|getenv)\([^,)]+,\s*["']{PARTITION}["']
    )""",
    re.VERBOSE,
)


def test_no_partition_literal_in_fallback_position() -> None:
    names = {path.name for path in candidates()}
    assert {"_deploy-common.sh", "helm-deploy-fangorn.sh"} <= names, (
        "expected deploy scripts are missing from the scan — the walk root is "
        "wrong, so this test would pass without checking anything"
    )

    found = offenders(IN_FALLBACK_POSITION)
    assert not found, (
        "AWS partition literal(s) used as a fallback. A partition must be "
        "derived from the region (or configured) and fail when absent:\n  "
        + "\n  ".join(found)
    )


def test_the_pattern_can_actually_fail() -> None:
    """Guard the guard: a pattern that matches nothing would pass silently."""
    assert IN_FALLBACK_POSITION.search('AWS_PARTITION="${AWS_PARTITION:-aws-us-gov}"')
    assert IN_FALLBACK_POSITION.search('AWS_PARTITION="${AWS_PARTITION:-aws}"')
    assert IN_FALLBACK_POSITION.search('partition = partition || "aws-cn"')
    assert IN_FALLBACK_POSITION.search(
        'get_partition_for_region(region) if region else "aws"'
    )
    assert IN_FALLBACK_POSITION.search('{{ .Values.partition | default "aws-iso-b" }}')
    assert IN_FALLBACK_POSITION.search('os.environ.get("AWS_PARTITION", "aws")')
    # Permitted: the derivation's own assignments, a fail-closed shell (partition
    # named only in the message), an ``or``-list of modes that mentions aws, and
    # an explicit ARN naming a commercial resource.
    assert not IN_FALLBACK_POSITION.search('    *) AWS_PARTITION="aws" ;;')
    assert not IN_FALLBACK_POSITION.search('us-gov-*) AWS_PARTITION="aws-us-gov" ;;')
    assert not IN_FALLBACK_POSITION.search("MODE must be 'local' or 'aws'")
    assert not IN_FALLBACK_POSITION.search(
        'AWS_PARTITION="${AWS_PARTITION:?derive it from the region, not aws}"'
    )
    assert not IN_FALLBACK_POSITION.search("arn:aws:iam::123456789012:role/jump")
