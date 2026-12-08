"""Pick the text encoding of a CSV asset by decode-testing the whole file.

pyarrow's CSV reader decodes UTF-8 only, so a Latin-1 or Windows-1252 file
with accented names fails to load. The order tried is the asset's declared
charset, then UTF-8, then cp1252, then Latin-1 (which accepts every byte).

The file is scanned in chunks with one incremental decoder per candidate, so
memory stays at one chunk. A mostly-ASCII file whose first accent sits deep in
the file is therefore still decoded correctly, rather than failing past a
sniffed head.
"""

from __future__ import annotations

import codecs
from pathlib import Path

CHUNK_BYTES = 1 << 20

_FALLBACKS = ("utf-8", "cp1252")
_LATIN1 = frozenset({"iso8859-1"})


def charset_of(media_type: str | None) -> str | None:
    """The ``charset`` parameter of a media type, or None if absent or unknown."""
    if not media_type:
        return None
    for param in media_type.split(";")[1:]:
        key, _, value = param.partition("=")
        if key.strip().lower() == "charset":
            name = value.strip().strip("\"'")
            try:
                return codecs.lookup(name).name
            except LookupError:
                return None
    return None


def sniff_csv_encoding(path: Path, declared: str | None = None) -> str:
    """The first encoding in the preference order that decodes the whole file.

    A declared Latin-1 is trusted as is (it accepts every byte, so there is
    nothing to test). Otherwise Latin-1 is never tried: it is the terminal
    fallback once every stricter candidate has dropped out, and the scan stops
    as soon as none is left.
    """
    if declared and codecs.lookup(declared).name in _LATIN1:
        return codecs.lookup(declared).name
    candidates = [declared] if declared else []
    candidates += list(_FALLBACKS)
    decoders: dict[str, codecs.IncrementalDecoder] = {}
    for name in candidates:
        canonical = codecs.lookup(name).name
        if canonical in _LATIN1 or canonical in decoders:
            continue
        decoders[canonical] = codecs.getincrementaldecoder(canonical)()
    with path.open("rb") as fh:
        while decoders and (chunk := fh.read(CHUNK_BYTES)):
            for name in list(decoders):
                try:
                    decoders[name].decode(chunk, final=False)
                except UnicodeDecodeError:
                    del decoders[name]
    for name, decoder in decoders.items():
        try:
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            continue
        return name
    return "latin-1"
