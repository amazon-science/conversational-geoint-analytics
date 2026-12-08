"""SDK namespaces self-document on a mis-called signature.

When the agent guesses a method's arguments wrong, Python raises a bare
TypeError at arg-binding time — before the call reaches the gateway, so the
invoker's schema-hint self-heal never fires. Without a signature in the error,
the agent re-guesses and each failed guess is a permanent tool-pair bloating
context. These tests pin the fix: SandboxNamespace re-raises binding TypeErrors
with the method's real signature + one-line doc inline.
"""

from __future__ import annotations

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SandboxNamespace


class _Sample(SandboxNamespace):
    def tag_visits(self, tracks: str, hotspots: str, entity_id_col: str) -> str:
        """Tag track observations with hotspot membership."""
        return f"{tracks}:{hotspots}:{entity_id_col}"

    def boom(self) -> None:
        """A method whose body raises TypeError unrelated to binding."""
        raise TypeError("internal explosion")


def test_missing_arg_error_carries_signature_and_doc():
    ns = _Sample()
    with pytest.raises(TypeError) as exc:
        ns.tag_visits(tracks="a")  # missing hotspots, entity_id_col
    msg = str(exc.value)
    assert "Correct signature: tag_visits(" in msg
    assert "entity_id_col" in msg
    # First docstring line is surfaced too.
    assert "Tag track observations" in msg


def test_unexpected_keyword_error_carries_signature():
    ns = _Sample()
    with pytest.raises(TypeError) as exc:
        ns.tag_visits(tracks="a", hotspots="b", entity_id_col="c", bogus="x")
    assert "Correct signature: tag_visits(" in str(exc.value)


def test_correct_call_is_unaffected():
    ns = _Sample()
    assert ns.tag_visits("a", "b", "c") == "a:b:c"


def test_internal_typeerror_is_not_relabeled():
    """A TypeError from inside the body (not arg binding) passes through as-is —
    it must not be dressed up with a misleading signature hint."""
    ns = _Sample()
    with pytest.raises(TypeError) as exc:
        ns.boom()
    assert str(exc.value) == "internal explosion"
    assert "Correct signature" not in str(exc.value)


def test_unknown_method_suggests_close_name():
    """Guessing a non-existent method (e.g. reconstruct_tracks vs
    segment_tracks) must list the real methods and name a close match, not just
    raise a bare AttributeError the agent guesses past."""
    ns = _Sample()
    with pytest.raises(AttributeError) as exc:
        ns.tag_visit  # close typo of tag_visits
    msg = str(exc.value)
    assert "Did you mean: tag_visits" in msg
    assert "Available:" in msg and "tag_visits" in msg


def test_unknown_method_with_no_close_match_still_lists_methods():
    ns = _Sample()
    with pytest.raises(AttributeError) as exc:
        ns.totally_unrelated_xyz
    msg = str(exc.value)
    assert "Available:" in msg and "tag_visits" in msg


def test_private_attribute_miss_is_plain_attribute_error():
    """A private-name miss stays a plain AttributeError (no method list) so
    normal Python introspection / hasattr('_x') behaves."""
    ns = _Sample()
    with pytest.raises(AttributeError):
        ns._nonexistent_private
