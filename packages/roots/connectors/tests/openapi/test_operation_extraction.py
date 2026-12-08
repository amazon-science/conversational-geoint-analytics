"""Operation extraction — turning a parsed spec into Operation records."""

from __future__ import annotations

from pathlib import Path

import pytest

from fangorn.roots.connectors.openapi.spec import extract_operations, load_spec

FIXTURE = Path(__file__).parent / "fixtures" / "tic_tac_toe.yaml"


@pytest.fixture
async def spec():
    return await load_spec(f"file://{FIXTURE}")


class TestExtractOperations:
    async def test_one_operation_per_path_method(self, spec):
        ops = extract_operations(spec)
        names = {op.tool_name for op in ops}
        # get-board canonicalises `-` → `_`; the four operations survive.
        assert names == {"get_board", "get_square", "put_square", "reset_game"}

    async def test_path_params_become_required_properties(self, spec):
        ops = {op.tool_name: op for op in extract_operations(spec)}

        get_square = ops["get_square"]
        assert get_square.method == "get"
        assert get_square.path == "/board/{row}/{column}"
        assert set(get_square.tool_input_schema["properties"]) == {"row", "column"}
        assert set(get_square.tool_input_schema["required"]) == {"row", "column"}

    async def test_non_object_body_becomes_body_property(self, spec):
        # put-square's body schema is `type: string` (a bare `mark` enum),
        # not a JSON object — so it must surface as a single `body` field
        # rather than being inlined.
        put_square = next(
            op for op in extract_operations(spec) if op.tool_name == "put_square"
        )
        props = put_square.tool_input_schema["properties"]
        assert "body" in props
        assert props["body"]["type"] == "string"
        # Path params still there, alongside the body.
        assert "row" in props and "column" in props
        assert "body" in put_square.tool_input_schema["required"]
        # Non-object body ⇒ nothing inlined (the handler reads kwargs["body"]).
        assert put_square.inlined_body_property_names == ()

    def test_object_body_inlines_and_property_agrees(self):
        # An object-typed JSON body inlines its properties as top-level args,
        # and Operation.inlined_body_property_names — the ONE predicate the
        # invocation handler also branches on — must name exactly those. This
        # pins the published-schema side and the invocation side together so a
        # future relaxation of the "is object body" test can't drift one alone.
        spec = {
            "openapi": "3.0.0",
            "paths": {
                "/pets": {
                    "post": {
                        "operationId": "create-pet",
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "name": {"type": "string"},
                                            "age": {"type": "integer"},
                                        },
                                        "required": ["name"],
                                    }
                                }
                            },
                        },
                    }
                }
            },
        }
        op = extract_operations(spec)[0]
        # Property names the handler will reassemble from flat kwargs.
        assert op.inlined_body_property_names == ("name", "age")
        # Published schema inlined exactly those — no `body` field.
        props = op.tool_input_schema["properties"]
        assert set(props) == {"name", "age"}
        assert "body" not in props
        assert op.tool_input_schema["required"] == ["name"]

    async def test_include_methods_filters(self, spec):
        ops = extract_operations(spec, include_methods={"get"})
        assert {op.method for op in ops} == {"get"}
        assert {op.tool_name for op in ops} == {"get_board", "get_square"}

    async def test_exclude_tags_filters(self, spec):
        ops = extract_operations(spec, exclude_tags={"Admin"})
        assert "reset_game" not in {op.tool_name for op in ops}

    async def test_include_tags_narrows(self, spec):
        ops = extract_operations(spec, include_tags={"Admin"})
        assert {op.tool_name for op in ops} == {"reset_game"}

    def test_fallback_op_id_when_missing(self):
        # No operationId → we synthesise one from method + path slug.
        ops = extract_operations({
            "openapi": "3.0.0",
            "paths": {"/pets/{id}": {"get": {}}},
        })
        assert ops[0].tool_name == "get_pets_id"

    def test_dedupe_collisions(self):
        # Two paths that would collapse to the same name get suffixed.
        ops = extract_operations({
            "openapi": "3.0.0",
            "paths": {"/pets": {"get": {}}, "/pets/": {"get": {}}},
        })
        names = [o.tool_name for o in ops]
        assert names == ["get_pets", "get_pets_2"]
