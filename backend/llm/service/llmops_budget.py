"""Shared daily LLMOps spend ledger. reserve before a call, settle after."""
from datetime import datetime, timezone
from decimal import Decimal

from django.db import IntegrityError, transaction

from llm.models import LlmopsDailySpend


class BudgetExceeded(Exception):
    pass


def _money(value):
    return Decimal(str(value or 0)).quantize(Decimal("0.00000001"))


def _today():
    return datetime.now(timezone.utc).date()


def _lock(scope):
    day = _today()
    try:
        with transaction.atomic():
            LlmopsDailySpend.objects.get_or_create(
                day=day, scope=scope, defaults={"reserved_usd": 0, "spent_usd": 0},
            )
    except IntegrityError:
        pass
    return LlmopsDailySpend.objects.select_for_update().get(day=day, scope=scope)


def reserve(scope, max_cost, cap):
    amount, limit = _money(max_cost), _money(cap)
    with transaction.atomic():
        row = _lock(scope)
        if row.spent_usd + row.reserved_usd + amount > limit:
            raise BudgetExceeded
        row.reserved_usd += amount
        row.save(update_fields=["reserved_usd"])
        return {"day": row.day, "scope": row.scope, "amount": amount}


def settle(token, actual_cost):
    actual = _money(actual_cost)
    with transaction.atomic():
        row = LlmopsDailySpend.objects.select_for_update().get(day=token["day"], scope=token["scope"])
        row.reserved_usd = max(Decimal("0"), row.reserved_usd - token["amount"])
        row.spent_usd += actual
        row.save(update_fields=["reserved_usd", "spent_usd"])


def spent(scope):
    row = LlmopsDailySpend.objects.filter(day=_today(), scope=scope).first()
    if row is None:
        return 0.0
    return float(row.spent_usd + row.reserved_usd)
