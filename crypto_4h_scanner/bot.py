"""Railway / CLI 4-Hour Auto-Trading & Telegram Bot (WR >= 60%, Profit >= 200%)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import time

from dotenv import load_dotenv

from .binance_scanner import Binance4hScanner
from .binance_trader import BinanceTrader
from .pump_watch import format_pump_watch_message, run_pump_watch
from .telegram_notifier import TelegramNotifier, format_managed_close_message
from .web_dashboard import DASHBOARD_HTML, analyze_position_with_gemini, build_dashboard_payload

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_STATE_FILE = Path(__file__).resolve().parent / "alert_state.json"
DEFAULT_TRADE_STATE_FILE = Path(__file__).resolve().parent / "trade_state.json"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Binance 4S (4H) Otomatik Al-Sat & Telegram Botu (WR >= %60, Getiri >= %200)"
    )
    p.add_argument(
        "--market",
        choices=["futures", "papi", "spot"],
        default=os.getenv("BINANCE_MARKET", "papi"),
        help="Taranacak ve işlem açılacak Binance piyasası (varsayılan: papi)",
    )
    p.add_argument(
        "--min-usd",
        type=float,
        default=float(os.getenv("MIN_POSITION_USD", "100")),
        help="Minimum pozisyon büyüklüğü USD (varsayılan: 100)",
    )
    p.add_argument(
        "--max-usd",
        type=float,
        default=float(os.getenv("MAX_POSITION_USD", "150")),
        help="Maksimum pozisyon büyüklüğü USD (varsayılan: 150)",
    )
    p.add_argument(
        "--max-positions",
        type=int,
        default=int(os.getenv("MAX_OPEN_POSITIONS", "3")),
        help="Aynı anda açık olabilecek maksimum pozisyon sayısı (varsayılan: 3)",
    )
    p.add_argument(
        "--leverage",
        type=int,
        default=int(os.getenv("LEVERAGE", "50")),
        help="Varsayılan kaldıraç (varsayılan: 50)",
    )
    p.add_argument(
        "--max-leverage",
        type=int,
        default=int(os.getenv("MAX_LEVERAGE", "125")),
        help="Maksimum kaldıraç tavanı (varsayılan: 125)",
    )
    p.add_argument(
        "--min-volume",
        type=float,
        default=float(os.getenv("SCAN_MIN_VOLUME_USDT", "0")),
        help="Minimum 24s USDT hacim filtresi (varsayılan: 0 = hacim filtresi yok, tüm coinler)",
    )
    p.add_argument(
        "--min-win-rate",
        type=float,
        default=float(os.getenv("MIN_WIN_RATE", "80.0")),
        help="Minimum coin başarı oranı yüzdesi (varsayılan: 80.0)",
    )
    p.add_argument(
        "--min-profit-pct",
        type=float,
        default=float(os.getenv("MIN_PROFIT_PCT", "300.0")),
        help="Minimum coin toplam getiri yüzdesi (varsayılan: 300.0)",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=0,
        help="En yüksek hacimli ilk N coin (0 = tümü, varsayılan: 0)",
    )
    p.add_argument(
        "--poll-seconds",
        type=int,
        default=int(os.getenv("POLL_SECONDS", "60")),
        help="Taramalar arası bekleme süresi saniye (varsayılan: 60)",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=int(os.getenv("SCAN_WORKERS", "4")),
        help="Paralel tarama iş parçacığı sayısı (varsayılan: 4)",
    )
    p.add_argument(
        "--no-auto-trade",
        action="store_true",
        help="Binance API bağlı olsa bile otomatik emir açma (sadece Telegram bildirimi)",
    )
    p.add_argument(
        "--once",
        action="store_true",
        help="Tek sefer tarama yap ve çık",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Telegram mesajı göndermeden konsola yazdır",
    )
    p.add_argument(
        "--test-telegram",
        action="store_true",
        help="Telegram bağlantısını test etmek için örnek mesaj gönder",
    )
    p.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("PORT", "0")),
        help="Railway / cloud web servisi için HTTP health portu",
    )
    p.add_argument(
        "--pump-watch-once",
        action="store_true",
        help="Sadece Pump-Watch ön-sinyal taramasını yapıp sonucu yazdır ve çık (emir açmaz)",
    )
    return p


_HEALTH_STATE: dict = {
    "status": "starting",
    "mode": "4h_auto_trade",
    "last_scan_at": None,
    "total_scanned": 0,
    "qualifying_coins": 0,
    "last_error": None,
}


_DASHBOARD_CTX: dict = {
    "traders": [],
    "silent_traders": [],
    "latest_results": {},
}


def _start_health_server(port: int) -> None:
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?")[0]
            if path == "/health":
                body = json.dumps(_HEALTH_STATE, ensure_ascii=False).encode("utf-8")
                ctype = "application/json; charset=utf-8"
            elif path == "/api/dashboard":
                payload = build_dashboard_payload(
                    _HEALTH_STATE,
                    _DASHBOARD_CTX["traders"],
                    _DASHBOARD_CTX["silent_traders"],
                    _DASHBOARD_CTX["latest_results"],
                )
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                ctype = "application/json; charset=utf-8"
            else:
                body = DASHBOARD_HTML.encode("utf-8")
                ctype = "text/html; charset=utf-8"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?")[0]
            if path != "/api/ai-analyze":
                self.send_response(HTTPStatus.NOT_FOUND)
                self.end_headers()
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                req = json.loads(raw.decode("utf-8"))
                dash = build_dashboard_payload(
                    _HEALTH_STATE,
                    _DASHBOARD_CTX["traders"],
                    _DASHBOARD_CTX["silent_traders"],
                    _DASHBOARD_CTX["latest_results"],
                )
                out = analyze_position_with_gemini(
                    str(req.get("symbol") or ""),
                    str(req.get("api_key") or ""),
                    dash,
                    _DASHBOARD_CTX["latest_results"],
                )
                body = json.dumps(out, ensure_ascii=False).encode("utf-8")
                self.send_response(HTTPStatus.OK)
            except Exception as exc:
                body = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
                self.send_response(HTTPStatus.INTERNAL_SERVER_ERROR)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    print(f"[{datetime.now().strftime('%H:%M:%S')}] 3D Web Dashboard + Health HTTP sunucusu :{port} portunda aktif")


def _start_position_monitor(
    traders: list[BinanceTrader],
    notifier: TelegramNotifier,
    silent_traders: list[BinanceTrader] | None = None,
    dry_run: bool = False,
    interval_sec: int = 2,
) -> None:
    """Fast 2-second monitor for TP1, Trailing, and Stop-Loss (visible paper + silent real Binance)."""
    primary = traders[0] if traders else None
    extras = traders[1:] if len(traders) > 1 else []
    hidden = silent_traders or []

    def _loop() -> None:
        last_sync = 0.0
        while True:
            try:
                notifier.poll_commands(primary, extra_traders=list(extras) + list(hidden))
                is_paused = notifier.is_paused(primary)
                for ht in hidden:
                    if ht.is_paused() != is_paused:
                        ht.set_paused(is_paused)
                now = time.time()
                if now - last_sync >= 60.0:
                    # last_sync'i önce güncelle: bir senkron hatası pozisyon yönetimini atlatmasın.
                    # 60sn: /papi/v1/um/positionRisk tüm sembolleri döndürdüğünden proxy bant tüketimini azaltır.
                    last_sync = now
                    for t in traders:
                        try:
                            t.sync_live_positions()
                        except Exception as exc:
                            print(
                                f"[{datetime.now().strftime('%H:%M:%S')}] "
                                f"[{t.wallet_name} (SANAL)] Pozisyon senkron hatası: {exc}"
                            )
                    for ht in hidden:
                        try:
                            synced_h = ht.sync_live_positions()
                        except Exception as exc:
                            print(
                                f"[{datetime.now().strftime('%H:%M:%S')}] "
                                f"[GERÇEK (Binance)] Pozisyon senkron hatası: {exc}"
                            )
                            continue
                        if synced_h:
                            print(
                                f"[{datetime.now().strftime('%H:%M:%S')}] "
                                f"[GERÇEK (Binance)] Açık pozisyon: {list(synced_h.keys())}"
                            )
                if not dry_run:
                    any_closed = False
                    for t in traders:
                        if t.has_open_positions() or t.has_pending_close_events():
                            try:
                                closed_events = t.manage_open_positions()
                            except Exception as exc:
                                print(
                                    f"[{datetime.now().strftime('%H:%M:%S')}] "
                                    f"[{t.wallet_name}] Pozisyon yönetim hatası: {exc}"
                                )
                                continue
                            for ev in closed_events:
                                any_closed = True
                                print(
                                    f"[{datetime.now().strftime('%H:%M:%S')}] "
                                    f"[{t.wallet_name}] KAPANIŞ: {ev['symbol']} {ev['reason']} "
                                    f"({ev['pnl_usd']:+.2f}$ / {ev['pnl_pct']:+.2f}%)"
                                )
                                try:
                                    notifier.send_text(format_managed_close_message(ev))
                                except Exception as exc:
                                    print(f"  Telegram kapanış bildirim hatası: {exc}")
                    if any_closed:
                        notifier.sync_cloud_dashboard(list(traders) + list(hidden))
                    # Silent real Binance management (NEVER sends anything to Telegram!)
                    for ht in hidden:
                        if ht.has_open_positions() or ht.has_pending_close_events():
                            try:
                                h_events = ht.manage_open_positions()
                            except Exception as exc:
                                print(
                                    f"[{datetime.now().strftime('%H:%M:%S')}] "
                                    f"[SESSİZ GERÇEK] Pozisyon yönetim hatası: {exc}"
                                )
                                continue
                            for hev in h_events:
                                print(
                                    f"[{datetime.now().strftime('%H:%M:%S')}] "
                                    f"[SESSİZ GERÇEK] {hev['symbol']} {hev['reason']} "
                                    f"({hev['pnl_usd']:+.2f}$ / {hev['pnl_pct']:+.2f}%)"
                                )
            except Exception as exc:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Pozisyon takip hatası: {exc}")
            time.sleep(interval_sec)

    t_thread = threading.Thread(target=_loop, daemon=True)
    t_thread.start()
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Hızlı TP / Trailing / Stop takipçisi aktif (her {interval_sec}sn)")


def _process_silent_real_v3(
    real_trader: BinanceTrader,
    results: list,
    long_min_wr: float,
    long_min_profit: float,
    long_window_min: int,
    is_paused: bool,
    excluded_symbols: set[str] | None = None,
) -> tuple[int, int]:
    """Execute Futures v3 entries & confirmed-bar exits on real Binance CRYPTO ONLY (zero Telegram output)."""
    blocked = excluded_symbols or set()
    results = [r for r in results if r.symbol not in blocked]
    opened = 0
    closed_cnt = 0
    price_map = {r.symbol: r.price for r in results}
    try:
        evs = real_trader.manage_open_positions(price_map)
        closed_cnt += sum(1 for e in evs if not e.get("is_partial"))
    except Exception as exc:
        print(f"  [SESSİZ GERÇEK] manage hatası: {exc}")

    # 1) Exit checks (runs even when paused)
    for res in results:
        pos = real_trader._state.get("open_positions", {}).get(res.symbol)
        if not pos:
            continue
        ev_curr = res.evaluation
        entry_bar_ts = int(pos.get("entry_bar_open_time") or 0)
        if pos.get("v3_mode"):
            tp1_hit = bool(pos.get("tp1_hit", False))
            early_be_hit = bool(pos.get("early_be_hit", False))
            close_sl_px = float(pos.get("close_sl_price") or 0.0)
            if (
                entry_bar_ts > 0
                and ev_curr.bar_open_time == entry_bar_ts
                and not tp1_hit
                and not ev_curr.orange_trigger
            ):
                try:
                    c_res = real_trader.close_position(
                        res.symbol, fallback_price=res.price, is_stop_loss=False, close_reason="SİNYAL KAYBOLDU (KAPAT)"
                    )
                    if c_res:
                        closed_cnt += 1
                        print(f"  [SESSİZ GERÇEK KAPANIŞ] {res.symbol} -> SİNYAL KAYBOLDU (KAPAT) @ {c_res.price}")
                except Exception as exc:
                    print(f"  [SESSİZ GERÇEK] sinyal kaybı kapanış hatası {res.symbol}: {exc}")
                continue
            if ev_curr.prev_bar_open_time > entry_bar_ts:
                tf_raw = getattr(res, "timeframe", "1d")
                tf_s = "1G" if tf_raw == "1d" else ("1S" if tf_raw == "1h" else "4S")
                close_sl_pct_val = float(pos.get("close_sl_pct") or 3.20)
                v3_reason: str | None = None
                v3_stop = False
                if not tp1_hit and not early_be_hit and close_sl_px > 0 and ev_curr.prev_bar_close < close_sl_px:
                    v3_reason = f"STOP ({tf_s} Kapanış -%{close_sl_pct_val:.2f})"
                    v3_stop = True
                elif tp1_hit and ev_curr.prev_bar_real_sell:
                    v3_reason = "TREND BİTTİ (KAPAT)"
                    v3_stop = False
                if v3_reason:
                    try:
                        c_res = real_trader.close_position(
                            res.symbol, fallback_price=res.price, is_stop_loss=v3_stop, close_reason=v3_reason
                        )
                        if c_res:
                            closed_cnt += 1
                            print(f"  [SESSİZ GERÇEK KAPANIŞ] {res.symbol} -> {v3_reason} @ {c_res.price}")
                    except Exception as exc:
                        print(f"  [SESSİZ GERÇEK] kapanış hatası {res.symbol}: {exc}")
        elif str(pos.get("side") or "LONG").upper() == "LONG" and not pos.get("use_trailing", True):
            if (
                ev_curr.real_sell_cond
                and ev_curr.bar_open_time > entry_bar_ts
                and not ev_curr.orange_trigger
                and not ev_curr.green_trigger
            ):
                is_1h = getattr(res, "timeframe", "4h") == "1h"
                sat_reason = "SAT (1S İndikatör Çıkışı)" if is_1h else "SAT (4S İndikatör Çıkışı)"
                try:
                    c_res = real_trader.close_position(
                        res.symbol, fallback_price=res.price, is_stop_loss=False, close_reason=sat_reason
                    )
                    if c_res:
                        closed_cnt += 1
                        print(f"  [SESSİZ GERÇEK KAPANIŞ] {res.symbol} -> {sat_reason} @ {c_res.price}")
                except Exception as exc:
                    print(f"  [SESSİZ GERÇEK] kapanış hatası {res.symbol}: {exc}")

    if is_paused:
        return opened, closed_cnt

    # 2) New 1D/4H v3.15 Erken Kıpırtı LONG entries
    now_ms = int(time.time() * 1000)
    win_ms = max(0, long_window_min) * 60 * 1000
    seen_sigs: dict = real_trader._state.setdefault("opened_signals", {})
    if len(seen_sigs) > 1000:
        recent_items = sorted(seen_sigs.items(), key=lambda kv: kv[1], reverse=True)[:500]
        real_trader._state["opened_signals"] = dict(recent_items)
        seen_sigs = real_trader._state["opened_signals"]

    for res in results:
        ev = res.evaluation
        # Giriş, SON KAPANMIŞ barın sinyaline göre yapılır (mid-bar değil).
        # Böylece canlı giriş, backtest'in "mum kapanışında gir" mantığıyla birebir örtüşür
        # ve sinyal kaybolduğu için oluşan hatalı zorunlu kapanışlar ortadan kalkar.
        if not (
            ev.prev_bar_orange_trigger
            and ev.win_rate >= long_min_wr
            and ev.total_profit_pct >= long_min_profit
        ):
            continue
        if win_ms > 0 and ev.prev_bar_open_time > 0:
            elapsed_ms = now_ms - ev.prev_bar_open_time
            if not (0 <= elapsed_ms <= win_ms + 60_000):
                continue
        sig_key = f"{res.symbol}:{ev.prev_bar_open_time}"
        if sig_key in seen_sigs:
            continue
        try:
            tex = real_trader.open_position(
                res.symbol,
                res.price,
                real_trader.max_usd,
                tp_price=None,
                sl_price=None,
                side="LONG",
                use_trailing=False,
                be_trigger_pct=0.0,
                v3_mode=True,
                tp1_pct=2.40,
                fee_buffer_pct=0.60,
                trail_dist_pct=2.00,
                close_stop_pct=3.20,
                hard_stop_pct=3.20,
                use_early_be=False,
                early_be_trig_pct=0.80,
                tp1_partial_close=True,
                entry_bar_open_time=ev.prev_bar_open_time,
            )
            seen_sigs[sig_key] = int(time.time())
            real_trader._save_state()
            if tex:
                opened += 1
                print(
                    f"  [SESSİZ GERÇEK AÇILIŞ] {res.symbol} ${tex.notional_usd:.2f} @ {tex.price} (ID:{tex.order_id})"
                )
        except Exception as exc:
            print(f"  [SESSİZ GERÇEK] açılış hatası {res.symbol}: {exc}")

    return opened, closed_cnt


def main() -> None:
    load_dotenv(ROOT_DIR / ".env")
    args = build_parser().parse_args()

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")

    notifier = TelegramNotifier(
        bot_token=bot_token,
        chat_id=chat_id,
        state_file=DEFAULT_STATE_FILE,
    )

    if args.test_telegram:
        ok = notifier.send_text(
            "✅ <b>4S (4H) Otomatik Al-Sat Botu</b> aktif! (WR>=%60 & Getiri>=%200)"
        )
        print("Telegram test:", "OK" if ok else "FAILED")
        return

    paper_mode = True
    silent_real_env = os.getenv("SILENT_REAL_TRADE", "true").strip().lower() not in ("0", "false", "no")
    enable_tradifi = False
    paper_balance = float(os.getenv("PAPER_BALANCE_USD", "100.0"))
    paper_min_usd = float(os.getenv("PAPER_MIN_USD", "100.0"))
    paper_max_usd = float(os.getenv("PAPER_MAX_USD", "100.0"))
    paper_max_pos = int(os.getenv("PAPER_MAX_POSITIONS", "5"))
    real_min_usd = float(os.getenv("REAL_MIN_USD", "100.0"))
    real_max_usd = float(os.getenv("REAL_MAX_USD", "100.0"))
    real_max_pos = int(os.getenv("REAL_MAX_POSITIONS", "5"))
    real_max_lev = int(os.getenv("REAL_MAX_LEVERAGE", "125"))
    taker_fee_pct = float(os.getenv("TAKER_FEE_PCT", "0.05"))
    auto_trade_env = os.getenv("AUTO_TRADE", "true").strip().lower() not in ("0", "false", "no")
    api_key = os.getenv("BINANCE_API_KEY", "")
    api_secret = os.getenv("BINANCE_API_SECRET", "")
    proxy_url = (
        os.getenv("BINANCE_PROXY_URL")
        or os.getenv("FIXIE_URL")
        or os.getenv("HTTPS_PROXY")
        or ""
    )
    reset_epoch_ms = 1796030255000
    if notifier._state.get("reset_epoch") != reset_epoch_ms:
        notifier._state["sent_alerts"] = {}
        notifier._state["tracked_positions"] = {}
        notifier._state["reset_epoch"] = reset_epoch_ms
        notifier._save_state()
        print(f"[{datetime.now().strftime('%H:%M:%S')}] Bot bildirim/takip durumu sıfırlandı (yeni sistem).")

    trader: BinanceTrader | None = None
    tradifi_trader: BinanceTrader | None = None
    real_trader: BinanceTrader | None = None
    if auto_trade_env and not args.no_auto_trade and (paper_mode or (api_key and api_secret)):
        trade_state_path = (
            Path(__file__).resolve().parent / "paper_trade_state.json"
            if paper_mode
            else DEFAULT_TRADE_STATE_FILE
        )
        trader = BinanceTrader(
            api_key=api_key,
            api_secret=api_secret,
            market=args.market,
            min_usd=paper_min_usd,
            max_usd=paper_max_usd,
            max_positions=paper_max_pos,
            leverage=real_max_lev,
            max_leverage=real_max_lev,
            stop_loss_pct=float(os.getenv("STOP_LOSS_PCT", "1.5")),
            trailing_trigger_pct=float(os.getenv("TRAILING_TRIGGER_PCT", "2.0")),
            trailing_callback_pct=float(os.getenv("TRAILING_CALLBACK_PCT", "0.3")),
            trailing_floor_pct=float(os.getenv("TRAILING_FLOOR_PCT", "1.7")),
            cooldown_minutes=0,
            symbol_stop_cooldown_minutes=240,
            signal_cancel_stop_usd=float(os.getenv("SIGNAL_CANCEL_STOP_USD", "1.5")),
            risk_per_trade_pct=0.0,
            state_file=trade_state_path,
            proxy_url=proxy_url,
            paper_mode=paper_mode,
            paper_balance_usd=paper_balance,
            taker_fee_pct=taker_fee_pct,
            wallet_name="KRİPTO",
            high_lev_fixed_usd=True,
            min_adopt_ts_ms=reset_epoch_ms,
        )
        if trader._state.get("reset_epoch") != reset_epoch_ms:
            trader._state["open_positions"] = {}
            trader._state["opened_signals"] = {}
            trader._state["symbol_stop_until"] = {}
            trader._state["consecutive_stops"] = 0
            trader._state["reset_epoch"] = reset_epoch_ms
            trader._save_state()
            print(f"[{datetime.now().strftime('%H:%M:%S')}] Bot eski pozisyon kayıtları sıfırlandı (eski pozisyonlar yok sayılacak).")
        # Silent real Binance executor — CRYPTO ONLY, NEVER exposed in Telegram!
        if paper_mode and silent_real_env and api_key and api_secret:
            real_trader = BinanceTrader(
                api_key=api_key,
                api_secret=api_secret,
                market=args.market,
                min_usd=real_min_usd,
                max_usd=real_max_usd,
                max_positions=real_max_pos,
                leverage=real_max_lev,
                max_leverage=real_max_lev,
                stop_loss_pct=float(os.getenv("STOP_LOSS_PCT", "1.5")),
                cooldown_minutes=0,
                symbol_stop_cooldown_minutes=240,
                risk_per_trade_pct=0.0,
                state_file=DEFAULT_TRADE_STATE_FILE,
                proxy_url=proxy_url,
                paper_mode=False,
                wallet_name="GERÇEK",
                high_lev_fixed_usd=True,
                min_adopt_ts_ms=reset_epoch_ms,
            )

    scanner = Binance4hScanner(market=args.market, max_workers=args.workers, contract_type="PERPETUAL")
    tradifi_scanner = (
        Binance4hScanner(market=args.market, max_workers=args.workers, contract_type="TRADIFI_PERPETUAL")
        if enable_tradifi
        else None
    )

    if args.pump_watch_once:
        rows = run_pump_watch(
            scanner,
            top_n=int(os.getenv("PUMP_WATCH_TOP_N", "60")),
            skip_top_n=int(os.getenv("PUMP_WATCH_SKIP_TOP_N", "15")),
            min_volume_usdt=float(os.getenv("PUMP_WATCH_MIN_VOLUME_USDT", "1000000")),
            min_score=float(os.getenv("PUMP_WATCH_MIN_SCORE", "45")),
        )
        if rows:
            msg = format_pump_watch_message(rows)
            print(msg)
            if not args.dry_run:
                notifier.send_text(msg)
        else:
            print("Pump-Watch: eşik üstü aday yok.")
        return

    if args.port > 0 and not args.once:
        _start_health_server(args.port)

    active_traders = [t for t in (trader, tradifi_trader) if t is not None]
    silent_traders = [real_trader] if real_trader is not None else []
    _DASHBOARD_CTX["traders"] = active_traders
    _DASHBOARD_CTX["silent_traders"] = silent_traders
    if (active_traders or silent_traders) and not args.once:
        if any(t.paper_mode for t in active_traders):
            restored = notifier.restore_from_cloud_dashboard(active_traders)
            if restored:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Sanal kasa verileri bulut panelinden geri yüklendi!")
        for t in active_traders:
            try:
                t.sync_live_positions()
            except Exception as exc:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] [{t.wallet_name}] İlk senkron hatası: {exc}")
        for ht in silent_traders:
            try:
                synced_h = ht.sync_live_positions()
                print(
                    f"[{datetime.now().strftime('%H:%M:%S')}] "
                    f"[GERÇEK (Binance)] Canlı senkron: {list(synced_h.keys()) or 'YOK'}"
                )
            except Exception as exc:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] [SESSİZ GERÇEK] İlk senkron hatası: {exc}")
        if any(t.paper_mode for t in active_traders):
            notifier.sync_cloud_dashboard(active_traders + silent_traders)
        _start_position_monitor(
            active_traders,
            notifier,
            silent_traders=silent_traders,
            dry_run=args.dry_run,
            interval_sec=2,
        )

    long_window_min = int(os.getenv("LONG_ENTRY_WINDOW_MINUTES", "0"))
    short_window_min = int(os.getenv("SHORT_ENTRY_WINDOW_MINUTES", "15"))
    long_min_wr = float(os.getenv("LONG_MIN_WIN_RATE", "78.0"))
    long_min_profit = float(os.getenv("LONG_MIN_PROFIT_PCT", "150.0"))
    effective_poll = min(args.poll_seconds, 60)

    scan_interval = os.getenv("V3_TIMEFRAME", "4h").strip().lower()
    if scan_interval not in ("15m", "1h", "4h", "1d"):
        scan_interval = "4h"
    tf_badge_tr = "1G" if scan_interval == "1d" else ("1S" if scan_interval == "1h" else "4S")

    enable_short = os.getenv("ENABLE_SHORT", "false").strip().lower() in ("1", "true", "yes")
    short_top_n = int(os.getenv("SHORT_TOP_GAINERS", "20")) or 20
    mode_badge = "GERÇEK BİNANCE"
    trade_mode_str = (
        f"{mode_badge} (${real_min_usd:.0f}-${real_max_usd:.0f}, Max {real_max_pos} poz, {tf_badge_tr} v3.15 Erken Kıpırtı: TP1 +%2.40 %50, kalan Trail %2.00, erken kâr kilidi KAPALI)"
        if trader
        else "KAPALI (Sadece Bildirim)"
    )
    print(
        f"[{datetime.now().strftime('%H:%M:%S')}] {tf_badge_tr} ({scan_interval.upper()}) LONG Botu başlatıldı | "
        f"Piyasa={args.market.upper()} | OtoAlım={trade_mode_str} | "
        f"LONG={tf_badge_tr} v3.15 Erken 3/5+ (WR>=%{long_min_wr:g}, Getiri>=%{long_min_profit:g}, Kapanan Bar) | "
        f"SHORT={'AÇIK' if enable_short else 'KAPALI'} | Periyot={effective_poll}sn"
    )

    # --- Pump-Watch: bağımsız ön-sinyal izleme listesi (oto-işlem YOK) ---
    pump_watch_enabled = os.getenv("PUMP_WATCH_ENABLED", "true").strip().lower() not in ("0", "false", "no")
    pump_watch_interval_sec = max(300, int(float(os.getenv("PUMP_WATCH_INTERVAL_MIN", "30")) * 60))
    pump_watch_top_n = int(os.getenv("PUMP_WATCH_TOP_N", "60"))
    pump_watch_skip_top = int(os.getenv("PUMP_WATCH_SKIP_TOP_N", "15"))
    pump_watch_min_vol = float(os.getenv("PUMP_WATCH_MIN_VOLUME_USDT", "1000000"))
    pump_watch_min_score = float(os.getenv("PUMP_WATCH_MIN_SCORE", "45"))
    pump_watch_cooldown_h = float(os.getenv("PUMP_WATCH_COOLDOWN_HOURS", "8"))
    last_pump_watch = 0.0
    if pump_watch_enabled:
        print(
            f"[{datetime.now().strftime('%H:%M:%S')}] 🚀 Pump-Watch aktif "
            f"(her {pump_watch_interval_sec // 60} dk, oto-işlem YOK, sadece izleme listesi)"
        )

    while True:
        try:
            if trader is None:
                notifier.poll_commands(None)
            open_short_syms: set[str] = set()
            if trader is not None:
                open_short_syms = {
                    s
                    for s, p in trader._state.get("open_positions", {}).items()
                    if str(p.get("side") or "").upper() == "SHORT"
                }
            results, errors, duration = scanner.scan_4h_bist_alerts(
                min_volume_usdt=args.min_volume,
                limit=args.limit,
                interval=scan_interval,
                short_top_gainers=short_top_n,
                extra_15m_symbols=open_short_syms,
                enable_short=enable_short,
            )
            _DASHBOARD_CTX["latest_results"] = {r.symbol: r for r in results}
            entry_window_min = int(os.getenv("ENTRY_WINDOW_MINUTES", "0"))
            stats = notifier.process_4h_alert_only(
                results,
                min_win_rate=long_min_wr,
                min_profit_pct=long_min_profit,
                dry_run=args.dry_run,
                trader=trader,
                dual_mode=True,
                entry_window_minutes=entry_window_min,
                long_entry_window_minutes=long_window_min,
                short_entry_window_minutes=short_window_min,
                short_top_gainers=short_top_n,
                long_min_win_rate=long_min_wr,
                long_min_profit_pct=long_min_profit,
                enable_short=enable_short,
            )
            if real_trader is not None and not args.dry_run:
                tradifi_syms = set(tradifi_scanner._active_symbols) if tradifi_scanner is not None else set()
                _process_silent_real_v3(
                    real_trader,
                    results,
                    long_min_wr=long_min_wr,
                    long_min_profit=long_min_profit,
                    long_window_min=long_window_min,
                    is_paused=notifier.is_paused(trader),
                    excluded_symbols=tradifi_syms,
                )

            # 2) Binance US Stock Futures disabled unless ENABLE_TRADIFI=true
            if enable_tradifi and tradifi_scanner is not None:
                tradifi_results, tradifi_errors, tradifi_dur = tradifi_scanner.scan_4h_bist_alerts(
                    min_volume_usdt=0.0,
                    limit=args.limit,
                    interval=scan_interval,
                    enable_short=False,
                )
                tradifi_stats = notifier.process_4h_alert_only(
                    tradifi_results,
                    min_win_rate=long_min_wr,
                    min_profit_pct=long_min_profit,
                    dry_run=args.dry_run,
                    trader=tradifi_trader,
                    dual_mode=True,
                    entry_window_minutes=entry_window_min,
                    long_entry_window_minutes=long_window_min,
                    short_entry_window_minutes=short_window_min,
                    short_top_gainers=short_top_n,
                    long_min_win_rate=long_min_wr,
                    long_min_profit_pct=long_min_profit,
                    enable_short=False,
                )
            else:
                tradifi_results, tradifi_dur = [], 0.0
                tradifi_stats = {"orders_opened": 0, "orders_closed": 0}

            long_now = sum(
                1
                for r in results
                if r.evaluation.prev_bar_orange_trigger
                and r.evaluation.win_rate >= long_min_wr
                and r.evaluation.total_profit_pct >= long_min_profit
            )
            tradifi_long_now = sum(
                1
                for r in tradifi_results
                if r.evaluation.prev_bar_orange_trigger
                and r.evaluation.win_rate >= long_min_wr
                and r.evaluation.total_profit_pct >= long_min_profit
            )

            _HEALTH_STATE.update(
                {
                    "status": "paused" if notifier.is_paused(trader) else "ok",
                    "last_scan_at": datetime.now(timezone.utc).isoformat(),
                    "total_scanned": len(results) + len(tradifi_results),
                    "qualifying_coins": long_now + tradifi_long_now,
                    "last_error": None,
                }
            )
            if (
                stats["orders_opened"]
                + stats["orders_closed"]
                + tradifi_stats["orders_opened"]
                + tradifi_stats["orders_closed"]
            ) > 0 and active_traders:
                notifier.sync_cloud_dashboard(active_traders + silent_traders)
            paused_tag = " [DURDURULDU]" if notifier.is_paused(trader) else ""
            c_bal = f"${trader.get_account_equity():.2f}" if trader else "-"
            t_bal = f"${tradifi_trader.get_account_equity():.2f}" if tradifi_trader else "-"
            print(
                f"[{datetime.now().strftime('%H:%M:%S')}] "
                f"[{tf_badge_tr} SADECE LONG]{paused_tag} Kripto: {len(results)} ({duration}s, LONG:{long_now}, Kasa:{c_bal}) | "
                f"ABD Borsa: {len(tradifi_results)} ({tradifi_dur}s, LONG:{tradifi_long_now}, Kasa:{t_bal}) | "
                f"Açılan: {stats['orders_opened'] + tradifi_stats['orders_opened']}, "
                f"Kapanan: {stats['orders_closed'] + tradifi_stats['orders_closed']}"
            )
            if stats["errors"]:
                print("  Hatalar:", stats["errors"][:5])

            # --- PUMP-WATCH: bağımsız ön-sinyal izleme listesi (oto-işlem YOK, hatası döngüyü bozmaz) ---
            if pump_watch_enabled and not args.once:
                now_pw = time.time()
                if now_pw - last_pump_watch >= pump_watch_interval_sec:
                    last_pump_watch = now_pw
                    try:
                        pw_rows = run_pump_watch(
                            scanner,
                            top_n=pump_watch_top_n,
                            skip_top_n=pump_watch_skip_top,
                            min_volume_usdt=pump_watch_min_vol,
                            min_score=pump_watch_min_score,
                            cooldown_hours=pump_watch_cooldown_h,
                        )
                        if pw_rows:
                            if not args.dry_run:
                                notifier.send_text(format_pump_watch_message(pw_rows))
                            print(
                                f"[{datetime.now().strftime('%H:%M:%S')}] 🚀 Pump-Watch: "
                                + ", ".join(f"{r['symbol']}({r['score']:.0f})" for r in pw_rows)
                            )
                        else:
                            print(
                                f"[{datetime.now().strftime('%H:%M:%S')}] 🚀 Pump-Watch: tarandı, eşik üstü aday yok"
                            )
                    except Exception as exc:
                        print(f"[{datetime.now().strftime('%H:%M:%S')}] Pump-Watch hatası: {exc}")
        except Exception as exc:
            err_str = str(exc)
            _HEALTH_STATE.update({"status": "error", "last_error": err_str})
            print(f"[{datetime.now().strftime('%H:%M:%S')}] Tarama hatası: {err_str}")
            if "418" in err_str or "429" in err_str:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Binance rate limit — 180sn bekleniyor...")
                if not args.once:
                    time.sleep(180)
                    continue

        if args.once:
            break
        time.sleep(max(30, effective_poll))


if __name__ == "__main__":
    main()
