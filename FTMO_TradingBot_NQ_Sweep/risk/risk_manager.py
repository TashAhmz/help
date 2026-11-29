"""Position sizing helpers shared by research and future execution code."""

from __future__ import annotations

import math


def round_volume_down(
    raw_volume: float,
    minimum: float,
    maximum: float,
    step: float,
) -> float:
    if min(minimum, maximum, step) <= 0 or minimum > maximum:
        raise ValueError("Invalid broker volume specifications")
    if raw_volume <= 0:
        return 0.0
    steps = math.floor(min(raw_volume, maximum) / step + 1e-12)
    volume = round(steps * step, 8)
    return volume if volume >= minimum - 1e-9 else 0.0


def calculate_position_size(
    *,
    balance: float,
    risk_fraction: float,
    direction: str,
    entry_fill: float,
    stop_price: float,
    tick_size: float,
    tick_value: float,
    contract_size: float,
    volume_min: float,
    volume_max: float,
    volume_step: float,
    commission_rate_per_side: float,
    slippage_ticks: float,
) -> dict:
    """Return broker-valid volume, or zero if minimum volume is too risky.

    The account currency is assumed to match the symbol's profit currency.
    The stop estimate includes adverse exit slippage and entry/exit commission.
    """
    if direction not in {"BUY", "SELL"}:
        raise ValueError("direction must be BUY or SELL")
    if balance <= 0 or not 0 < risk_fraction < 1:
        raise ValueError("Invalid balance or risk fraction")
    if min(tick_size, tick_value, contract_size) <= 0:
        raise ValueError("Invalid tick or contract specification")
    if commission_rate_per_side < 0 or slippage_ticks < 0:
        raise ValueError("Invalid commission or slippage setting")

    slip_price = slippage_ticks * tick_size
    expected_stop_fill = (
        stop_price - slip_price if direction == "BUY"
        else stop_price + slip_price
    )
    stop_ticks = abs(entry_fill - expected_stop_fill) / tick_size

    entry_commission_per_lot = (
        contract_size * abs(entry_fill) * commission_rate_per_side
    )
    exit_commission_per_lot = (
        contract_size * abs(expected_stop_fill) * commission_rate_per_side
    )
    loss_per_lot = (
        stop_ticks * tick_value
        + entry_commission_per_lot
        + exit_commission_per_lot
    )
    if not math.isfinite(loss_per_lot) or loss_per_lot <= 0:
        raise ValueError("Could not calculate a valid loss per lot")

    risk_budget = balance * risk_fraction
    raw_volume = risk_budget / loss_per_lot
    lots = round_volume_down(raw_volume, volume_min, volume_max, volume_step)

    return {
        "lots": lots,
        "raw_volume": raw_volume,
        "risk_budget": risk_budget,
        "loss_per_lot": loss_per_lot,
        "planned_risk_cash": lots * loss_per_lot,
        "expected_stop_fill": expected_stop_fill,
    }
