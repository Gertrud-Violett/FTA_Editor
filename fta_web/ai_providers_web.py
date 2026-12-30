"""The editor's own AI providers: the vendored ones, made to obey the endpoint
and to say when a reply was cut off.

The vendored ``ai_providers`` module is frozen, so the two things it gets
wrong are corrected here, in subclasses that :func:`install` puts in its
factory in place of the originals:

* **The endpoint decides the host.** Every client is given the endpoint
  typed in the settings dialog explicitly, which takes precedence over the
  ``ANTHROPIC_BASE_URL`` and ``GOOGLE_GEMINI_BASE_URL`` variables, so the key
  and the tree go to the address the dialog shows and to no other.
* **A reply that ended for length is reported.** Each ``send_message`` records
  in :func:`reply_was_cut_off` whether the provider stopped at the output
  limit (OpenAI and Azure ``finish_reason == "length"``, Anthropic
  ``stop_reason == "max_tokens"``, Gemini ``MAX_TOKENS``), for the thread that
  made the call.

Calls keep the vendored signature, ``send_message(api_key, endpoint, model,
messages, max_tokens=...)``, and the vendored deadline and retry settings,
read at call time from ``ai_providers``.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Dict, List, Optional, Tuple

import ai_providers  # on sys.path once ``config`` has been imported
from ai_providers import (
    AIProviderFactory,
    AnthropicProvider,
    GeminiProvider,
    MicrosoftCopilotProvider,
    OpenAIProvider,
)

_state = threading.local()


def reply_was_cut_off() -> bool:
    """Whether the last ``send_message`` on this thread ended at the output
    limit. False before any call, and for a provider that does not record it."""
    return bool(getattr(_state, "cut_off", False))


def reset_cut_off() -> None:
    """Forget the last call's outcome, so a provider that records nothing
    reads as not cut off."""
    _record(False)


def _record(cut_off: bool) -> None:
    _state.cut_off = bool(cut_off)


def _timeout() -> float:
    return ai_providers.REQUEST_TIMEOUT_SECONDS


def _retries() -> int:
    return ai_providers.MAX_RETRIES


class WebOpenAIProvider(OpenAIProvider):
    """OpenAI and GitHub Copilot: the vendored calls, plus the finish reason
    and the default endpoint for an empty one."""

    def send_message(self, api_key: str, endpoint: str, model: str,
                     messages: List[Dict[str, str]],
                     max_tokens: int = 2000) -> Tuple[Optional[str], Optional[str]]:
        _record(False)
        try:
            from openai import OpenAI

            client = OpenAI(api_key=api_key,
                            base_url=(endpoint or "").strip() or self.get_default_endpoint(),
                            timeout=_timeout(), max_retries=_retries())
            response = client.chat.completions.create(
                model=model,
                messages=messages,
                **self._length_args(model, max_tokens, temperature=0.7)
            )
            choice = response.choices[0]
            _record(getattr(choice, "finish_reason", None) == "length")
            return choice.message.content, None
        except ImportError:
            return None, "OpenAI package not installed. Run: pip install openai"
        except Exception as e:
            return None, f"OpenAI error: {str(e)}"


class WebAzureProvider(MicrosoftCopilotProvider):
    """Azure OpenAI: the vendored calls, plus the finish reason."""

    def send_message(self, api_key: str, endpoint: str, model: str,
                     messages: List[Dict[str, str]],
                     max_tokens: int = 2000) -> Tuple[Optional[str], Optional[str]]:
        _record(False)
        try:
            from openai import AzureOpenAI

            base_url, deployment = self._azure_target(endpoint, model)
            client = AzureOpenAI(
                api_key=api_key,
                azure_endpoint=base_url,
                api_version="2024-08-01-preview",
                timeout=_timeout(),
                max_retries=_retries(),
            )
            response = client.chat.completions.create(
                model=deployment,
                messages=messages,
                max_tokens=max_tokens,
                temperature=0.7
            )
            choice = response.choices[0]
            _record(getattr(choice, "finish_reason", None) == "length")
            return choice.message.content, None
        except ImportError:
            return None, "OpenAI package not installed. Run: pip install openai>=1.0.0"
        except Exception as e:
            return None, f"Microsoft Copilot error: {str(e)}"


class WebAnthropicProvider(AnthropicProvider):
    """Anthropic: every client is built with the endpoint, so it, and not an
    environment variable, decides where the key and the tree go."""

    def _client(self, api_key: str, endpoint: str):
        from anthropic import Anthropic

        return Anthropic(api_key=api_key,
                         base_url=(endpoint or "").strip() or self.get_default_endpoint(),
                         timeout=_timeout(), max_retries=_retries())

    def get_available_models(self, api_key: str, endpoint: str) -> Tuple[List[str], Optional[str]]:
        try:
            models = [model.id for model in self._client(api_key, endpoint).models.list()]
            if not models:
                return self.get_default_models(), "Anthropic returned an empty model list"
            return models, None
        except ImportError:
            return self.get_default_models(), "Anthropic package not installed"
        except Exception as e:
            return self.get_default_models(), f"Could not fetch models: {str(e)}"

    def test_connection(self, api_key: str, endpoint: str, model: str) -> Tuple[bool, str]:
        try:
            self._client(api_key, endpoint).messages.create(
                model=model,
                max_tokens=10,
                messages=[{"role": "user", "content": "Hello, this is a test."}]
            )
            return True, "Anthropic Claude connection successful!"
        except ImportError:
            return False, "Anthropic package not installed. Run: pip install anthropic"
        except Exception as e:
            return False, f"Anthropic connection failed: {str(e)}"

    def send_message(self, api_key: str, endpoint: str, model: str,
                     messages: List[Dict[str, str]],
                     max_tokens: int = 2000) -> Tuple[Optional[str], Optional[str]]:
        _record(False)
        try:
            client = self._client(api_key, endpoint)
            system_message = ""
            user_messages = []
            for msg in messages:
                if msg.get("role") == "system":
                    system_message = msg.get("content", "")
                else:
                    user_messages.append(msg)

            response = client.messages.create(
                model=model,
                max_tokens=max(max_tokens, self.MIN_MAX_TOKENS),
                system=system_message if system_message else None,
                messages=user_messages
            )
            _record(getattr(response, "stop_reason", None) == "max_tokens")
            # A thinking model's reply starts with a block that has no text;
            # the answer is every text block.
            text = "".join(
                block.text for block in response.content
                if getattr(block, "type", None) == "text"
            )
            if not text:
                return None, (
                    "Anthropic error: the reply contained no text (stop_reason: %s)."
                    % getattr(response, "stop_reason", None)
                )
            return text, None
        except ImportError:
            return None, "Anthropic package not installed. Run: pip install anthropic"
        except Exception as e:
            return None, f"Anthropic error: {str(e)}"


_API_VERSION = re.compile(r"/(v\d+(?:alpha|beta)?\d*)$")


def gemini_target(endpoint: str, default: str) -> Tuple[str, Optional[str]]:
    """``(base_url, api_version)`` for a Gemini endpoint. The SDK adds the API
    version to the base URL itself, so a trailing ``/v1beta`` or ``/v1`` is
    split off rather than doubled; ``None`` leaves the SDK's own version."""
    url = (endpoint or "").strip().split("#", 1)[0].split("?", 1)[0].rstrip("/") or default
    found = _API_VERSION.search(url)
    if found:
        return url[: found.start()], found.group(1)
    return url, None


class WebGeminiProvider(GeminiProvider):
    """Gemini: the client is built with the endpoint as its base URL."""

    def __init__(self) -> None:
        self._where = threading.local()

    def _client(self, api_key: str):
        from google import genai
        from google.genai import types

        base_url, api_version = gemini_target(
            getattr(self._where, "endpoint", ""), self.get_default_endpoint())
        options: Dict[str, Any] = {
            "base_url": base_url,
            "timeout": int(_timeout() * 1000),
        }
        if api_version:
            options["api_version"] = api_version
        return genai.Client(api_key=api_key, http_options=types.HttpOptions(**options))

    def _aimed(self, endpoint: str) -> None:
        self._where.endpoint = endpoint

    def get_available_models(self, api_key: str, endpoint: str) -> Tuple[List[str], Optional[str]]:
        self._aimed(endpoint)
        return super().get_available_models(api_key, endpoint)

    def test_connection(self, api_key: str, endpoint: str, model: str) -> Tuple[bool, str]:
        self._aimed(endpoint)
        return super().test_connection(api_key, endpoint, model)

    def send_message(self, api_key: str, endpoint: str, model: str,
                     messages: List[Dict[str, str]],
                     max_tokens: int = 2000) -> Tuple[Optional[str], Optional[str]]:
        _record(False)
        self._aimed(endpoint)
        try:
            from google.genai import types

            client = self._client(api_key)
            system_instruction = ""
            turns: List[Tuple[str, str]] = []
            for msg in messages:
                if msg.get("role") == "system":
                    system_instruction = msg.get("content", "")
                else:
                    role = "user" if msg.get("role") == "user" else "model"
                    turns.append((role, msg.get("content", "")))

            config = types.GenerateContentConfig(
                system_instruction=system_instruction or None,
                max_output_tokens=max_tokens,
            )
            history = [
                {"role": role, "parts": [{"text": text}]}
                for role, text in turns[:-1]
            ]
            chat = client.chats.create(model=model, config=config, history=history)
            response = chat.send_message(turns[-1][1] if turns else "Hello")

            candidates = getattr(response, "candidates", None) or []
            reason = getattr(candidates[0], "finish_reason", None) if candidates else None
            _record(str(getattr(reason, "name", reason)).upper().endswith("MAX_TOKENS"))
            return response.text, None
        except ImportError:
            return None, "google-genai package not installed. Run: pip install google-genai"
        except Exception as e:
            return None, f"Gemini error: {str(e)}"


def install() -> None:
    """Put these providers in the vendored factory, one instance per name it
    already lists, so every route and the handler resolve them."""
    made = {
        OpenAIProvider: WebOpenAIProvider,
        MicrosoftCopilotProvider: WebAzureProvider,
        AnthropicProvider: WebAnthropicProvider,
        GeminiProvider: WebGeminiProvider,
    }
    for name, current in list(AIProviderFactory._providers.items()):
        for original, replacement in made.items():
            if type(current) is original:
                AIProviderFactory._providers[name] = replacement()
                break
