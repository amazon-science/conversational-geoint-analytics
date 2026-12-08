"""The prefix workspace datasets live under, shared by every roots server.

Each server's ``ROOTS_<X>_S3_PREFIX`` names where that server WRITES; the chart
scopes it per server, so it says nothing about where datasets live. The
location guard needs the latter, which is one platform-wide value: the chart
renders ``ROOTS_DATA_PREFIX`` into every roots server from ``components.yaml``
``storage.prefix``, the same value it renders as Xylem's ``XYLEM_S3_PREFIX``.
"""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.config.base import BaseLoadableSettings
from fangorn.heartwood.utils import DEFAULT_DATA_PREFIX

__all__ = ["DataPrefixSettings"]


class DataPrefixSettings(BaseLoadableSettings):
    """Where workspace datasets live (``ROOTS_DATA_PREFIX``)."""

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_",
        case_sensitive=False,
        extra="ignore",
    )

    data_prefix: str = Field(
        default=DEFAULT_DATA_PREFIX,
        description=(
            "Prefix under which workspace datasets live — the location "
            "guard's half of the read boundary. Must match the prefix Xylem "
            "writes with; distinct from each server's own output ``s3_prefix``."
        ),
    )
