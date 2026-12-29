"""
Daily quotas: what requests are counted under, when each day ends, and what is left.

A quota is a name. For Gemini it is the model, because Google limits each model.
All free OpenRouter models share one, because OpenRouter limits the account.
Names that start with "openrouter:" follow UTC days, all others Pacific days.
Design: openspec/changes/add-llm-providers/design.md, Decision 7.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List

from ..services.llm import openrouter
from ..services.llm.catalog import OPENROUTER, OPENROUTER_FREE_QUOTA
from .scoring import quota_day_start

# Of OpenRouter's 50 free requests a day without credits. The rest is for trying
# models from the command line. EVAL_DAILY_BUDGETS can set another number.
DEFAULT_OPENROUTER_BUDGET = 45


class CountUnknown(Exception):
    """OpenRouter's own count can't be read, so nobody knows what is left today."""

    def __init__(self, reason: str):
        super().__init__(f"OpenRouter can't be reached ({reason}), so today's remaining free requests are unknown. "
                         "Nothing was sent; try again later")


def _follows_utc(quota: str) -> bool:
    return quota.startswith(f"{OPENROUTER}:")


def day_start(quota: str, now: datetime) -> datetime:
    """The last midnight of the quota's provider at or before `now` (an aware datetime)."""
    if _follows_utc(quota):
        return now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return quota_day_start(now)


def next_reset(quota: str, now: datetime) -> datetime:
    """When the quota is full again, in UTC."""
    return (day_start(quota, now) + timedelta(days=1)).astimezone(timezone.utc)


def budgets(settings, quotas: Iterable[str] = ()) -> Dict[str, int]:
    """The daily budgets of the settings, plus the one of OpenRouter's free models when `quotas` has it."""
    configured = dict(settings.eval_daily_budgets)
    if OPENROUTER_FREE_QUOTA in quotas:
        configured.setdefault(OPENROUTER_FREE_QUOTA, DEFAULT_OPENROUTER_BUDGET)
    return configured


def used_today(store, now: datetime, quotas: Iterable[str]) -> Dict[str, int]:
    """Evaluation's requests per quota since that quota's own midnight.

    The UTC day is read only when `quotas` has one that follows it.
    """
    used = {quota: count for quota, count in store.requests_since(quota_day_start(now)).items()
            if not _follows_utc(quota)}
    if any(_follows_utc(quota) for quota in quotas):
        since = store.requests_since(day_start(OPENROUTER_FREE_QUOTA, now))
        used.update({quota: count for quota, count in since.items() if _follows_utc(quota)})
    return used


def shown(settings) -> List[str]:
    """Quotas that a page lists besides EVAL_DAILY_BUDGETS: OpenRouter's, once its key is set."""
    return [OPENROUTER_FREE_QUOTA] if settings.openrouter_api_key.strip() else []


def resets(quotas: Iterable[str], now: datetime) -> Dict[str, str]:
    """{quota: when it is full again, in ISO format}."""
    return {quota: next_reset(quota, now).isoformat() for quota in quotas}


@dataclass
class Usage:
    """What is used of each quota today, and why a number is higher than the application's own count."""

    used: Dict[str, int]
    notes: Dict[str, str] = field(default_factory=dict)


async def current_usage(store, now: datetime, quotas: Iterable[str], limits: Dict[str, int], settings: Any) -> Usage:
    """`used_today`, corrected by OpenRouter's own count when one of its free models is involved.

    Whichever count leaves fewer requests is used: OpenRouter's also covers
    requests from the command line and from other applications of the account.
    Raises CountUnknown when it can't be read.
    """
    quotas = list(quotas)
    usage = Usage(used_today(store, now, quotas))
    if OPENROUTER_FREE_QUOTA not in quotas:
        return usage
    try:
        # Without a key of its own, only the configured endpoint can be OpenRouter.
        today = await openrouter.free_requests(settings.openrouter_api_key.strip() or settings.openai_api_key)
    except openrouter.CheckFailed as failed:
        raise CountUnknown(str(failed)) from None
    implied = limits.get(OPENROUTER_FREE_QUOTA, 0) - today.remaining
    if implied > usage.used.get(OPENROUTER_FREE_QUOTA, 0):
        usage.used[OPENROUTER_FREE_QUOTA] = implied
        usage.notes[OPENROUTER_FREE_QUOTA] = (f"OpenRouter counts {today.used} of {today.limit} used, "
                                              f"so {max(today.remaining, 0)} are left")
    return usage
