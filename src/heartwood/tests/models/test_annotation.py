"""Tests for Annotation model and AnnotationNamespace enum."""

from fangorn.heartwood.models.annotation import AnnotationNamespace


class TestAnnotationNamespace:
    """Tests for annotation namespace classification."""

    def test_mutable_namespaces(self):
        mutable = AnnotationNamespace.mutable()
        assert AnnotationNamespace.TAG in mutable
        assert AnnotationNamespace.LABEL in mutable
        assert AnnotationNamespace.USER in mutable

    def test_immutable_namespaces_not_mutable(self):
        mutable = AnnotationNamespace.mutable()
        assert AnnotationNamespace.SYSTEM not in mutable

    def test_is_mutable_simple_key(self):
        assert AnnotationNamespace.is_mutable("tag") is True
        assert AnnotationNamespace.is_mutable("system") is False

    def test_is_mutable_namespaced_key(self):
        assert AnnotationNamespace.is_mutable("user:preference") is True
        assert AnnotationNamespace.is_mutable("label") is True

    def test_is_mutable_unknown_namespace(self):
        assert AnnotationNamespace.is_mutable("unknown:key") is False
        assert AnnotationNamespace.is_mutable("random") is False

    def test_enum_values_are_strings(self):
        for ns in AnnotationNamespace:
            assert isinstance(ns.value, str)
