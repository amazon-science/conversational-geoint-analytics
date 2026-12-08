"""``ErrorBody`` is the one shape producers send and clients read."""

import pytest

from fangorn.heartwood.exceptions import ErrorBody, ErrorCode


class TestErrorBody:
    def test_round_trips_through_json_content(self):
        body = ErrorBody(detail="gone", error_code=ErrorCode.DATASET_NOT_FOUND)

        assert body.to_content() == {
            "detail": "gone",
            "error_code": "DATASET_NOT_FOUND",
        }
        assert ErrorBody.parse(body.to_content()) == body

    @pytest.mark.parametrize(
        "body",
        [
            {"detail": "x"},
            {"detail": "x", "error_code": "NOT_A_CODE"},
            {"detail": ["validation list"], "error_code": "VALIDATION_ERROR"},
            "<html>bad gateway</html>",
            None,
        ],
    )
    def test_other_shapes_have_no_code(self, body):
        assert ErrorBody.parse(body) is None
