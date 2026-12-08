"""Tests for the deterministic plain-English script step summary."""

from __future__ import annotations

from fangorn.entmoot.domain.script_graph import summarize_graph, summarize_steps


class TestSummarizeSteps:
    def test_empty_or_blank_is_empty(self):
        assert summarize_steps("") == []
        assert summarize_steps("   \n  ") == []

    def test_unparseable_code_is_empty_not_raise(self):
        assert summarize_steps("def (:\n  oops") == []

    def test_fetch_source_named(self):
        steps = summarize_steps(
            'fires = data.sources.usa_wildfires(where="1=1")\nfires'
        )
        assert steps == ["Fetch data from usa_wildfires"]

    def test_multistep_fetch_then_sql_in_run_order(self):
        code = (
            'fires = data.sources.usa_wildfires(where="1=1")\n'
            "summary = analytics.sql([fires], 'SELECT COUNT(*) FROM t')\n"
            "summary"
        )
        assert summarize_steps(code) == [
            "Fetch data from usa_wildfires",
            "Run a SQL query",
        ]

    def test_chainable_handle_sql_described(self):
        code = (
            'fires = data.sources.usa_wildfires(where="1=1")\n'
            'counted = fires.sql("SELECT COUNT(*) FROM t")\n'
            "counted"
        )
        assert summarize_steps(code) == [
            "Fetch data from usa_wildfires",
            "Query the result with SQL",
        ]

    def test_report_and_capability(self):
        code = "risk = capabilities.wildfire_risk(region='CA')\nreports.create([risk])"
        steps = summarize_steps(code)
        assert "Run the wildfire_risk model" in steps
        assert "Build an artifact" in steps

    def test_ml_train_and_deploy_are_described(self):
        # ml is a real sandbox namespace; its steps must not be silently
        # dropped from the summary.
        code = "model = ml.train(dataset='d', target='y')\nml.deploy(model)"
        assert summarize_steps(code) == ["Train a model", "Deploy a model"]

    def test_alerts_verbs_are_described(self):
        # The whole point of the namespace fix: `alerts` is granted to every saved
        # script, and a script whose only job is declaring alert state used to
        # produce an empty step list.
        code = "alerts.alarm('high risk')\nalerts.ok('all clear')"
        assert summarize_steps(code) == ["Raise the alert", "Clear the alert"]

    def test_alerts_only_script_still_has_steps(self):
        # The exact shape that rendered nothing before: no data, no analytics, just
        # a declared verdict.
        steps = summarize_steps("alerts.alarm('gap exceeded 4h')")
        assert steps == ["Raise the alert"]

    def test_unknown_sdk_verb_falls_back_to_generic(self):
        # A known namespace with an unmapped verb still produces a step, so the
        # list never silently drops an operation.
        steps = summarize_steps("data.frobnicate(x=1)")
        assert steps == ["Call data.frobnicate"]

    def test_pure_python_glue_is_skipped(self):
        # Local helpers / builtins aren't SDK ops — no noise steps.
        code = "x = len([1, 2, 3])\ny = str(x)\nprint(y)"
        assert summarize_steps(code) == []

    def test_deterministic_same_code_same_steps(self):
        code = 'a = data.sources.s()\nb = analytics.sql([a], "q")'
        assert summarize_steps(code) == summarize_steps(code)


class TestSummarizeGraph:
    """The dataflow projection the viewport's diagram renders.

    Edges come from REAL variable dataflow parsed server-side (one step's
    assigned var read by a later step), so the UI never infers structure.
    """

    def test_empty_and_unparseable_yield_empty_graph(self):
        for code in ("", "   \n ", "def (:\n  oops"):
            g = summarize_graph(code)
            assert g.nodes == []
            assert g.edges == []

    def test_fetch_sql_report_chains_in_dataflow_order(self):
        code = (
            'fires = data.sources.usa_wildfires(where="1=1")\n'
            'summary = analytics.sql([fires], "SELECT COUNT(*) FROM t")\n'
            "reports.create([summary])"
        )
        g = summarize_graph(code)
        assert [n.label for n in g.nodes] == [
            "Fetch data from usa_wildfires",
            "Run a SQL query",
            "Build an artifact",
        ]
        # kinds drive node styling — the UI must not infer them from the label.
        assert [n.kind for n in g.nodes] == ["source", "transform", "report"]
        assert [n.call for n in g.nodes] == [
            "data.sources",
            "analytics.sql",
            "reports.create",
        ]
        ids = [n.id for n in g.nodes]
        assert [(e.source, e.target) for e in g.edges] == [
            (ids[0], ids[1]),
            (ids[1], ids[2]),
        ]

    def test_fluent_handle_call_links_to_its_receiver(self):
        # ``fires.sql(...)`` consumes ``fires`` even though it's not an arg.
        code = (
            'fires = data.sources.usa_wildfires(where="1=1")\n'
            'counted = fires.sql("SELECT COUNT(*) FROM t")\n'
            "counted"
        )
        g = summarize_graph(code)
        assert len(g.nodes) == 2
        assert [(e.source, e.target) for e in g.edges] == [
            (g.nodes[0].id, g.nodes[1].id)
        ]

    def test_reassigned_variable_links_to_most_recent_producer(self):
        # ``d`` is rewritten; the report must link to the SQL step (the latest
        # writer), and the SQL step must not self-edge on its own output.
        code = 'd = data.sources.a()\nd = analytics.sql([d], "q")\nreports.create([d])'
        g = summarize_graph(code)
        n1, n2, n3 = (n.id for n in g.nodes)
        assert [(e.source, e.target) for e in g.edges] == [(n1, n2), (n2, n3)]

    def test_independent_steps_have_no_edges(self):
        g = summarize_graph("a = data.sources.x()\nb = data.sources.y()")
        assert len(g.nodes) == 2
        assert g.edges == []

    def test_alerts_node_carries_the_alert_kind(self):
        # The UI colours and labels a node by `kind`, so an unmapped namespace
        # renders as the generic "Step" and tells the reader nothing.
        g = summarize_graph("alerts.alarm('high risk')")
        assert [n.kind for n in g.nodes] == ["alert"]
        assert g.nodes[0].label == "Raise the alert"

    def test_alerts_chains_from_the_analysis_that_feeds_it(self):
        # A declared verdict downstream of a query is the real script shape.
        g = summarize_graph('rows = analytics.sql("select 1")\nalerts.alarm(rows)')
        assert [n.kind for n in g.nodes] == ["transform", "alert"]
        assert [(e.source, e.target) for e in g.edges] == [
            (g.nodes[0].id, g.nodes[1].id)
        ]

    def test_ml_train_then_deploy_links(self):
        g = summarize_graph('m = ml.train(dataset="d", target="y")\nml.deploy(m)')
        assert [n.kind for n in g.nodes] == ["model", "model"]
        assert [(e.source, e.target) for e in g.edges] == [
            (g.nodes[0].id, g.nodes[1].id)
        ]

    def test_nested_calls_follow_evaluation_order_and_link(self):
        code = 'reports.create([analytics.sql([data.sources.x()], "SELECT 1")])'

        g = summarize_graph(code)

        assert [node.call for node in g.nodes] == [
            "data.sources",
            "analytics.sql",
            "reports.create",
        ]
        assert [(edge.source, edge.target) for edge in g.edges] == [
            ("n1", "n2"),
            ("n2", "n3"),
        ]

    def test_node_lines_are_source_lines(self):
        g = summarize_graph('a = data.sources.x()\n\nb = analytics.sql([a], "q")')
        assert [n.line for n in g.nodes] == [1, 3]

    def test_graph_labels_match_the_flat_steps(self):
        # The two projections must never disagree — same walk, same steps.
        code = (
            'fires = data.sources.usa_wildfires(where="1=1")\n'
            'summary = analytics.sql([fires], "q")\n'
            "reports.create([summary])"
        )
        assert [n.label for n in summarize_graph(code).nodes] == summarize_steps(code)

    def test_deterministic_same_code_same_graph(self):
        code = 'a = data.sources.s()\nb = analytics.sql([a], "q")'
        first, second = summarize_graph(code), summarize_graph(code)
        assert first.model_dump() == second.model_dump()


class TestParameterizedScripts:
    """A `$params.<name>` placeholder must not blank out both projections.

    The ScriptExecutor substitutes `$params.<name>` with token-aware
    ``params[...]`` lookups only at RUN time, so the STORED code contains that
    literal text — which is not valid Python. Parsing it raw raises SyntaxError,
    and since both projections degrade to empty on a parse failure, the viewport
    showed NO steps and NO Flow diagram for precisely the scripts that take
    parameters (found on a real
    vessel-monitoring script whose `threshold_hours = $params.threshold_hours`
    silently produced a 0-node graph).
    """

    _CODE = (
        "threshold = $params.threshold_hours\n"
        'rows = analytics.sql(["ais"], f"SELECT * FROM t WHERE x > {threshold}")\n'
        "reports.create([rows])"
    )

    def test_placeholder_does_not_blank_the_steps(self):
        steps = summarize_steps(self._CODE)
        assert steps, "a parameterized script must still describe its steps"
        assert len(steps) == 2

    def test_placeholder_does_not_blank_the_graph(self):
        graph = summarize_graph(self._CODE)
        assert [n.call for n in graph.nodes] == ["analytics.sql", "reports.create"]
        # Dataflow still links the query to the report that consumes it.
        assert [(e.source, e.target) for e in graph.edges] == [("n1", "n2")]

    def test_placeholder_inside_a_call_argument_is_handled(self):
        code = 'rows = analytics.sql(["ais"], $params.query)'
        assert [n.call for n in summarize_graph(code).nodes] == ["analytics.sql"]

    def test_genuinely_broken_code_still_yields_nothing(self):
        # The placeholder swap must not mask real syntax errors.
        assert summarize_steps("def broken(:") == []
        assert summarize_graph("def broken(:").nodes == []

    def test_artifacts_write_is_a_report_step(self):
        """``artifacts.write`` renders as the report step (post-rename name).

        The namespace was ``reports`` before the rename; if ``artifacts`` is
        missing from ``_SDK_NAMESPACES`` the call is not recognized as an SDK
        operation at all and the step vanishes from the viewport — a silent hole,
        not a styling nit. So assert the node EXISTS and is chained.
        """
        code = (
            'fires = data.sources.usa_wildfires(where="1=1")\n'
            'summary = analytics.sql([fires], "SELECT COUNT(*) FROM t")\n'
            'artifacts.write("Fires", summary)'
        )
        g = summarize_graph(code)
        assert [n.call for n in g.nodes] == [
            "data.sources",
            "analytics.sql",
            "artifacts.write",
        ]
        assert [n.kind for n in g.nodes] == ["source", "transform", "report"]
        assert g.nodes[-1].label == "Build an artifact"
        ids = [n.id for n in g.nodes]
        assert (ids[1], ids[2]) in [(e.source, e.target) for e in g.edges]

    def test_legacy_reports_namespace_still_renders(self):
        """Scripts SAVED before the rename still contain ``reports.create``.

        The graph is derived from stored code at read time, so dropping the old
        name would blank the report step on every pre-rename script.
        """
        g = summarize_graph('reports.create([analytics.sql([data.sources.x()], "q")])')
        assert [n.kind for n in g.nodes][-1] == "report"
        assert [n.label for n in g.nodes][-1] == "Build an artifact"
