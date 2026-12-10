"""Günlük Sistem (ATR + %2-%3 TP) v6 — çok-coin 4H backtest & whitelist üretici.

Her coin için evaluate_4h_atr_long_system (v6, gerçekçi simülasyon) çalıştırır,
win rate ve bileşik net getiriyi hesaplar ve 'iyi' coinlerden bir whitelist yazar.

Kullanım:
    python backtest_atr_system.py --top 60 --days 250
    python backtest_atr_system.py --symbols BTCUSDT,ETHUSDT,SOLUSDT --days 250
    python backtest_atr_system.py --top 100 --days 365 --min-wr 70 --output atr_whitelist.json
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone

from crypto_4h_scanner.binance_scanner import Binance4hScanner
from crypto_4h_scanner.indicators import evaluate_4h_atr_long_system

WARMUP_BARS = 260  # EMA200 + payı için ısınma


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="ATR Günlük Sistem v6 çok-coin 4H backtest")
    p.add_argument("--symbols", type=str, default="", help="Virgülle ayrılmış semboller (boşsa hacme göre top N)")
    p.add_argument("--top", type=int, default=60, help="Hacme göre taranacak coin sayısı")
    p.add_argument("--interval", type=str, default="4h", choices=["15m", "1h", "4h", "1d"], help="Test mum periyodu")
    p.add_argument("--days", type=int, default=250, help="Geriye dönük test günü")
    p.add_argument("--min-volume", type=float, default=5_000_000.0, help="Min 24s hacim (USDT)")
    p.add_argument("--min-trades", type=int, default=4, help="Whitelist için min işlem sayısı")
    p.add_argument("--min-wr", type=float, default=70.0, help="Whitelist için min win rate (%)")
    p.add_argument("--output", type=str, default="atr_whitelist.json", help="Whitelist JSON çıktı dosyası")
    p.add_argument("--csv", type=str, default="", help="Tüm sonuçları CSV'ye yaz (opsiyonel)")
    p.add_argument("--pine", action="store_true", help="Pine/TradingView birebir (optimistic) simülasyon: avg(open,high) giriş, stop=close, aynı barda TP kazanır, kayma/komisyon yok")
    p.add_argument("--entry-mode", type=str, default="momentum", choices=["momentum", "dip"], help="Giriş mantığı")
    p.add_argument("--only-all5", action="store_true", help="Yalnızca 5/5 (turuncu) sinyalde gir, ilk-3 (yeşil) atla")
    p.add_argument("--trend-filter", action="store_true", help="Yalnızca close > EMA200 iken long gir")
    p.add_argument("--sl-tighter", action="store_true", help="Hibrit stopta destek/ATR'den daha sıkı (yakın) olanı seç")
    p.add_argument("--tp-atr-mult", type=float, default=0.0, help="TP = entry + ATR*çarpan (0 = sabit %%2-%%3 bant)")
    p.add_argument("--sl-atr-mult", type=float, default=0.0, help="SL = entry - ATR*çarpan (0 = hibrit destek/ATR)")
    p.add_argument("--be-trigger", type=float, default=1.3, help="Başabaş kilit tetiği (%%)")
    return p.parse_args()


def main() -> None:
    args = parse_args()

    scanner = Binance4hScanner(market="futures", max_workers=4)
    bars_per_day = {"15m": 96, "1h": 24, "4h": 6, "1d": 1}.get(args.interval, 6)
    bars = args.days * bars_per_day + WARMUP_BARS
    pages = max(1, (bars + 1499) // 1500)
    max_rows = pages * 1500

    if args.symbols.strip():
        symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    else:
        coins = scanner.get_active_usdt_symbols(min_volume_usdt=args.min_volume, limit=args.top)
        symbols = [c["symbol"] for c in coins]

    print(
        f"📊 ATR Günlük Sistem v6 backtest | {len(symbols)} coin | {args.interval} | ~{args.days} gün | "
        f"min_trades={args.min_trades} min_wr={args.min_wr}%",
        flush=True,
    )

    rows: list[dict] = []
    for idx, sym in enumerate(symbols):
        try:
            df_4h = scanner.fetch_klines_cached(
                sym, interval=args.interval, initial_limit=1500, pages=pages, max_rows=max_rows
            )
            df_1m = scanner.fetch_klines_cached(
                sym, interval="1M", initial_limit=36, pages=1, max_rows=48
            )
        except Exception as exc:  # ağ hatası vs.
            print(f"[{idx+1}/{len(symbols)}] {sym} VERİ HATASI: {exc}", flush=True)
            continue

        if df_4h is None or len(df_4h) < 260:
            print(f"[{idx+1}/{len(symbols)}] {sym} yetersiz veri ({0 if df_4h is None else len(df_4h)})", flush=True)
            continue

        ev = evaluate_4h_atr_long_system(
            df_4h,
            df_1m=df_1m,
            pine_faithful=args.pine,
            entry_mode=args.entry_mode,
            only_all5=args.only_all5,
            trend_filter=args.trend_filter,
            sl_tighter=args.sl_tighter,
            tp_atr_mult=args.tp_atr_mult,
            sl_atr_mult=args.sl_atr_mult,
            be_trigger_pct=args.be_trigger,
        )
        if ev is None:
            print(f"[{idx+1}/{len(symbols)}] {sym} değerlendirme yok", flush=True)
            continue

        net = ev.total_profit_pct
        rows.append(
            {
                "symbol": sym,
                "trades": ev.total_trades,
                "wins": ev.win_trades,
                "win_rate": round(ev.win_rate, 1),
                "net_return_pct": round(net, 2),
                "avg_trade_pct": round(net / ev.total_trades, 3) if ev.total_trades else 0.0,
            }
        )
        print(
            f"[{idx+1}/{len(symbols)}] {sym:<12} WR={ev.win_rate:5.1f}% "
            f"({ev.win_trades}/{ev.total_trades})  Net={net:+7.2f}%",
            flush=True,
        )

    if not rows:
        print("\n❌ Hiç sonuç yok. Ağ erişimini kontrol et.", flush=True)
        return

    rows.sort(key=lambda r: r["net_return_pct"], reverse=True)

    # --- Özet ---
    total = len(rows)
    tradable = [r for r in rows if r["trades"] > 0]
    profitable = [r for r in rows if r["net_return_pct"] > 0]
    whitelist = [
        r["symbol"]
        for r in rows
        if r["trades"] >= args.min_trades and r["win_rate"] >= args.min_wr and r["net_return_pct"] > 0
    ]

    print("\n" + "=" * 78)
    print("🎯 ATR GÜNLÜK SİSTEM v6 — ÇOK-COİN BACKTEST RAPORU (4H)")
    print("=" * 78)
    print(f"Taranan coin            : {total}")
    print(f"İşlem üreten coin        : {len(tradable)}")
    print(f"Net getirisi > 0 coin    : {len(profitable)}")
    if tradable:
        avg_wr = sum(r["win_rate"] for r in tradable) / len(tradable)
        median_net = sorted(r["net_return_pct"] for r in tradable)[len(tradable) // 2]
        print(f"Ortalama WR (işlemli)    : %{avg_wr:.1f}")
        print(f"Medyan net getiri        : %{median_net:+.2f}")
    print(f"WHITELIST (WR≥{args.min_wr}% & net>0 & ≥{args.min_trades} işlem): {len(whitelist)} coin")
    print("=" * 78)

    print(f"\n{'Sembol':<14}{'İşlem':>6}{'Win':>5}{'WR%':>7}{'Net%':>9}{'Ort/işlem%':>12}")
    for r in rows[:30]:
        print(
            f"{r['symbol']:<14}{r['trades']:>6}{r['wins']:>5}{r['win_rate']:>7.1f}"
            f"{r['net_return_pct']:>9.2f}{r['avg_trade_pct']:>12.3f}"
        )

    print(f"\n✅ İyi coinler ({len(whitelist)}): {', '.join(whitelist) if whitelist else '(yok)'}")

    # --- Çıktılar ---
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "timeframe": "4h",
        "days": args.days,
        "criteria": {"min_trades": args.min_trades, "min_wr": args.min_wr, "min_net_return_pct": 0.0},
        "symbols": whitelist,
        "all_results": rows,
    }
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n💾 Whitelist -> {args.output}")

    if args.csv:
        import csv

        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["symbol", "trades", "wins", "win_rate", "net_return_pct", "avg_trade_pct"])
            w.writeheader()
            w.writerows(rows)
        print(f"💾 CSV -> {args.csv}")


if __name__ == "__main__":
    t0 = time.time()
    main()
    print(f"\n⏱️  Süre: {time.time() - t0:.1f}s")
