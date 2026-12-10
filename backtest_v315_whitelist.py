"""Kripto Futures v3.15 'Erken Kıpırtı' — çok-coin backtest & coin whitelist üretici.

Canlı bottaki (binance_scanner._scan_one_4h_bist) v3.15 execution parametreleriyle
BİREBİR aynı ayarlarla her coin için gerçekçi backtest çalıştırır; win rate (WR),
profit factor (PF) ve bileşik net getiriyi ölçer; WR & getirisi iyi olan coinlerden
bota entegre edilecek bir whitelist yazar.

İki ölçüm modu vardır:
  - optimistic : canlı filtrenin kullandığı varsayılanlar (aynı mumda tetik+çıkış
                 mümkün; kayma/komisyon yok). Canlının gördüğü WR budur.
  - realistic  : realistic_fills=True + enter_next_bar=True (sinyal kapanan mumda
                 oluşur, giriş sonraki mum açılışında; bar-içi sıralama bilinmez).
                 Kayma/komisyon da düşülür -> gerçeğe en yakın WR/getiri.

Kullanım:
    python backtest_v315_whitelist.py --top 60 --days 500
    python backtest_v315_whitelist.py --symbols BTCUSDT,ETHUSDT,SOLUSDT --days 500
    python backtest_v315_whitelist.py --top 100 --days 700 --min-wr 70 --basis realistic
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import time
from datetime import datetime, timezone

from crypto_4h_scanner.binance_scanner import Binance4hScanner
from crypto_4h_scanner.indicators import evaluate_futures_v315_system

WARMUP_BARS = 260  # EMA200 + payı için ısınma

# Canlı bottaki v3.15 execution parametreleri (binance_scanner.py ile birebir).
LIVE_V315_KW = dict(
    use_early_be=True,
    early_be_trig_pct=0.50,
    tp1_pct=2.40,
    fee_buffer_pct=0.60,
    trail_dist_pct=2.00,
    max_stop_pct=2.00,
    hard_stop_pct=2.00,
    tp1_partial_close=False,
    runner_frac=1.0,
)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="v3.15 çok-coin backtest & whitelist üretici")
    p.add_argument("--symbols", type=str, default="", help="Virgülle ayrılmış semboller (boşsa hacme göre top N)")
    p.add_argument("--top", type=int, default=60, help="Hacme göre taranacak coin sayısı")
    p.add_argument("--interval", type=str, default="4h", choices=["15m", "1h", "4h", "1d"], help="Test mum periyodu")
    p.add_argument("--days", type=int, default=500, help="Geriye dönük test günü")
    p.add_argument("--min-volume", type=float, default=5_000_000.0, help="Min 24s hacim (USDT)")
    p.add_argument("--max-bars", type=int, default=5000, help="Coin başına maksimum mum (canlı: 5000)")
    p.add_argument("--min-trades", type=int, default=10, help="Whitelist için min işlem sayısı")
    p.add_argument("--min-wr", type=float, default=80.0, help="Whitelist için min win rate (%%)")
    p.add_argument("--min-net", type=float, default=100.0, help="Whitelist için min bileşik net getiri (%%)")
    p.add_argument("--min-pf", type=float, default=0.0, help="Whitelist için min profit factor")
    p.add_argument(
        "--basis",
        type=str,
        default="realistic",
        choices=["realistic", "optimistic"],
        help="Whitelist kriterinin hangi ölçüme göre uygulanacağı",
    )
    p.add_argument("--cost-pct", type=float, default=0.20, help="İşlem başı gidiş/dönüş maliyet (komisyon+kayma %%)")
    p.add_argument("--output", type=str, default="v315_whitelist.json", help="Whitelist JSON çıktı dosyası")
    p.add_argument("--csv", type=str, default="v315_results.csv", help="Tüm sonuçları CSV'ye yaz")
    return p.parse_args()


def _compound_net(pnls: list[float], cost_pct: float) -> float:
    """Bileşik net getiri (%) — her işlemden maliyet düşülerek."""
    eq = 1.0
    for p in pnls:
        eq *= 1.0 + (p - cost_pct) / 100.0
    return (eq - 1.0) * 100.0


def _profit_factor(pnls: list[float]) -> float:
    gp = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p < 0)
    if gl <= 0:
        return float("inf") if gp > 0 else 0.0
    return gp / gl


def _run_mode(df, realistic: bool, cost_pct: float) -> dict:
    pnls: list[float] = []
    ev = evaluate_futures_v315_system(
        df,
        trade_pnls=pnls,
        realistic_fills=realistic,
        enter_next_bar=realistic,
        **LIVE_V315_KW,
    )
    if ev is None:
        return {"trades": 0, "wins": 0, "wr": 0.0, "pf": 0.0, "net": 0.0, "avg": 0.0}
    if not pnls:
        return {"trades": 0, "wins": 0, "wr": 0.0, "pf": 0.0, "net": 0.0, "avg": 0.0}
    wins = sum(1 for p in pnls if p > 0)
    net = _compound_net(pnls, cost_pct)
    return {
        "trades": len(pnls),
        "wins": wins,
        "wr": round(wins / len(pnls) * 100.0, 1),
        "pf": round(_profit_factor(pnls), 2),
        "net": round(net, 1),
        "avg": round(net / len(pnls), 3),
    }


def main() -> None:
    args = parse_args()

    scanner = Binance4hScanner(market="futures", max_workers=4)
    bars_per_day = {"15m": 96, "1h": 24, "4h": 6, "1d": 1}.get(args.interval, 6)
    need = args.days * bars_per_day + WARMUP_BARS
    max_rows = max(args.max_bars, min(need, 5000))
    pages = max(1, (max_rows + 1499) // 1500)

    if args.symbols.strip():
        symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    else:
        coins = scanner.get_active_usdt_symbols(min_volume_usdt=args.min_volume, limit=args.top)
        symbols = [c["symbol"] for c in coins]

    print(
        f"📊 v3.15 Erken Kıpırtı backtest | {len(symbols)} coin | {args.interval} | ~{args.days} gün | "
        f"cost={args.cost_pct}% | basis={args.basis} | min_trades={args.min_trades} min_wr={args.min_wr}%",
        flush=True,
    )

    rows: list[dict] = []
    for idx, sym in enumerate(symbols):
        try:
            df = scanner.fetch_klines_cached(
                sym, interval=args.interval, initial_limit=1500, pages=pages, max_rows=max_rows
            )
        except Exception as exc:
            print(f"[{idx+1}/{len(symbols)}] {sym} VERİ HATASI: {exc}", flush=True)
            continue

        if df is None or len(df) < 260:
            print(f"[{idx+1}/{len(symbols)}] {sym} yetersiz veri ({0 if df is None else len(df)})", flush=True)
            continue

        opt = _run_mode(df, realistic=False, cost_pct=0.0)
        real = _run_mode(df, realistic=True, cost_pct=args.cost_pct)
        rows.append({"symbol": sym, "opt": opt, "real": real, "bars": len(df)})
        print(
            f"[{idx+1}/{len(symbols)}] {sym:<12} "
            f"OPT WR={opt['wr']:5.1f}% Net={opt['net']:+9.1f}% ({opt['trades']:>3})  |  "
            f"REAL WR={real['wr']:5.1f}% PF={real['pf']:>5} Net={real['net']:+8.1f}% ({real['trades']:>3})",
            flush=True,
        )

    if not rows:
        print("\n❌ Hiç sonuç yok. Ağ erişimini kontrol et.", flush=True)
        return

    mk = "real" if args.basis == "realistic" else "opt"

    rows.sort(key=lambda r: r[mk]["net"], reverse=True)

    def _select(mk_: str) -> list[str]:
        """Verilen ölçüm (real/opt) üzerinden whitelist seçer: WR & net & PF & işlem eşikleri."""
        return [
            r["symbol"]
            for r in rows
            if r[mk_]["trades"] >= args.min_trades
            and r[mk_]["wr"] >= args.min_wr
            and r[mk_]["net"] >= args.min_net
            and r[mk_]["pf"] >= args.min_pf
        ]

    whitelist_real = _select("real")
    whitelist_opt = _select("opt")
    whitelist = whitelist_real if mk == "real" else whitelist_opt

    tradable = [r for r in rows if r[mk]["trades"] > 0]
    profitable = [r for r in rows if r[mk]["net"] > 0]

    print("\n" + "=" * 96)
    print(f"🎯 v3.15 ERKEN KIPIRTI — ÇOK-COİN BACKTEST RAPORU ({args.interval.upper()}) | basis={args.basis}")
    print("=" * 96)
    if tradable:
        med_wr = sorted(r[mk]["wr"] for r in tradable)[len(tradable) // 2]
        med_net = sorted(r[mk]["net"] for r in tradable)[len(tradable) // 2]
        avg_wr = sum(r[mk]["wr"] for r in tradable) / len(tradable)
        print(f"İşlem üreten coin        : {len(tradable)}")
        print(f"Net getirisi > 0 coin    : {len(profitable)}")
        print(f"Ortalama / medyan WR     : %{avg_wr:.1f} / %{med_wr:.1f}")
        print(f"Medyan net getiri        : %{med_net:+.1f}")
    print(
        f"Whitelist şartları (≥{args.min_trades} işlem & WR≥{args.min_wr}% & net≥+{args.min_net}% & PF≥{args.min_pf}):"
    )
    print(f"  REALISTIC ölçüm  -> {len(whitelist_real)} coin")
    print(f"  OPTIMISTIC ölçüm -> {len(whitelist_opt)} coin")
    print(f"  Seçilen (basis={args.basis}) -> {len(whitelist)} coin")
    print("=" * 96)

    print(f"\n{'Sembol':<12}{'OptWR%':>8}{'OptNet%':>10}{'RlWR%':>8}{'PF':>6}{'RlNet%':>10}{'İşlem':>7}{'Ort/işlem%':>12}")
    for r in rows[:40]:
        o, rl = r["opt"], r["real"]
        pf = "inf" if math.isinf(rl["pf"]) else f"{rl['pf']:.2f}"
        print(
            f"{r['symbol']:<12}{o['wr']:>8.1f}{o['net']:>10.1f}"
            f"{rl['wr']:>8.1f}{pf:>6}{rl['net']:>10.1f}{rl['trades']:>7}{rl['avg']:>12.3f}"
        )

    print(f"\n✅ Seçilen whitelist ({len(whitelist)}): {', '.join(whitelist) if whitelist else '(yok)'}")
    print(f"   ↳ REALISTIC'e göre ({len(whitelist_real)}): {', '.join(whitelist_real) if whitelist_real else '(yok)'}")
    print(f"   ↳ OPTIMISTIC'e göre ({len(whitelist_opt)}): {', '.join(whitelist_opt) if whitelist_opt else '(yok)'}")

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "timeframe": args.interval,
        "days": args.days,
        "basis": args.basis,
        "cost_pct": args.cost_pct,
        "criteria": {
            "min_trades": args.min_trades,
            "min_wr": args.min_wr,
            "min_net_return_pct": args.min_net,
            "min_pf": args.min_pf,
        },
        "symbols": whitelist,
        "symbols_realistic": whitelist_real,
        "symbols_optimistic": whitelist_opt,
        "all_results": rows,
    }
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n💾 Whitelist -> {args.output}")

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(
                ["symbol", "opt_wr", "opt_net", "opt_trades", "real_wr", "real_pf", "real_net", "real_trades", "real_avg"]
            )
            for r in rows:
                o, rl = r["opt"], r["real"]
                w.writerow([r["symbol"], o["wr"], o["net"], o["trades"], rl["wr"], rl["pf"], rl["net"], rl["trades"], rl["avg"]])
        print(f"💾 CSV -> {args.csv}")


if __name__ == "__main__":
    t0 = time.time()
    main()
    print(f"\n⏱️  Süre: {time.time() - t0:.1f}s")
