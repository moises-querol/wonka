"""Model providers and the settings of one model, with no model SDK imported.

Commands that call no model read the configuration through this module, so it
must stay free of `wonka.models` and the SDKs it loads.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TypedDict

APIS = ("openai-chat", "openai-responses", "anthropic", "gemini")
# How hard a model reasons, in the only names the config uses: those of the
# OpenAI-compatible APIs, which their servers get unchanged.
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# The levels other APIs and providers name differently. One they lack becomes
# the nearest they have, rounding up.
_API_EFFORTS = {"anthropic": {"none": "low", "minimal": "low"}}
# Kimi K3, DeepSeek V4, and GLM-5.3 take low, high, or max.
_LOW_HIGH_MAX_EFFORTS = {
    "none": "low",
    "minimal": "low",
    "medium": "high",
    "xhigh": "max",
}
# Gemini takes minimal, low, medium, or high.
_GEMINI_EFFORTS = {"none": "minimal", "xhigh": "high", "max": "high"}


@dataclass(frozen=True)
class Provider:
    """A server that answers model requests, and how to reach it."""

    name: str
    api: str
    base_url: str | None = None
    api_key_env: str | None = None
    efforts: Mapping[str, str] | None = None
    """The levels of EFFORTS the provider names differently from its API."""
    max_output_tokens: int | None = None
    """The most tokens one answer may take, or None for the client's default."""

    def effort(self, effort: str) -> str:
        """Translate one of EFFORTS into the provider's own name for it."""
        renamed = {**_API_EFFORTS.get(self.api, {}), **(self.efforts or {})}
        return renamed.get(effort, effort)


def builtin_providers() -> dict[str, Provider]:
    """Return the providers Wonka knows without a config file."""
    return {
        "anthropic": Provider(
            "anthropic", "anthropic", api_key_env="ANTHROPIC_API_KEY"
        ),
        "openai": Provider("openai", "openai-responses", api_key_env="OPENAI_API_KEY"),
        "gemini": Provider(
            "gemini",
            # Gemini's own API, unlike its OpenAI-compatible one, reports each
            # answer's tokens once rather than summed over its streamed chunks.
            "gemini",
            api_key_env="GEMINI_API_KEY",
            efforts=_GEMINI_EFFORTS,
        ),
        "mimo": Provider(
            "mimo",
            # Not in MiMo's documentation, but it keeps the model's reasoning
            # across tool calls, as MiMo asks; the OpenAI Chat Completions
            # client drops it. Its documented Anthropic API at /anthropic
            # keeps it too.
            "openai-responses",
            base_url="https://api.xiaomimimo.com/v1",
            api_key_env="MIMO_API_KEY",
            # Far above any plan or tool call, thinking included, and far below
            # the ~130K tokens a model that loops writes before the server stops it.
            max_output_tokens=32_768,
        ),
        "moonshot": Provider(
            "moonshot",
            "openai-chat",
            # Keys issued in mainland China work only at https://api.moonshot.cn/v1.
            base_url="https://api.moonshot.ai/v1",
            api_key_env="MOONSHOT_API_KEY",
            efforts=_LOW_HIGH_MAX_EFFORTS,
        ),
        "deepseek": Provider(
            "deepseek",
            # Once a request carries tools, DeepSeek refuses every later one
            # that does not send back the model's reasoning: the Anthropic
            # client sends it back as thinking blocks, the OpenAI one drops it.
            "anthropic",
            base_url="https://api.deepseek.com/anthropic",
            api_key_env="DEEPSEEK_API_KEY",
            efforts=_LOW_HIGH_MAX_EFFORTS,
            # The Anthropic client does not know DeepSeek's models, so it would
            # cut their answers, reasoning included, at 4,096 tokens; DeepSeek
            # V4 allows 384K.
            max_output_tokens=65_536,
        ),
        "qwen": Provider(
            "qwen",
            # Qwen asks for the model's reasoning back with each tool result:
            # the Anthropic client sends it, the OpenAI one drops it.
            "anthropic",
            # Keys work only in the region that issued them.
            base_url="https://ap-southeast-1.maas.qwencloudapi.com/apps/anthropic",
            api_key_env="QWEN_API_KEY",
            # The Anthropic client does not know Qwen's models, so it would cut
            # their answers at 4,096 tokens; Qwen 3.5 and later allow 64K.
            max_output_tokens=65_536,
        ),
        "zai": Provider(
            "zai",
            # GLM reasons between tool calls and wants that reasoning back
            # with each tool result: the Anthropic client sends it, the OpenAI
            # one drops it.
            "anthropic",
            # Keys issued on open.bigmodel.cn work only at
            # https://open.bigmodel.cn/api/anthropic.
            base_url="https://api.z.ai/api/anthropic",
            api_key_env="ZAI_API_KEY",
            efforts=_LOW_HIGH_MAX_EFFORTS,
            # The Anthropic client does not know GLM's models, so it would cut
            # their answers at 4,096 tokens; GLM-5.3 allows 128K.
            max_output_tokens=65_536,
        ),
        "openrouter": Provider(
            "openrouter",
            # Many makers' models behind one key, named `<maker>/<model>`. On
            # its Chat Completions API, Wonka keeps the reasoning details it
            # streams and sends them back between tool calls, as it asks.
            "openai-chat",
            base_url="https://openrouter.ai/api/v1",
            api_key_env="OPENROUTER_API_KEY",
            # Its OpenAI-style reasoning_effort stops at xhigh.
            efforts={"max": "xhigh"},
        ),
        "ollama": Provider(
            "ollama", "openai-chat", base_url="http://localhost:11434/v1"
        ),
    }


# Where LangChain puts the tokens written to a provider's cache. It reports them
# by lifetime when the provider does, and then leaves `cache_creation` at 0.
CACHE_WRITES = (
    "cache_creation",
    "ephemeral_5m_input_tokens",
    "ephemeral_1h_input_tokens",
)


class LoggedSettings(TypedDict):
    """Which of the config's settings a step of the log ran with."""

    profile: str
    effort: str | None


@dataclass(frozen=True)
class ModelSettings:
    """Everything one agent or model call needs to know about its model.

    `reasoning_effort` is the provider's own name for the level, or None to
    leave the field out of requests. `max_output_tokens` caps one answer, or
    None for the client's default. `profile` names where the settings came
    from, for people to read.
    """

    provider: Provider
    model: str
    reasoning_effort: str | None
    timeout: int
    max_agent_steps: int
    max_retries: int = 3
    max_output_tokens: int | None = None
    profile: str = field(default="", compare=False)

    @property
    def label(self) -> str:
        """Name the model and its provider, as the log records them."""
        return f"{self.provider.name}:{self.model}"

    @property
    def logged(self) -> LoggedSettings:
        """The profile and effort the log records beside the model."""
        return {"profile": self.profile, "effort": self.reasoning_effort}


class ModelCallError(Exception):
    """A model call or agent run failed; the message says what to do about it."""
