#!/usr/bin/env python3
r"""Safe, local-only repair of the FTMO demo bot's overly small --check money probe.

Save beside main.py and run:
    .venv\Scripts\python.exe fix_profit_margin_probe.py

Only modifies main.py's READ-ONLY readiness calculation. It will not connect to
MetaTrader 5, send orders, or alter configuration, strategy, or trading state.
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys

OLD = '''                loss = api.order_calc_profit(api.ORDER_TYPE_BUY, config.NASDAQ_SYMBOL, info.volume_min, quote.ask, quote.ask-info.trade_tick_size)
                margin = api.order_calc_margin(api.ORDER_TYPE_BUY, config.NASDAQ_SYMBOL, info.volume_min, quote.ask)
                if loss is None or loss >= 0 or margin is None or margin < 0:
                    raise SafetyError("Broker profit/margin probe failed")
'''

NEW = '''                check_broker_money(api, config, info, quote)
'''

HELPER = '''\n\n# FTMO_MONEY_PROBE_REPAIR_V1: keep the broker's real profit/margin checks enabled.\ndef check_broker_money(api, conf, info, quote):
    """Read-only check using a resolvable hypothetical price move, not a micro-loss.

    At 0.01 lots, a one-tick loss on US100.cash can round to 0.00 USD.
    An actual position is never created by either of these MT5 API functions.
    The live position sizer still validates risk and margin for its actual volume.
    """
    import math

    # One thousand valid ticks (at least 10 price units for US100.cash) prevents
    # account-currency rounding from disguising a valid loss as zero.
    move = max(1000 * float(info.trade_tick_size), 10.0)
    exit_price = float(quote.ask) - move
    if not math.isfinite(exit_price) or exit_price <= 0:
        raise SafetyError("Broker profit probe has invalid test prices")
    try:
        loss = api.order_calc_profit(api.ORDER_TYPE_BUY, conf.NASDAQ_SYMBOL,
                                     info.volume_min, quote.ask, exit_price)
        loss_error = api.last_error() if loss is None else None
        margin = api.order_calc_margin(api.ORDER_TYPE_BUY, conf.NASDAQ_SYMBOL,
                                       info.volume_min, quote.ask)
        margin_error = api.last_error() if margin is None else None
    except Exception as exc:
        raise SafetyError(f"Broker money calculation raised {type(exc).__name__}: {exc}") from exc
    if loss is None or not isinstance(loss, (int, float)) or not math.isfinite(loss) or loss >= 0:
        raise SafetyError(f"Broker PROFIT probe failed: result={loss!r}, MT5 error={loss_error!r}")
    if margin is None or not isinstance(margin, (int, float)) or not math.isfinite(margin) or margin < 0:
        raise SafetyError(f"Broker MARGIN probe failed: result={margin!r}, MT5 error={margin_error!r}")
    return loss, margin
'''

TESTS = '''"""Read-only broker money probe regression tests. Never connects to MT5."""
from types import SimpleNamespace
import math
import pytest
from main import check_broker_money
from core import SafetyError

C = SimpleNamespace(NASDAQ_SYMBOL="US100.cash")
I = SimpleNamespace(trade_tick_size=0.01, volume_min=0.01)
Q = SimpleNamespace(ask=25100.0)

class FakeMT5:
    ORDER_TYPE_BUY = 0
    def __init__(self, profit=None, margin=1.25):
        self.profit = profit
        self.margin = margin
        self.orders_sent = 0
        self.profit_args = None
        self.margin_args = None
    def order_calc_profit(self, *args):
        self.profit_args = args
        if self.profit is not None:
            return self.profit
        # Emulate an account-currency rounded result; old one-tick check is 0.
        value = -(args[3] - args[4]) * args[2] * 1.0
        return round(value, 2)
    def order_calc_margin(self, *args):
        self.margin_args = args
        return self.margin
    def last_error(self):
        return (-1, "simulated error")
    def order_send(self, request):
        self.orders_sent += 1
        raise AssertionError("Read-only function must never place orders")


def test_tiny_minimum_trade_is_not_false_refusal():
    api = FakeMT5()
    # A one-tick move at min lot would round to 0, even though math works.
    assert round(-0.01*0.01, 2) == 0.0
    loss, margin = check_broker_money(api, C, I, Q)
    assert loss == -0.1
    assert margin == 1.25
    assert api.profit_args == (0, 'US100.cash', 0.01, 25100.0, 25090.0)
    assert api.margin_args == (0, 'US100.cash', 0.01, 25100.0)
    assert api.orders_sent == 0

@pytest.mark.parametrize("profit", [0.0, 1.0, float('nan'), float('inf')])
def test_invalid_profit_still_blocks(profit):
    with pytest.raises(SafetyError, match="PROFIT"):
        check_broker_money(FakeMT5(profit=profit), C, I, Q)

@pytest.mark.parametrize("margin", [None, -1.0, float('nan'), float('inf')])
def test_invalid_margin_still_blocks(margin):
    with pytest.raises(SafetyError, match="MARGIN"):
        check_broker_money(FakeMT5(margin=margin), C, I, Q)

def test_zero_margin_is_accepted_if_calculation_succeeds():
    assert check_broker_money(FakeMT5(margin=0.0), C, I, Q)[1] == 0.0

def test_missing_profit_still_blocks():
    api = FakeMT5()
    api.order_calc_profit = lambda *args: None
    with pytest.raises(SafetyError, match="PROFIT"):
        check_broker_money(api, C, I, Q)

def test_invalid_probe_price_blocks():
    with pytest.raises(SafetyError, match="invalid test prices"):
        check_broker_money(FakeMT5(), C, I, SimpleNamespace(ask=5.0))
'''


def main() -> int:
    root = Path(__file__).resolve().parent
    main_py = root / 'main.py'
    tests = root / 'tests' / 'test_broker_money_probe.py'
    print('FTMO profit/margin probe repair (read-only).', flush=True)
    print('The bot must be stopped. This does NOT connect to MT5 or send orders.', flush=True)
    if not main_py.is_file() or not (root / 'nasdaq_config.py').is_file():
        print('ERROR: place this file in your existing nasdaq_live_bot folder, beside main.py.', flush=True)
        return 1
    content = main_py.read_text(encoding='utf-8')
    if 'FTMO_MONEY_PROBE_REPAIR_V1' in content:
        print('This probe repair is already installed; checking tests again.', flush=True)
    else:
        if content.count(OLD) != 1 or 'def main(argv=None):' not in content:
            print('ERROR: The source differs from the expected repaired bot. No files were changed.', flush=True)
            return 1
        amended = content.replace(OLD, NEW).replace('def main(argv=None):', HELPER + '\n\ndef main(argv=None):', 1)
        try:
            ast.parse(amended, filename='main.py')
        except SyntaxError as exc:
            print(f'ERROR: repaired source did not parse ({exc}); no files changed.', flush=True)
            return 1
        backup = root / ('main.py.before_money_probe_' + datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f') + '.bak')
        backup.write_text(content, encoding='utf-8')
        work = root / 'main.py.money_probe_tmp'
        work.write_text(amended, encoding='utf-8')
        os.replace(work, main_py)
        print('Repaired ONLY the read-only --check profit/margin probe.', flush=True)
        print(f'Main source backup: {backup.name}', flush=True)
    if not tests.is_file():
        tests.write_text(TESTS, encoding='utf-8')
    else:
        if tests.read_text(encoding='utf-8') != TESTS:
            print('Existing test_broker_money_probe.py differs; refusing to overwrite it.', flush=True)
            return 1
    result = subprocess.run([sys.executable, '-m', 'pytest', '-q'], cwd=root, check=False)
    if result.returncode != 0:
        print('OFFLINE TESTS FAILED. Do NOT start the bot. Send the error output.', flush=True)
        return 1
    print('\nMONEY-PROBE REPAIR TESTS PASSED. Bot NOT started, no MT5 order submitted.', flush=True)
    print('Next: .venv\\Scripts\\python.exe main.py --check', flush=True)
    print('If it still says REFUSED, send its exact message; it now identifies PROFIT vs MARGIN.', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
