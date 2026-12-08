"""Base configuration classes for Fangorn services.

Provides BaseLoadableSettings which extends pydantic-settings BaseSettings
with environment variable priority over init values.
"""

from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
)


class BaseLoadableSettings(BaseSettings):
    """Base settings class with environment variable priority.

    Extends pydantic-settings BaseSettings to prioritize environment variables
    over init values. All Fangorn service configs should inherit from this.

    Example:
        >>> class MyConfig(BaseLoadableSettings):
        ...     host: str = "localhost"
        ...     port: int = 8000
        ...
        >>> # Environment: MY_HOST=0.0.0.0
        >>> config = MyConfig()  # host="0.0.0.0", port=8000
    """

    @classmethod
    def settings_customize_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Customize settings sources to prioritize env vars over init values."""
        return (
            env_settings,
            dotenv_settings,
            init_settings,
        )
