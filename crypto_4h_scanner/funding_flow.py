"""Funding / Open Interest / Likidasyon akış analizi.

Grafik dışı (order-flow & positioning) verilerden iki çıktı üretir:

  1. **'Yükselecek coin' skoru (long_score 0-100):** OI + fiyat uyumu, taker alım
     baskısı, funding kalabalığı, long/short oranı ve momentum birlikte değerlendirilir.
  2. **Delta-neutral funding arbitrage getirisi (arb_annual_pct):** yüksek pozitif
     funding'de spot-long + perp-short ile piyasa nötr getiri.

Binance USDT-M Futures public API kullanır (auth gerekmez). Likidasyon REST endpoint'i
kaldırıldığı için likidasyon kaskadı, OI düşüşü + aynı yönlü sert fiyat hareketi ile
proxy olarak hesaplanır.

CLI:
    python -m crypto_4h_scanner.funding_flow --top 60
    python -m crypto_4h_scanner.funding_flow --symbols BTCUSDT,ETHUSDT
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

import requests

FAPI_BASE = "https://fapi.binance.com"
FAPI_HOSTS = (FAPI_BASE, "https://fapi1.binance.com", "https://fapi2.binance.com")
FUNDING_PER_DAY = 3  # 8 saatlik funding -> günde 3 (çoğu parite)
DEFAULT_SNAPSHOT = "funding_flow.json"

_local = threading.local()


def _session() -> requests.Session:
    s = getattr(_local, "sess", None)
    if s is None:
        s = requests.Session()
        s.headers.update({"User-Agent": "CryptoFundingFlow/1.0"})
        _local.sess = s
    return s


def _get(path: str, params: dict, timeout: float = 8.0):
    sess = _session()
    for host in FAPI_HOSTS:
        try:
            r = sess.get(host + path, params=params, timeout=timeout)
            if r.status_code == 200:
                return r.json()
        except Exception:
            continue
    return None


def _f(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


@dataclass
class SymbolFlow:
    symbol: str
    price: float = 0.0
    change_24h: float = 0.0
    volume_24h_usdt: float = 0.0
    mark_price: float = 0.0
    change_1h: float = 0.0
    funding_now: float = 0.0
    funding_annual_pct: float = 0.0
    funding_avg3_annual_pct: float = 0.0
    oi_value_usd: float = 0.0
    oi_chg_1h_pct: float = 0.0
    oi_chg_4h_pct: float = 0.0
    oi_chg_24h_pct: float = 0.0
    long_short_ratio: float = 1.0
    top_pos_ratio: float = 1.0
    taker_buy_sell: float = 1.0
    liq_flag: str = ""
    long_score: float = 50.0
    arb_annual_pct: float = 0.0
    notes: list[str] = field(default_factory=list)
    error: str = ""


def fetch_tickers() -> dict[str, dict]:
    """Tek çağrıda tüm sembollerin 24s fiyat/hacim bilgisi (weight 40)."""
    data = _get("/fapi/v1/ticker/24hr", {})
    if not isinstance(data, list):
        return {}
    out: dict[str, dict] = {}
    for t in data:
        sym = t.get("symbol", "")
        if sym.endswith("USDT"):
            out[sym] = {
                "price": _f(t.get("lastPrice")) or 0.0,
                "change_24h": _f(t.get("priceChangePercent")) or 0.0,
                "volume_24h_usdt": _f(t.get("quoteVolume")) or 0.0,
            }
    return out


def _pct_change(series: list[float], back: int) -> float:
    """series en yeni -> en eski sırasız olabilir; kronolojik (eski->yeni) beklenir."""
    if len(series) < back + 1:
        return 0.0
    past = series[-(back + 1)]
    now = series[-1]
    if past <= 0:
        return 0.0
    return (now / past - 1.0) * 100.0


def fetch_symbol_flow(symbol: str, ticker: dict | None, period: str = "1h") -> SymbolFlow:
    fl = SymbolFlow(symbol=symbol)
    if ticker:
        fl.price = ticker.get("price", 0.0)
        fl.change_24h = ticker.get("change_24h", 0.0)
        fl.volume_24h_usdt = ticker.get("volume_24h_usdt", 0.0)

    # 1) Funding (güncel + son 3 ortalama)
    prem = _get("/fapi/v1/premiumIndex", {"symbol": symbol})
    if isinstance(prem, dict):
        fl.mark_price = _f(prem.get("markPrice")) or fl.price
        fl.funding_now = _f(prem.get("lastFundingRate")) or 0.0
        fl.funding_annual_pct = fl.funding_now * FUNDING_PER_DAY * 365 * 100.0
        fl.arb_annual_pct = round(fl.funding_annual_pct, 2)

    fr_hist = _get("/fapi/v1/fundingRate", {"symbol": symbol, "limit": 3})
    if isinstance(fr_hist, list) and fr_hist:
        rates = [_f(x.get("fundingRate")) or 0.0 for x in fr_hist]
        avg3 = sum(rates) / len(rates)
        fl.funding_avg3_annual_pct = round(avg3 * FUNDING_PER_DAY * 365 * 100.0, 2)

    # 2) Open Interest (USD) geçmişi
    oi = _get("/futures/data/openInterestHist", {"symbol": symbol, "period": period, "limit": 25})
    if isinstance(oi, list) and oi:
        vals = [_f(x.get("sumOpenInterestValue")) or 0.0 for x in oi]
        fl.oi_value_usd = vals[-1]
        fl.oi_chg_1h_pct = round(_pct_change(vals, 1), 2)
        fl.oi_chg_4h_pct = round(_pct_change(vals, 4), 2)
        fl.oi_chg_24h_pct = round(_pct_change(vals, 24), 2)

    # 3) Positioning: global L/S hesap oranı, top trader pozisyon oranı, taker buy/sell
    ls = _get("/futures/data/globalLongShortAccountRatio", {"symbol": symbol, "period": period, "limit": 2})
    if isinstance(ls, list) and ls:
        fl.long_short_ratio = round(_f(ls[-1].get("longShortRatio")) or 1.0, 3)
    tp = _get("/futures/data/topLongShortPositionRatio", {"symbol": symbol, "period": period, "limit": 2})
    if isinstance(tp, list) and tp:
        fl.top_pos_ratio = round(_f(tp[-1].get("longShortRatio")) or 1.0, 3)
    tk = _get("/futures/data/takerlongshortRatio", {"symbol": symbol, "period": period, "limit": 24})
    if isinstance(tk, list) and tk:
        recent = [_f(x.get("buySellRatio")) or 1.0 for x in tk[-3:]]
        fl.taker_buy_sell = round(sum(recent) / len(recent), 3)

    # 4) Likidasyon kaskadı proxy: OI 1h sert düşüş + aynı yönlü 1h fiyat hareketi
    kl = _get("/fapi/v1/klines", {"symbol": symbol, "interval": period, "limit": 3})
    if isinstance(kl, list) and len(kl) >= 2:
        o_last, c_last = _f(kl[-1][1]) or 0.0, _f(kl[-1][4]) or 0.0
        c_prev = _f(kl[-2][4]) or 0.0
        if c_prev > 0:
            fl.change_1h = round((c_last / c_prev - 1.0) * 100.0, 2)
        if fl.oi_chg_1h_pct <= -3.0:
            if fl.change_1h <= -2.0:
                fl.liq_flag = "LONG_LIQ"
            elif fl.change_1h >= 2.0:
                fl.liq_flag = "SHORT_LIQ"

    return fl


def score_flow(fl: SymbolFlow) -> SymbolFlow:
    """Transparan katkı tabanlı 'yükselecek coin' skoru + gerekçe listesi."""
    score = 50.0
    notes: list[str] = []

    # 1) OI + fiyat uyumu (en önemli: gerçek para girişi mi?)
    oi24 = fl.oi_chg_24h_pct
    if oi24:
        if fl.change_24h > 0 and oi24 > 0:
            score += 12
            notes.append(f"OI↑+Fiyat↑ (%{oi24:+.1f}) yeni uzun girişi")
        elif fl.change_24h < 0 and oi24 > 0:
            score -= 10
            notes.append(f"OI↑+Fiyat↓ (%{oi24:+.1f}) short baskısı")
        elif fl.change_24h > 0 and oi24 < -3:
            score -= 3
            notes.append("OI↓+Fiyat↑ short squeeze (sürdürülemez)")

    # 2) Taker alım/satım baskısı
    if fl.taker_buy_sell >= 1.05:
        score += 8
        notes.append(f"Agresif alım (taker {fl.taker_buy_sell:.2f})")
    elif fl.taker_buy_sell <= 0.92:
        score -= 6
        notes.append(f"Agresif satım (taker {fl.taker_buy_sell:.2f})")

    # 3) Funding kalabalığı
    ann = fl.funding_annual_pct
    if ann > 60:
        score -= 12
        notes.append(f"Funding aşırı dolu (yıllık %{ann:.0f}) long tuzağı")
    elif ann < -15:
        score += 8
        notes.append(f"Negatif funding (%{ann:.0f}) short squeeze potansiyeli")
    elif -5 <= ann <= 25:
        score += 4
        notes.append("Funding sağlıklı")

    # 4) Kalabalık long/short
    if fl.long_short_ratio > 2.5:
        score -= 8
        notes.append(f"Aşırı kalabalık long (L/S {fl.long_short_ratio:.2f})")
    elif fl.long_short_ratio < 1.0:
        score += 4
        notes.append(f"Short taraf kalabalık (L/S {fl.long_short_ratio:.2f})")

    # 5) Momentum tatlı noktası
    c = fl.change_24h
    if 2 <= c <= 15:
        score += 8
        notes.append(f"Sağlıklı momentum (%{c:.1f})")
    elif c > 30:
        score -= 8
        notes.append(f"Aşırı uzamış (%{c:.1f})")
    elif c < -12:
        score -= 4
        notes.append(f"Sert düşüş (%{c:.1f})")

    # 6) Squeeze kurulumu
    if ann < 0 and oi24 > 0 and c > 0:
        score += 10
        notes.append("SQUEEZE KURULUMU (negatif funding + OI↑ + fiyat↑)")

    fl.long_score = round(max(0.0, min(100.0, score)), 1)
    fl.notes = notes
    return fl


def collect_flows(
    symbols: list[str],
    period: str = "1h",
    max_workers: int = 6,
    progress: bool = True,
) -> list[SymbolFlow]:
    tickers = fetch_tickers()
    flows: list[SymbolFlow] = []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(fetch_symbol_flow, s, tickers.get(s), period): s for s in symbols}
        for i, fut in enumerate(as_completed(futs), 1):
            sym = futs[fut]
            try:
                fl = score_flow(fut.result())
                flows.append(fl)
                if progress:
                    print(
                        f"[{i}/{len(symbols)}] {sym:<14} score={fl.long_score:5.1f} "
                        f"fund%={fl.funding_annual_pct:+7.1f} OI24%={fl.oi_chg_24h_pct:+6.1f} "
                        f"taker={fl.taker_buy_sell:.2f} {fl.liq_flag}",
                        flush=True,
                    )
            except Exception as exc:
                print(f"[{i}/{len(symbols)}] {sym} HATA: {exc}", flush=True)
    flows.sort(key=lambda f: f.long_score, reverse=True)
    return flows


def write_snapshot(flows: list[SymbolFlow], path: str = DEFAULT_SNAPSHOT) -> None:
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(flows),
        "scores": {f.symbol: f.long_score for f in flows},
        "funding_annual": {f.symbol: f.funding_annual_pct for f in flows},
        "arb": {f.symbol: f.arb_annual_pct for f in flows},
        "flows": [asdict(f) for f in flows],
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Funding/OI/likidasyon akış tarayıcısı + funding arbitraj")
    p.add_argument("--symbols", type=str, default="", help="Virgülle ayrılmış semboller (boşsa hacme göre top N)")
    p.add_argument("--top", type=int, default=60, help="Hacme göre taranacak coin sayısı")
    p.add_argument("--min-volume", type=float, default=5_000_000.0, help="Min 24s hacim (USDT)")
    p.add_argument("--period", type=str, default="1h", choices=["5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"])
    p.add_argument("--min-score", type=float, default=65.0, help="'Yükselecek' eşiği")
    p.add_argument("--min-arb", type=float, default=20.0, help="Funding arbitraj eşiği (yıllık %%)")
    p.add_argument("--output", type=str, default=DEFAULT_SNAPSHOT, help="JSON çıktı")
    return p.parse_args()


def main() -> None:
    args = _parse_args()
    t0 = time.time()

    if args.symbols.strip():
        symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    else:
        from .binance_scanner import Binance4hScanner

        sc = Binance4hScanner(market="futures", max_workers=4)
        coins = sc.get_active_usdt_symbols(min_volume_usdt=args.min_volume, limit=args.top)
        symbols = [c["symbol"] for c in coins]

    print(f"📡 Funding/OI akış taraması | {len(symbols)} coin | period={args.period}", flush=True)
    flows = collect_flows(symbols, period=args.period)

    long_candidates = [f for f in flows if f.long_score >= args.min_score]
    squeezes = [f for f in flows if "SQUEEZE" in " ".join(f.notes)]
    arbs = sorted([f for f in flows if f.arb_annual_pct >= args.min_arb], key=lambda f: f.arb_annual_pct, reverse=True)

    print("\n" + "=" * 100)
    print("🎯 YÜKSELEBİLECEK COİNLER (funding/OI/order-flow skoru)")
    print("=" * 100)
    print(f"{'Sembol':<14}{'Skor':>6}{'24s%':>8}{'Fund/yıl%':>11}{'OI24%':>8}{'L/S':>6}{'Taker':>7}  Not")
    for f in flows[:25]:
        print(
            f"{f.symbol:<14}{f.long_score:>6.1f}{f.change_24h:>8.1f}{f.funding_annual_pct:>11.1f}"
            f"{f.oi_chg_24h_pct:>8.1f}{f.long_short_ratio:>6.2f}{f.taker_buy_sell:>7.2f}  {'; '.join(f.notes[:2])}"
        )

    print(f"\n✅ Eşiği geçen 'yükselecek' aday ({args.min_score:g}+): "
          f"{', '.join(f.symbol for f in long_candidates) if long_candidates else '(yok)'}")
    print(f"🔄 Short-squeeze kurulumları: "
          f"{', '.join(f.symbol for f in squeezes) if squeezes else '(yok)'}")
    print(f"\n💱 DELTA-NEUTRAL FUNDING ARBITRAJ fırsatları (≥%{args.min_arb:g}/yıl):")
    if arbs:
        for f in arbs[:15]:
            print(f"   {f.symbol:<14} yıllık %{f.arb_annual_pct:+7.1f}  (funding/8s {f.funding_now*100:+.4f}%)")
    else:
        print("   (yok)")

    write_snapshot(flows, args.output)
    print(f"\n💾 Snapshot -> {args.output}  | ⏱️  {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
