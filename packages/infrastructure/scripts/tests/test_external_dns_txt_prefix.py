"""external-dns ownership TXT records must land inside the zone they guard.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

The TXT registry records which external-dns instance owns each record in a TXT
whose name is derived from the record's own name: with no `--txt-prefix`, it
prepends the record type to the first label, so `fangorn-integ.example.com`
is owned by `a-fangorn-integ.example.com`. When the hostname is the zone
apex that name belongs to the parent domain, the AWS provider skips it
("pinned hosted zone ... is not among the configured/suitable zones"), and the
A/AAAA records are created but never owned — external-dns reports "All records
are already up to date" while it can no longer update them.

external-dns's own `docs/registry/txt.md` prescribes the fix for apex domains:
a `--txt-prefix` that carries `%{record_type}` and ends in a period, so the
record type moves into a new leftmost label instead of rewriting the apex one. These tests hold every
configured env domain to that property using the registry's own naming rule.
"""

from __future__ import annotations

import re
from pathlib import Path

from packages.infrastructure.scripts.tests._deployment_edges import route53_edges

_INFRA_DIR = Path(__file__).resolve().parents[2]
_VERSIONS = _INFRA_DIR / "operator-versions.env"
_INSTALL_OPERATORS = _INFRA_DIR / "scripts" / "install-operators.sh"

_PREFIX_VAR = "EXTERNAL_DNS_TXT_PREFIX"
_RECORD_TEMPLATE = "%{record_type}"
# The record types the gateway's ALIAS hostname produces on Route 53.
_RECORD_TYPES = ("A", "AAAA")


def _configured_prefix() -> str:
    match = re.search(rf"^{_PREFIX_VAR}=(.*)$", _VERSIONS.read_text(), re.MULTILINE)
    assert match, f"operator-versions.env defines no {_PREFIX_VAR}"
    return match.group(1).strip()


def _env_domains() -> dict[str, str]:
    """The zone-apex hostname external-dns manages, per Route 53 edge."""
    return {env: edge.hostname for env, edge in route53_edges().items()}


def _txt_name(dns_name: str, record_type: str, prefix: str) -> str:
    """The ownership TXT name, per external-dns `AffixNameMapper.ToTXTName`.

    Mirrors upstream `AffixNameMapper.ToTXTName` for the prefix-only case: the
    type is substituted into the prefix when it carries the template, otherwise
    prepended to the first label; the prefix then precedes the first label.
    """
    first, _, rest = dns_name.partition(".")
    record_type = record_type.lower()
    if _RECORD_TEMPLATE in prefix:
        prefix = prefix.replace(_RECORD_TEMPLATE, record_type)
    else:
        first = f"{record_type}-{first}"
    return f"{prefix}{first}.{rest}" if rest else f"{prefix}{first}"


def _inside(name: str, zone: str) -> bool:
    return name == zone or name.endswith(f".{zone}")


class TestTheConfiguredPrefix:
    def test_it_carries_the_record_type_and_ends_in_a_period(self) -> None:
        """The two conditions docs/registry/txt.md sets for apex domains."""
        prefix = _configured_prefix()
        assert _RECORD_TEMPLATE in prefix, (
            f"{_PREFIX_VAR}={prefix!r} lacks {_RECORD_TEMPLATE}: A and AAAA owners "
            f"would collide on one TXT name"
        )
        assert prefix.endswith("."), (
            f"{_PREFIX_VAR}={prefix!r} must end in '.', or the type is glued onto "
            f"the apex label and the TXT leaves the zone"
        )

    def test_the_install_passes_the_variable_not_a_literal(self) -> None:
        script = _INSTALL_OPERATORS.read_text()
        assert f'--set "txtPrefix=${{{_PREFIX_VAR}}}"' in script, (
            f"install-operators.sh does not set txtPrefix from ${_PREFIX_VAR}"
        )

    def test_the_install_asserts_the_flag_reached_the_container(self) -> None:
        script = _INSTALL_OPERATORS.read_text()
        assert f"--txt-prefix=${{{_PREFIX_VAR}}}" in script, (
            "nothing checks that --txt-prefix reached the external-dns container"
        )


class TestOwnershipRecordsStayInTheZone:
    def test_every_env_domain_keeps_its_owner_records_inside_it(self) -> None:
        """The domain filter is the zone, and the gateway hostname is its apex."""
        prefix = _configured_prefix()
        offenders = [
            f"{env}: {record_type} -> {_txt_name(domain, record_type, prefix)}"
            for env, domain in _env_domains().items()
            for record_type in _RECORD_TYPES
            if not _inside(_txt_name(domain, record_type, prefix), domain)
        ]
        assert not offenders, (
            f"these ownership TXT names fall outside their zone, so external-dns "
            f"skips them and stops owning the gateway record: {offenders}"
        )

    def test_the_check_would_catch_a_missing_prefix(self) -> None:
        """Non-vacuous: without a prefix, an apex owner leaves its zone."""
        domains = _env_domains()
        assert domains, "no deployment config declares a Route 53 edge"
        domain = next(iter(domains.values()))
        assert not _inside(_txt_name(domain, "A", ""), domain)
