"""Unit tests for the 4H 5-indicator Pine Script scanner and Telegram notifier."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd

from crypto_4h_scanner.binance_scanner import Coin4hResult
from crypto_4h_scanner.binance_trader import BinanceTrader
from crypto_4h_scanner.indicators import (
    ShortPeakEvaluation,
    SystemEvaluation,
    check_1h_short_zone,
    compute_pivots,
    evaluate_1h_15m_system,
    evaluate_45m_scalp_system,
    evaluate_4h_atr_long_system,
    evaluate_4h_system,
    evaluate_futures_v3_system,
    evaluate_short_15m_system,
    fisher_transform,
    resample_15m_to_45m,
    resample_1h_to_4h,
    stochastic_momentum_index,
    stochastic_rsi,
    wavetrend,
    wilder_rsi,
)
from crypto_4h_scanner.telegram_notifier import TelegramNotifier, format_entry_message


def _make_ohlcv(closes: np.ndarray, start_ts: int = 1_700_000_000_000) -> pd.DataFrame:
    step_ms = 4 * 3600 * 1000
    n = len(closes)
    opens = np.roll(closes, 1)
    opens[0] = closes[0]
    highs = np.maximum(opens, closes) * 1.008
    lows = np.minimum(opens, closes) * 0.992
    open_times = [start_ts + i * step_ms for i in range(n)]
    close_times = [t + step_ms - 1 for t in open_times]
    return pd.DataFrame(
        {
            "open_time": open_times,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": np.full(n, 1000.0),
            "close_time": close_times,
        }
    )


class TestCrypto4hIndicators(unittest.TestCase):
    def test_five_indicators_and_state_machine_on_wave(self) -> None:
        x = np.linspace(0, 8 * np.pi, 220)
        closes = 100.0 + 15.0 * np.sin(x)
        df = _make_ohlcv(closes)

        rsi = wilder_rsi(df["close"], 14)
        self.assertTrue((rsi.dropna() >= 0.0).all() and (rsi.dropna() <= 100.0).all())

        k, d = stochastic_rsi(df["close"])
        self.assertTrue((k.dropna() >= 0.0).all() and (k.dropna() <= 100.0).all())
        self.assertTrue((d.dropna() >= 0.0).all() and (d.dropna() <= 100.0).all())

        fish, trig = fisher_transform(df["high"], df["low"], 9)
        self.assertEqual(len(fish), len(df))
        self.assertEqual(len(trig), len(df))

        wt1, wt2 = wavetrend(df["high"], df["low"], df["close"], 10, 21)
        self.assertTrue(wt1.iloc[40:].notna().all())
        self.assertTrue(wt2.iloc[45:].notna().all())

        smi, smi_sig, smi_ema9 = stochastic_momentum_index(
            df["high"], df["low"], df["close"]
        )
        self.assertTrue(smi.iloc[30:].notna().all())
        self.assertTrue(smi_sig.iloc[30:].notna().all())
        self.assertTrue(smi_ema9.iloc[30:].notna().all())

        # Monthly candle before the 4h series
        df_1m = pd.DataFrame(
            {
                "open_time": [1_695_000_000_000],
                "high": [120.0],
                "low": [80.0],
                "close": [105.0],
                "close_time": [1_699_999_999_999],
            }
        )

        seen_green = False
        seen_orange = False
        seen_exit = False
        for end in range(80, len(df) + 1):
            ev = evaluate_4h_system(df.iloc[:end].copy(), df_1m=df_1m, ema200_filter=False)
            self.assertIsNotNone(ev)
            assert ev is not None
            seen_green = seen_green or ev.green_trigger
            seen_orange = seen_orange or ev.orange_trigger
            seen_exit = seen_exit or ev.exit_trigger

        self.assertTrue(seen_green, "Expected at least one green trigger")
        self.assertTrue(seen_orange, "Expected at least one orange trigger")
        self.assertTrue(seen_exit, "Expected at least one exit trigger")

    def test_pivots_confirm_after_right_bars(self) -> None:
        highs = pd.Series([10.0] * 7 + [20.0] + [10.0] * 7)
        lows = pd.Series([5.0] * 15)
        piv_h, _ = compute_pivots(highs, lows, left=7, right=7)
        self.assertTrue(np.isnan(piv_h[:14]).all())
        self.assertEqual(piv_h[14], 20.0)

    def test_45m_resample_and_scalp_system(self) -> None:
        step_ms = 15 * 60 * 1000
        start_ts = (1_700_000_000_000 // (45 * 60 * 1000)) * (45 * 60 * 1000)
        n = 300
        x = np.linspace(0, 10 * np.pi, n)
        closes = 100.0 + 5.0 * np.sin(x) + np.linspace(0, 4.0, n)
        opens = np.roll(closes, 1)
        opens[0] = closes[0]
        df_15m = pd.DataFrame(
            {
                "open_time": [start_ts + i * step_ms for i in range(n)],
                "open": opens,
                "high": np.maximum(opens, closes) * 1.003,
                "low": np.minimum(opens, closes) * 0.997,
                "close": closes,
                "volume": np.full(n, 100.0),
                "close_time": [start_ts + (i + 1) * step_ms - 1 for i in range(n)],
            }
        )
        df_45m = resample_15m_to_45m(df_15m)
        self.assertEqual(len(df_45m), 100)
        ev = evaluate_45m_scalp_system(df_45m, df_15m)
        self.assertIsNotNone(ev)

    def test_1h_15m_optimize_system(self) -> None:
        x = np.linspace(0, 8 * np.pi, 200)
        closes = 100.0 + 8.0 * np.sin(x) + np.linspace(0, 6.0, 200)
        df_1h = _make_ohlcv(closes)
        df_4h = _make_ohlcv(closes[:100])
        df_1d = _make_ohlcv(closes[:30])
        ev = evaluate_1h_15m_system(df_1h, df_4h, df_1d, timeframe="1h")
        self.assertIsNotNone(ev)


class TestTelegramNotifier(unittest.TestCase):
    def test_deduplication_and_tracked_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "alert_state.json"
            notifier = TelegramNotifier("dummy_token", "dummy_chat", state_file)
            sent_messages: list[str] = []
            notifier.send_text = lambda text: sent_messages.append(text) or True  # type: ignore[method-assign]

            ev_entry = SystemEvaluation(
                bar_open_time=1_700_000_000_000,
                price=100.0,
                cond1_buy=True,
                cond2_buy=True,
                cond3_buy=True,
                cond4_buy=True,
                cond5_buy=True,
                trend_ok=True,
                first_three_buy=True,
                all_five_buy=True,
                green_trigger=True,
                orange_trigger=True,
                exit_trigger=False,
                exit_reason=None,
                exit_price=None,
                exit_trade_pct=None,
                in_green_pos=True,
                in_orange_pos=True,
                be_locked=False,
                entry_price=100.0,
                tp_level=105.0,
                sl_level=97.0,
                next_res=105.0,
                prev_sup=97.0,
                total_trades=10,
                win_trades=7,
                win_rate=70.0,
                total_profit_pct=18.5,
            )
            res = Coin4hResult(
                symbol="BTCUSDT",
                market="futures",
                price=100.0,
                change_24h=2.5,
                volume_24h_usdt=1_500_000_000.0,
                evaluation=ev_entry,
            )

            # First call sends ORANGE alert
            stats1 = notifier.process_results([res])
            self.assertEqual(stats1["orange"], 1)
            self.assertEqual(len(sent_messages), 1)
            self.assertIn("TURUNCU KESİN AL", format_entry_message(res, "ORANGE"))

            # Second call on same bar_open_time is deduplicated
            stats2 = notifier.process_results([res])
            self.assertEqual(stats2["orange"], 0)
            self.assertEqual(len(sent_messages), 1)

            # Exit on next bar for tracked symbol sends exit alert
            ev_exit = SystemEvaluation(
                **{
                    **ev_entry.__dict__,
                    "bar_open_time": 1_700_014_400_000,
                    "green_trigger": False,
                    "orange_trigger": False,
                    "exit_trigger": True,
                    "exit_reason": "KÂR AL (Direnç)",
                    "exit_price": 105.0,
                    "exit_trade_pct": 5.0,
                    "in_green_pos": False,
                    "in_orange_pos": False,
                }
            )
            res_exit = Coin4hResult(
                symbol="BTCUSDT",
                market="futures",
                price=105.0,
                change_24h=5.0,
                volume_24h_usdt=1_500_000_000.0,
                evaluation=ev_exit,
            )
            stats3 = notifier.process_results([res_exit])
            self.assertEqual(stats3["exit"], 1)
            self.assertEqual(len(sent_messages), 2)


class TestBinanceTrader(unittest.TestCase):
    def test_min_max_notional_and_max_three_positions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trader = BinanceTrader(
                api_key="k",
                api_secret="s",
                market="futures",
                min_usd=200.0,
                max_usd=300.0,
                max_positions=3,
                leverage=15,
                max_leverage=20,
                stop_loss_pct=1.0,
                trailing_trigger_pct=1.0,
                trailing_callback_pct=0.4,
                trailing_floor_pct=0.3,
                max_consecutive_stops=3,
                cooldown_minutes=240,
                symbol_stop_cooldown_minutes=0,
                state_file=Path(tmp) / "trade_state.json",
            )
            trader._filters_cache = {
                "BTCUSDT": {"stepSize": 0.001, "minQty": 0.001, "minNotional": 5.0},
                "ETHUSDT": {"stepSize": 0.001, "minQty": 0.001, "minNotional": 5.0},
                "SOLUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0},
                "XRPUSDT": {"stepSize": 1.0, "minQty": 1.0, "minNotional": 5.0},
            }
            trader.get_free_usdt = lambda: 2000.0  # type: ignore[method-assign]
            trader.get_live_open_positions = lambda: {}  # type: ignore[method-assign]

            def fake_signed(method: str, path: str, params=None):
                if path == "/fapi/v1/order":
                    return {
                        "orderId": 12345,
                        "avgPrice": "100.0",
                        "executedQty": params["quantity"],
                    }
                return {}

            trader._signed_request = fake_signed  # type: ignore[method-assign]

            # 1) Entry ($250)
            t1 = trader.open_position("BTCUSDT", price=100.0, target_usd=250.0)
            self.assertIsNotNone(t1)
            assert t1 is not None
            self.assertGreaterEqual(t1.notional_usd, 200.0)

            # 2) Entry ($300)
            t2 = trader.open_position("ETHUSDT", price=100.0, target_usd=300.0)
            self.assertIsNotNone(t2)
            assert t2 is not None
            self.assertLessEqual(t2.notional_usd, 300.0)

            # 3) Third position allowed
            t3 = trader.open_position("SOLUSDT", price=100.0, target_usd=300.0)
            self.assertIsNotNone(t3)

            # 4) Fourth position blocked by max_positions=3
            t4 = trader.open_position("XRPUSDT", price=100.0, target_usd=300.0)
            self.assertIsNone(t4)

            # 5) Closing one frees a slot
            closed = trader.close_position("BTCUSDT", fallback_price=105.0)
            self.assertIsNotNone(closed)
            t4_retry = trader.open_position("XRPUSDT", price=100.0, target_usd=250.0)
            self.assertIsNotNone(t4_retry)

    def test_three_dollar_sl_trailing_and_three_stop_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trader = BinanceTrader(
                api_key="k",
                api_secret="s",
                market="papi",
                min_usd=200.0,
                max_usd=300.0,
                max_positions=3,
                leverage=15,
                max_leverage=20,
                stop_loss_pct=1.0,
                trailing_trigger_pct=1.0,
                trailing_callback_pct=0.4,
                trailing_floor_pct=0.3,
                max_consecutive_stops=3,
                cooldown_minutes=240,
                symbol_stop_cooldown_minutes=0,
                state_file=Path(tmp) / "trade_state.json",
            )
            trader._filters_cache = {
                "AUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0},
                "BUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0},
                "CUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0},
                "DUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0},
            }
            trader.get_free_usdt = lambda: 500.0  # type: ignore[method-assign]
            trader.get_live_open_positions = lambda: {}  # type: ignore[method-assign]

            last_price = {"p": 100.0}

            def fake_signed(method: str, path: str, params=None):
                if path == "/papi/v1/um/order":
                    return {
                        "orderId": 999,
                        "avgPrice": str(last_price["p"]),
                        "executedQty": params["quantity"],
                    }
                return {}

            trader._signed_request = fake_signed  # type: ignore[method-assign]

            # Trailing stop test: open at 100, peak at 102 (+2%), pullback to 101.5 (< 102*0.996=101.592) -> closes in profit
            last_price["p"] = 100.0
            trader.open_position("AUSDT", price=100.0, target_usd=300.0)
            self.assertEqual(len(trader.manage_open_positions({"AUSDT": 102.0})), 0)
            self.assertTrue(trader._state["open_positions"]["AUSDT"]["trailing_active"])
            last_price["p"] = 101.5
            evs = trader.manage_open_positions({"AUSDT": 101.5})
            self.assertEqual(len(evs), 1)
            self.assertEqual(evs[0]["reason"], "TRAILING STOP")
            self.assertGreater(evs[0]["pnl_usd"], 0)
            self.assertEqual(trader._state["consecutive_stops"], 0)

            # 3 consecutive -1% stops trigger cooldown (even with $22 balance via auto-leverage)
            trader.get_free_usdt = lambda: 22.0  # type: ignore[method-assign]
            for idx, sym in enumerate(("AUSDT", "BUSDT", "CUSDT"), start=1):
                last_price["p"] = 100.0
                opened = trader.open_position(sym, price=100.0, target_usd=300.0)
                self.assertIsNotNone(opened)
                last_price["p"] = 98.9  # -1.1% <= -1.0% SL
                stop_evs = trader.manage_open_positions({sym: 98.9})
                self.assertEqual(len(stop_evs), 1)
                self.assertIn("STOP", stop_evs[0]["reason"])
                self.assertEqual(trader._state["consecutive_stops"], idx)

            self.assertTrue(trader.is_in_cooldown())
            self.assertIsNone(trader.open_position("DUSDT", price=100.0, target_usd=250.0))

    def test_sync_live_positions_ignores_manual_positions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trader = BinanceTrader(
                api_key="k",
                api_secret="s",
                market="papi",
                stop_loss_pct=2.5,
                state_file=Path(tmp) / "trade_state.json",
            )
            # Manual position opened by user on Binance (no BOT4H_ tag) must NOT be adopted,
            # while bot-opened position (BOT4H_ tag) MUST be re-adopted after restart.
            trader.get_live_open_positions = lambda: {  # type: ignore[method-assign]
                "HUSDT": {"symbol": "HUSDT", "qty": 1000.0, "entry_price": 0.02, "side": "LONG"},
                "BARDUSDT": {"symbol": "BARDUSDT", "qty": 500.0, "entry_price": 0.10, "side": "SHORT"},
            }

            def fake_signed(method: str, path: str, params=None):
                if path == "/papi/v1/um/allOrders":
                    if params["symbol"] == "HUSDT":
                        return [{"side": "BUY", "executedQty": "1000", "clientOrderId": "web_manual_1", "updateTime": 100}]
                    if params["symbol"] == "BARDUSDT":
                        return [{"side": "SELL", "executedQty": "500", "clientOrderId": "BOT4H_BARDUSDT_170000", "updateTime": 200}]
                return []

            trader._signed_request = fake_signed  # type: ignore[method-assign]
            synced = trader.sync_live_positions()
            self.assertNotIn("HUSDT", synced)
            self.assertIn("BARDUSDT", synced)
            self.assertEqual(synced["BARDUSDT"]["side"], "SHORT")
            self.assertAlmostEqual(synced["BARDUSDT"]["sl_price"], 0.1025, places=5)

            # When Binance exchange-side STOP_MARKET closes BARDUSDT, sync_live_positions
            # must emit a close event so Telegram receives the notification!
            trader.get_live_open_positions = lambda: {}  # type: ignore[method-assign]

            def fake_closed(method: str, path: str, params=None):
                if path == "/papi/v1/um/userTrades":
                    return [{"side": "BUY", "price": "0.1025", "qty": "500", "realizedPnl": "-1.25", "orderId": 999, "time": int(1e15)}]
                return []

            trader._signed_request = fake_closed  # type: ignore[method-assign]
            trader.sync_live_positions()
            self.assertTrue(trader.has_pending_close_events())
            evs = trader.manage_open_positions()
            self.assertEqual(len(evs), 1)
            self.assertEqual(evs[0]["symbol"], "BARDUSDT")
            self.assertEqual(evs[0]["pnl_usd"], -1.25)
            self.assertIn("Binance", evs[0]["reason"])

    def test_signal_cancel_tightens_stop_to_1_5_usd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trader = BinanceTrader(
                api_key="k",
                api_secret="s",
                market="papi",
                min_usd=150.0,
                max_usd=250.0,
                stop_loss_pct=1.5,
                signal_cancel_stop_usd=1.5,
                state_file=Path(tmp) / "trade_state.json",
            )
            trader._filters_cache = {
                "AUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0, "tickSize": 0.01},
                "BUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0, "tickSize": 0.01},
            }
            trader.get_free_usdt = lambda: 500.0  # type: ignore[method-assign]
            trader.get_live_open_positions = lambda: {}  # type: ignore[method-assign]

            placed_stops: list[tuple[str, float]] = []
            last_price = {"p": 100.0}

            def fake_signed(method: str, path: str, params=None):
                if path == "/papi/v1/um/order":
                    return {
                        "orderId": 777,
                        "avgPrice": str(last_price["p"]),
                        "executedQty": params["quantity"],
                    }
                if path == "/papi/v1/um/algo/order":
                    placed_stops.append((params["symbol"], float(params["triggerPrice"])))
                    return {"algoId": 888}
                return {}

            trader._signed_request = fake_signed  # type: ignore[method-assign]

            # 1) Open $250 position (qty=2.5 @ 100.0). Signal drops while in profit (101.0)
            trader.open_position("AUSDT", price=100.0, target_usd=250.0)
            out = trader.apply_signal_cancel_stop("AUSDT", current_price=101.0)
            self.assertIsNotNone(out)
            assert out is not None
            self.assertEqual(out["action"], "tightened")
            self.assertAlmostEqual(out["sl_price"], 99.4, places=4)
            self.assertEqual(placed_stops[-1], ("AUSDT", 99.4))
            # Position stays open at 99.5 (-$1.25)
            self.assertEqual(len(trader.manage_open_positions({"AUSDT": 99.5})), 0)
            # Hits -$1.50 stop at 99.35 -> closes
            last_price["p"] = 99.35
            evs = trader.manage_open_positions({"AUSDT": 99.35})
            self.assertEqual(len(evs), 1)
            self.assertIn("Sinyal Bozuldu -$1.5", evs[0]["reason"])

            # 2) If already below -$1.50 when signal drops -> closes immediately
            last_price["p"] = 100.0
            trader.open_position("BUSDT", price=100.0, target_usd=250.0)
            last_price["p"] = 99.3
            out2 = trader.apply_signal_cancel_stop("BUSDT", current_price=99.3)
            self.assertIsNotNone(out2)
            assert out2 is not None
            self.assertEqual(out2["action"], "closed")
            self.assertNotIn("BUSDT", trader._state["open_positions"])

    def test_short_position_trailing_sl_and_dynamic_risk_sizing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trader = BinanceTrader(
                api_key="k",
                api_secret="s",
                market="papi",
                min_usd=150.0,  # Even if env has 150, dynamic risk sizing protects $23 equity!
                max_usd=250.0,
                leverage=10,
                max_leverage=10,
                stop_loss_pct=2.5,
                trailing_trigger_pct=3.5,
                trailing_callback_pct=2.0,
                trailing_floor_pct=0.5,
                risk_per_trade_pct=8.0,
                symbol_stop_cooldown_minutes=0,
                state_file=Path(tmp) / "trade_state.json",
            )
            trader._filters_cache = {
                "SUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0, "tickSize": 0.01},
                "TUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0, "tickSize": 0.01},
            }
            trader.get_account_equity = lambda: 23.0  # type: ignore[method-assign]
            trader.get_free_usdt = lambda: 20.0  # type: ignore[method-assign]
            trader.get_live_open_positions = lambda: {}  # type: ignore[method-assign]

            order_log: list[tuple[str, str]] = []
            stop_log: list[tuple[str, str, float]] = []
            last_price = {"p": 100.0}

            def fake_signed(method: str, path: str, params=None):
                if path == "/papi/v1/um/order":
                    order_log.append((params["symbol"], params["side"]))
                    return {
                        "orderId": 555,
                        "avgPrice": str(last_price["p"]),
                        "executedQty": params["quantity"],
                    }
                if path == "/papi/v1/um/algo/order":
                    stop_log.append((params["symbol"], params["side"], float(params["triggerPrice"])))
                    return {"algoId": 666}
                return {}

            trader._signed_request = fake_signed  # type: ignore[method-assign]

            # 1) Open SHORT with $23 equity -> risk notional = 23 * (8/2.5) = $73.6 -> qty=0.7 -> $70
            t_short = trader.open_position("SUSDT", price=100.0, target_usd=250.0, side="SHORT")
            self.assertIsNotNone(t_short)
            assert t_short is not None
            self.assertEqual(t_short.side, "SELL")
            self.assertAlmostEqual(t_short.notional_usd, 70.0, places=1)
            self.assertEqual(stop_log[-1], ("SUSDT", "BUY", 102.5))

            # Price drops to 95.0 (+5% profit -> activates trailing), bounces to 97.0 (> 95 * 1.02 = 96.9) -> closes in profit
            self.assertEqual(len(trader.manage_open_positions({"SUSDT": 95.0})), 0)
            self.assertTrue(trader._state["open_positions"]["SUSDT"]["trailing_active"])
            last_price["p"] = 97.0
            evs = trader.manage_open_positions({"SUSDT": 97.0})
            self.assertEqual(len(evs), 1)
            self.assertEqual(evs[0]["side"], "SHORT")
            self.assertEqual(evs[0]["reason"], "TRAILING STOP")
            self.assertGreater(evs[0]["pnl_usd"], 0)
            self.assertEqual(order_log[-1], ("SUSDT", "BUY"))

            # 2) SHORT Stop-Loss at +2.5% upward move
            last_price["p"] = 100.0
            trader.open_position("TUSDT", price=100.0, target_usd=250.0, side="SHORT")
            last_price["p"] = 102.6
            sl_evs = trader.manage_open_positions({"TUSDT": 102.6})
            self.assertEqual(len(sl_evs), 1)
            self.assertIn("STOP", sl_evs[0]["reason"])
            self.assertLess(sl_evs[0]["pnl_usd"], 0)

    def test_dual_4h_entry_window_gate(self) -> None:
        import time as _time
        with tempfile.TemporaryDirectory() as tmp:
            notifier = TelegramNotifier("tok", "chat", Path(tmp) / "alert.json")
            sent: list[str] = []
            notifier.send_text = lambda text: sent.append(text) or True  # type: ignore[method-assign]

            now_ms = int(_time.time() * 1000)
            ev_mid = SystemEvaluation(
                bar_open_time=now_ms - 60 * 60_000,
                bar_close_time=now_ms + 180 * 60_000,  # 3 hours left
                price=100.0,
                cond1_buy=False, cond2_buy=False, cond3_buy=False, cond4_buy=False, cond5_buy=False,
                trend_ok=False, first_three_buy=False, all_five_buy=False,
                green_trigger=False, orange_trigger=False, exit_trigger=False,
                exit_reason=None, exit_price=None, exit_trade_pct=None,
                in_green_pos=False, in_orange_pos=False, be_locked=False,
                entry_price=None, tp_level=None, sl_level=None, next_res=105.0, prev_sup=95.0,
                total_trades=10, win_trades=5, win_rate=50.0, total_profit_pct=10.0,
                ema200_bear=True, all_five_sell=True, short_5_trigger=True,
            )
            res_mid = Coin4hResult("BTCUSDT", "papi", 100.0, -2.0, 100_000_000.0, ev_mid, timeframe="4h")
            # Default enable_short=False blocks SHORT completely!
            ev_last15 = SystemEvaluation(**{**ev_mid.__dict__, "bar_close_time": now_ms + 12 * 60_000})
            res_last15 = Coin4hResult("BTCUSDT", "papi", 100.0, -2.0, 100_000_000.0, ev_last15, timeframe="4h")
            st_off = notifier.process_4h_alert_only([res_last15], dual_mode=True, short_entry_window_minutes=15, short_top_gainers=0)
            self.assertEqual(st_off["short"], 0)

            # With enable_short=True and short_entry_window_minutes=15, mid-candle (3h left) SHORT is blocked!
            st0 = notifier.process_4h_alert_only([res_mid], dual_mode=True, short_entry_window_minutes=15, short_top_gainers=0, enable_short=True)
            self.assertEqual(st0["short"], 0)

            # 30m left is also outside last-15m SHORT window
            ev_30m = SystemEvaluation(**{**ev_mid.__dict__, "bar_close_time": now_ms + 30 * 60_000})
            res_30m = Coin4hResult("BTCUSDT", "papi", 100.0, -2.0, 100_000_000.0, ev_30m, timeframe="4h")
            st_30m = notifier.process_4h_alert_only([res_30m], dual_mode=True, short_entry_window_minutes=15, short_top_gainers=0, enable_short=True)
            self.assertEqual(st_30m["short"], 0)

            # Inside final 15 minutes (12m left) with enable_short=True -> SHORT 5/5 + EMA200 fires!
            st1 = notifier.process_4h_alert_only([res_last15], dual_mode=True, short_entry_window_minutes=15, short_top_gainers=0, enable_short=True)
            self.assertEqual(st1["short"], 1)
            self.assertEqual(len(sent), 1)
            self.assertIn("SHORT 5/5 + EMA200", sent[0])
            self.assertNotIn("Fiyat < 4S", sent[0])
            self.assertIn("Fiyat &lt; 4S", sent[0])
            self.assertIn("Son 15dk", sent[0])

            # 4H LONG Pine 5/5 requires win_rate >= 65% AND total_profit_pct >= 300% (instant entry, no close wait)
            ev_4h_low_profit = SystemEvaluation(
                **{
                    **ev_mid.__dict__,  # 3 hours left in 4H bar!
                    "ema200_bear": False,
                    "all_five_sell": False,
                    "short_5_trigger": False,
                    "orange_trigger": True,
                    "prev_bar_orange_trigger": True,
                    "tp_level": 106.0,
                    "win_rate": 70.0,
                    "total_profit_pct": 250.0,  # Below 300% -> must NOT enter
                }
            )
            res_low_p = Coin4hResult("SOLUSDT", "papi", 100.0, 3.0, 100_000_000.0, ev_4h_low_profit, timeframe="4h")
            st_low_p = notifier.process_4h_alert_only(
                [res_low_p], dual_mode=True, long_entry_window_minutes=0, short_entry_window_minutes=15,
                long_min_win_rate=65.0, long_min_profit_pct=300.0
            )
            self.assertEqual(st_low_p["long"], 0)

            # Profit >= 300% (350%), but win_rate = 62% (< 65%) -> must NOT enter
            ev_4h_low_wr = SystemEvaluation(
                **{
                    **ev_4h_low_profit.__dict__,
                    "win_rate": 62.0,
                    "total_profit_pct": 350.0,
                }
            )
            res_low_wr = Coin4hResult("SOLUSDT", "papi", 100.0, 3.0, 100_000_000.0, ev_4h_low_wr, timeframe="4h")
            st_low_wr = notifier.process_4h_alert_only(
                [res_low_wr], dual_mode=True, long_entry_window_minutes=0, short_entry_window_minutes=15,
                long_min_win_rate=65.0, long_min_profit_pct=300.0
            )
            self.assertEqual(st_low_wr["long"], 0)

            # Win Rate 68% (< 70%) -> blocked by default WR >= 70% filter!
            ev_4h_68wr = SystemEvaluation(
                **{
                    **ev_4h_low_profit.__dict__,
                    "win_rate": 68.0,
                    "total_profit_pct": 350.0,
                }
            )
            res_sol_68 = Coin4hResult("SOLUSDT", "papi", 100.0, 3.0, 100_000_000.0, ev_4h_68wr, timeframe="4h")
            st_68 = notifier.process_4h_alert_only(
                [res_sol_68], dual_mode=True, long_entry_window_minutes=0, short_entry_window_minutes=15,
                long_min_win_rate=70.0, long_min_profit_pct=300.0
            )
            self.assertEqual(st_68["long"], 0)

            # Win Rate >= 70% (75%) AND Profit >= 300% (350%) -> fires immediately!
            ev_4h_ok = SystemEvaluation(
                **{
                    **ev_4h_low_profit.__dict__,
                    "win_rate": 75.0,
                    "total_profit_pct": 350.0,
                }
            )
            res_sol = Coin4hResult("SOLUSDT", "papi", 100.0, 3.0, 100_000_000.0, ev_4h_ok, timeframe="4h")
            st3 = notifier.process_4h_alert_only(
                [res_sol], dual_mode=True, long_entry_window_minutes=0, short_entry_window_minutes=15,
                long_min_win_rate=70.0, long_min_profit_pct=300.0
            )
            self.assertEqual(st3["long"], 1)
            self.assertIn("[4S v3.15 ERKEN KIPIRTI]", sent[-1])
            self.assertIn("Trailing Tetik (TP1)", sent[-1])
            self.assertIn("Anlık Giriş", sent[-1])

            # Pause (/durdur) blocks new entries; Resume (/baslat) re-enables them
            notifier.set_paused(True)
            res_ada = Coin4hResult("ADAUSDT", "papi", 1.0, 3.0, 100_000_000.0, ev_4h_ok, timeframe="4h")
            st_paused = notifier.process_4h_alert_only(
                [res_ada], dual_mode=True, long_entry_window_minutes=0, short_entry_window_minutes=15,
                long_min_win_rate=70.0, long_min_profit_pct=300.0
            )
            self.assertEqual(st_paused["long"], 0)
            notifier.set_paused(False)
            st_resumed = notifier.process_4h_alert_only(
                [res_ada], dual_mode=True, long_entry_window_minutes=0, short_entry_window_minutes=15,
                long_min_win_rate=70.0, long_min_profit_pct=300.0
            )
            self.assertEqual(st_resumed["long"], 1)

    def test_4h_futures_v3_tp1_50_trailing_50_and_confirmed_exits(self) -> None:
        import time as _time
        # 1) Verify evaluate_futures_v3_system runs cleanly on wave data
        x = np.linspace(0, 8 * np.pi, 220)
        closes = 100.0 + 15.0 * np.sin(x)
        df_wave = _make_ohlcv(closes)
        ev_v3 = evaluate_futures_v3_system(df_wave)
        self.assertIsNotNone(ev_v3)
        assert ev_v3 is not None
        self.assertAlmostEqual(ev_v3.next_res, ev_v3.price * 1.011, places=4)
        self.assertAlmostEqual(ev_v3.prev_sup, ev_v3.price * 0.978, places=4)

        with tempfile.TemporaryDirectory() as tmp:
            trader = BinanceTrader(
                api_key="k",
                api_secret="s",
                market="papi",
                min_usd=100.0,
                max_usd=200.0,
                leverage=20,
                max_leverage=20,
                stop_loss_pct=1.5,
                symbol_stop_cooldown_minutes=0,
                state_file=Path(tmp) / "trade_state.json",
            )
            trader._filters_cache = {
                "ETHUSDT": {"stepSize": 0.01, "minQty": 0.01, "minNotional": 5.0, "tickSize": 0.01},
                "XRPUSDT": {"stepSize": 1.0, "minQty": 1.0, "minNotional": 5.0, "tickSize": 0.0001},
            }
            trader.get_free_usdt = lambda: 500.0  # type: ignore[method-assign]
            trader.get_live_open_positions = lambda: {}  # type: ignore[method-assign]

            last_price = {"p": 100.0}
            placed_stops: list[tuple[str, float]] = []

            def fake_signed(method: str, path: str, params=None):
                if path == "/papi/v1/um/order":
                    return {
                        "orderId": 321,
                        "avgPrice": str(last_price["p"]),
                        "executedQty": params["quantity"],
                    }
                if path == "/papi/v1/um/algo/order":
                    placed_stops.append((params["symbol"], float(params["triggerPrice"])))
                    return {"algoId": 654}
                return {}

            trader._signed_request = fake_signed  # type: ignore[method-assign]
            notifier = TelegramNotifier("tok", "chat", Path(tmp) / "alert.json")
            sent: list[str] = []
            notifier.send_text = lambda text: sent.append(text) or True  # type: ignore[method-assign]

            now_ms = int(_time.time() * 1000)
            bar1_open = 1_700_000_000_000
            ev_entry = SystemEvaluation(
                bar_open_time=bar1_open,
                bar_close_time=now_ms + 180 * 60_000,
                price=100.0,
                cond1_buy=True, cond2_buy=True, cond3_buy=True, cond4_buy=True, cond5_buy=True,
                trend_ok=True, first_three_buy=True, all_five_buy=True,
                green_trigger=True, orange_trigger=True, exit_trigger=False,
                exit_reason=None, exit_price=None, exit_trade_pct=None,
                in_green_pos=True, in_orange_pos=True, be_locked=False,
                entry_price=100.0, tp_level=106.0, sl_level=98.5, next_res=106.0, prev_sup=95.0,
                total_trades=40, win_trades=34, win_rate=85.0, total_profit_pct=460.0,
            )
            res_eth = Coin4hResult("ETHUSDT", "papi", 100.0, 4.0, 200_000_000.0, ev_entry, timeframe="4h")
            st_open = notifier.process_4h_alert_only(
                [res_eth], trader=trader, dual_mode=True, long_entry_window_minutes=0
            )
            self.assertEqual(st_open["orders_opened"], 1)
            pos_v315 = trader._state["open_positions"]["ETHUSDT"]
            self.assertTrue(pos_v315.get("v3_mode", False))
            self.assertAlmostEqual(pos_v315["tp1_pct"], 2.40)
            self.assertAlmostEqual(pos_v315["close_sl_price"], 96.80, places=2)
            self.assertAlmostEqual(pos_v315["sl_price"], 96.80, places=2)

            # Close v3.15 position via intrabar -3.20% stop even when paused
            notifier.set_paused(True, trader)
            last_price["p"] = 96.7
            ev_sat = SystemEvaluation(
                **{
                    **ev_entry.__dict__,
                    "bar_open_time": bar1_open + 8 * 3600_000,
                    "prev_bar_open_time": bar1_open + 4 * 3600_000,
                    "prev_bar_close": 96.7,
                    "price": 96.7,
                    "green_trigger": False,
                    "orange_trigger": False,
                }
            )
            res_eth_sat = Coin4hResult("ETHUSDT", "papi", 96.7, 5.0, 200_000_000.0, ev_sat, timeframe="4h")
            st_sat = notifier.process_4h_alert_only(
                [res_eth_sat], trader=trader, dual_mode=True, long_entry_window_minutes=0
            )
            self.assertEqual(st_sat["orders_closed"], 1)
            self.assertNotIn("ETHUSDT", trader._state["open_positions"])
            self.assertIn("ACİL STOP (-%3.2 Fitil)", sent[-1])
            trader._state["open_positions"].pop("ETHUSDT", None)

            # Direct v3.7 trader unit check (TP1 50% + trailing 50% + hard stop)
            notifier.set_paused(False, trader)
            last_price["p"] = 100.0
            trader.open_position(
                "ETHUSDT",
                100.0,
                200.0,
                tp_price=101.1,
                sl_price=96.8,
                side="LONG",
                use_trailing=False,
                be_trigger_pct=0.0,
                entry_bar_open_time=bar1_open,
                allow_wide_sl=True,
                v3_mode=True,
                tp1_pct=1.10,
                fee_buffer_pct=0.15,
                trail_dist_pct=1.20,
                close_stop_pct=2.20,
                hard_stop_pct=3.20,
                use_early_be=True,
                early_be_trig_pct=0.65,
            )
            pos = trader._state["open_positions"]["ETHUSDT"]
            self.assertTrue(pos["v3_mode"])
            self.assertAlmostEqual(pos["tp_price"], 101.1, places=2)
            self.assertAlmostEqual(pos["close_sl_price"], 97.8, places=2)
            self.assertAlmostEqual(pos["sl_price"], 96.8, places=2)  # -3.20% hard stop!

            # Dip to 97.5 (-2.5% intrabar) does NOT trigger -3.20% hard stop!
            self.assertEqual(len(trader.manage_open_positions({"ETHUSDT": 97.5})), 0)

            # Reaching +1.1% (101.1) closes 50% at TP1 and locks SL at 100.15 (+0.15%)!
            last_price["p"] = 101.1
            tp1_evs = trader.manage_open_positions({"ETHUSDT": 101.1})
            self.assertEqual(len(tp1_evs), 1)
            self.assertTrue(tp1_evs[0]["is_partial"])
            self.assertTrue(trader._state["open_positions"]["ETHUSDT"]["tp1_hit"])
            self.assertAlmostEqual(trader._state["open_positions"]["ETHUSDT"]["sl_price"], 100.15, places=2)

            # Rally to 104.0 (+4.0%) moves trailing SL up to 104.0 * 0.988 = 102.752!
            self.assertEqual(len(trader.manage_open_positions({"ETHUSDT": 104.0})), 0)
            self.assertAlmostEqual(trader._state["open_positions"]["ETHUSDT"]["sl_price"], 102.752, places=2)

            # Confirmed 4H bar closes with TREND BİTTİ (prev_bar_real_sell=True) -> closes remaining 50% even if paused!
            notifier.set_paused(True, trader)
            last_price["p"] = 103.2
            ev_sell = SystemEvaluation(
                **{
                    **ev_entry.__dict__,
                    "bar_open_time": bar1_open + 8 * 3600_000,
                    "prev_bar_open_time": bar1_open + 4 * 3600_000,
                    "prev_bar_close": 103.2,
                    "prev_bar_real_sell": True,
                    "price": 103.2,
                    "green_trigger": False,
                    "orange_trigger": False,
                }
            )
            res_eth_sell = Coin4hResult("ETHUSDT", "papi", 103.2, 5.0, 200_000_000.0, ev_sell, timeframe="4h")
            st_close = notifier.process_4h_alert_only(
                [res_eth_sell], trader=trader, dual_mode=True, long_entry_window_minutes=0
            )
            self.assertEqual(st_close["orders_closed"], 1)
            self.assertNotIn("ETHUSDT", trader._state["open_positions"])
            self.assertIn("TREND BİTTİ (KAPAT)", sent[-1])

            # Hard stop (-3.2% wick) test before TP1
            notifier.set_paused(False, trader)
            last_price["p"] = 1.00
            trader.open_position("XRPUSDT", price=1.00, target_usd=200.0, side="LONG", v3_mode=True)
            last_price["p"] = 0.967
            hs_evs = trader.manage_open_positions({"XRPUSDT": 0.967})
            self.assertEqual(len(hs_evs), 1)
            self.assertEqual(hs_evs[0]["reason"], "ACİL STOP (-%3.2 Fitil)")

    def test_resample_1h_to_4h_preserves_true_4h_close_time(self) -> None:
        h1_ms = 3600 * 1000
        h4_ms = 4 * h1_ms
        bucket_start = (1_700_000_000_000 // h4_ms) * h4_ms
        # Only 1st hour of the new 4H candle exists -> close_time of 4H bar must still be bucket_start + 4h - 1
        df_1h = pd.DataFrame(
            {
                "open_time": [bucket_start - h1_ms, bucket_start],
                "open": [100.0, 101.0],
                "high": [102.0, 103.0],
                "low": [99.0, 100.5],
                "close": [101.0, 102.5],
                "volume": [1000.0, 500.0],
                "close_time": [bucket_start - 1, bucket_start + h1_ms - 1],
            }
        )
        df_4h = resample_1h_to_4h(df_1h)
        self.assertEqual(int(df_4h["open_time"].iloc[-1]), bucket_start)
        self.assertEqual(int(df_4h["close_time"].iloc[-1]), bucket_start + h4_ms - 1)

    def test_1h_zone_and_15m_early_short_full_lifecycle(self) -> None:
        # 1) Pure parabolic uptrend with NO overhead resistance/EMA200 wall must NOT pass check_1h_short_zone!
        parabolic_closes = np.linspace(50.0, 150.0, 250)  # Pure bull run, high RSI/WT, way above EMA200 & old pivots
        df_parabolic = _make_ohlcv(parabolic_closes)
        in_parabolic_zone, _ = check_1h_short_zone(df_parabolic, df_4h=df_parabolic)
        self.assertFalse(in_parabolic_zone, "Parabolic runner in price discovery must NOT be shorted!")

        # Rally up to EMA200 wall + first red rejection candle MUST pass check_1h_short_zone!
        downtrend_then_bounce = np.concatenate([
            np.linspace(140.0, 90.0, 210),
            np.linspace(90.0, 106.0, 39),
            np.array([104.5]),  # Red candle rejecting right below EMA200!
        ])
        df_wall = _make_ohlcv(downtrend_then_bounce)
        # Ensure high of penultimate bar touched EMA200 (~106-107) and last bar closed red below it
        ema_approx = float(df_wall["close"].ewm(span=200, adjust=False).mean().iloc[-1])
        df_wall.loc[df_wall.index[-2], "high"] = ema_approx * 1.005
        df_wall.loc[df_wall.index[-1], "open"] = ema_approx * 0.998
        df_wall.loc[df_wall.index[-1], "high"] = ema_approx * 1.001
        df_wall.loc[df_wall.index[-1], "close"] = ema_approx * 0.985
        in_wall_zone, wall_reason = check_1h_short_zone(df_wall, df_4h=df_wall)
        self.assertTrue(in_wall_zone)
        self.assertIn("EMA200 Reddi", wall_reason)
        self.assertIn("Kırmızı Mum", wall_reason)

        # Oscillating wave triggers evaluate_short_15m_system on red reversal bars
        x = np.linspace(0, 6 * np.pi, 260)
        closes = 100.0 + 14.0 * np.sin(x)
        df_wave = _make_ohlcv(closes)
        seen_early = False
        for end in range(90, len(df_wave) + 1):
            sev = evaluate_short_15m_system(df_wave.iloc[:end].copy(), in_1h_zone=True, htf_reason="1S EMA200 Reddi")
            self.assertIsNotNone(sev)
            assert sev is not None
            if sev.early_fired:
                seen_early = True
                self.assertAlmostEqual(sev.tp_level or 0.0, sev.price * 0.955, places=4)
        self.assertTrue(seen_early, "Expected at least one 15m ERKEN SHORT trigger on wave")

        # 2) Trader + Notifier lifecycle test for 1S -> 15dk SHORT
        with tempfile.TemporaryDirectory() as tmp:
            trader = BinanceTrader(
                api_key="k",
                api_secret="s",
                market="papi",
                min_usd=150.0,
                max_usd=250.0,
                leverage=20,
                max_leverage=20,
                stop_loss_pct=1.5,
                symbol_stop_cooldown_minutes=0,
                state_file=Path(tmp) / "trade_state.json",
            )
            trader._filters_cache = {
                "EVAAUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0, "tickSize": 0.01},
                "ZECUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0, "tickSize": 0.01},
            }
            trader.get_free_usdt = lambda: 500.0  # type: ignore[method-assign]
            trader.get_live_open_positions = lambda: {}  # type: ignore[method-assign]

            last_price = {"p": 100.0}
            placed_stops: list[tuple[str, str, float]] = []

            def fake_signed(method: str, path: str, params=None):
                if path == "/papi/v1/um/order":
                    return {
                        "orderId": 789,
                        "avgPrice": str(last_price["p"]),
                        "executedQty": params["quantity"],
                    }
                if path == "/papi/v1/um/algo/order":
                    placed_stops.append((params["symbol"], params["side"], float(params["triggerPrice"])))
                    return {"algoId": 987}
                return {}

            trader._signed_request = fake_signed  # type: ignore[method-assign]
            notifier = TelegramNotifier("tok", "chat", Path(tmp) / "alert.json")
            sent: list[str] = []
            notifier.send_text = lambda text: sent.append(text) or True  # type: ignore[method-assign]

            base_4h_ev = SystemEvaluation(
                bar_open_time=1_700_000_000_000,
                bar_close_time=1_700_014_399_999,
                price=100.0,
                cond1_buy=False, cond2_buy=False, cond3_buy=False, cond4_buy=False, cond5_buy=False,
                trend_ok=False, first_three_buy=False, all_five_buy=False,
                green_trigger=False, orange_trigger=False, exit_trigger=False,
                exit_reason=None, exit_price=None, exit_trade_pct=None,
                in_green_pos=False, in_orange_pos=False, be_locked=False,
                entry_price=None, tp_level=None, sl_level=None, next_res=105.0, prev_sup=95.0,
                total_trades=20, win_trades=10, win_rate=50.0, total_profit_pct=120.0,
            )

            bar15_open = 1_700_003_600_000
            sev_no_zone = ShortPeakEvaluation(
                bar_open_time=bar15_open,
                bar_close_time=bar15_open + 900_000 - 1,
                prev_bar_open_time=bar15_open - 900_000,
                price=100.0,
                ema200=101.0,
                recent_high4=100.9,
                cond1_dn=True, cond2_dn=True, cond3_dn=True, cond4_dn=False, cond5_dn=False,
                ema200_reject=True, sharp_peak_reject=False,
                early_short_cond=True, full_short_cond=False,
                early_fired=True, full_fired=False,
                in_short_pos=True, in_full_short_pos=False, be_locked=False,
                entry_price=100.0, tp_level=95.5, sl_level=101.1,
                cover_confirmed_prev_bar=False,
                in_1h_zone=False,  # Not in 1H resistance/EMA200 zone -> blocked!
                htf_reason="",
            )
            res_blocked = Coin4hResult(
                "EVAAUSDT", "papi", 100.0, 6.0, 80_000_000.0, base_4h_ev, timeframe="4h",
                short_15m_evaluation=sev_no_zone,
            )
            st_blk = notifier.process_4h_alert_only([res_blocked], trader=trader, dual_mode=True)
            self.assertEqual(st_blk["orders_opened"], 0)

            # In 1H zone + 15m early_fired, but if ranked #21 outside Top 20 Gainers -> MUST BE BLOCKED!
            sev_ok = ShortPeakEvaluation(
                **{**sev_no_zone.__dict__, "in_1h_zone": True, "htf_reason": "1S EMA200 Reddi"}
            )
            top20_dummies = [
                Coin4hResult(f"GAIN{i}USDT", "papi", 10.0, 50.0 - i, 50_000_000.0, base_4h_ev, timeframe="4h")
                for i in range(20)
            ]
            res_rank21 = Coin4hResult(
                "BORINGUSDT", "papi", 100.0, 3.0, 80_000_000.0, base_4h_ev, timeframe="4h",
                short_15m_evaluation=sev_ok,
            )
            st_rank21 = notifier.process_4h_alert_only(top20_dummies + [res_rank21], trader=trader, dual_mode=True, short_top_gainers=20, enable_short=True)
            self.assertEqual(st_rank21["orders_opened"], 0)

            # Ranked #1 in Top 20 Gainers (+65% 24h) + 1H zone + 15m early_fired -> opens SHORT only when enable_short=True!
            res_ok = Coin4hResult(
                "EVAAUSDT", "papi", 100.0, 65.0, 80_000_000.0, base_4h_ev, timeframe="4h",
                short_15m_evaluation=sev_ok,
            )
            st_disabled = notifier.process_4h_alert_only(top20_dummies + [res_ok], trader=trader, dual_mode=True, short_top_gainers=20)
            self.assertEqual(st_disabled["orders_opened"], 0)
            st_open = notifier.process_4h_alert_only(top20_dummies + [res_ok], trader=trader, dual_mode=True, short_top_gainers=20, enable_short=True)
            self.assertEqual(st_open["orders_opened"], 1)
            self.assertIn("[1S→15dk] ERKEN SHORT", sent[-1])
            self.assertIn("Top 20 Gainer (+65.00%)", sent[-1])
            self.assertIn("1S EMA200 Reddi", sent[-1])

            spos = trader._state["open_positions"]["EVAAUSDT"]
            self.assertEqual(spos["side"], "SHORT")
            self.assertFalse(spos["use_trailing"])
            self.assertEqual(spos["be_trigger_pct"], 1.5)
            self.assertAlmostEqual(spos["tp_price"], 95.5, places=2)
            self.assertAlmostEqual(spos["sl_price"], 101.1, places=2)
            self.assertEqual(placed_stops[-1], ("EVAAUSDT", "BUY", 101.1))

            # Price drops +1.6% (to 98.4 <= 98.5) -> locks BE at 99.60 (+0.40%), stays open!
            self.assertEqual(len(trader.manage_open_positions({"EVAAUSDT": 98.4})), 0)
            self.assertTrue(trader._state["open_positions"]["EVAAUSDT"]["be_locked"])
            self.assertAlmostEqual(trader._state["open_positions"]["EVAAUSDT"]["sl_price"], 99.6, places=2)
            self.assertEqual(placed_stops[-1], ("EVAAUSDT", "BUY", 99.6))

            # Subsequent confirmed 15m bar triggers KAPAT (Dönüş) -> closes SHORT even when paused!
            notifier.set_paused(True, trader)
            last_price["p"] = 98.0
            sev_cover = ShortPeakEvaluation(
                **{
                    **sev_ok.__dict__,
                    "bar_open_time": bar15_open + 2 * 900_000,
                    "prev_bar_open_time": bar15_open + 900_000,  # > entry_bar_open_time!
                    "price": 98.0,
                    "early_fired": False,
                    "cover_confirmed_prev_bar": True,
                }
            )
            res_cover = Coin4hResult(
                "EVAAUSDT", "papi", 98.0, 4.0, 80_000_000.0, base_4h_ev, timeframe="4h",
                short_15m_evaluation=sev_cover,
            )
            st_cov = notifier.process_4h_alert_only([res_cover], trader=trader, dual_mode=True)
            self.assertEqual(st_cov["orders_closed"], 1)
            self.assertNotIn("EVAAUSDT", trader._state["open_positions"])
            self.assertIn("KAPAT (15dk Dönüş Sinyali)", sent[-1])

            # Direct -4.5% TP hit test on SHORT
            notifier.set_paused(False, trader)
            last_price["p"] = 100.0
            trader.open_position(
                "ZECUSDT", price=100.0, target_usd=200.0, tp_price=95.5, sl_price=101.2,
                side="SHORT", use_trailing=False, be_trigger_pct=1.5
            )
            last_price["p"] = 95.4
            tp_evs = trader.manage_open_positions({"ZECUSDT": 95.4})
            self.assertEqual(len(tp_evs), 1)
            self.assertEqual(tp_evs[0]["reason"], "KÂR AL (-%4.5 Hedef)")
            self.assertGreater(tp_evs[0]["pnl_usd"], 0)

    def test_paper_trading_100_usd_with_binance_commission(self) -> None:
        import time as _time
        with tempfile.TemporaryDirectory() as tmp:
            # Works with empty API keys in paper_mode=True and never calls _signed_request!
            trader = BinanceTrader(
                api_key="",
                api_secret="",
                market="papi",
                min_usd=100.0,
                max_usd=200.0,
                leverage=20,
                max_leverage=20,
                stop_loss_pct=1.5,
                risk_per_trade_pct=7.5,
                paper_mode=True,
                paper_balance_usd=100.0,
                taker_fee_pct=0.05,
                state_file=Path(tmp) / "paper_state.json",
            )
            self.assertTrue(trader.is_configured)
            trader._filters_cache = {
                "SOLUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0, "tickSize": 0.01},
            }

            def forbid_signed(*args, **kwargs):
                raise AssertionError("Paper mode must NEVER call real Binance _signed_request!")

            trader._signed_request = forbid_signed  # type: ignore[method-assign]
            notifier = TelegramNotifier("tok", "chat", Path(tmp) / "alert.json")
            sent: list[str] = []
            notifier.send_text = lambda text: sent.append(text) or True  # type: ignore[method-assign]

            now_ms = int(_time.time() * 1000)
            ev_long = SystemEvaluation(
                bar_open_time=now_ms - 3600_000,
                bar_close_time=now_ms + 3 * 3600_000,
                price=100.0,
                cond1_buy=True, cond2_buy=True, cond3_buy=True, cond4_buy=True, cond5_buy=True,
                trend_ok=True, first_three_buy=True, all_five_buy=True,
                green_trigger=True, orange_trigger=True, exit_trigger=False,
                exit_reason=None, exit_price=None, exit_trade_pct=None,
                in_green_pos=True, in_orange_pos=True, be_locked=False,
                entry_price=100.0, tp_level=101.0, sl_level=97.8, next_res=101.0, prev_sup=97.8,
                total_trades=20, win_trades=17, win_rate=85.0, total_profit_pct=460.0,
                prev_bar_orange_trigger=True,
            )
            res = Coin4hResult("SOLUSDT", "papi", 100.0, 2.0, 200_000_000.0, ev_long, timeframe="4h")
            st = notifier.process_4h_alert_only([res], trader=trader, dual_mode=True)
            self.assertEqual(st["orders_opened"], 1)
            self.assertIn("[KRİPTO SANAL] LONG EMİR AÇILDI", sent[-1])
            self.assertIn("Giriş Komisyonu (%0.05)", sent[-1])

            pos = trader._state["open_positions"]["SOLUSDT"]
            # With $100 equity, 7.5% risk, 2.2% stop -> risk_notional=$340.9 -> clamped to max_usd=$200.0 (qty=2.0)
            self.assertAlmostEqual(pos["notional_usd"], 200.0, places=1)
            # Entry fee = $200 * 0.05% = $0.10 deducted from $100.00 -> $99.90
            self.assertAlmostEqual(pos["entry_fee_usd"], 0.10, places=4)
            self.assertAlmostEqual(trader.get_account_equity(), 99.90, places=2)

            # Hit TP1 at 102.4 (+2.40%) -> NO partial close (full qty stays open, trailing starts), then close via confirmed TREND BİTTİ at 102.2
            qty_before_tp1 = paper_qty = trader._state["open_positions"]["SOLUSDT"]["qty"]
            tp1_evs = trader.manage_open_positions({"SOLUSDT": 102.4})
            self.assertEqual(len(tp1_evs), 0)
            self.assertTrue(trader._state["open_positions"]["SOLUSDT"]["tp1_hit"])
            self.assertAlmostEqual(trader._state["open_positions"]["SOLUSDT"]["qty"], qty_before_tp1)
            ev_sol_sat = SystemEvaluation(
                **{
                    **ev_long.__dict__,
                    "bar_open_time": ev_long.bar_open_time + 8 * 3600_000,
                    "prev_bar_open_time": ev_long.bar_open_time + 4 * 3600_000,
                    "prev_bar_close": 102.2,
                    "prev_bar_real_sell": True,
                    "price": 102.2,
                    "real_sell_cond": True,
                    "green_trigger": False,
                    "orange_trigger": False,
                }
            )
            res_sol_sat = Coin4hResult("SOLUSDT", "papi", 102.2, 4.0, 200_000_000.0, ev_sol_sat, timeframe="4h")
            st_sat = notifier.process_4h_alert_only([res_sol_sat], trader=trader, dual_mode=True)
            self.assertEqual(st_sat["orders_closed"], 1)
            self.assertNotIn("SOLUSDT", trader._state["open_positions"])
            self.assertIn("TREND BİTTİ (KAPAT)", sent[-1])
            self.assertGreater(trader.get_account_equity(), 103.5)

            # Second independent $100 wallet for Binance US Stock Futures (ABD BORSA)
            tradifi_trader = BinanceTrader(
                api_key="",
                api_secret="",
                market="papi",
                min_usd=100.0,
                max_usd=200.0,
                max_positions=5,
                stop_loss_pct=1.5,
                risk_per_trade_pct=7.5,
                paper_mode=True,
                paper_balance_usd=100.0,
                taker_fee_pct=0.05,
                wallet_name="ABD BORSA",
                state_file=Path(tmp) / "paper_tradifi_state.json",
            )
            res_tsla = Coin4hResult("TSLAUSDT", "papi", 350.0, 4.0, 20_000_000.0, ev_long, timeframe="4h")
            st_tsla = notifier.process_4h_alert_only([res_tsla], trader=tradifi_trader, dual_mode=True)
            self.assertEqual(st_tsla["orders_opened"], 1)
            self.assertIn("[ABD BORSA SANAL] LONG EMİR AÇILDI", sent[-1])

            # Verify cloud snapshot pack/unpack & daily report (so tomorrow's status query works 100%)
            rep = trader.get_daily_report()
            self.assertEqual(rep["today_trades"], 1)
            self.assertEqual(rep["today_wins"], 1)
            self.assertEqual(rep["today_stops"], 0)
            self.assertAlmostEqual(rep["today_profit_usd"], 4.20, places=2)

            b64 = notifier._pack_cloud_payload([trader, tradifi_trader])
            self.assertTrue(len(b64) > 10)
            unpacked = TelegramNotifier.unpack_cloud_payload(
                {"entities": [{"url": f"https://t.me/estrabim_bot?start=st_{b64}"}]}
            )
            self.assertIsNotNone(unpacked)
            assert unpacked is not None
            self.assertAlmostEqual(unpacked["wallets"]["KRİPTO"]["paper_balance"], 104.20, places=1)
            self.assertIn("TSLAUSDT", unpacked["wallets"]["ABD BORSA"]["open_positions"])

            # Verify min $100 .. max $200 clamp on wide (-15%) and tight (-1%) stops
            t_wide = tradifi_trader.open_position("NVDAUSDT", price=100.0, target_usd=200.0, sl_price=85.0, allow_wide_sl=True)
            self.assertIsNotNone(t_wide)
            assert t_wide is not None
            self.assertAlmostEqual(t_wide.notional_usd, 100.0, places=1)  # Clamped up to min $100!
            t_tight = tradifi_trader.open_position("AAPLUSDT", price=100.0, target_usd=200.0, sl_price=99.0, allow_wide_sl=True)
            self.assertIsNotNone(t_tight)
            assert t_tight is not None
            self.assertAlmostEqual(t_tight.notional_usd, 200.0, places=1)  # Clamped down to max $200!

            # Reset paper wallet back to $100.00
            ps = trader.reset_paper_account()
            self.assertEqual(ps["balance"], 100.0)
            self.assertEqual(ps["total_trades"], 0)

    def test_silent_real_18_usd_high_leverage_3_slots_zero_telegram_leak(self) -> None:
        import time as _time
        from crypto_4h_scanner.bot import _process_silent_real_v3

        with tempfile.TemporaryDirectory() as tmp:
            # 1) Visible paper trader for Telegram ($100-$150, Max 3)
            paper_trader = BinanceTrader(
                api_key="",
                api_secret="",
                market="papi",
                min_usd=100.0,
                max_usd=150.0,
                max_positions=3,
                paper_mode=True,
                paper_balance_usd=112.22,
                taker_fee_pct=0.05,
                wallet_name="KRİPTO",
                state_file=Path(tmp) / "paper_state.json",
            )
            # 2) Silent real Binance trader ($18.50 equity, $100-$150, Max 3, high_lev_fixed_usd=True)
            real_trader = BinanceTrader(
                api_key="real_k",
                api_secret="real_s",
                market="papi",
                min_usd=100.0,
                max_usd=150.0,
                max_positions=3,
                leverage=75,
                max_leverage=75,
                paper_mode=False,
                wallet_name="GERÇEK",
                high_lev_fixed_usd=True,
                symbol_stop_cooldown_minutes=0,
                state_file=Path(tmp) / "real_state.json",
            )
            real_trader._filters_cache = {
                sym: {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0, "tickSize": 0.01}
                for sym in ("SOLUSDT", "APTUSDT", "WIFUSDT", "SUIUSDT")
            }

            live_wallet = {"free": 18.50}
            live_positions: dict[str, dict] = {}
            lev_caps = {"SOLUSDT": 50, "APTUSDT": 25, "WIFUSDT": 25, "SUIUSDT": 50}
            real_orders: list[tuple[str, str, float]] = []

            real_trader.get_free_usdt = lambda: live_wallet["free"]  # type: ignore[method-assign]
            real_trader.get_live_open_positions = lambda: dict(live_positions)  # type: ignore[method-assign]

            def fake_real_signed(method: str, path: str, params=None):
                if path == "/papi/v1/um/leverage":
                    sym = params["symbol"]
                    req_lev = int(params["leverage"])
                    if req_lev > lev_caps[sym]:
                        raise RuntimeError("Leverage exceeds max bracket")
                    return {"symbol": sym, "leverage": req_lev}
                if path == "/papi/v1/um/order":
                    sym = params["symbol"]
                    qty = float(params["quantity"])
                    side = params["side"]
                    real_orders.append((sym, side, qty))
                    if side == "BUY":
                        notional = qty * 10.0
                        used_margin = notional / lev_caps[sym]
                        live_wallet["free"] = max(0.0, live_wallet["free"] - used_margin)
                        live_positions[sym] = {"symbol": sym, "qty": qty, "entry_price": 10.0, "side": "LONG"}
                    else:
                        if sym in live_positions:
                            rem = live_positions[sym]["qty"] - qty
                            if rem <= 1e-6:
                                live_positions.pop(sym, None)
                            else:
                                live_positions[sym]["qty"] = rem
                    return {"orderId": 888999, "avgPrice": "10.0", "executedQty": str(qty)}
                if path == "/papi/v1/um/algo/order":
                    return {"algoId": 777111}
                return {}

            real_trader._signed_request = fake_real_signed  # type: ignore[method-assign]

            notifier = TelegramNotifier("tok", "chat", Path(tmp) / "alert.json")
            telegram_msgs: list[str] = []
            notifier.send_text = lambda text: telegram_msgs.append(text) or True  # type: ignore[method-assign]

            now_ms = int(_time.time() * 1000)
            bar_open = 1_700_100_000_000
            ev_v3 = SystemEvaluation(
                bar_open_time=bar_open,
                bar_close_time=now_ms + 3 * 3600_000,
                price=10.0,
                cond1_buy=True, cond2_buy=True, cond3_buy=True, cond4_buy=True, cond5_buy=True,
                trend_ok=True, first_three_buy=True, all_five_buy=True,
                green_trigger=True, orange_trigger=True, exit_trigger=False,
                exit_reason=None, exit_price=None, exit_trade_pct=None,
                in_green_pos=True, in_orange_pos=True, be_locked=False,
                entry_price=10.0, tp_level=10.1, sl_level=9.78, next_res=10.1, prev_sup=9.78,
                total_trades=30, win_trades=26, win_rate=85.0, total_profit_pct=460.0,
                prev_bar_orange_trigger=True,
            )
            results = [
                Coin4hResult(sym, "papi", 10.0, 4.0, 100_000_000.0, ev_v3, timeframe="4h")
                for sym in ("SOLUSDT", "APTUSDT", "WIFUSDT", "SUIUSDT")
            ]

            # Paper trader opens 3 positions and notifies Telegram ONLY with SANAL info
            st_paper = notifier.process_4h_alert_only(results, trader=paper_trader, dual_mode=True)
            self.assertEqual(st_paper["orders_opened"], 3)
            msg_count_after_paper = len(telegram_msgs)
            self.assertGreater(msg_count_after_paper, 0)

            # Silent real trader opens 3 positions ($100-$150 each on $18.50 equity!) with ZERO Telegram messages!
            r_opened, r_closed = _process_silent_real_v3(
                real_trader, results, long_min_wr=70.0, long_min_profit=300.0, long_window_min=0, is_paused=False
            )
            self.assertEqual(r_opened, 3)
            self.assertEqual(r_closed, 0)
            self.assertEqual(len(telegram_msgs), msg_count_after_paper)  # Zero extra Telegram messages!
            for m in telegram_msgs:
                self.assertNotIn("GERÇEK", m)
                self.assertNotIn("888999", m)
                self.assertNotIn("18.50", m)

            # Verify all 3 real positions are sized strictly inside [$100, $150] and 4th (SUIUSDT) was blocked by max_positions=3
            self.assertEqual(set(real_trader._state["open_positions"].keys()), {"SOLUSDT", "APTUSDT", "WIFUSDT"})
            for sym, rpos in real_trader._state["open_positions"].items():
                self.assertGreaterEqual(rpos["notional_usd"], 100.0)
                self.assertLessEqual(rpos["notional_usd"], 150.0)
                self.assertTrue(rpos.get("v3_mode", False))

            # Verify v3.15 confirmed TREND BİTTİ exit after TP1 on real_trader produces ZERO Telegram messages
            real_trader._state["open_positions"]["SOLUSDT"]["tp1_hit"] = True
            ev_exit = SystemEvaluation(
                **{
                    **ev_v3.__dict__,
                    "bar_open_time": bar_open + 8 * 3600_000,
                    "prev_bar_open_time": bar_open + 4 * 3600_000,
                    "prev_bar_close": 10.25,
                    "prev_bar_real_sell": True,
                    "price": 10.25,
                    "real_sell_cond": True,
                    "orange_trigger": False,
                    "green_trigger": False,
                }
            )
            exit_results = [Coin4hResult("SOLUSDT", "papi", 10.25, 5.0, 100_000_000.0, ev_exit, timeframe="4h")]
            r_op2, r_cl2 = _process_silent_real_v3(
                real_trader, exit_results, long_min_wr=65.0, long_min_profit=300.0, long_window_min=0, is_paused=True
            )
            self.assertEqual(r_op2, 0)
            self.assertEqual(r_cl2, 1)
            self.assertNotIn("SOLUSDT", real_trader._state["open_positions"])
            self.assertEqual(len(telegram_msgs), msg_count_after_paper)  # Still zero real leaks!

            # 3) Verify 24h volume filter is removed (min_volume=0) and US Stock / Equity symbols are excluded
            from crypto_4h_scanner.binance_scanner import Binance4hScanner
            from crypto_4h_scanner.bot import build_parser

            parsed_defaults = build_parser().parse_args([])
            self.assertEqual(parsed_defaults.min_volume, 0.0)

            sc = Binance4hScanner(market="papi", contract_type="PERPETUAL")

            class _FakeResp:
                headers: dict[str, str] = {}

                def __init__(self, data):
                    self._data = data

                def raise_for_status(self) -> None:
                    return

                def json(self):
                    return self._data

            class _FakeSess:
                def get(self, url: str, timeout: float = 10.0, **kwargs):
                    if "exchangeInfo" in url:
                        return _FakeResp(
                            {
                                "symbols": [
                                    {"symbol": "MICROUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT", "status": "TRADING", "underlyingType": "COIN"},
                                    {"symbol": "TSLAUSDT", "contractType": "TRADIFI_PERPETUAL", "quoteAsset": "USDT", "status": "TRADING", "underlyingType": "EQUITY"},
                                    {"symbol": "AAPLUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT", "status": "TRADING", "underlyingType": "EQUITY"},
                                ]
                            }
                        )
                    return _FakeResp(
                        [
                            {"symbol": "MICROUSDT", "lastPrice": "0.05", "priceChangePercent": "2.0", "quoteVolume": "120.0"},
                            {"symbol": "TSLAUSDT", "lastPrice": "350.0", "priceChangePercent": "3.0", "quoteVolume": "90000000.0"},
                            {"symbol": "AAPLUSDT", "lastPrice": "230.0", "priceChangePercent": "1.0", "quoteVolume": "80000000.0"},
                        ]
                    )

            sc._get_session = lambda: _FakeSess()  # type: ignore[method-assign]
            active_coins = sc.get_active_usdt_symbols(min_volume_usdt=parsed_defaults.min_volume)
            self.assertEqual([c["symbol"] for c in active_coins], ["MICROUSDT"])

            # 4) Verify US Stock symbol (TSLAUSDT) opens on Telegram ABD BORSA virtual wallet,
            #    while _process_silent_real_v3 strictly blocks excluded_symbols on real Binance!
            tradifi_paper = BinanceTrader(
                api_key="",
                api_secret="",
                market="papi",
                min_usd=100.0,
                max_usd=150.0,
                max_positions=3,
                paper_mode=True,
                paper_balance_usd=99.59,
                taker_fee_pct=0.05,
                wallet_name="ABD BORSA",
                state_file=Path(tmp) / "tradifi_paper.json",
            )
            res_tsla_v3 = Coin4hResult("TSLAUSDT", "papi", 10.0, 4.0, 90_000_000.0, ev_v3, timeframe="4h")
            st_tradifi = notifier.process_4h_alert_only([res_tsla_v3], trader=tradifi_paper, dual_mode=True)
            self.assertEqual(st_tradifi["orders_opened"], 1)
            self.assertIn("[ABD BORSA SANAL] LONG EMİR AÇILDI", telegram_msgs[-1])

            r_op_tsla, _ = _process_silent_real_v3(
                real_trader,
                [res_tsla_v3],
                long_min_wr=70.0,
                long_min_profit=300.0,
                long_window_min=0,
                is_paused=False,
                excluded_symbols={"TSLAUSDT"},
            )
            self.assertEqual(r_op_tsla, 0)
            self.assertNotIn("TSLAUSDT", real_trader._state["open_positions"])

            # 5) STRICT MIN $100 CHECK: If free margin ($3.50) * coin max lev (10x) = $33.25 (< $100),
            #    real_trader MUST REJECT and NEVER open a $30 or $50 position!
            lev_caps["SUIUSDT"] = 10
            live_wallet["free"] = 3.50
            rejected_small = real_trader.open_position(
                "SUIUSDT", price=10.0, target_usd=150.0, side="LONG", v3_mode=True
            )
            self.assertIsNone(rejected_small)
            self.assertIn("yetersiz", real_trader.last_reject_reason)
            self.assertNotIn("SUIUSDT", real_trader._state["open_positions"])

            # 6) Recovery check: if a BOT4H_ LONG position (like DODOXUSDT) opened $100 (2400 qty)
            #    and already sold 50% (1200 qty reduceOnly) at TP1, sync_live_positions restores tp1_hit=True!
            rec_trader = BinanceTrader(
                api_key="real_k",
                api_secret="real_s",
                market="papi",
                min_usd=100.0,
                max_usd=150.0,
                paper_mode=False,
                high_lev_fixed_usd=True,
                state_file=Path(tmp) / "rec_state.json",
            )
            rec_trader.get_live_open_positions = lambda: {  # type: ignore[method-assign]
                "DODOXUSDT": {"symbol": "DODOXUSDT", "qty": 1202.0, "entry_price": 0.0417, "side": "LONG"}
            }
            rec_trader._signed_request = lambda method, path, params=None: (  # type: ignore[method-assign]
                [
                    {"side": "BUY", "executedQty": "2404", "reduceOnly": False, "clientOrderId": "BOT4H_DODOXUSDT_100", "updateTime": 1000},
                    {"side": "SELL", "executedQty": "1202", "reduceOnly": True, "clientOrderId": "tp1_fill", "updateTime": 2000},
                ]
                if path == "/papi/v1/um/allOrders"
                else {}
            )
            rec_synced = rec_trader.sync_live_positions()
            self.assertTrue(rec_synced["DODOXUSDT"]["tp1_hit"])
            self.assertTrue(rec_synced["DODOXUSDT"]["v3_mode"])
            self.assertAlmostEqual(rec_synced["DODOXUSDT"]["tp1_pct"], 2.40)
            self.assertAlmostEqual(rec_synced["DODOXUSDT"]["trail_dist_pct"], 2.00)
            self.assertAlmostEqual(rec_synced["DODOXUSDT"]["initial_qty"], 2404.0, places=1)
            self.assertAlmostEqual(rec_synced["DODOXUSDT"]["sl_price"], 0.0417 * 1.0025, places=6)

            # Verify min_adopt_ts_ms ignores old BOT4H_ positions opened before reset
            rec_trader_reset = BinanceTrader(
                api_key="real_k",
                api_secret="real_s",
                market="papi",
                min_usd=100.0,
                max_usd=150.0,
                paper_mode=False,
                high_lev_fixed_usd=True,
                min_adopt_ts_ms=5000,
                state_file=Path(tmp) / "rec_reset_state.json",
            )
            rec_trader_reset.get_live_open_positions = rec_trader.get_live_open_positions  # type: ignore[method-assign]
            rec_trader_reset._signed_request = rec_trader._signed_request  # type: ignore[method-assign]
            self.assertEqual(rec_trader_reset.sync_live_positions(), {})

            # 7) Verify 1h timeframe scan runs evaluate_4h_system and formats [1S SİSTEM]
            x1h = np.linspace(0, 8 * np.pi, 220)
            df_1h_wave = _make_ohlcv(100.0 + 15.0 * np.sin(x1h))
            sc.fetch_klines_cached = lambda sym, interval="1h", **kw: df_1h_wave  # type: ignore[method-assign]
            res_1h = sc._scan_one_4h_bist(
                {"symbol": "MICROUSDT", "change_24h": 3.5, "volume_24h_usdt": 5000.0},
                interval="1h",
                allow_short_scan=False,
            )
            self.assertIsNotNone(res_1h)
            assert res_1h is not None
            self.assertEqual(res_1h.timeframe, "1h")
            self.assertIsNotNone(res_1h.evaluation.next_res)
            self.assertIsNotNone(res_1h.evaluation.prev_sup)

            res_1h_sig = Coin4hResult("AVAXUSDT", "papi", 10.0, 4.0, 50_000_000.0, ev_v3, timeframe="1h")
            st_1h = notifier.process_4h_alert_only([res_1h_sig], trader=paper_trader, dual_mode=True)
            self.assertEqual(st_1h["long"], 1)
            self.assertIn("[1S v3.15 ERKEN KIPIRTI]", telegram_msgs[-1])
            self.assertIn("1S Backtest", telegram_msgs[-1])

    def test_1d_futures_v315_erken_kipirti_system(self) -> None:
        from crypto_4h_scanner.binance_scanner import Binance4hScanner, Coin4hResult
        from crypto_4h_scanner.bot import _process_silent_real_v3
        from crypto_4h_scanner.indicators import evaluate_futures_v315_system
        from crypto_4h_scanner.telegram_notifier import TelegramNotifier

        x = np.linspace(0, 8 * np.pi, 220)
        df_1d = _make_ohlcv(100.0 + 15.0 * np.sin(x))
        df_1d["volume"] = 1000.0
        # Force a clean breakout + volume spike on the last bar
        last_idx = df_1d.index[-1]
        prev_max_h = float(df_1d.loc[last_idx - 3 : last_idx - 1, "high"].max())
        df_1d.loc[last_idx, "open"] = prev_max_h * 0.99
        df_1d.loc[last_idx, "high"] = prev_max_h * 1.03
        df_1d.loc[last_idx, "low"] = prev_max_h * 0.985
        df_1d.loc[last_idx, "close"] = prev_max_h * 1.025
        df_1d.loc[last_idx, "volume"] = 2500.0

        ev_v315 = evaluate_futures_v315_system(df_1d)
        self.assertIsNotNone(ev_v315)
        assert ev_v315 is not None
        self.assertGreaterEqual(ev_v315.vol_ratio, 1.3)

        sc = Binance4hScanner(market="papi", max_workers=1)
        sc.fetch_klines_cached = lambda sym, interval="1d", **kw: df_1d  # type: ignore[method-assign]
        res_1d = sc._scan_one_4h_bist(
            {"symbol": "ETHUSDT", "change_24h": 4.2, "volume_24h_usdt": 80_000_000.0},
            interval="1d",
            allow_short_scan=False,
        )
        self.assertIsNotNone(res_1d)
        assert res_1d is not None
        self.assertEqual(res_1d.timeframe, "1d")

        with tempfile.TemporaryDirectory() as tmp:
            paper_trader = BinanceTrader(
                api_key="",
                api_secret="",
                market="papi",
                min_usd=100.0,
                max_usd=150.0,
                max_positions=3,
                paper_mode=True,
                paper_balance_usd=100.0,
                state_file=Path(tmp) / "paper_v315.json",
            )
            real_trader = BinanceTrader(
                api_key="r_k",
                api_secret="r_s",
                market="papi",
                min_usd=100.0,
                max_usd=150.0,
                max_positions=3,
                paper_mode=False,
                high_lev_fixed_usd=True,
                state_file=Path(tmp) / "real_v315.json",
            )
            real_trader._filters_cache = {
                "NEARUSDT": {"stepSize": 0.1, "minQty": 0.1, "minNotional": 5.0, "tickSize": 0.01}
            }
            real_trader.get_free_usdt = lambda: 100.0  # type: ignore[method-assign]
            real_trader.get_live_open_positions = lambda: {}  # type: ignore[method-assign]
            real_trader._signed_request = lambda method, path, params=None: (  # type: ignore[method-assign]
                {"symbol": "NEARUSDT", "leverage": 25}
                if path == "/papi/v1/um/leverage"
                else {"orderId": 777111, "avgPrice": "10.0", "executedQty": "15.0"}
            )

            sent_msgs: list[str] = []
            notifier = TelegramNotifier("tok", "chat", state_file=Path(tmp) / "alert_v315.json")
            notifier.send_text = lambda text: sent_msgs.append(text)  # type: ignore[method-assign]

            import time as _time
            bar_open_ms = int(_time.time() * 1000) - 30 * 60 * 1000
            bar_close_ms = bar_open_ms + 24 * 3600 * 1000 - 1
            from crypto_4h_scanner.indicators import SystemEvaluation

            ev_sig = SystemEvaluation(
                bar_open_time=bar_open_ms,
                bar_close_time=bar_close_ms,
                price=10.0,
                cond1_buy=True,
                cond2_buy=True,
                cond3_buy=False,
                cond4_buy=False,
                cond5_buy=False,
                trend_ok=True,
                first_three_buy=False,
                all_five_buy=False,
                green_trigger=True,
                orange_trigger=True,
                exit_trigger=False,
                exit_reason=None,
                exit_price=None,
                exit_trade_pct=None,
                in_green_pos=True,
                in_orange_pos=True,
                be_locked=False,
                entry_price=10.0,
                tp_level=10.24,
                sl_level=9.68,
                next_res=10.24,
                prev_sup=9.68,
                total_trades=20,
                win_trades=17,
                win_rate=85.0,
                total_profit_pct=460.0,
                buy_score=2,
                vol_ratio=1.8,
            )
            res_sig = Coin4hResult("NEARUSDT", "papi", 10.0, 4.0, 50_000_000.0, ev_sig, timeframe="1d")
            st = notifier.process_4h_alert_only([res_sig], trader=paper_trader, dual_mode=True)
            opened_r, _ = _process_silent_real_v3(real_trader, [res_sig], 80.0, 450.0, 0, False)

            self.assertEqual(st["long"], 1)
            self.assertEqual(st["orders_opened"], 1)
            self.assertEqual(opened_r, 1)
            self.assertIn("[1G v3.15 ERKEN KIPIRTI] (2/5 | 1.8x Hacim) — LONG", sent_msgs[-1])

            p_pos = paper_trader._state["open_positions"]["NEARUSDT"]
            r_pos = real_trader._state["open_positions"]["NEARUSDT"]
            for pos in (p_pos, r_pos):
                self.assertTrue(pos["v3_mode"])
                self.assertAlmostEqual(pos["tp1_pct"], 2.40)
                self.assertAlmostEqual(pos["fee_buffer_pct"], 0.25)
                self.assertAlmostEqual(pos["trail_dist_pct"], 2.00)
                self.assertAlmostEqual(pos["early_be_trig_pct"], 0.0)
                self.assertAlmostEqual(pos["close_sl_price"], 10.0 * (1.0 - 0.032), places=4)
                self.assertAlmostEqual(pos["sl_price"], 10.0 * (1.0 - 0.032), places=4)
                self.assertFalse(pos["tp1_partial_close"])


if __name__ == "__main__":
    unittest.main()
