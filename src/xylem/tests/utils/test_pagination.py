"""Tests for the opaque cursor codecs.

Keyset cursors carry a row's sort key rather than a position, which is what lets
a client scroll a list that is being written to. The properties that matter are
that a cursor round-trips exactly, and that anything else is *rejected* rather
than silently read as "start from the beginning" — that fallback is how a
scrolling reader ends up with duplicated rows.
"""

from datetime import datetime, timedelta, timezone

import pytest

from fangorn.xylem.utils.pagination import (
    decode_cursor,
    decode_keyset_cursor,
    encode_cursor,
    encode_keyset_cursor,
)


class TestOffsetCursor:
    def test_round_trips(self):
        assert decode_cursor(encode_cursor(150)) == 150

    def test_absent_cursor_is_the_first_page(self):
        assert decode_cursor(None) == 0

    def test_malformed_cursor_falls_back_to_the_first_page(self):
        # Long-standing behaviour of the offset codec, relied on by the routes
        # that still use it; the keyset codec deliberately does not do this.
        assert decode_cursor("not-base64") == 0


class TestKeysetCursor:
    def test_round_trips_the_sort_key(self):
        key = (datetime(2026, 8, 14, 15, 25, 47, tzinfo=timezone.utc), "ds-42")
        assert decode_keyset_cursor(encode_keyset_cursor(key)) == key

    def test_preserves_microseconds(self):
        # created_at is a timestamptz; truncating it would make two rows written
        # in the same second collide and page unstably.
        key = (datetime(2026, 8, 14, 15, 25, 47, 123456, tzinfo=timezone.utc), "ds-1")
        assert decode_keyset_cursor(encode_keyset_cursor(key)) == key

    def test_preserves_ids_containing_the_delimiter(self):
        # A naive "ts:id" encoding splits wrong on either half — the timestamp
        # contains colons too.
        key = (datetime(2026, 8, 14, tzinfo=timezone.utc), "ws:1/ds:2")
        assert decode_keyset_cursor(encode_keyset_cursor(key)) == key

    def test_absent_cursor_means_start_at_the_newest(self):
        assert decode_keyset_cursor(None) is None

    @pytest.mark.parametrize(
        "cursor",
        [
            "not-base64-at-all!!",
            encode_cursor(50),  # an offset cursor from the old scheme
        ],
    )
    def test_rejects_anything_it_did_not_issue(self, cursor):
        with pytest.raises(ValueError, match="malformed pagination cursor"):
            decode_keyset_cursor(cursor)

    def test_rejects_an_unknown_version(self):
        # Lets a future encoding change fail loudly instead of being mis-read.
        import base64
        import json

        forged = base64.urlsafe_b64encode(
            json.dumps({
                "v": 99,
                "t": "2026-08-14T00:00:00+00:00",
                "i": "ds-1",
            }).encode()
        ).decode()

        with pytest.raises(ValueError, match="unsupported pagination cursor version"):
            decode_keyset_cursor(forged)

    def test_distinct_keys_encode_distinctly(self):
        base = datetime(2026, 8, 14, tzinfo=timezone.utc)
        cursors = {
            encode_keyset_cursor((base, "ds-1")),
            encode_keyset_cursor((base, "ds-2")),
            encode_keyset_cursor((base + timedelta(seconds=1), "ds-1")),
        }
        assert len(cursors) == 3
