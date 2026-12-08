"""Pump-Watch: Büyük hareket öncesi öncü (leading) sinyalleri tarayan BAĞIMSIZ modül.

Bu modül mevcut oto-trade sistemine DOKUNMAZ; hiçbir emir açmaz/kapatmaz.
Yalnızca "top gainer" adayı olabilecek coinleri kompozit bir skorla sıralayıp
Telegram'a izleme listesi olarak bildirir (bilgilendirme amaçlı).

Kompozit skor (0-100) bileşenleri ve ağırlıkları:
  1) Volatilite sıkışması (Bollinger Band Width yüzdelik dilimi)  -> %30
  2) Hacim anomalisi (RVOL - göreli hacim)                        -> %25
  3) Open Interest değişimi (türev: yeni para girişi)             -> %20
  4) BTC'ye göre göreli güç (relative strength)                   -> %15
  5) Funding oranı (aşırı negatif = short-squeeze yakıtı)         -> %10

UYARI: Bu sinyallerin isabet oranı düşüktür; kesin bir "pompa önceden bilme"
yöntemi yoktur. Çoğu sıkışma büyük harekete dönüşmez. Bu yüzden sadece izleme
listesi olarak kullanılır, otomatik işlem açmaz.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import time

import pandas as pd

from .binance_trader import FAPI_BASE
from .binance_scanner import Binance4hScanner

# Aynı coini kısa süre içinde tekrar bildirmemek için (bellek içi).
_last_alert_ts: dict[str, float] = {}

# Stablecoin / endeks benzeri, hareket etmesi beklenmeyen pariteler.
_SKIP_SYMBOLS = {
    "USDCUSDT", "FDUSDUSDT", "BUSDUSDT", "TUSDUSDT", "USDPUSDT",
    "DAIUSDT", "EURUSDT", "AEURUSDT", "USD1USDT",
}


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _ema(series: "pd.Series", length: int) -> "pd.Series":
    return series.ewm(span=length, adjust=False).mean()


def _bb_squeeze_score(df: "pd.DataFrame", period: int = 20, lookback: int = 100) -> float:
    """Bollinger Band Width şu an geçmişe göre ne kadar dar? (dar = yüksek skor)."""
    close = df["close"]
    if len(close) < period + 5:
        return 0.0
    mid = close.rolling(period).mean()
    std = close.rolling(period).std(ddof=0)
    bbw = (4.0 * std) / mid
    w = bbw.dropna()
    if len(w) < 30:
        return 0.0
    cur = float(w.iloc[-1])
    window = w.iloc[-min(lookback, len(w)):]
    pct = float((window <= cur).mean())  # 0 = en dar (sıkışma), 1 = en geniş
    return _clamp((1.0 - pct) * 100.0, 0.0, 100.0)


def _rvol(df: "pd.DataFrame", period: int = 20) -> float:
    """Son bar hacmi / son 20 bar ortalama hacmi."""
    vol = df["volume"]
    if len(vol) < period + 1:
        return 0.0
    avg = float(vol.iloc[-(period + 1):-1].mean())
    last = float(vol.iloc[-1])
    if avg <= 0:
        return 0.0
    return last / avg


def _oi_change_pct(hist: list) -> float:
    """Open Interest değişimi (%, ilk->son)."""
    if not hist or len(hist) < 2:
        return 0.0
    try:
        first = float(hist[0].get("sumOpenInterest") or 0.0)
        last = float(hist[-1].get("sumOpenInterest") or 0.0)
    except Exception:
        return 0.0
    if first <= 0:
        return 0.0
    return (last - first) / first * 100.0


def _rs_pct(df: "pd.DataFrame", btc_df: "pd.DataFrame", bars: int = 6) -> float:
    """Coin getirisi - BTC getirisi (yüzde puan)."""
    if len(df) < bars + 1 or btc_df is None or len(btc_df) < bars + 1:
        return 0.0
    try:
        r_coin = float(df["close"].iloc[-1]) / float(df["close"].iloc[-1 - bars]) - 1.0
        r_btc = float(btc_df["close"].iloc[-1]) / float(btc_df["close"].iloc[-1 - bars]) - 1.0
    except Exception:
        return 0.0
    return (r_coin - r_btc) * 100.0


def _fetch_oi_hist(scanner: Binance4hScanner, symbol: str, period: str = "1h", limit: int = 24) -> list:
    try:
        sess = scanner._get_session()
        resp = sess.get(
            f"{FAPI_BASE}/futures/data/openInterestHist",
            params={"symbol": symbol, "period": period, "limit": limit},
            timeout=scanner.timeout,
        )
        scanner._respect_rate_limit(resp)
        if resp.status_code != 200:
            return []
        return resp.json() or []
    except Exception:
        return []


def _fetch_funding_map(scanner: Binance4hScanner) -> dict[str, float]:
    """Tüm sembollerin son funding oranları (tek istek)."""
    try:
        sess = scanner._get_session()
        resp = sess.get(f"{FAPI_BASE}/fapi/v1/premiumIndex", timeout=scanner.timeout)
        scanner._respect_rate_limit(resp)
        if resp.status_code != 200:
            return {}
        out: dict[str, float] = {}
        for row in resp.json():
            sym = row.get("symbol")
            if not sym:
                continue
            try:
                out[sym] = float(row.get("lastFundingRate") or 0.0)
            except Exception:
                continue
        return out
    except Exception:
        return {}


def _funding_score(rate: float) -> float:
    """Negatif funding = short'lar sıkışmış = squeeze yakıtı (yüksek skor)."""
    rate_pct = rate * 100.0  # 8 saatlik yüzde
    if rate_pct < 0:
        return _clamp(abs(rate_pct) / 0.05 * 100.0, 0.0, 100.0)
    return _clamp(50.0 - rate_pct / 0.1 * 50.0, 0.0, 100.0)


def _analyze_symbol(
    scanner: Binance4hScanner,
    symbol: str,
    btc_df: "pd.DataFrame",
    funding_map: dict[str, float],
) -> dict | None:
    try:
        df = scanner.fetch_klines(symbol, "1h", 220)
    except Exception:
        return None
    if df is None or len(df) < 61:
        return None
    # Son mum henüz kapanmadığı için (kısmi hacim) onu düşür: kapalı barlarla analiz et.
    df = df.iloc[:-1].reset_index(drop=True)

    close = df["close"]
    ema200 = _ema(close, 200)
    trend_ok = float(close.iloc[-1]) >= float(ema200.iloc[-1])

    bb = _bb_squeeze_score(df)
    rvol = _rvol(df)
    rvol_score = _clamp((rvol - 1.0) / 3.0 * 100.0, 0.0, 100.0)

    oi_chg = _oi_change_pct(_fetch_oi_hist(scanner, symbol))
    oi_score = _clamp(oi_chg / 25.0 * 100.0, 0.0, 100.0)

    rs = _rs_pct(df, btc_df)
    rs_score = _clamp(50.0 + rs * 2.5, 0.0, 100.0)

    rate = float(funding_map.get(symbol, 0.0))
    fscore = _funding_score(rate)

    score = (
        0.30 * bb
        + 0.25 * rvol_score
        + 0.20 * oi_score
        + 0.15 * rs_score
        + 0.10 * fscore
    )

    # İdeal "pompa öncesi" kombinasyonu ödüllendir: sıkışma + hacim + OI + göreli güç.
    if bb >= 70 and rvol >= 1.5:
        score += 10.0
    if oi_chg >= 10.0 and rs >= 2.0:
        score += 6.0

    breakout = False
    if len(df) >= 21:
        prev_high = float(df["high"].iloc[-21:-1].max())
        if float(close.iloc[-1]) >= prev_high and rvol >= 2.0:
            breakout = True
            score += 8.0

    if not trend_ok:
        score *= 0.7  # düşüş trendindeki coinleri geri plana at

    return {
        "symbol": symbol,
        "score": round(_clamp(score, 0.0, 100.0), 1),
        "bb": round(bb, 0),
        "rvol": round(rvol, 2),
        "oi_chg": round(oi_chg, 1),
        "rs": round(rs, 1),
        "funding_pct": round(rate * 100.0, 4),
        "trend_ok": trend_ok,
        "breakout": breakout,
    }


def run_pump_watch(
    scanner: Binance4hScanner,
    top_n: int = 60,
    skip_top_n: int = 15,
    min_volume_usdt: float = 1_000_000.0,
    min_score: float = 45.0,
    cooldown_hours: float = 8.0,
    max_rows: int = 10,
) -> list[dict]:
    """Mid-cap evrendeki coinleri tarar, kompozit skora göre sıralı aday listesi döndürür."""
    coins = scanner.get_active_usdt_symbols(min_volume_usdt=min_volume_usdt, limit=0)
    coins = [c for c in coins if c["symbol"] not in _SKIP_SYMBOLS]
    # En büyük majörleri atla (BTC/ETH/SOL nadiren %50 hareket eder), mid-cap'lere odaklan.
    coins = coins[skip_top_n: skip_top_n + top_n]
    if not coins:
        return []

    try:
        btc_df = scanner.fetch_klines("BTCUSDT", "1h", 220)
    except Exception:
        btc_df = None
    funding_map = _fetch_funding_map(scanner)

    rows: list[dict] = []
    workers = max(2, min(scanner.max_workers * 2, 8))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(_analyze_symbol, scanner, c["symbol"], btc_df, funding_map): c["symbol"]
            for c in coins
        }
        for fut in as_completed(futs):
            try:
                res = fut.result()
            except Exception:
                continue
            if res and res["score"] >= min_score:
                rows.append(res)

    rows.sort(key=lambda r: r["score"], reverse=True)

    # Cooldown: son X saatte bildirilen coini tekrar göndermeyelim.
    now = time.time()
    fresh: list[dict] = []
    for r in rows:
        last = _last_alert_ts.get(r["symbol"], 0.0)
        if now - last >= cooldown_hours * 3600:
            fresh.append(r)
        if len(fresh) >= max_rows:
            break
    for r in fresh:
        _last_alert_ts[r["symbol"]] = now
    return fresh


def _tr_now() -> str:
    return datetime.now(timezone(timedelta(hours=3))).strftime("%d.%m %H:%M")


def format_pump_watch_message(rows: list[dict]) -> str:
    lines = [
        "🚀 <b>PUMP-WATCH</b> — Büyük hareket ön-sinyali (izleme listesi)",
        f"🕐 {_tr_now()} · oto-işlem YOK, sadece bilgilendirme",
        "",
    ]
    for i, r in enumerate(rows, 1):
        tags: list[str] = []
        if r["breakout"]:
            tags.append("KIRILIM")
        if r["trend_ok"]:
            tags.append("trend üstü")
        else:
            tags.append("trend altı")
        if r["funding_pct"] < -0.01:
            tags.append("short-squeeze")
        line1 = f"{i}) 🔥 <b>{r['symbol']}</b> — Skor {r['score']:.0f}"
        line2 = (
            f"   Sıkışma%{r['bb']:.0f} · RVOL {r['rvol']:.1f}x · "
            f"OI {r['oi_chg']:+.1f}% · RS {r['rs']:+.1f}% · Fund {r['funding_pct']:+.3f}%"
        )
        line3 = "   " + " · ".join(tags)
        lines.extend([line1, line2, line3, ""])
    lines.append("<i>Not: İsabet garantisi yok. En güçlü: sıkışma + hacim patlaması + OI artışı.</i>")
    return "\n".join(lines)
