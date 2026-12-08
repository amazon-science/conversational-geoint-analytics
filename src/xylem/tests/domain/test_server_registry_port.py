"""The server-registry port's update contract.

``UPDATABLE_SERVER_FIELDS`` is what ``PATCH /servers/{id}`` may write, and it is
an allowlist so that silence denies. The risk an allowlist carries is the
opposite of an annotation's: a field added to ``ServerRegistration`` is silently
un-updatable, and nobody finds out until an operator cannot edit it.

These tests make the two sets partition the model exactly, so adding a field
fails here until someone classifies it — the property an ``updatable=True``
annotation on the model would have bought, without moving one service's API
concern into the shared heartwood model, and without making a new field
writable by default.
"""

from fangorn.heartwood.models import ServerRegistration
from fangorn.xylem.domain.interfaces import (
    NOT_UPDATABLE_SERVER_FIELDS,
    UPDATABLE_SERVER_FIELDS,
)


def test_every_server_field_is_classified() -> None:
    """No field may be absent from both sets."""
    unclassified = (
        set(ServerRegistration.model_fields)
        - UPDATABLE_SERVER_FIELDS
        - set(NOT_UPDATABLE_SERVER_FIELDS)
    )
    assert not unclassified, (
        f"ServerRegistration fields {sorted(unclassified)} are in neither "
        "UPDATABLE_SERVER_FIELDS nor NOT_UPDATABLE_SERVER_FIELDS. Decide "
        "whether PATCH /servers/{id} may write them: add to the allowlist, or "
        "to NOT_UPDATABLE_SERVER_FIELDS with the reason it is not an "
        "operator's to assert."
    )


def test_no_field_is_in_both_sets() -> None:
    """A field cannot be both writable and refused."""
    both = UPDATABLE_SERVER_FIELDS & set(NOT_UPDATABLE_SERVER_FIELDS)
    assert not both, f"Fields classified twice: {sorted(both)}"


def test_neither_set_names_a_field_the_model_does_not_have() -> None:
    """A stale entry is a rule that silently governs nothing.

    The allowlist is compared against caller-supplied keys, so a name the model
    dropped would go on permitting a column that no longer exists.
    """
    fields = set(ServerRegistration.model_fields)
    assert not (UPDATABLE_SERVER_FIELDS - fields), (
        f"UPDATABLE_SERVER_FIELDS names non-fields: "
        f"{sorted(UPDATABLE_SERVER_FIELDS - fields)}"
    )
    assert not (set(NOT_UPDATABLE_SERVER_FIELDS) - fields), (
        f"NOT_UPDATABLE_SERVER_FIELDS names non-fields: "
        f"{sorted(set(NOT_UPDATABLE_SERVER_FIELDS) - fields)}"
    )


def test_identity_and_observed_state_are_refused() -> None:
    """The specific fields whose writability would be a bug.

    ``id`` is the key tool rows reference, so a "rename" would orphan a
    server's tools. The rest are what the heartbeat found, not what an operator
    wants.
    """
    for field in ("id", "health_status", "last_seen", "consecutive_failures"):
        assert field not in UPDATABLE_SERVER_FIELDS
        assert NOT_UPDATABLE_SERVER_FIELDS[field], f"{field} needs a stated reason"
