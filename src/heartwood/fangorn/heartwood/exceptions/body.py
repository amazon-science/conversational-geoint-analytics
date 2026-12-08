"""The JSON body every service sends with a failed HTTP request."""

from __future__ import annotations

from pydantic import BaseModel

from .codes import ErrorCode


class ErrorBody(BaseModel):
    """``{"detail", "error_code"}``: the failure and its structured class.

    One definition for the producers (Warden's refusals, Xylem's invoke route)
    and the consumer (Entmoot's client), so renaming a key cannot silently drop
    clients back to guessing the class from the HTTP status.
    """

    detail: str
    error_code: ErrorCode

    def to_content(self) -> dict[str, str]:
        """The body as a JSON-ready dict."""
        return self.model_dump(mode="json")

    @classmethod
    def parse(cls, body: object) -> ErrorBody | None:
        """Read a response body as an ``ErrorBody``; None if it is not one.

        Args:
            body: Decoded JSON of an error response (any shape).

        Returns:
            The parsed body, or None for a body without a recognised
            ``error_code`` (a proxy's page, a bare framework 404, a new code).
        """
        try:
            return cls.model_validate(body)
        except Exception:  # noqa: BLE001 — any non-matching shape means "no code"
            return None


__all__ = ["ErrorBody"]
