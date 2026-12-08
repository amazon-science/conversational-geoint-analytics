"""Stand in for the browser that answers the agent's ``ui.snapshot()``.

A live chat turn whose submission declares the ``map_snapshot`` client
capability (``client_capabilities``) is offered ``ui.snapshot()``, which emits a
``capture_map_snapshot`` UI action and blocks its sandbox cell until someone
posts a picture to ``POST /executions/{id}/map-snapshots/{request_id}``. In the
product that is the user's browser. The eval harness has none, so this
responder watches the execution's event buffer while the turn runs and posts a
generated image instead.

The images are drawn here, with no imaging dependency (the eval job image does
not ship Pillow), as plain PNGs:

- ``codeword``: a map-like frame with a random word and number printed on it.
  The word is drawn per run and appears nowhere else, so an answer that names
  it proves the model read the image rather than guessed from the prompt.
- ``speck``: a whole-map view with the data shrunk to a few pixels.
- ``heatmap``: the same data spread into a large, readable blob.

A scenario lists its frames in order (``metadata.map_snapshot.frames``). The
first capture gets the first frame. The responder moves to the next frame only
when the agent changed the view since its last capture, so a snapshot taken
without acting on the previous one shows the same picture, as a real map would.
The last frame then answers every later capture. A view change is one of
:data:`VIEW_CHANGING_ACTIONS`, the same set Entmoot uses to remind the agent to
look (``_MAP_CHANGING_ACTIONS`` in ``sandbox/sdk/ui.py``).
"""

from __future__ import annotations

import base64
import math
import random
import struct
import zlib
from typing import Any

import httpx

# ── Constants ────────────────────────────────────────────────────────────

SNAPSHOT_ACTION = "capture_map_snapshot"
MAP_SNAPSHOT_CAPABILITY = "map_snapshot"
# Mirrors Entmoot's _MAP_CHANGING_ACTIONS (sandbox/sdk/ui.py); a test pins them.
# The eval job image does not ship Entmoot, so it is restated, not imported.
VIEW_CHANGING_ACTIONS = frozenset({
    "set_active_dataset",
    "set_layer_style",
    "filter_dataset",
    "fit_to_data",
    "fit_to_bounds",
    "set_map_view",
})
FRAME_NAMES = ("codeword", "speck", "heatmap")

_WIDTH = 800
_HEIGHT = 500
_WATER = (170, 200, 222)
_LAND = (233, 227, 206)
_LABEL = (255, 255, 255)
_INK = (20, 20, 20)
_POINT = (214, 39, 40)

# Words and digits chosen so no glyph reads as another: no 0/O or 1/I pairs.
_WORDS = (
    "HERON",
    "OSPREY",
    "PLOVER",
    "CONDOR",
    "CURLEW",
    "GANNET",
    "PETREL",
    "DUNLIN",
    "SISKIN",
    "MERLIN",
    "AVOCET",
    "BUNTING",
)
_DIGITS = "2345789"

# 5x7 bitmap glyphs for the codeword alphabet (``#`` = ink).
_GLYPHS: dict[str, tuple[str, ...]] = {
    "A": (".###.", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "B": ("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
    "C": (".###.", "#...#", "#....", "#....", "#....", "#...#", ".###."),
    "D": ("####.", "#...#", "#...#", "#...#", "#...#", "#...#", "####."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "G": (".###.", "#...#", "#....", "#.###", "#...#", "#...#", ".####"),
    "H": ("#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "I": (".###.", "..#..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "K": ("#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"),
    "L": ("#....", "#....", "#....", "#....", "#....", "#....", "#####"),
    "M": ("#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#", "#...#"),
    "N": ("#...#", "#...#", "##..#", "#.#.#", "#..##", "#...#", "#...#"),
    "O": (".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "P": ("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": (".####", "#....", "#....", ".###.", "....#", "....#", "####."),
    "T": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "U": ("#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "V": ("#...#", "#...#", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "W": ("#...#", "#...#", "#...#", "#.#.#", "#.#.#", "#.#.#", ".#.#."),
    "Y": ("#...#", "#...#", ".#.#.", "..#..", "..#..", "..#..", "..#.."),
    "2": (".###.", "#...#", "....#", "...#.", "..#..", ".#...", "#####"),
    "3": ("#####", "...#.", "..#..", "...#.", "....#", "#...#", ".###."),
    "4": ("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
    "5": ("#####", "#....", "####.", "....#", "....#", "#...#", ".###."),
    "7": ("#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."),
    "8": (".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": (".###.", "#...#", "#...#", ".####", "....#", "...#.", ".##.."),
    " ": (".....",) * 7,
}
_GLYPH_SCALE = 10

# ── Types ────────────────────────────────────────────────────────────────

_Color = tuple[int, int, int]


# ── Classes ──────────────────────────────────────────────────────────────


class MapSnapshotResponder:
    """Answer one scenario-run's ``capture_map_snapshot`` requests.

    Call :meth:`poll` between status checks while a turn runs. It reads the
    UI actions emitted since the last poll, records them in order, and posts
    a frame for each capture it has not answered yet: the current one, or the
    next one if the view changed since the previous capture.

    Attributes:
        codeword: The word and number printed on the ``codeword`` frame, or
            ``""`` when the scenario serves no such frame.
        ui_actions: Every UI action seen, in emission order, captures included.
        answered: How many capture requests got an image.
        errors: Reply failures, for the run's error list.
    """

    def __init__(self, frames: list[str], rng: random.Random | None = None) -> None:
        """Prepare the frames a scenario serves.

        Args:
            frames: Frame names, advanced on a view change; the last repeats.
            rng: Source for the codeword (seeded in tests).

        Raises:
            ValueError: No frames, or a name outside :data:`FRAME_NAMES`.
        """
        if not frames:
            raise ValueError("map_snapshot.frames must name at least one frame")
        unknown = [f for f in frames if f not in FRAME_NAMES]
        if unknown:
            raise ValueError(
                f"Unknown map_snapshot frames {unknown}; use {list(FRAME_NAMES)}"
            )
        self.codeword = (
            draw_codeword(rng or random.Random()) if ("codeword" in frames) else ""
        )
        self._images = [render_frame(name, self.codeword) for name in frames]
        # Event sequences restart with each execution (one per turn), so the
        # read cursor is per execution; frames and the action record are not.
        self._execution_id = ""
        self._after = 0
        self._seen_sequences: set[int] = set()
        self._answered_ids: set[str] = set()
        self._frame = 0
        self._has_captured = False
        self._view_changed = False
        self.ui_actions: list[str] = []
        self.answered = 0
        self.errors: list[str] = []

    async def poll(
        self,
        client: httpx.AsyncClient,
        entmoot_url: str,
        headers: dict[str, str],
        execution_id: str,
    ) -> None:
        """Answer every capture request emitted since the last poll.

        Network errors are swallowed: the next poll retries the read, and an
        unanswered capture surfaces as the agent's own timeout.

        Args:
            client: HTTP client for the Entmoot API.
            entmoot_url: Entmoot base URL.
            headers: Auth headers of the user who submitted the execution.
            execution_id: The running execution.
        """
        if execution_id != self._execution_id:
            self._execution_id = execution_id
            self._after = 0
            self._seen_sequences = set()
        base = f"{entmoot_url}/api/v1/executions/{execution_id}"
        try:
            response = await client.get(
                f"{base}/events",
                headers=headers,
                params={"format": "json", "after": self._after},
            )
            response.raise_for_status()
            events = response.json()
        except (httpx.HTTPError, ValueError):
            return
        if not isinstance(events, list):
            return

        for event in events:
            if not isinstance(event, dict):
                continue
            sequence = event.get("sequence")
            if isinstance(sequence, int):
                if sequence in self._seen_sequences:
                    continue
                self._seen_sequences.add(sequence)
                self._after = max(self._after, sequence)
            if event.get("type") != "ui_action":
                continue
            action = str(event.get("action") or "")
            self.ui_actions.append(action)
            if action != SNAPSHOT_ACTION:
                if action in VIEW_CHANGING_ACTIONS and self._has_captured:
                    self._view_changed = True
                continue
            params = event.get("params") or {}
            request_id = params.get("request_id") if isinstance(params, dict) else None
            if not isinstance(request_id, str) or not request_id:
                continue
            if request_id in self._answered_ids:
                continue
            if self._view_changed:
                self._frame = min(self._frame + 1, len(self._images) - 1)
                self._view_changed = False
            self._has_captured = True
            await self._reply(
                client, base, headers, request_id, self._images[self._frame]
            )

    async def _reply(
        self,
        client: httpx.AsyncClient,
        base: str,
        headers: dict[str, str],
        request_id: str,
        image: bytes,
    ) -> None:
        self._answered_ids.add(request_id)
        try:
            response = await client.post(
                f"{base}/map-snapshots/{request_id}",
                headers=headers,
                json={
                    "image_base64": base64.b64encode(image).decode("ascii"),
                    "media_type": "image/png",
                    "width": _WIDTH,
                    "height": _HEIGHT,
                },
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            self.errors.append(f"map snapshot reply failed: {exc}")
            return
        self.answered += 1


# ── Functions ────────────────────────────────────────────────────────────


def draw_codeword(rng: random.Random) -> str:
    """Pick a word and a four-digit number, e.g. ``"PLOVER 4827"``."""
    number = "".join(rng.choice(_DIGITS) for _ in range(4))
    return f"{rng.choice(_WORDS)} {number}"


def render_frame(name: str, codeword: str = "") -> bytes:
    """Draw one named frame as a PNG.

    Args:
        name: One of :data:`FRAME_NAMES`.
        codeword: Text for the ``codeword`` frame.

    Returns:
        PNG bytes, ``_WIDTH`` x ``_HEIGHT``.
    """
    pixels = bytearray(bytes(_WATER) * (_WIDTH * _HEIGHT))
    _fill(pixels, 0, 0, int(_WIDTH * 0.62), _HEIGHT, _LAND)
    if name == "codeword":
        _draw_label(pixels, codeword)
    elif name == "speck":
        cx, cy = int(_WIDTH * 0.42), int(_HEIGHT * 0.55)
        _fill(pixels, cx - 3, cy - 3, cx + 3, cy + 3, _POINT)
    elif name == "heatmap":
        _draw_heat(pixels, int(_WIDTH * 0.42), int(_HEIGHT * 0.55), 170)
    else:
        raise ValueError(f"Unknown frame {name!r}")
    return _encode_png(pixels)


def _fill(pixels: bytearray, x0: int, y0: int, x1: int, y1: int, color: _Color) -> None:
    x0, x1 = max(0, x0), min(_WIDTH, x1)
    y0, y1 = max(0, y0), min(_HEIGHT, y1)
    if x0 >= x1 or y0 >= y1:
        return
    run = bytes(color) * (x1 - x0)
    for y in range(y0, y1):
        start = (y * _WIDTH + x0) * 3
        pixels[start : start + len(run)] = run


def _draw_label(pixels: bytearray, text: str) -> None:
    cell = 6 * _GLYPH_SCALE  # 5 columns of ink + 1 of spacing
    text_w = len(text) * cell - _GLYPH_SCALE
    text_h = 7 * _GLYPH_SCALE
    x0 = (_WIDTH - text_w) // 2
    y0 = (_HEIGHT - text_h) // 2
    pad = 2 * _GLYPH_SCALE
    _fill(pixels, x0 - pad, y0 - pad, x0 + text_w + pad, y0 + text_h + pad, _LABEL)
    for i, char in enumerate(text):
        glyph = _GLYPHS[char]
        for row, bits in enumerate(glyph):
            for col, bit in enumerate(bits):
                if bit == "#":
                    gx = x0 + i * cell + col * _GLYPH_SCALE
                    gy = y0 + row * _GLYPH_SCALE
                    _fill(pixels, gx, gy, gx + _GLYPH_SCALE, gy + _GLYPH_SCALE, _INK)


def _draw_heat(pixels: bytearray, cx: int, cy: int, radius: int) -> None:
    # Red core fading to yellow, then blended into the base map at the rim.
    for y in range(max(0, cy - radius), min(_HEIGHT, cy + radius)):
        for x in range(max(0, cx - radius), min(_WIDTH, cx + radius)):
            d = math.hypot(x - cx, y - cy) / radius
            if d >= 1.0:
                continue
            i = (y * _WIDTH + x) * 3
            heat = (255, int(40 + 200 * d), 30)
            alpha = 1.0 - d**2
            for c in range(3):
                pixels[i + c] = int(heat[c] * alpha + pixels[i + c] * (1 - alpha))


def _encode_png(pixels: bytearray) -> bytes:
    stride = _WIDTH * 3
    raw = b"".join(
        b"\x00" + bytes(pixels[y * stride : (y + 1) * stride]) for y in range(_HEIGHT)
    )

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", _WIDTH, _HEIGHT, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def snapshot_frames(metadata: dict[str, Any] | None) -> list[str] | None:
    """The frames a scenario's ``metadata.map_snapshot`` asks for.

    Args:
        metadata: The scenario's metadata.

    Returns:
        Frame names (``["codeword"]`` when the spec names none), or None when
        the scenario has no ``map_snapshot`` block.
    """
    spec = (metadata or {}).get("map_snapshot")
    if not spec:
        return None
    frames = spec.get("frames") if isinstance(spec, dict) else None
    return list(frames) if frames else ["codeword"]


__all__ = [
    "MAP_SNAPSHOT_CAPABILITY",
    "FRAME_NAMES",
    "SNAPSHOT_ACTION",
    "VIEW_CHANGING_ACTIONS",
    "MapSnapshotResponder",
    "draw_codeword",
    "render_frame",
    "snapshot_frames",
]
