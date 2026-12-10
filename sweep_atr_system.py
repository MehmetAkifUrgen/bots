"""ATR Günlük Sistem v7 — parametre taraması (grid sweep) & en iyi konfigürasyon arayıcı.

Veriyi her coin için BİR kez indirir, ardından tüm konfigürasyonları bellekte çalıştırır.
Amaç: gerçekçi simülasyonda (kayma+komisyon, bar-içi stop) POZİTİF beklenti üreten
bir ayar bulmak.

Kullanım:
    python sweep_atr_system.py --top 50 --interval 4h --days 250
    python sweep_atr_system.py --symbols BTCUSDT,ETHUSDT,SOLUSDT --interval 4h --days 250
"""

from __future__ import annotations

import argparse
import itertools
import json
import time
from statistics import median

from crypto_4h_scanner.binance_scanner import Binance4hScanner
from crypto_4h_scanner.indicators import evaluate_4h_atr_long_system

WARMUP_BARS = 260

# Giriş/çıkış risk konfigürasyonları (tp_atr_mult, sl_atr_mult, sl_tighter)
RISK_CONFIGS: dict[str, dict] = {
    "band_hybrid(v6)": {},
    "band_tight": dict(sl_tighter=True),
    "tp2.0_sl1.0": dict(tp_atr_mult=2.0, sl_atr_mult=1.0),
    "tp3.0_sl1.5": dict(tp_atr_mult=3.0, sl_atr_mult=1.5),
}


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="ATR sistem v7 parametre taraması")
    p.add_argument("--symbols", type=str, default="")
    p.add_argument("--top", type=int, default=50)
    p.add_argument("--interval", type=str, default="4h", choices=["15m", "1h", "4h", "1d"])
    p.add_argument("--days", type=int, default=250)
    p.add_argument("--mode", type=str, default="momentum", choices=["momentum", "dip"],
                   help="momentum=takip, dip=trend içinde düşüşten alım (mean-reversion)")
    p.add_argument("--min-volume", type=float, default=5_000_000.0)
    p.add_argument("--output", type=str, default="sweep_results.json")
    return p.parse_args()


def build_grid(mode: str = "momentum") -> list[tuple[str, dict]]:
    grid: list[tuple[str, dict]] = []
    if mode == "dip":
        for trend, nrs in itertools.product([True, False], [True, False]):
            for risk_name, risk_kw in RISK_CONFIGS.items():
                kw = dict(risk_kw)
                kw.update(trend_filter=trend, only_all5=False, use_real_sell=nrs, entry_mode="dip")
                label = f"dip trend={int(trend)} nrs={int(nrs)} {risk_name}"
                grid.append((label, kw))
        return grid
    for trend, all5, nrs in itertools.product([False, True], [False, True], [True, False]):
        for risk_name, risk_kw in RISK_CONFIGS.items():
            kw = dict(risk_kw)
            kw.update(trend_filter=trend, only_all5=all5, use_real_sell=nrs)
            label = f"trend={int(trend)} all5={int(all5)} nrs={int(nrs)} {risk_name}"
            grid.append((label, kw))
    return grid


def main() -> None:
    args = parse_args()
    scanner = Binance4hScanner(market="futures", max_workers=4)
    bpd = {"15m": 96, "1h": 24, "4h": 6, "1d": 1}.get(args.interval, 6)
    bars = args.days * bpd + WARMUP_BARS
    pages = max(1, (bars + 1499) // 1500)
    max_rows = pages * 1500

    if args.symbols.strip():
        symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    else:
        coins = scanner.get_active_usdt_symbols(min_volume_usdt=args.min_volume, limit=args.top)
        symbols = [c["symbol"] for c in coins]

    print(f"📥 Veri indiriliyor: {len(symbols)} coin | {args.interval} | ~{args.days} gün", flush=True)
    datasets: dict[str, tuple] = {}
    for idx, sym in enumerate(symbols):
        try:
            df = scanner.fetch_klines_cached(sym, interval=args.interval, initial_limit=1500, pages=pages, max_rows=max_rows)
            dfm = scanner.fetch_klines_cached(sym, interval="1M", initial_limit=36, pages=1, max_rows=48)
        except Exception as exc:
            print(f"  [{idx+1}/{len(symbols)}] {sym} VERİ HATASI: {exc}", flush=True)
            continue
        if df is None or len(df) < 260:
            continue
        datasets[sym] = (df, dfm)
    print(f"✅ {len(datasets)} coin verisi hazır. Grid taranıyor...\n", flush=True)

    grid = build_grid(args.mode)
    results: list[dict] = []
    t0 = time.time()
    for gi, (label, kw) in enumerate(grid):
        nets: list[float] = []
        wrs: list[float] = []
        trades_all: list[int] = []
        win_coins: list[str] = []
        strong: list[str] = []  # WR>=70 & net>0 & >=4 işlem
        for sym, (df, dfm) in datasets.items():
            ev = evaluate_4h_atr_long_system(df, df_1m=dfm, **kw)
            if ev is None:
                continue
            nets.append(ev.total_profit_pct)
            wrs.append(ev.win_rate)
            trades_all.append(ev.total_trades)
            if ev.total_profit_pct > 0:
                win_coins.append(sym)
            if ev.total_trades >= 4 and ev.win_rate >= 70 and ev.total_profit_pct > 0:
                strong.append(sym)
        if not nets:
            continue
        results.append(
            {
                "config": label,
                "capital_kw": kw,
                "coins": len(nets),
                "profitable": len(win_coins),
                "strong": len(strong),
                "median_net": round(median(nets), 2),
                "mean_net": round(sum(nets) / len(nets), 2),
                "mean_wr": round(sum(wrs) / len(wrs), 1),
                "mean_trades": round(sum(trades_all) / len(trades_all), 0),
                "profitable_symbols": win_coins,
                "strong_symbols": strong,
            }
        )
        print(
            f"  [{gi+1:>2}/{len(grid)}] {label:<38} kârlı={len(win_coins):>2}/{len(nets)} "
            f"iyi={len(strong)} medNet={median(nets):+7.2f}% ortWR={sum(wrs)/len(wrs):5.1f}% ({time.time()-t0:.0f}s)",
            flush=True,
        )

    results.sort(key=lambda r: (r["strong"], r["profitable"], r["median_net"]), reverse=True)

    print("\n" + "=" * 104)
    print("🏆 ATR SİSTEM v7 — PARAMETRE TARAMASI (sıralama: iyi coin > kârlı coin > medyan getiri)")
    print("=" * 104)
    print(f"{'#':>2} {'Konfigürasyon':<40}{'Coin':>5}{'Kârlı':>6}{'İyi':>5}{'MedNet%':>9}{'OrtNet%':>9}{'OrtWR%':>8}{'Ortİşl':>7}")
    for i, r in enumerate(results[:25], 1):
        print(
            f"{i:>2} {r['config']:<40}{r['coins']:>5}{r['profitable']:>6}{r['strong']:>5}"
            f"{r['median_net']:>9.2f}{r['mean_net']:>9.2f}{r['mean_wr']:>8.1f}{r['mean_trades']:>7.0f}"
        )

    best = results[0] if results else None
    if best:
        print("\n" + "=" * 104)
        print(f"✅ EN İYİ: {best['config']}")
        print(f"   Kârlı coin: {best['profitable']}/{best['coins']}  |  İyi coin (WR≥70 & net>0 & ≥4): {best['strong']}")
        print(f"   İyi coinler: {', '.join(best['strong_symbols']) if best['strong_symbols'] else '(yok)'}")
        print(f"   Kârlı coinler: {', '.join(best['profitable_symbols']) if best['profitable_symbols'] else '(yok)'}")
        print("=" * 104)

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump({"interval": args.interval, "days": args.days, "results": results}, f, ensure_ascii=False, indent=2)
    print(f"\n💾 Sweep sonuçları -> {args.output}")


if __name__ == "__main__":
    t0 = time.time()
    main()
    print(f"\n⏱️  Süre: {time.time() - t0:.1f}s")
