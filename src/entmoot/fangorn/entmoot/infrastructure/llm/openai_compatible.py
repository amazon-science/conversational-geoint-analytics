"""OpenAI-compatible provider adapter.

Routes Entmoot's agent LLM calls to any OpenAI-spec HTTP gateway configured out
of band by base URL + API key — a LiteLLM proxy fronting a self-hosted model,
a sanctioned enterprise gateway, or another OpenAI-compatible surface. Lets an
environment run the agent on its own model instead of requiring Bedrock.

Unlike the Bedrock adapters this carries no AWS-region concept: one endpoint is
configured, so ``ModelRef.region`` is the fixed ``OPENAI_COMPATIBLE_REGION``
sentinel. Per the Entmoot layer rule this module imports none of
``infrastructure/llm/aws.py``.

Authentication supports a bearer API key and/or mutual-TLS (PKI) with a client
certificate, plus a custom CA bundle. When any TLS material is configured,
``create_model`` hands the OpenAI SDK a pre-built ``httpx.AsyncClient``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ClassVar

import httpx
import openai
from strands.models.model import Model
from strands.models.openai import OpenAIModel

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.llm import (
    OPENAI_COMPATIBLE_REGION,
    DiscoveredModel,
    LLMProvider,
    ModelAvailability,
    ModelCapabilities,
    ModelRef,
    ModelRoutingScope,
    OpenAIGatewayConfig,
)
from fangorn.entmoot.infrastructure.llm import base
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces.llm_settings_store import ILLMSettingsStore

# The OpenAI SDK requires a non-empty api_key string even when the gateway
# authenticates purely by mTLS. This placeholder is sent only when no key is
# configured; a PKI-only gateway ignores it.
_PLACEHOLDER_API_KEY = "not-used"  # noqa: S105  (not a secret — a sentinel)


class OpenAICompatibleAdapter(base.LLMProviderAdapter):
    """Provider adapter for an OpenAI-compatible gateway (chat completions API)."""

    provider: ClassVar[LLMProvider] = LLMProvider.OPENAI_COMPATIBLE

    def __init__(
        self,
        *,
        config: EntmootConfig | None = None,
        settings_store: "ILLMSettingsStore | None" = None,
    ) -> None:
        self._config = config or EntmootConfig()
        # An admin-stored gateway (LLMSettings.openai_gateway) overrides this
        # deploy's static env config. Cached as an instance attribute and
        # refreshed by discover()/probe_model() (both async, run before
        # create_model) since create_model itself is sync and can't await the
        # store. None when no settings_store is wired (e.g. a unit test),
        # leaving env config as the only source.
        self._settings_store = settings_store
        self._gateway: OpenAIGatewayConfig | None = None
        self._owned_client: openai.AsyncOpenAI | None = None
        self._owned_client_base_url: str | None = None

    async def _refresh_gateway(self) -> None:
        """Refresh the cached admin-stored gateway override from the store."""
        if self._settings_store is None:
            return
        try:
            self._gateway = (await self._settings_store.get()).openai_gateway
        except Exception as error:  # noqa: BLE001  (keep the last-known value)
            logger.warning(
                "Failed to read stored openai_compatible gateway config; "
                "keeping the last-known value",
                error=base.safe_error(error),
            )

    async def refresh_overrides(self) -> None:
        """Re-read admin-stored config so a later sync ``create_model`` sees it.

        In the API process discover()/probe_model() already refresh the cache;
        the worker calls neither, so it invokes this once per execution before
        building a model (see WorkerLoop) — otherwise an admin-stored gateway
        override would never reach the worker's adapter.
        """
        await self._refresh_gateway()

    def _resolved_base_url(self) -> str:
        if self._gateway is not None:
            return self._gateway.base_url.strip()
        return self._config.openai_base_url.strip()

    def _resolved_model_ids(self) -> list[str]:
        if self._gateway is not None:
            return list(self._gateway.model_ids)
        return list(self._config.openai_model_ids)

    def auth_warning(self) -> str | None:
        """A startup warning when the gateway is configured but has no auth, else None.

        A base URL with neither a bearer API key nor a client certificate means
        the adapter falls back to the placeholder key. Checked only against the
        env-configured base URL — an admin-stored gateway is not checked here or
        anywhere else; ``PUT /admin/llm/settings`` validates governance and the
        model chain but not the submitted ``openai_gateway``'s auth posture.
        """
        if not self._config.openai_base_url.strip():
            return None
        has_key = bool(self._config.openai_api_key.get_secret_value())
        has_cert = bool(self._config.openai_client_cert)
        if has_key or has_cert:
            return None
        return (
            "OpenAI-compatible gateway is configured with neither an API key nor "
            "a client certificate; requests will use a placeholder key and a "
            "gateway that requires authentication will reject them. Set "
            "ENTMOOT_OPENAI_API_KEY (or a PKI client cert) unless the gateway is "
            "intentionally unauthenticated."
        )

    # -- discovery ---------------------------------------------------------

    async def discover(self) -> base.ProviderDiscovery:
        """Enumerate the gateway's models, or none when it is not configured.

        With no base URL the adapter is inert, returning an empty result.
        Explicit model ids are advertised directly; otherwise the gateway's
        ``/models`` endpoint is listed.
        """
        await self._refresh_gateway()
        base_url = self._resolved_base_url()
        if not base_url:
            return base.ProviderDiscovery()
        observed_at = datetime.now(UTC)
        configured_ids = self._resolved_model_ids()
        if configured_ids:
            return base.ProviderDiscovery(
                models=[
                    self._model_from_id(model_id, observed_at=observed_at)
                    for model_id in configured_ids
                ]
            )
        try:
            raw = await self._list_catalog()
        except Exception as error:  # noqa: BLE001  (reachability is not fatal)
            logger.warning(
                "OpenAI-compatible catalog listing failed",
                base_url=base_url,
                error=base.safe_error(error),
            )
            return base.ProviderDiscovery(errors={"catalog": base.safe_error(error)})
        return base.ProviderDiscovery(
            models=[
                self._model_from_item(item, observed_at=observed_at)
                for item in raw
                if isinstance(item, dict) and (item.get("id") or item.get("model_id"))
            ]
        )

    async def _list_catalog(self) -> list[dict[str, Any]]:
        """List models through the gateway's OpenAI ``/models`` endpoint."""
        async with self._client() as client:
            page = await client.models.list()
        return [model.model_dump() for model in page.data]

    def _model_from_id(
        self, model_id: str, *, observed_at: datetime
    ) -> DiscoveredModel:
        """Build a selectable entry for an operator-declared model id.

        Declaring an id in ``openai_model_ids`` asserts the gateway serves it
        for Entmoot's tool-using agents, so it's advertised tool-capable; the
        capability probe still verifies before first real use.
        """
        capabilities = ModelCapabilities(
            chat=True, seads=True, streaming=True, tool_use=True
        )
        return DiscoveredModel(
            ref=self._ref(model_id),
            display_name=model_id,
            provider_name="OpenAI-compatible gateway",
            source_type="openai_compatible_configured",
            capabilities=capabilities,
            availability=ModelAvailability.AVAILABLE,
            selectable=True,
            base_selectable=True,
            discovered_at=observed_at,
            metadata={"configured": True},
        )

    def _model_from_item(
        self, item: dict[str, Any], *, observed_at: datetime
    ) -> DiscoveredModel:
        """Build an entry from one ``/models`` listing row.

        Selectable only when its metadata declares tool use — the capability
        Entmoot's code-native agents require. A gateway returning bare rows
        (no capabilities) is better configured through ``openai_model_ids``.
        """
        model_id = str(item.get("id") or item.get("model_id") or "")
        features = item.get("capabilities") or item.get("features") or []
        tool_use = base.feature_enabled(features, "tool")
        streaming = base.feature_enabled(features, "stream") if features else True
        reasons: list[str] = []
        availability = ModelAvailability.AVAILABLE
        selectable = tool_use
        if not tool_use:
            availability = ModelAvailability.UNSUPPORTED
            reasons.append(base.TOOL_CAPABILITY_UNVERIFIED)
        return DiscoveredModel(
            ref=self._ref(model_id),
            display_name=str(item.get("display_name") or item.get("name") or model_id),
            provider_name=str(
                item.get("owned_by")
                or item.get("provider")
                or "OpenAI-compatible gateway"
            ),
            source_type="openai_compatible_model",
            capabilities=ModelCapabilities(
                chat=tool_use, seads=tool_use, streaming=streaming, tool_use=tool_use
            ),
            availability=availability,
            selectable=selectable,
            base_selectable=selectable,
            disabled_reasons=reasons,
            discovered_at=observed_at,
            metadata=base.json_safe(item),
        )

    def _ref(self, model_id: str) -> ModelRef:
        return ModelRef(
            provider=LLMProvider.OPENAI_COMPATIBLE,
            model_id=model_id,
            region=OPENAI_COMPATIBLE_REGION,
            routing_scope=ModelRoutingScope.REGIONAL,
        )

    # -- probe -------------------------------------------------------------

    async def probe_model(self, ref: ModelRef) -> None:
        """Verify the model calls a forced tool via the chat completions API."""
        await self._refresh_gateway()
        async with self._client() as client:
            response = await client.chat.completions.create(
                model=ref.model_id,
                messages=[
                    {
                        "role": "user",
                        "content": base.TOOL_PROBE_INPUT,
                    }
                ],
                tools=[
                    {
                        "type": "function",
                        "function": {
                            "name": base.TOOL_PROBE_NAME,
                            "description": base.PROBE_TOOL_DESCRIPTION,
                            "parameters": {
                                "type": "object",
                                "properties": {},
                                "additionalProperties": False,
                            },
                        },
                    }
                ],
                tool_choice="required",
                max_tokens=base.MODEL_TEST_MAX_TOKENS,
                temperature=0,
            )
        base.raise_probe_verdict(
            has_probe_call=self._has_probe_call(response),
            was_truncated=self._was_truncated(response),
        )

    @staticmethod
    def _was_truncated(response: Any) -> bool:
        """Whether the probe turn hit the output-token budget before a call."""
        for choice in getattr(response, "choices", []) or []:
            if getattr(choice, "finish_reason", None) == "length":
                return True
        return False

    @staticmethod
    def _has_probe_call(response: Any) -> bool:
        for choice in getattr(response, "choices", []) or []:
            message = getattr(choice, "message", None)
            for call in getattr(message, "tool_calls", None) or []:
                function = getattr(call, "function", None)
                if getattr(function, "name", None) == base.TOOL_PROBE_NAME:
                    return True
        return False

    # -- model construction ------------------------------------------------

    def create_model(self, ref: ModelRef) -> Model:
        """Build a Strands ``OpenAIModel`` bound to the configured gateway.

        Uses Strands' caller-owned ``client=`` path (a cached, adapter-owned
        ``AsyncOpenAI``) rather than ``client_args``, which Strands rebuilds
        per request — see ``_caller_owned_client``.
        """
        return OpenAIModel(
            client=self._caller_owned_client(),
            model_id=ref.model_id,
            params={"max_tokens": self._config.openai_max_tokens},
        )

    # -- error taxonomy ----------------------------------------------------

    def is_candidate_failure(self, error: Exception) -> bool:
        """Whether an error condemns this candidate but permits routing fallback."""
        return base.is_openai_sdk_candidate_failure(error)

    # -- client wiring -----------------------------------------------------

    def _client(self) -> openai.AsyncOpenAI:
        """Build an OpenAI client for discovery/probe against the gateway.

        Uses the short ``catalog_read_timeout``/``catalog_connect_timeout``
        (not the inference budget) and disables the SDK's automatic retries.
        """
        return openai.AsyncOpenAI(
            max_retries=0,
            **self._client_args(
                read_timeout=(
                    self._config.openai_probe_read_timeout
                    or self._config.catalog_read_timeout
                ),
                connect_timeout=self._config.catalog_connect_timeout,
            ),
        )

    def _caller_owned_client(self) -> openai.AsyncOpenAI:
        """The adapter-owned, cached ``AsyncOpenAI`` client for inference.

        Always caller-owned, not just when TLS is set: the chart's default
        shape (in-cluster LiteLLM, plain HTTP) is the common case, and
        Strands' other path (``client_args``) rebuilds the client — and its
        httpx connection pool — on every turn with no reuse.

        Keyed on the resolved base URL, so a gateway override invalidates the
        cache on the next call. The superseded client is dropped, not closed
        (this method is sync; ``aclose`` is async), relying on the SDK's
        idle-connection handling — acceptable since overrides are infrequent.
        """
        base_url = self._resolved_base_url()
        if self._owned_client is None or self._owned_client_base_url != base_url:
            self._owned_client = openai.AsyncOpenAI(**self._client_args())
            self._owned_client_base_url = base_url
        return self._owned_client

    async def aclose(self) -> None:
        """Close the cached caller-owned client, if one was built.

        Called by the composition root on shutdown. Idempotent and a no-op
        when ``create_model`` was never called.
        """
        client = self._owned_client
        self._owned_client = None
        self._owned_client_base_url = None
        if client is not None:
            await client.close()

    def _client_args(
        self,
        *,
        read_timeout: float | None = None,
        connect_timeout: float | None = None,
    ) -> dict[str, Any]:
        """Assemble ``openai.AsyncOpenAI`` kwargs from configuration.

        The API key is read from the ``SecretStr`` only here, at the boundary,
        and never logged. When any TLS material is configured a pre-built
        ``httpx.AsyncClient`` carries the client certificate (mTLS/PKI) and CA
        bundle.

        ``read_timeout``/``connect_timeout`` default to the inference budget
        (``openai_read_timeout``/``openai_connect_timeout``). Discovery and the
        probe pass the short ``catalog_read_timeout``/``catalog_connect_timeout``
        instead, so a gateway that is slow to connect or stalls on read fails
        fast rather than holding the catalog's process-wide refresh lock.
        """
        cfg = self._config
        key = cfg.openai_api_key.get_secret_value() or _PLACEHOLDER_API_KEY
        args: dict[str, Any] = {
            "base_url": self._resolved_base_url(),
            "api_key": key,
            "timeout": httpx.Timeout(
                cfg.openai_read_timeout if read_timeout is None else read_timeout,
                connect=(
                    cfg.openai_connect_timeout
                    if connect_timeout is None
                    else connect_timeout
                ),
            ),
        }
        http_client = self._build_http_client()
        if http_client is not None:
            args["http_client"] = http_client
        return args

    def _build_http_client(self) -> httpx.AsyncClient | None:
        """Build an httpx client carrying the mTLS/PKI client cert, or None."""
        cfg = self._config
        if not cfg.openai_client_cert:
            return None
        cert: Any = (
            (cfg.openai_client_cert, cfg.openai_client_key)
            if cfg.openai_client_key
            else cfg.openai_client_cert
        )
        return httpx.AsyncClient(cert=cert)


__all__ = ["OpenAICompatibleAdapter"]
