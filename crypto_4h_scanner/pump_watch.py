"""Pump-Watch (ERKEN mod): henüz hareket etmemiş, "pusuya yatmış" coinleri tarayan BAĞIMSIZ modül.

Bu modül mevcut oto-trade sistemine DOKUNMAZ; hiçbir emir açmaz/kapatmaz.
Yalnızca BÜYÜK HAREKETTEN ÖNCE sinyal verebilecek adayları sıralayıp Telegram'a
izleme listesi olarak bildirir (bilgilendirme amaçlı).

ÖNEMLİ (erken mod mantığı):
  - Zaten uçmuş coinler CEZALANDIRILIR (son 24s değişim yüksekse skor sert düşer).
  - Kırılım/momentum bonusu YOKTUR (kırılım = hareket başladı = geç kalındı).
  - Amaç: dar bantta sıkışmış + OI sessizce artıyor + hacim yavaşça artıyor ama
    fiyat HÂLÂ YATAY olan "coiled spring" (pusu) adaylarını bulmak.

Kompozit skor (0-100) bileşenleri:
  1) Volatilite sıkışması (Bollinger Band Width yüzdelik dilimi)   -> %30
  2) Hacim birikimi (son 6 bar hacmi / önceki 20 bar ortalaması)   -> %25
  3) Open Interest artışı (türev: yeni para girişi)                -> %20
  4) Yataylık (son 24 saatte ne kadar az hareket etti)             -> %15
  5) Funding oranı (aşırı negatif = short-squeeze yakıtı)          -> %10

UYARI: "Patlamadan önce" tespit doğası gereği zordur ve isabet oranı düşüktür;
çoğu sıkışma büyük harekete dönüşmez. Kesin bir "pompa önceden bilme" yoktur.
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


def _vol_accumulation(df: "pd.DataFrame", recent: int = 6, base_win: int = 20) -> tuple[float, float]:
    """(hacim_orani, son_bar_orani): yakın hacim taban hacme göre ne kadar arttı + son bar patladı mı."""
    vol = df["volume"]
    need = recent + base_win + 1
    if len(vol) < need:
        return 0.0, 0.0
    recent_vol = float(vol.iloc[-recent:].mean())
    base_vol = float(vol.iloc[-(recent + base_win):-recent].mean())
    last_vol = float(vol.iloc[-1])
    avg20 = float(vol.iloc[-21:-1].mean())
    ratio = recent_vol / base_vol if base_vol > 0 else 0.0
    last_ratio = last_vol / avg20 if avg20 > 0 else 0.0
    return ratio, last_ratio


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
    high = df["high"]
    low = df["low"]

    ema200 = _ema(close, 200)
    trend_ok = float(close.iloc[-1]) >= float(ema200.iloc[-1])

    # Son 24 saatlik değişim (henüz hareket etmiş mi?)
    chg24 = 0.0
    if len(close) >= 25:
        try:
            chg24 = (float(close.iloc[-1]) / float(close.iloc[-25]) - 1.0) * 100.0
        except Exception:
            chg24 = 0.0

    # Sıkışma
    bb = _bb_squeeze_score(df)

    # 20 barlık aralık içindeki konum (0 = dip, 1 = zirve). Kırıldıysa >1.
    high20 = float(high.iloc[-21:-1].max()) if len(df) >= 21 else float(close.iloc[-1])
    low20 = float(low.iloc[-21:-1].min()) if len(df) >= 21 else float(close.iloc[-1])
    span = (high20 - low20)
    range_pos = (float(close.iloc[-1]) - low20) / span if span > 0 else 0.5
    broke_out = float(close.iloc[-1]) >= high20

    # Hacim birikimi (henüz patlamamış olması tercih edilir)
    vol_ratio, last_vol_ratio = _vol_accumulation(df)
    vol_score = _clamp((vol_ratio - 1.0) / 1.5 * 100.0, 0.0, 100.0)

    # Open Interest artışı
    oi_chg = _oi_change_pct(_fetch_oi_hist(scanner, symbol))
    oi_score = _clamp(oi_chg / 20.0 * 100.0, 0.0, 100.0)

    # Yataylık: son 24s ne kadar az oynadıysa o kadar iyi (henüz uçmamış)
    flat_score = _clamp((18.0 - abs(chg24)) / 18.0 * 100.0, 0.0, 100.0)

    # Funding
    rate = float(funding_map.get(symbol, 0.0))
    fscore = _funding_score(rate)

    score = (
        0.30 * bb
        + 0.25 * vol_score
        + 0.20 * oi_score
        + 0.15 * flat_score
        + 0.10 * fscore
    )

    # İdeal "pusu" kombinasyonu: sıkışma + OI artıyor + hacim artıyor + fiyat yatay
    if bb >= 70 and oi_chg >= 8.0 and vol_ratio >= 1.2 and abs(chg24) <= 8.0:
        score += 10.0

    # --- ERKEN MOD CEZALARI: zaten hareket etmiş / kırılmış olanları ele ---
    if broke_out:
        score *= 0.5  # zirveyi kırdıysa hareket başlamış
    if range_pos > 0.95:
        score *= 0.8
    if chg24 > 15.0:
        score *= 0.6
    if chg24 > 25.0:
        score *= 0.5
    if chg24 > 40.0:
        score = min(score, 20.0)
    if last_vol_ratio >= 3.0:
        score *= 0.7  # son bar hacmi patladıysa hareket başlamış olabilir
    if not trend_ok:
        score *= 0.7  # düşüş trendi

    return {
        "symbol": symbol,
        "score": round(_clamp(score, 0.0, 100.0), 1),
        "bb": round(bb, 0),
        "vol_ratio": round(vol_ratio, 2),
        "oi_chg": round(oi_chg, 1),
        "chg24": round(chg24, 1),
        "range_pos": round(range_pos, 2),
        "funding_pct": round(rate * 100.0, 4),
        "trend_ok": trend_ok,
        "broke_out": broke_out,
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
    """Mid-cap evrendeki coinleri tarar, "pusu" skoruna göre sıralı aday listesi döndürür."""
    coins = scanner.get_active_usdt_symbols(min_volume_usdt=min_volume_usdt, limit=0)
    coins = [c for c in coins if c["symbol"] not in _SKIP_SYMBOLS]
    # En büyük majörleri atla (BTC/ETH/SOL nadiren %50 hareket eder), mid-cap'lere odaklan.
    coins = coins[skip_top_n: skip_top_n + top_n]
    if not coins:
        return []

    funding_map = _fetch_funding_map(scanner)

    rows: list[dict] = []
    workers = max(2, min(scanner.max_workers * 2, 8))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(_analyze_symbol, scanner, c["symbol"], funding_map): c["symbol"]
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
        "🧭 <b>PUMP-WATCH (ERKEN)</b> — Henüz hareket etmemiş 'pusu' adayları",
        f"🕐 {_tr_now()} · oto-işlem YOK, sadece bilgilendirme",
        "",
    ]
    for i, r in enumerate(rows, 1):
        tags: list[str] = []
        if r["bb"] >= 70:
            tags.append("sıkışma")
        if r["oi_chg"] >= 8:
            tags.append("OI artıyor")
        if r["vol_ratio"] >= 1.2:
            tags.append("hacim artıyor")
        if abs(r["chg24"]) <= 6:
            tags.append("yatay")
        tags.append("trend üstü" if r["trend_ok"] else "trend altı")
        if r["funding_pct"] < -0.01:
            tags.append("short-squeeze")
        line1 = f"{i}) 🧭 <b>{r['symbol']}</b> — Skor {r['score']:.0f}"
        line2 = (
            f"   Sıkışma%{r['bb']:.0f} · hacim {r['vol_ratio']:.1f}x · "
            f"OI {r['oi_chg']:+.1f}% · 24s {r['chg24']:+.1f}% · Fund {r['funding_pct']:+.3f}%"
        )
        line3 = "   " + " · ".join(tags)
        lines.extend([line1, line2, line3, ""])
    lines.append("<i>Not: 'Erken' mod — zaten uçmuş coinler cezalandırılır. İsabet garantisi yok.</i>")
    return "\n".join(lines)
