"""Whose chat session a piece of carried state belongs to."""

from urllib.parse import quote

from pydantic import BaseModel, ConfigDict


class SessionKey(BaseModel):
    """One user's chat session in one workspace: whose carried state this is."""

    model_config = ConfigDict(frozen=True)

    workspace_id: str
    user_id: str
    session_id: str

    def suffix(self) -> str:
        """The Valkey key suffix: workspace, owner and session id, each escaped."""
        return ":".join(
            quote(part, safe="")
            for part in (self.workspace_id, self.user_id, self.session_id)
        )


__all__ = ["SessionKey"]
