"""
What only OpenRouter needs: a fixed host per request, and its free checks.

OpenRouter is a gateway. Each request names the one host that may run the model,
so results stay comparable, and never an alternative model, because OpenRouter
bills a paid alternative even when the first model was free. The optional
headers that would name this application are not sent.
Design: openspec/changes/add-llm-providers/design.md, Decisions 4 and 8.
"""

from dataclasses import dataclass
from typing import Any, Dict, Optional

import httpx

from .catalog import OPENROUTER, PROVIDERS, ModelSpec
from .openai_compatible import OpenAICompatibleProvider

BASE_URL = PROVIDERS[OPENROUTER].base_url
CHECK_TIMEOUT_S = 15.0


class OpenRouterProvider(OpenAICompatibleProvider):
    """Sends a model's requests to its host only."""

    def extra_body(self, spec: ModelSpec) -> Dict[str, Any]:
        body: Dict[str, Any] = {"provider": {
            "order": [spec.host],
            "allow_fallbacks": False,
            # Without this, a setting the host doesn't support is silently ignored.
            "require_parameters": True,
        }}
        if spec.reasoning is not None:
            body["reasoning"] = {"enabled": False} if spec.reasoning == "off" else {"effort": spec.reasoning}
        return body


# --- Checks: plain reads that cost nothing and use up no request ----------------------------------


class CheckFailed(Exception):
    """OpenRouter couldn't be asked. Carries the error type or HTTP status only."""


@dataclass(frozen=True)
class FreeRequests:
    """Today's free requests of the whole account, as OpenRouter counts them."""

    used: int
    limit: int
    remaining: int


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=CHECK_TIMEOUT_S)


async def _read(path: str, key: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The "data" of a response; None when OpenRouter doesn't know the path."""
    try:
        async with _client() as client:
            response = await client.get(f"{BASE_URL}{path}", headers={"Authorization": f"Bearer {key}"} if key else {})
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise CheckFailed(f"HTTP {response.status_code}")
        data = response.json()["data"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise CheckFailed(type(exc).__name__) from None
    if not isinstance(data, dict):
        raise CheckFailed("UnexpectedReply")
    return data


async def model_problem(spec: ModelSpec) -> Optional[str]:
    """Why a model can't be used as its entry says; None when it can. Raises CheckFailed.

    The public list of a model's hosts tells whether it exists, whether its host
    still offers it, and whether it is still free there.
    """
    data = await _read(f"/models/{spec.model}/endpoints")
    offers = [offer for offer in (data or {}).get("endpoints") or [] if isinstance(offer, dict)]
    if not offers:
        return "OpenRouter no longer offers it"
    if spec.host is None:
        return None  # it exists; without a host it isn't asked anyway
    offer = next((offer for offer in offers if offer.get("tag") == spec.host), None)
    if offer is None:
        return f"its host {spec.host} no longer offers it"
    if spec.free:
        prices = offer.get("pricing")
        try:
            charged = any(float(prices[name]) != 0 for name in ("prompt", "completion", "request") if name in prices)
        except (TypeError, ValueError):
            charged = True  # an unreadable price isn't a free one
        if charged or not {"prompt", "completion"} <= set(prices or {}):
            return "it is no longer free"
    return None


async def free_requests(key: str) -> FreeRequests:
    """Today's free requests, used and left. Raises CheckFailed."""
    data = await _read("/key", key)
    counts = (data or {}).get("free_model_daily_requests")
    try:
        return FreeRequests(*(int(counts[name]) for name in ("used", "limit", "remaining")))
    except (KeyError, TypeError, ValueError):
        raise CheckFailed("UnexpectedReply") from None
