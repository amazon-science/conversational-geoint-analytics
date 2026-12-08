"""Tests for the citation value objects: the caps and the lineage trace."""

from fangorn.heartwood.models import XylemConfig
from fangorn.xylem.domain.models import CitationLimits, ExtractionTrace


class TestCitationLimits:
    def test_defaults_are_the_config_defaults(self):

        limits = CitationLimits()
        fields = XylemConfig.model_fields

        assert limits.max_citations_per_call == fields["max_citations_per_call"].default
        assert (
            limits.max_citation_text_chars == fields["max_citation_text_chars"].default
        )
        assert limits.max_lineage_depth == fields["max_citation_lineage_depth"].default
        assert limits.max_lineage_nodes == fields["max_citation_lineage_nodes"].default

    def test_from_config_carries_every_field(self):

        config = XylemConfig(
            postgres_dsn="postgresql://test:test@localhost:5432/test",
            s3_bucket="test-bucket",
            warden_url="http://localhost:8001",
            max_citations_per_call=7,
            max_citation_text_chars=123,
            max_citation_lineage_depth=2,
            max_citation_lineage_nodes=9,
        )

        assert CitationLimits.from_config(config) == CitationLimits(
            max_citations_per_call=7,
            max_citation_text_chars=123,
            max_lineage_depth=2,
            max_lineage_nodes=9,
        )


class TestExtractionTrace:
    def test_a_new_trace_found_nothing_and_was_not_cut_short(self):
        trace = ExtractionTrace()

        assert trace.roots == []
        assert trace.truncated is False
        assert trace.unreadable is False
