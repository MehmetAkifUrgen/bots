"""Pine Script v5 'Gün İçi Anlık Sistem (Yüksek Başarı Oranı %70+)' 4H implementation."""

from __future__ import annotations

from dataclasses import dataclass
import math
import numpy as np
import pandas as pd


@dataclass(frozen=True)
class SystemEvaluation:
    bar_open_time: int
    price: float
    cond1_buy: bool  # 1. Stoch RSI (k > d)
    cond2_buy: bool  # 2. RSI (14) > RSI MA (14)
    cond3_buy: bool  # 3. Fisher (9) > Fisher[1]
    cond4_buy: bool  # 4. WaveTrend (wt1 > wt2)
    cond5_buy: bool  # 5. SMI > SMI Signal & EMA9
    trend_ok: bool   # close > EMA(200)
    first_three_buy: bool
    all_five_buy: bool
    green_trigger: bool
    orange_trigger: bool
    exit_trigger: bool
    exit_reason: str | None
    exit_price: float | None
    exit_trade_pct: float | None
    in_green_pos: bool
    in_orange_pos: bool
    be_locked: bool
    entry_price: float | None
    tp_level: float | None
    sl_level: float | None
    next_res: float
    prev_sup: float
    total_trades: int
    win_trades: int
    win_rate: float
    total_profit_pct: float
    bar_close_time: int = 0
    ema200_bull: bool = False
    ema200_bear: bool = False
    all_five_sell: bool = False
    long_5_trigger: bool = False
    short_5_trigger: bool = False
    first_three_sell: bool = False
    short_3_trigger: bool = False
    short_any2_trigger: bool = False
    short_any4_trigger: bool = False
    long_3_trigger: bool = False
    short_rev_trigger: bool = False
    real_sell_cond: bool = False
    prev_bar_open_time: int = 0
    prev_bar_close: float = 0.0
    prev_bar_real_sell: bool = False
    prev_bar_orange_trigger: bool = False
    bar_open: float = 0.0
    bar_low: float = 0.0
    has_lower_wick: bool = True
    buy_score: int = 0
    vol_ratio: float = 0.0


@dataclass(frozen=True)
class ShortPeakEvaluation:
    bar_open_time: int
    bar_close_time: int
    prev_bar_open_time: int
    price: float
    ema200: float
    recent_high4: float
    cond1_dn: bool
    cond2_dn: bool
    cond3_dn: bool
    cond4_dn: bool
    cond5_dn: bool
    ema200_reject: bool
    sharp_peak_reject: bool
    early_short_cond: bool
    full_short_cond: bool
    early_fired: bool
    full_fired: bool
    in_short_pos: bool
    in_full_short_pos: bool
    be_locked: bool
    entry_price: float | None
    tp_level: float | None
    sl_level: float | None
    cover_confirmed_prev_bar: bool
    in_1h_zone: bool = True
    htf_reason: str = ""


def wilder_rsi(closes: pd.Series, length: int = 14) -> pd.Series:
    """Compute RSI using Wilder's Smoothing (RMA), matching TradingView ta.rsi."""
    if len(closes) < length + 1:
        return pd.Series(np.nan, index=closes.index, dtype=float)

    delta = closes.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)

    ag_vals = np.full(len(closes), np.nan, dtype=float)
    al_vals = np.full(len(closes), np.nan, dtype=float)

    ag_vals[length] = gain.iloc[1 : length + 1].mean()
    al_vals[length] = loss.iloc[1 : length + 1].mean()

    alpha = 1.0 / length
    gain_vals = gain.to_numpy(dtype=float)
    loss_vals = loss.to_numpy(dtype=float)

    for i in range(length + 1, len(closes)):
        ag_vals[i] = alpha * gain_vals[i] + (1.0 - alpha) * ag_vals[i - 1]
        al_vals[i] = alpha * loss_vals[i] + (1.0 - alpha) * al_vals[i - 1]

    with np.errstate(divide="ignore", invalid="ignore"):
        rs = ag_vals / al_vals
        rsi = np.where(al_vals == 0.0, 100.0, 100.0 - (100.0 / (1.0 + rs)))
        rsi = np.where((ag_vals == 0.0) & (al_vals == 0.0), 50.0, rsi)
        rsi[:length] = np.nan

    return pd.Series(rsi, index=closes.index, dtype=float)


def wilder_atr(
    highs: pd.Series, lows: pd.Series, closes: pd.Series, length: int = 14
) -> pd.Series:
    """Compute ATR using Wilder's RMA of True Range, matching TradingView ta.atr."""
    n = len(closes)
    if n < length:
        return pd.Series(np.nan, index=closes.index, dtype=float)

    h = highs.to_numpy(dtype=float)
    l = lows.to_numpy(dtype=float)
    c = closes.to_numpy(dtype=float)

    tr = np.empty(n, dtype=float)
    tr[0] = h[0] - l[0]
    for i in range(1, n):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))

    atr = np.full(n, np.nan, dtype=float)
    atr[length - 1] = float(np.mean(tr[:length]))
    alpha = 1.0 / length
    for i in range(length, n):
        atr[i] = alpha * tr[i] + (1.0 - alpha) * atr[i - 1]

    return pd.Series(atr, index=closes.index, dtype=float)


def pine_ema(series: pd.Series, length: int) -> pd.Series:
    """EMA matching TradingView ta.ema (alpha = 2 / (length + 1), NaN-aware)."""
    vals = series.to_numpy(dtype=float)
    out = np.full(len(vals), np.nan, dtype=float)
    alpha = 2.0 / (length + 1.0)

    # Find first valid index to seed EMA with SMA of first `length` valid points if possible,
    # or first valid value when fewer remain.
    valid_indices = np.where(~np.isnan(vals))[0]
    if len(valid_indices) == 0:
        return pd.Series(out, index=series.index, dtype=float)

    first = valid_indices[0]
    if first + length <= len(vals) and not np.isnan(vals[first : first + length]).any():
        seed_idx = first + length - 1
        out[seed_idx] = float(np.mean(vals[first : first + length]))
        start = seed_idx + 1
    else:
        out[first] = float(vals[first])
        start = first + 1

    for i in range(start, len(vals)):
        if np.isnan(vals[i]):
            out[i] = out[i - 1]
        elif np.isnan(out[i - 1]):
            out[i] = vals[i]
        else:
            out[i] = alpha * vals[i] + (1.0 - alpha) * out[i - 1]

    return pd.Series(out, index=series.index, dtype=float)


def stochastic_rsi(
    closes: pd.Series,
    smooth_k: int = 3,
    smooth_d: int = 3,
    rsi_length: int = 14,
    stoch_length: int = 14,
) -> tuple[pd.Series, pd.Series]:
    """Stoch RSI (3, 3, 14, 14) matching TradingView."""
    rsi = wilder_rsi(closes, length=rsi_length)
    lowest_rsi = rsi.rolling(window=stoch_length, min_periods=stoch_length).min()
    highest_rsi = rsi.rolling(window=stoch_length, min_periods=stoch_length).max()

    denom = highest_rsi - lowest_rsi
    with np.errstate(divide="ignore", invalid="ignore"):
        raw_stoch = np.where(denom == 0.0, 0.0, 100.0 * (rsi - lowest_rsi) / denom)
    raw_stoch = np.clip(raw_stoch, 0.0, 100.0)
    raw_stoch_s = pd.Series(raw_stoch, index=closes.index, dtype=float)
    raw_stoch_s[rsi.isna() | lowest_rsi.isna()] = np.nan

    k_line = raw_stoch_s.rolling(window=smooth_k, min_periods=smooth_k).mean()
    d_line = k_line.rolling(window=smooth_d, min_periods=smooth_d).mean()
    return k_line, d_line


def fisher_transform(
    highs: pd.Series, lows: pd.Series, length: int = 9
) -> tuple[pd.Series, pd.Series]:
    """Fisher Transform (9) matching Pine Script var val1 / fisher."""
    hl2 = (highs + lows) / 2.0
    high_ = hl2.rolling(window=length, min_periods=1).max()
    low_ = hl2.rolling(window=length, min_periods=1).min()

    hl2_arr = hl2.to_numpy(dtype=float)
    hi_arr = high_.to_numpy(dtype=float)
    lo_arr = low_.to_numpy(dtype=float)

    n = len(hl2_arr)
    fisher_arr = np.zeros(n, dtype=float)
    trigger_arr = np.zeros(n, dtype=float)

    val1_prev = 0.0
    fisher_prev = 0.0

    for i in range(n):
        span = max(hi_arr[i] - lo_arr[i], 1e-10)
        val1 = 0.66 * ((hl2_arr[i] - lo_arr[i]) / span - 0.5) + 0.67 * val1_prev
        if val1 > 0.99:
            val1 = 0.999
        elif val1 < -0.99:
            val1 = -0.999

        fisher = 0.5 * math.log((1.0 + val1) / max(1.0 - val1, 1e-10)) + 0.5 * fisher_prev
        trigger_arr[i] = fisher_prev
        fisher_arr[i] = fisher

        val1_prev = val1
        fisher_prev = fisher

    return (
        pd.Series(fisher_arr, index=highs.index, dtype=float),
        pd.Series(trigger_arr, index=highs.index, dtype=float),
    )


def wavetrend(
    highs: pd.Series,
    lows: pd.Series,
    closes: pd.Series,
    n1: int = 10,
    n2: int = 21,
) -> tuple[pd.Series, pd.Series]:
    """WT_CROSS_LB (10, 21) matching Pine Script."""
    ap = (highs + lows + closes) / 3.0
    esa = pine_ema(ap, n1)
    d_wt = pine_ema((ap - esa).abs(), n1)
    denom = 0.015 * d_wt.clip(lower=1e-10)
    ci = (ap - esa) / denom
    wt1 = pine_ema(ci, n2)
    wt2 = wt1.rolling(window=4, min_periods=4).mean()
    return wt1, wt2


def stochastic_momentum_index(
    highs: pd.Series,
    lows: pd.Series,
    closes: pd.Series,
    k_len: int = 10,
    d_len: int = 3,
    ema_len: int = 3,
    ema9_len: int = 9,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Stoch MI (10, 3, 3) + EMA 9 matching Pine Script."""
    ll = lows.rolling(window=k_len, min_periods=k_len).min()
    hh = highs.rolling(window=k_len, min_periods=k_len).max()
    diff = hh - ll
    rdiff = closes - (hh + ll) / 2.0

    avgrel = pine_ema(pine_ema(rdiff, d_len), ema_len)
    avgdiff = pine_ema(pine_ema(diff, d_len), ema_len)

    with np.errstate(divide="ignore", invalid="ignore"):
        smi_vals = np.where(
            (avgdiff != 0.0) & (~np.isnan(avgdiff)),
            avgrel / (avgdiff / 2.0) * 100.0,
            0.0,
        )
    smi = pd.Series(smi_vals, index=closes.index, dtype=float)
    smi[avgdiff.isna()] = np.nan
    smi_signal = pine_ema(smi, d_len)
    smi_ema9 = pine_ema(smi, ema9_len)
    return smi, smi_signal, smi_ema9


def compute_pivots(
    highs: pd.Series, lows: pd.Series, left: int = 7, right: int = 7
) -> tuple[np.ndarray, np.ndarray]:
    """
    Compute confirmed pivot highs and lows at confirmation bar index (p + right),
    matching Pine Script ta.pivothigh(high, left, right) and ta.pivotlow(low, left, right).
    """
    h = highs.to_numpy(dtype=float)
    l = lows.to_numpy(dtype=float)
    n = len(h)
    piv_h = np.full(n, np.nan, dtype=float)
    piv_l = np.full(n, np.nan, dtype=float)

    for i in range(left + right, n):
        p = i - right
        win_h = h[p - left : p + right + 1]
        if h[p] >= np.max(h[p - left : p]) and h[p] > np.max(h[p + 1 : p + right + 1]):
            piv_h[i] = h[p]
        if l[p] <= np.min(l[p - left : p]) and l[p] < np.min(l[p + 1 : p + right + 1]):
            piv_l[i] = l[p]
        _ = win_h  # keep clear

    return piv_h, piv_l


def _monthly_fib_for_bar(
    bar_open_time: int, monthly_df: pd.DataFrame | None
) -> tuple[float | None, float | None, float | None, float | None, float | None]:
    """Return (fibP, fibR1, fibR2, fibS1, fibS2) from previous completed 1M candle."""
    if monthly_df is None or monthly_df.empty:
        return None, None, None, None, None

    closed = monthly_df[monthly_df["close_time"] < bar_open_time]
    if closed.empty:
        return None, None, None, None, None

    prev = closed.iloc[-1]
    h = float(prev["high"])
    l = float(prev["low"])
    c = float(prev["close"])
    fib_p = (h + l + c) / 3.0
    fib_r1 = fib_p + 0.382 * (h - l)
    fib_r2 = fib_p + 0.618 * (h - l)
    fib_s1 = fib_p - 0.382 * (h - l)
    fib_s2 = fib_p - 0.618 * (h - l)
    return fib_p, fib_r1, fib_r2, fib_s1, fib_s2


def _get_next_res(
    price: float,
    last_res: float | None,
    fib_p: float | None,
    fib_r1: float | None,
    fib_r2: float | None,
    h20: float,
) -> float:
    thresh = price * 1.015
    if last_res is not None and last_res > thresh:
        return last_res
    if fib_p is not None and fib_p > thresh:
        return fib_p
    if fib_r1 is not None and fib_r1 > thresh:
        return fib_r1
    if fib_r2 is not None and fib_r2 > thresh:
        return fib_r2
    return h20 if h20 > thresh else price * 1.05


def _get_prev_sup(
    price: float,
    last_sup: float | None,
    fib_p: float | None,
    fib_s1: float | None,
    fib_s2: float | None,
    l15: float,
) -> float:
    thresh = price * 0.985
    if last_sup is not None and last_sup < thresh:
        return last_sup
    if fib_p is not None and fib_p < thresh:
        return fib_p
    if fib_s1 is not None and fib_s1 < thresh:
        return fib_s1
    if fib_s2 is not None and fib_s2 < thresh:
        return fib_s2
    return l15 if l15 < thresh else price * 0.95


def evaluate_4h_system(
    df_4h: pd.DataFrame,
    df_1m: pd.DataFrame | None = None,
    pivot_len: int = 7,
    be_trigger_pct: float = 2.5,
    ema200_filter: bool = False,
) -> SystemEvaluation | None:
    """
    Run the Pine Script 'Gün İçi Anlık Sistem' state machine on 4H OHLCV DataFrame.
    df_4h must have columns: open_time, open, high, low, close.
    df_1m (optional) must have columns: open_time, high, low, close, close_time.
    """
    if len(df_4h) < 60:
        return None

    opens = df_4h["open"].astype(float).reset_index(drop=True)
    highs = df_4h["high"].astype(float).reset_index(drop=True)
    lows = df_4h["low"].astype(float).reset_index(drop=True)
    closes = df_4h["close"].astype(float).reset_index(drop=True)
    open_times = df_4h["open_time"].astype("int64").reset_index(drop=True)

    # 1. Stoch RSI (3, 3, 14, 14)
    k, d = stochastic_rsi(closes, smooth_k=3, smooth_d=3, rsi_length=14, stoch_length=14)
    # 2. RSI (14) + MA (14)
    rsi_main = wilder_rsi(closes, length=14)
    rsi_ma = rsi_main.rolling(window=14, min_periods=14).mean()
    # 3. Fisher (9)
    fisher, fisher_trigger = fisher_transform(highs, lows, length=9)
    # 4. WaveTrend (10, 21)
    wt1, wt2 = wavetrend(highs, lows, closes, n1=10, n2=21)
    # 5. Stoch MI (10, 3, 3) + EMA 9
    smi, smi_sig, smi_ema9 = stochastic_momentum_index(
        highs, lows, closes, k_len=10, d_len=3, ema_len=3, ema9_len=9
    )
    # 6. Crypto Trend Filter (EMA 200)
    ema200 = pine_ema(closes, 200)

    piv_h, piv_l = compute_pivots(highs, lows, left=pivot_len, right=pivot_len)
    h20_s = highs.rolling(window=20, min_periods=1).max()
    l15_s = lows.rolling(window=15, min_periods=1).min()

    in_green_pos = False
    in_orange_pos = False
    be_locked = False
    entry_price: float | None = None
    tp_level: float | None = None
    sl_level: float | None = None
    total_trades = 0
    win_trades = 0
    total_profit_pct = 0.0

    last_res: float | None = None
    last_sup: float | None = None

    n = len(df_4h)
    last_green_trig = False
    last_orange_trig = False
    last_exit_trig = False
    last_exit_reason: str | None = None
    last_exit_price: float | None = None
    last_exit_pct: float | None = None

    last_c1 = last_c2 = last_c3 = last_c4 = last_c5 = False
    last_trend_ok = True
    last_first3 = last_all5 = False
    last_all5_sell = False
    last_ema200_bull = False
    last_ema200_bear = False
    last_long_5_trig = False
    last_long_3_trig = False
    last_short_5_trig = False
    last_first3_sell = False
    last_short_3_trig = False
    last_short_any2_trig = False
    last_short_any4_trig = False
    last_short_rev_trig = False
    last_real_sell = False
    prev_all5_up_strict = False
    prev_first3_up = False
    prev_all5_dn_strict = False
    prev_first3_dn = False
    prev_any2_dn = False
    prev_any4_dn = False
    prev_rev_dn = False
    bull4_hist: list[bool] = []
    last_fib_p = last_fib_r1 = last_fib_r2 = last_fib_s1 = last_fib_s2 = None

    for i in range(n):
        if not np.isnan(piv_h[i]):
            last_res = float(piv_h[i])
        if not np.isnan(piv_l[i]):
            last_sup = float(piv_l[i])

        # Skip until all indicators have valid values
        if any(
            np.isnan(x)
            for x in (
                k.iloc[i],
                d.iloc[i],
                rsi_main.iloc[i],
                rsi_ma.iloc[i],
                wt1.iloc[i],
                wt2.iloc[i],
                smi.iloc[i],
                smi_sig.iloc[i],
                smi_ema9.iloc[i],
            )
        ):
            continue

        c1 = bool(k.iloc[i] > d.iloc[i])
        c2 = bool(rsi_main.iloc[i] > rsi_ma.iloc[i])
        c3 = bool(fisher.iloc[i] > fisher_trigger.iloc[i])
        c4 = bool(wt1.iloc[i] > wt2.iloc[i])
        c5 = bool(
            (smi.iloc[i] > smi_sig.iloc[i])
            and (smi.iloc[i] > smi_ema9.iloc[i])
            and (smi_sig.iloc[i] > smi_ema9.iloc[i])
        )

        first3 = c1 and c2 and c3
        all5 = first3 and c4 and c5
        # Dual-direction 5/5 strict conditions (matches 25-coin 4H backtest)
        all5_up_strict = bool(
            c1 and c2 and c3 and c4
            and (smi.iloc[i] > smi_sig.iloc[i])
            and (smi.iloc[i] > smi_ema9.iloc[i])
        )
        c1_dn = bool(k.iloc[i] < d.iloc[i])
        c2_dn = bool(rsi_main.iloc[i] < rsi_ma.iloc[i])
        c3_dn = bool(fisher.iloc[i] < fisher_trigger.iloc[i])
        c4_dn = bool(wt1.iloc[i] < wt2.iloc[i])
        c5_dn = bool((smi.iloc[i] < smi_sig.iloc[i]) and (smi.iloc[i] < smi_ema9.iloc[i]))
        first3_dn = c1_dn and c2_dn and c3_dn
        dn_count = int(c1_dn) + int(c2_dn) + int(c3_dn) + int(c4_dn) + int(c5_dn)
        any2_dn = dn_count >= 2
        any4_dn = dn_count >= 4
        all5_dn_strict = bool(first3_dn and c4_dn and c5_dn)
        up_count = int(c1) + int(c2) + int(c3) + int(c4) + int((smi.iloc[i] > smi_sig.iloc[i]) and (smi.iloc[i] > smi_ema9.iloc[i]))
        recent_bull4 = any(bull4_hist[-3:]) if bull4_hist else False
        rev_dn = recent_bull4 and (dn_count >= 2)
        real_sell = bool(
            (smi.iloc[i] < smi_ema9.iloc[i])
            or ((wt1.iloc[i] < wt2.iloc[i]) and (fisher.iloc[i] < fisher_trigger.iloc[i]))
        )

        bar_o = float(opens.iloc[i])
        bar_h = float(highs.iloc[i])
        bar_c = float(closes.iloc[i])
        bar_ts = int(open_times.iloc[i])
        ema200_val = float(ema200.iloc[i])
        trend_ok = True if (not ema200_filter or np.isnan(ema200_val)) else (bar_c > ema200_val)

        # Last bar acts as realtime (close), historical bars use avg(open, high)
        exec_price = bar_c if i == n - 1 else (bar_o + bar_h) / 2.0

        fib_p, fib_r1, fib_r2, fib_s1, fib_s2 = _monthly_fib_for_bar(bar_ts, df_1m)
        h20 = float(h20_s.iloc[i])
        l15 = float(l15_s.iloc[i])

        green_trig = False
        orange_trig = False
        exit_trig = False
        exit_reason: str | None = None
        exit_price: float | None = None
        exit_pct: float | None = None

        # 1. YEŞİL AL
        if first3 and trend_ok and not in_green_pos:
            green_trig = True
            in_green_pos = True
            be_locked = False
            if entry_price is None:
                entry_price = exec_price
                tp_level = _get_next_res(entry_price, last_res, fib_p, fib_r1, fib_r2, h20)
                sl_level = _get_prev_sup(entry_price, last_sup, fib_p, fib_s1, fib_s2, l15)

        # 2. TURUNCU KESİN AL
        if all5 and trend_ok and not in_orange_pos:
            orange_trig = True
            in_orange_pos = True
            in_green_pos = True
            be_locked = False
            if entry_price is None:
                entry_price = exec_price
                tp_level = _get_next_res(entry_price, last_res, fib_p, fib_r1, fib_r2, h20)
                sl_level = _get_prev_sup(entry_price, last_sup, fib_p, fib_s1, fib_s2, l15)

        # 3. ÇIKIŞ KONTROLÜ
        any_pos = in_green_pos or in_orange_pos
        if any_pos and not green_trig and not orange_trig:
            assert entry_price is not None and tp_level is not None and sl_level is not None
            if not be_locked and bar_h >= entry_price * (1.0 + be_trigger_pct / 100.0):
                be_locked = True
                sl_level = entry_price * 1.003

            hit_stop = bar_c < sl_level
            hit_tp = bar_h >= tp_level

            if hit_tp:
                exit_trig = True
                exec_tp = max(bar_o, tp_level)
                trade_pct = ((exec_tp - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "KÂR AL (Direnç)"
                exit_price = exec_tp
                exit_pct = trade_pct
                in_green_pos = False
                in_orange_pos = False
                be_locked = False
                entry_price = None
                tp_level = None
                sl_level = None
            elif hit_stop:
                exit_trig = True
                exec_sl = sl_level if be_locked else bar_c
                trade_pct = ((exec_sl - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT (Kâr Kilidi)" if be_locked else "STOP (Destek)"
                exit_price = exec_sl
                exit_pct = trade_pct
                in_green_pos = False
                in_orange_pos = False
                be_locked = False
                entry_price = None
                tp_level = None
                sl_level = None
            elif real_sell:
                exit_trig = True
                trade_pct = ((bar_c - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT"
                exit_price = bar_c
                exit_pct = trade_pct
                in_green_pos = False
                in_orange_pos = False
                be_locked = False
                entry_price = None
                tp_level = None
                sl_level = None

        if i == n - 1:
            last_green_trig = green_trig
            last_orange_trig = orange_trig
            last_exit_trig = exit_trig
            last_exit_reason = exit_reason
            last_exit_price = exit_price
            last_exit_pct = exit_pct
            last_c1, last_c2, last_c3, last_c4, last_c5 = c1, c2, c3, c4, c5
            last_trend_ok = trend_ok
            last_first3, last_all5 = first3, all5
            last_all5_sell = all5_dn_strict
            last_first3_sell = first3_dn
            last_ema200_bull = bool(not np.isnan(ema200_val) and bar_c > ema200_val)
            last_ema200_bear = bool(not np.isnan(ema200_val) and bar_c < ema200_val)
            last_long_5_trig = all5_up_strict and (not prev_all5_up_strict) and last_ema200_bull
            last_long_3_trig = first3 and (not prev_first3_up) and last_ema200_bull
            last_short_5_trig = all5_dn_strict and (not prev_all5_dn_strict) and last_ema200_bear
            last_short_3_trig = first3_dn and (not prev_first3_dn) and last_ema200_bear
            last_short_any2_trig = any2_dn and (not prev_any2_dn) and last_ema200_bear
            last_short_any4_trig = any4_dn and (not prev_any4_dn) and last_ema200_bear
            last_short_rev_trig = rev_dn and (not prev_rev_dn)
            last_real_sell = real_sell
            last_fib_p, last_fib_r1, last_fib_r2, last_fib_s1, last_fib_s2 = (
                fib_p,
                fib_r1,
                fib_r2,
                fib_s1,
                fib_s2,
            )

        prev_all5_up_strict = all5_up_strict
        prev_first3_up = first3
        prev_all5_dn_strict = all5_dn_strict
        prev_first3_dn = first3_dn
        prev_any2_dn = any2_dn
        prev_any4_dn = any4_dn
        prev_rev_dn = rev_dn
        bull4_hist.append(up_count == 5)

    last_close = float(closes.iloc[-1])
    next_res = (
        tp_level
        if tp_level is not None
        else _get_next_res(
            last_close,
            last_res,
            last_fib_p,
            last_fib_r1,
            last_fib_r2,
            float(h20_s.iloc[-1]),
        )
    )
    prev_sup = (
        sl_level
        if sl_level is not None
        else _get_prev_sup(
            last_close,
            last_sup,
            last_fib_p,
            last_fib_s1,
            last_fib_s2,
            float(l15_s.iloc[-1]),
        )
    )
    win_rate = (win_trades / total_trades) * 100.0 if total_trades > 0 else 0.0

    bar_close_ts = (
        int(df_4h["close_time"].iloc[-1])
        if "close_time" in df_4h.columns
        else int(open_times.iloc[-1]) + 4 * 3600 * 1000 - 1
    )
    last_open = float(opens.iloc[-1])
    last_low = float(lows.iloc[-1])
    last_has_lower_wick = bool(last_low < last_open)

    return SystemEvaluation(
        bar_open_time=int(open_times.iloc[-1]),
        price=last_close,
        cond1_buy=last_c1,
        cond2_buy=last_c2,
        cond3_buy=last_c3,
        cond4_buy=last_c4,
        cond5_buy=last_c5,
        trend_ok=last_trend_ok,
        first_three_buy=last_first3,
        all_five_buy=last_all5,
        green_trigger=last_green_trig,
        orange_trigger=last_orange_trig,
        exit_trigger=last_exit_trig,
        exit_reason=last_exit_reason,
        exit_price=last_exit_price,
        exit_trade_pct=last_exit_pct,
        in_green_pos=in_green_pos,
        in_orange_pos=in_orange_pos,
        be_locked=be_locked,
        entry_price=entry_price,
        tp_level=tp_level,
        sl_level=sl_level,
        next_res=next_res,
        prev_sup=prev_sup,
        total_trades=total_trades,
        win_trades=win_trades,
        win_rate=round(win_rate, 2),
        total_profit_pct=round(total_profit_pct, 2),
        bar_close_time=bar_close_ts,
        ema200_bull=last_ema200_bull,
        ema200_bear=last_ema200_bear,
        all_five_sell=last_all5_sell,
        long_5_trigger=last_long_5_trig,
        short_5_trigger=last_short_5_trig,
        first_three_sell=last_first3_sell,
        short_3_trigger=last_short_3_trig,
        short_any2_trigger=last_short_any2_trig,
        short_any4_trigger=last_short_any4_trig,
        long_3_trigger=last_long_3_trig,
        short_rev_trigger=last_short_rev_trig,
        real_sell_cond=last_real_sell,
        bar_open=last_open,
        bar_low=last_low,
        has_lower_wick=last_has_lower_wick,
    )


def _get_target_tp_band(
    price: float,
    last_res: float | None,
    fib_p: float | None,
    fib_r1: float | None,
    fib_r2: float | None,
    h20: float,
    min_tp_pct: float = 2.0,
    max_tp_pct: float = 3.0,
) -> float:
    eff_min = min(min_tp_pct, max_tp_pct)
    eff_max = max(min_tp_pct, max_tp_pct)
    min_p = price * (1.0 + eff_min / 100.0)
    max_p = price * (1.0 + eff_max / 100.0)
    mid_p = price * (1.0 + ((eff_min + eff_max) * 0.5) / 100.0)

    best: float | None = None
    for cand in (last_res, fib_p, fib_r1, fib_r2, h20):
        if cand is not None and not np.isnan(cand) and min_p <= cand <= max_p:
            best = cand if best is None else min(best, cand)
    return best if best is not None else mid_p


def _get_init_stop_atr(
    price: float,
    last_sup: float | None,
    fib_p: float | None,
    fib_s1: float | None,
    fib_s2: float | None,
    l15: float,
    atr_val: float,
    use_atr_stop: bool = True,
    atr_mult: float = 2.5,
) -> float:
    sup_stop = _get_prev_sup(price, last_sup, fib_p, fib_s1, fib_s2, l15)
    if use_atr_stop and not np.isnan(atr_val) and atr_val > 0:
        atr_stop = max(price * 0.01, price - (atr_val * atr_mult))
        return min(sup_stop, atr_stop)
    return sup_stop


def evaluate_4h_atr_long_system(
    df_4h: pd.DataFrame,
    df_1m: pd.DataFrame | None = None,
    pivot_len: int = 7,
    min_tp_pct: float = 2.0,
    max_tp_pct: float = 3.0,
    be_trigger_pct: float = 1.3,
    use_atr_stop: bool = True,
    atr_len: int = 14,
    atr_mult: float = 2.5,
) -> SystemEvaluation | None:
    """
    Pine Script v5 'Günlük Sistem (ATR + %2-%3 TP + Yüksek Başarı)' run on 4H OHLCV.
    - 5 indicators: Stoch RSI, RSI+MA, Fisher(9), WaveTrend(10,21), SMI(10,3,3)+EMA9.
    - TP band: 2.0%-3.0% (lowest resistance in band, else +2.5% midpoint).
    - Stop: min(Support Stop, entry - ATR(14)*2.5), BE lock at +1.3% -> +0.3%.
    - SAT exit: (smi < smiEma9) and (wt1 < wt2) and (fisher < fisherTrigger).
    """
    if len(df_4h) < 60:
        return None

    opens = df_4h["open"].astype(float).reset_index(drop=True)
    highs = df_4h["high"].astype(float).reset_index(drop=True)
    lows = df_4h["low"].astype(float).reset_index(drop=True)
    closes = df_4h["close"].astype(float).reset_index(drop=True)
    open_times = df_4h["open_time"].astype("int64").reset_index(drop=True)

    k, d = stochastic_rsi(closes, smooth_k=3, smooth_d=3, rsi_length=14, stoch_length=14)
    rsi_main = wilder_rsi(closes, length=14)
    rsi_ma = rsi_main.rolling(window=14, min_periods=14).mean()
    fisher, fisher_trigger = fisher_transform(highs, lows, length=9)
    wt1, wt2 = wavetrend(highs, lows, closes, n1=10, n2=21)
    smi, smi_sig, smi_ema9 = stochastic_momentum_index(
        highs, lows, closes, k_len=10, d_len=3, ema_len=3, ema9_len=9
    )
    atr_s = wilder_atr(highs, lows, closes, length=atr_len)
    ema200 = pine_ema(closes, 200)

    piv_h, piv_l = compute_pivots(highs, lows, left=pivot_len, right=pivot_len)
    h20_s = highs.rolling(window=20, min_periods=1).max()
    l15_s = lows.rolling(window=15, min_periods=1).min()

    pos_stage = "NONE"
    be_locked = False
    entry_price: float | None = None
    tp_level: float | None = None
    sl_level: float | None = None
    total_trades = 0
    win_trades = 0
    total_profit_pct = 0.0

    last_res: float | None = None
    last_sup: float | None = None

    n = len(df_4h)
    last_green_trig = False
    last_orange_trig = False
    last_exit_trig = False
    last_exit_reason: str | None = None
    last_exit_price: float | None = None
    last_exit_pct: float | None = None

    last_c1 = last_c2 = last_c3 = last_c4 = last_c5 = False
    last_first3 = last_all5 = False
    last_real_sell = False
    last_ema200_bull = False
    last_ema200_bear = False
    last_fib_p = last_fib_r1 = last_fib_r2 = last_fib_s1 = last_fib_s2 = None

    for i in range(n):
        if not np.isnan(piv_h[i]):
            last_res = float(piv_h[i])
        if not np.isnan(piv_l[i]):
            last_sup = float(piv_l[i])

        if any(
            np.isnan(x)
            for x in (
                k.iloc[i],
                d.iloc[i],
                rsi_main.iloc[i],
                rsi_ma.iloc[i],
                wt1.iloc[i],
                wt2.iloc[i],
                smi.iloc[i],
                smi_sig.iloc[i],
                smi_ema9.iloc[i],
            )
        ):
            continue

        c1 = bool(k.iloc[i] > d.iloc[i])
        c2 = bool(rsi_main.iloc[i] > rsi_ma.iloc[i])
        c3 = bool(fisher.iloc[i] > fisher_trigger.iloc[i])
        c4 = bool(wt1.iloc[i] > wt2.iloc[i])
        c5 = bool(
            (smi.iloc[i] > smi_sig.iloc[i])
            and (smi.iloc[i] > smi_ema9.iloc[i])
            and (smi_sig.iloc[i] > smi_ema9.iloc[i])
        )

        first3 = c1 and c2 and c3
        all5 = first3 and c4 and c5
        real_sell = bool(
            (smi.iloc[i] < smi_ema9.iloc[i])
            and (wt1.iloc[i] < wt2.iloc[i])
            and (fisher.iloc[i] < fisher_trigger.iloc[i])
        )

        bar_o = float(opens.iloc[i])
        bar_h = float(highs.iloc[i])
        bar_c = float(closes.iloc[i])
        bar_ts = int(open_times.iloc[i])
        atr_val = float(atr_s.iloc[i])
        ema200_val = float(ema200.iloc[i])

        exec_price = bar_c if i == n - 1 else (bar_o + bar_h) / 2.0
        fib_p, fib_r1, fib_r2, fib_s1, fib_s2 = _monthly_fib_for_bar(bar_ts, df_1m)
        h20 = float(h20_s.iloc[i])
        l15 = float(l15_s.iloc[i])

        green_trig = False
        orange_trig = False
        exit_trig = False
        exit_reason: str | None = None
        exit_price: float | None = None
        exit_pct: float | None = None

        if pos_stage == "NONE":
            if all5:
                orange_trig = True
                pos_stage = "ORANGE"
                be_locked = False
                entry_price = exec_price
                tp_level = _get_target_tp_band(
                    entry_price, last_res, fib_p, fib_r1, fib_r2, h20, min_tp_pct, max_tp_pct
                )
                sl_level = _get_init_stop_atr(
                    entry_price, last_sup, fib_p, fib_s1, fib_s2, l15, atr_val, use_atr_stop, atr_mult
                )
            elif first3:
                green_trig = True
                pos_stage = "GREEN"
                be_locked = False
                entry_price = exec_price
                tp_level = _get_target_tp_band(
                    entry_price, last_res, fib_p, fib_r1, fib_r2, h20, min_tp_pct, max_tp_pct
                )
                sl_level = _get_init_stop_atr(
                    entry_price, last_sup, fib_p, fib_s1, fib_s2, l15, atr_val, use_atr_stop, atr_mult
                )
        elif pos_stage == "GREEN" and all5:
            orange_trig = True
            pos_stage = "ORANGE"

        any_pos = pos_stage != "NONE" and not green_trig and not orange_trig
        if any_pos:
            assert entry_price is not None and tp_level is not None and sl_level is not None
            if not be_locked and bar_h >= entry_price * (1.0 + be_trigger_pct / 100.0):
                be_locked = True
                sl_level = entry_price * 1.003

            hit_stop = bar_c < sl_level
            hit_tp = bar_h >= tp_level

            if hit_tp:
                exit_trig = True
                exec_tp = max(bar_o, tp_level)
                trade_pct = ((exec_tp - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "KÂR AL (%2-%3)"
                exit_price = exec_tp
                exit_pct = trade_pct
                pos_stage = "NONE"
                be_locked = False
                entry_price = tp_level = sl_level = None
            elif hit_stop:
                exit_trig = True
                exec_sl = sl_level if be_locked else bar_c
                trade_pct = ((exec_sl - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT (Kâr Kilidi)" if be_locked else "STOP (ATR+Destek)"
                exit_price = exec_sl
                exit_pct = trade_pct
                pos_stage = "NONE"
                be_locked = False
                entry_price = tp_level = sl_level = None
            elif real_sell:
                exit_trig = True
                trade_pct = ((bar_c - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT"
                exit_price = bar_c
                exit_pct = trade_pct
                pos_stage = "NONE"
                be_locked = False
                entry_price = tp_level = sl_level = None

        if i == n - 1:
            last_green_trig = green_trig
            last_orange_trig = orange_trig
            last_exit_trig = exit_trig
            last_exit_reason = exit_reason
            last_exit_price = exit_price
            last_exit_pct = exit_pct
            last_c1, last_c2, last_c3, last_c4, last_c5 = c1, c2, c3, c4, c5
            last_first3, last_all5 = first3, all5
            last_real_sell = real_sell
            last_ema200_bull = bool(not np.isnan(ema200_val) and bar_c > ema200_val)
            last_ema200_bear = bool(not np.isnan(ema200_val) and bar_c < ema200_val)
            last_fib_p, last_fib_r1, last_fib_r2, last_fib_s1, last_fib_s2 = (
                fib_p,
                fib_r1,
                fib_r2,
                fib_s1,
                fib_s2,
            )

    last_close = float(closes.iloc[-1])
    last_atr = float(atr_s.iloc[-1])
    # Always expose fresh %2-%3 TP and ATR+Destek SL anchored to current live price
    live_tp = _get_target_tp_band(
        last_close, last_res, last_fib_p, last_fib_r1, last_fib_r2, float(h20_s.iloc[-1]), min_tp_pct, max_tp_pct
    )
    live_sl = _get_init_stop_atr(
        last_close, last_sup, last_fib_p, last_fib_s1, last_fib_s2, float(l15_s.iloc[-1]), last_atr, use_atr_stop, atr_mult
    )
    win_rate = (win_trades / total_trades) * 100.0 if total_trades > 0 else 0.0
    bar_close_ts = (
        int(df_4h["close_time"].iloc[-1])
        if "close_time" in df_4h.columns
        else int(open_times.iloc[-1]) + 4 * 3600 * 1000 - 1
    )
    last_open = float(opens.iloc[-1])
    last_low = float(lows.iloc[-1])
    last_has_lower_wick = bool(last_low < last_open)

    return SystemEvaluation(
        bar_open_time=int(open_times.iloc[-1]),
        price=last_close,
        cond1_buy=last_c1,
        cond2_buy=last_c2,
        cond3_buy=last_c3,
        cond4_buy=last_c4,
        cond5_buy=last_c5,
        trend_ok=True,
        first_three_buy=last_first3,
        all_five_buy=last_all5,
        green_trigger=last_green_trig,
        orange_trigger=last_orange_trig,
        exit_trigger=last_exit_trig,
        exit_reason=last_exit_reason,
        exit_price=last_exit_price,
        exit_trade_pct=last_exit_pct,
        in_green_pos=(pos_stage != "NONE"),
        in_orange_pos=(pos_stage == "ORANGE"),
        be_locked=be_locked,
        entry_price=entry_price,
        tp_level=tp_level,
        sl_level=sl_level,
        next_res=live_tp,
        prev_sup=live_sl,
        total_trades=total_trades,
        win_trades=win_trades,
        win_rate=round(win_rate, 2),
        total_profit_pct=round(total_profit_pct, 2),
        bar_close_time=bar_close_ts,
        ema200_bull=last_ema200_bull,
        ema200_bear=last_ema200_bear,
        real_sell_cond=last_real_sell,
    )


def evaluate_futures_v3_system(
    df_ohlcv: pd.DataFrame,
    use_local_trend: bool = False,
    use_anti_top: bool = True,
    use_early_be: bool = True,
    early_be_trig_pct: float = 0.65,
    tp1_pct: float = 1.10,
    fee_buffer_pct: float = 0.15,
    trail_dist_pct: float = 1.20,
    max_stop_pct: float = 2.20,
    hard_stop_pct: float = 3.20,
) -> SystemEvaluation | None:
    """
    Exact 1:1 port of Pine Script v5:
    'Kripto Futures v3.7: Sinyal & İstatistik Düzeltildi'
    """
    if len(df_ohlcv) < 60:
        return None

    opens = df_ohlcv["open"].astype(float).reset_index(drop=True)
    highs = df_ohlcv["high"].astype(float).reset_index(drop=True)
    lows = df_ohlcv["low"].astype(float).reset_index(drop=True)
    closes = df_ohlcv["close"].astype(float).reset_index(drop=True)
    open_times = df_ohlcv["open_time"].astype("int64").reset_index(drop=True)

    k, d = stochastic_rsi(closes, smooth_k=3, smooth_d=3, rsi_length=14, stoch_length=14)
    rsi_main = wilder_rsi(closes, length=14)
    rsi_ma = rsi_main.rolling(window=14, min_periods=14).mean()
    fisher, fisher_trigger = fisher_transform(highs, lows, length=9)
    wt1, wt2 = wavetrend(highs, lows, closes, n1=10, n2=21)
    smi, smi_sig, smi_ema9 = stochastic_momentum_index(
        highs, lows, closes, k_len=10, d_len=3, ema_len=3, ema9_len=9
    )
    ema50 = pine_ema(closes, 50)
    ema200 = pine_ema(closes, 200)

    in_pos = False
    early_be_hit = False
    tp1_hit = False
    entry_price: float | None = None
    tp1_level: float | None = None
    sl_level: float | None = None
    peak_price: float | None = None
    tp1_locked_gain = 0.0
    entry_bar_idx: int | None = None
    total_trades = 0
    win_trades = 0
    total_profit_pct = 0.0

    n = len(df_ohlcv)
    last_green_fired = False
    last_orange_fired = False
    last_exit_trig = False
    last_exit_reason: str | None = None
    last_exit_price: float | None = None
    last_exit_pct: float | None = None

    last_c1 = last_c2 = last_c3 = last_c4 = last_c5 = False
    last_trend_ok = True
    last_first3 = last_all5 = False
    last_real_sell = False
    prev_real_sell = False
    prev_orange_fired = False
    last_ema200_bull = False
    last_ema200_bear = False

    for i in range(n):
        if any(
            np.isnan(x)
            for x in (
                k.iloc[i],
                d.iloc[i],
                rsi_main.iloc[i],
                rsi_ma.iloc[i],
                wt1.iloc[i],
                wt2.iloc[i],
                smi.iloc[i],
                smi_sig.iloc[i],
                smi_ema9.iloc[i],
            )
        ):
            continue

        bar_o = float(opens.iloc[i])
        bar_h = float(highs.iloc[i])
        bar_l = float(lows.iloc[i])
        bar_c = float(closes.iloc[i])
        ema50_val = float(ema50.iloc[i])
        ema200_val = float(ema200.iloc[i])

        c1 = bool(k.iloc[i] > d.iloc[i])
        c2 = bool(rsi_main.iloc[i] > rsi_ma.iloc[i])
        c3 = bool(fisher.iloc[i] > fisher_trigger.iloc[i])
        c4 = bool(wt1.iloc[i] > wt2.iloc[i])
        c5 = bool(
            (smi.iloc[i] > smi_sig.iloc[i])
            and (smi.iloc[i] > smi_ema9.iloc[i])
            and (smi_sig.iloc[i] > smi_ema9.iloc[i])
        )

        cond_trend = (not use_local_trend) or np.isnan(ema50_val) or (bar_c >= ema50_val)
        not_top = (not use_anti_top) or (float(rsi_main.iloc[i]) < 72.0)

        is_confirmed = i < n - 1
        first3 = c1 and c2 and c3 and cond_trend and not_top
        all5 = first3 and c4 and c5
        real_sell = bool(
            (smi.iloc[i] < smi_ema9.iloc[i])
            and (wt1.iloc[i] < wt2.iloc[i])
            and (fisher.iloc[i] < fisher_trigger.iloc[i])
        )

        green_fired = False
        orange_fired = False
        exit_trig = False
        exit_reason: str | None = None
        exit_price: float | None = None
        exit_pct: float | None = None

        if not in_pos and is_confirmed and all5:
            orange_fired = True
            in_pos = True
            early_be_hit = False
            tp1_hit = False
            tp1_locked_gain = 0.0
            entry_price = bar_c
            peak_price = bar_c
            entry_bar_idx = i
            tp1_level = entry_price * (1.0 + tp1_pct / 100.0)
            sl_level = entry_price * (1.0 - max_stop_pct / 100.0)

        if in_pos and entry_bar_idx is not None and i > entry_bar_idx:
            assert entry_price is not None and tp1_level is not None and sl_level is not None
            peak_price = max(peak_price if peak_price is not None else bar_h, bar_h)

            if (
                use_early_be
                and not tp1_hit
                and not early_be_hit
                and bar_h >= entry_price * (1.0 + early_be_trig_pct / 100.0)
            ):
                early_be_hit = True
                sl_level = max(sl_level, entry_price * (1.0 + fee_buffer_pct / 100.0))

            if not tp1_hit and bar_h >= tp1_level:
                tp1_hit = True
                exec_tp1 = max(bar_o, tp1_level)
                tp1_locked_gain = ((exec_tp1 - entry_price) / entry_price) * 100.0
                sl_level = max(sl_level, entry_price * (1.0 + fee_buffer_pct / 100.0))

            if tp1_hit:
                trail_sl = peak_price * (1.0 - trail_dist_pct / 100.0)
                sl_level = max(sl_level, trail_sl)

            hard_stop_px = entry_price * (1.0 - hard_stop_pct / 100.0)
            hit_hard_stop = (not tp1_hit) and (not early_be_hit) and (bar_l <= hard_stop_px)
            hit_stop = ((not tp1_hit) and (not early_be_hit) and is_confirmed and (bar_c < sl_level)) or (
                (tp1_hit or early_be_hit) and (bar_l <= sl_level)
            )
            hit_sell = is_confirmed and real_sell and tp1_hit

            if hit_hard_stop or hit_stop:
                exit_trig = True
                exec_sl = hard_stop_px if hit_hard_stop else (sl_level if (tp1_hit or early_be_hit) else bar_c)
                runner_pct = ((exec_sl - entry_price) / entry_price) * 100.0
                final_pct = (
                    (tp1_locked_gain * 0.5 + runner_pct * 0.5)
                    if (tp1_hit and tp1_partial_close)
                    else runner_pct
                )
                total_trades += 1
                total_profit_pct += final_pct
                if final_pct > 0:
                    win_trades += 1
                exit_reason = (
                    "TRAILING KÂR (%50)"
                    if tp1_hit
                    else ("KÂR KİLİDİ" if early_be_hit else ("ACİL STOP" if hit_hard_stop else "STOP"))
                )
                exit_price = exec_sl
                exit_pct = final_pct
                in_pos = False
                early_be_hit = False
                tp1_hit = False
                tp1_locked_gain = 0.0
                entry_price = tp1_level = sl_level = peak_price = entry_bar_idx = None
            elif hit_sell:
                exit_trig = True
                runner_pct = ((bar_c - entry_price) / entry_price) * 100.0
                final_pct = (
                    (tp1_locked_gain * 0.5 + runner_pct * 0.5)
                    if (tp1_hit and tp1_partial_close)
                    else runner_pct
                )
                total_trades += 1
                total_profit_pct += final_pct
                if final_pct > 0:
                    win_trades += 1
                exit_reason = "TREND BİTTİ (KAPAT)"
                exit_price = bar_c
                exit_pct = final_pct
                in_pos = False
                early_be_hit = False
                tp1_hit = False
                tp1_locked_gain = 0.0
                entry_price = tp1_level = sl_level = peak_price = entry_bar_idx = None

        if i == n - 2:
            prev_real_sell = real_sell
            prev_orange_fired = orange_fired
        if i == n - 1:
            last_green_fired = green_fired
            last_orange_fired = orange_fired
            last_exit_trig = exit_trig
            last_exit_reason = exit_reason
            last_exit_price = exit_price
            last_exit_pct = exit_pct
            last_c1, last_c2, last_c3, last_c4, last_c5 = c1, c2, c3, c4, c5
            last_trend_ok = cond_trend and not_top
            last_first3, last_all5 = first3, all5
            last_real_sell = real_sell
            last_ema200_bull = bool(not np.isnan(ema200_val) and bar_c > ema200_val)
            last_ema200_bear = bool(not np.isnan(ema200_val) and bar_c < ema200_val)

    last_close = float(closes.iloc[-1])
    prev_bar_ts = int(open_times.iloc[-2]) if n >= 2 else 0
    prev_bar_c = float(closes.iloc[-2]) if n >= 2 else last_close
    live_tp1 = last_close * (1.0 + tp1_pct / 100.0)
    live_sl = last_close * (1.0 - max_stop_pct / 100.0)
    win_rate = (win_trades / total_trades) * 100.0 if total_trades > 0 else 0.0
    bar_close_ts = (
        int(df_ohlcv["close_time"].iloc[-1])
        if "close_time" in df_ohlcv.columns
        else int(open_times.iloc[-1]) + 4 * 3600 * 1000 - 1
    )

    return SystemEvaluation(
        bar_open_time=int(open_times.iloc[-1]),
        price=last_close,
        cond1_buy=last_c1,
        cond2_buy=last_c2,
        cond3_buy=last_c3,
        cond4_buy=last_c4,
        cond5_buy=last_c5,
        trend_ok=last_trend_ok,
        first_three_buy=last_first3,
        all_five_buy=last_all5,
        green_trigger=last_green_fired,
        orange_trigger=last_orange_fired,
        exit_trigger=last_exit_trig,
        exit_reason=last_exit_reason,
        exit_price=last_exit_price,
        exit_trade_pct=last_exit_pct,
        in_green_pos=in_pos,
        in_orange_pos=in_pos,
        be_locked=(tp1_hit or early_be_hit),
        entry_price=entry_price,
        tp_level=tp1_level,
        sl_level=sl_level,
        next_res=live_tp1,
        prev_sup=live_sl,
        total_trades=total_trades,
        win_trades=win_trades,
        win_rate=round(win_rate, 2),
        total_profit_pct=round(total_profit_pct, 2),
        bar_close_time=bar_close_ts,
        ema200_bull=last_ema200_bull,
        ema200_bear=last_ema200_bear,
        real_sell_cond=last_real_sell,
        prev_bar_open_time=prev_bar_ts,
        prev_bar_close=prev_bar_c,
        prev_bar_real_sell=prev_real_sell,
        prev_bar_orange_trigger=prev_orange_fired,
    )


def evaluate_futures_v315_system(
    df_ohlcv: pd.DataFrame,
    break_lookback: int = 3,
    close_break_only: bool = False,
    vol_avg_len: int = 20,
    vol_mult: float = 1.30,
    min_buy_score: int = 2,
    use_wick_guard: bool = False,
    max_wick_ratio: float = 1.50,
    use_local_trend: bool = False,
    use_anti_top: bool = True,
    confirm_on_close: bool = False,
    use_early_be: bool = True,
    early_be_trig_pct: float = 1.20,
    tp1_pct: float = 2.40,
    fee_buffer_pct: float = 0.25,
    trail_dist_pct: float = 2.00,
    max_stop_pct: float = 3.20,
    hard_stop_pct: float = 4.80,
    tp1_partial_close: bool = True,
    enter_next_bar: bool = False,
) -> SystemEvaluation | None:
    """
    Exact 1:1 port of Pine Script v5:
    'Kripto Futures v3.15: 4S & 1G Erken Kıpırtı'
    """
    if len(df_ohlcv) < 60:
        return None

    opens = df_ohlcv["open"].astype(float).reset_index(drop=True)
    highs = df_ohlcv["high"].astype(float).reset_index(drop=True)
    lows = df_ohlcv["low"].astype(float).reset_index(drop=True)
    closes = df_ohlcv["close"].astype(float).reset_index(drop=True)
    volumes = (
        df_ohlcv["volume"].astype(float).reset_index(drop=True)
        if "volume" in df_ohlcv.columns
        else pd.Series(0.0, index=closes.index)
    )
    open_times = df_ohlcv["open_time"].astype("int64").reset_index(drop=True)

    k, d = stochastic_rsi(closes, smooth_k=3, smooth_d=3, rsi_length=14, stoch_length=14)
    rsi_main = wilder_rsi(closes, length=14)
    rsi_ma = rsi_main.rolling(window=14, min_periods=14).mean()
    fisher, fisher_trigger = fisher_transform(highs, lows, length=9)
    wt1, wt2 = wavetrend(highs, lows, closes, n1=10, n2=21)
    smi, smi_sig, smi_ema9 = stochastic_momentum_index(
        highs, lows, closes, k_len=10, d_len=3, ema_len=3, ema9_len=9
    )
    ema50 = pine_ema(closes, 50)
    ema200 = pine_ema(closes, 200)

    prev_high_s = highs.shift(1).rolling(window=break_lookback, min_periods=break_lookback).max()
    vol_sma_s = volumes.rolling(window=vol_avg_len, min_periods=vol_avg_len).mean()

    in_pos = False
    pending_entry = False
    early_be_hit = False
    tp1_hit = False
    entry_price: float | None = None
    tp1_level: float | None = None
    sl_level: float | None = None
    peak_price: float | None = None
    tp1_locked_gain = 0.0
    entry_bar_idx: int | None = None
    total_trades = 0
    win_trades = 0
    total_profit_pct = 0.0

    n = len(df_ohlcv)
    last_entry_fired = False
    last_exit_trig = False
    last_exit_reason: str | None = None
    last_exit_price: float | None = None
    last_exit_pct: float | None = None

    last_c1 = last_c2 = last_c3 = last_c4 = last_c5 = False
    last_trend_ok = True
    last_first3 = last_all5 = False
    last_buy_score = 0
    last_vol_ratio = 0.0
    last_real_sell = False
    prev_real_sell = False
    prev_entry_fired = False
    last_ema200_bull = False
    last_ema200_bear = False

    for i in range(n):
        if any(
            np.isnan(x)
            for x in (
                k.iloc[i],
                d.iloc[i],
                rsi_main.iloc[i],
                rsi_ma.iloc[i],
                wt1.iloc[i],
                wt2.iloc[i],
                smi.iloc[i],
                smi_sig.iloc[i],
                smi_ema9.iloc[i],
            )
        ):
            continue

        bar_o = float(opens.iloc[i])
        bar_h = float(highs.iloc[i])
        bar_l = float(lows.iloc[i])
        bar_c = float(closes.iloc[i])
        bar_v = float(volumes.iloc[i])
        ema50_val = float(ema50.iloc[i])
        ema200_val = float(ema200.iloc[i])

        c1 = bool(k.iloc[i] > d.iloc[i])
        c2 = bool(rsi_main.iloc[i] > rsi_ma.iloc[i])
        c3 = bool(fisher.iloc[i] > fisher_trigger.iloc[i])
        c4 = bool(wt1.iloc[i] > wt2.iloc[i])
        c5 = bool(
            (smi.iloc[i] > smi_sig.iloc[i])
            and (smi.iloc[i] > smi_ema9.iloc[i])
            and (smi_sig.iloc[i] > smi_ema9.iloc[i])
        )
        buy_score = int(c1) + int(c2) + int(c3) + int(c4) + int(c5)

        prev_high_val = float(prev_high_s.iloc[i])
        broke_high = (
            (not np.isnan(prev_high_val))
            and (bar_c >= bar_o)
            and ((bar_c > prev_high_val) if close_break_only else (bar_h > prev_high_val))
        )

        body_size = abs(bar_c - bar_o)
        upper_wick = bar_h - max(bar_c, bar_o)
        wick_ok = (not use_wick_guard) or (upper_wick <= max(body_size, 1e-6) * max_wick_ratio)

        vol_sma_val = float(vol_sma_s.iloc[i])
        vol_ratio = (bar_v / vol_sma_val) if (not np.isnan(vol_sma_val) and vol_sma_val > 0) else 0.0
        vol_up = (not np.isnan(vol_sma_val)) and (vol_sma_val > 0) and (bar_v >= vol_sma_val * vol_mult)

        trend_ok = (not use_local_trend) or np.isnan(ema50_val) or (bar_c >= ema50_val)
        not_top_ok = (not use_anti_top) or (float(rsi_main.iloc[i]) < 75.0)

        is_confirmed = i < n - 1
        time_cond = (not confirm_on_close) or is_confirmed
        kipirti_spark = broke_high or vol_up
        can_enter = time_cond and kipirti_spark and wick_ok and (buy_score >= min_buy_score) and trend_ok and not_top_ok
        real_sell = bool(
            (smi.iloc[i] < smi_ema9.iloc[i])
            and (wt1.iloc[i] < wt2.iloc[i])
            and (fisher.iloc[i] < fisher_trigger.iloc[i])
        )

        entry_fired = False
        exit_trig = False
        exit_reason: str | None = None
        exit_price: float | None = None
        exit_pct: float | None = None

        if enter_next_bar:
            # Sinyal KAPANAN mumda oluşur -> giriş BİR SONRAKİ mumun açılışında yapılır
            if pending_entry and not in_pos:
                entry_fired = True
                in_pos = True
                early_be_hit = False
                tp1_hit = False
                tp1_locked_gain = 0.0
                entry_price = bar_o
                peak_price = bar_o
                entry_bar_idx = i
                tp1_level = entry_price * (1.0 + tp1_pct / 100.0)
                sl_level = entry_price * (1.0 - max_stop_pct / 100.0)
                pending_entry = False
            if not in_pos and can_enter:
                pending_entry = True
        elif not in_pos and can_enter:
            entry_fired = True
            in_pos = True
            early_be_hit = False
            tp1_hit = False
            tp1_locked_gain = 0.0
            entry_price = bar_c
            peak_price = bar_c
            entry_bar_idx = i
            tp1_level = entry_price * (1.0 + tp1_pct / 100.0)
            sl_level = entry_price * (1.0 - max_stop_pct / 100.0)

        if in_pos and entry_bar_idx is not None and (
            i > entry_bar_idx or (enter_next_bar and i == entry_bar_idx)
        ):
            assert entry_price is not None and tp1_level is not None and sl_level is not None
            peak_price = max(peak_price if peak_price is not None else bar_h, bar_h)

            if (
                use_early_be
                and not tp1_hit
                and not early_be_hit
                and bar_h >= entry_price * (1.0 + early_be_trig_pct / 100.0)
            ):
                early_be_hit = True
                sl_level = max(sl_level, entry_price * (1.0 + fee_buffer_pct / 100.0))

            if not tp1_hit and bar_h >= tp1_level:
                tp1_hit = True
                exec_tp1 = max(bar_o, tp1_level)
                tp1_locked_gain = ((exec_tp1 - entry_price) / entry_price) * 100.0
                sl_level = max(sl_level, entry_price * (1.0 + fee_buffer_pct / 100.0))

            if tp1_hit:
                trail_sl = peak_price * (1.0 - trail_dist_pct / 100.0)
                sl_level = max(sl_level, trail_sl)

            hard_stop_px = entry_price * (1.0 - hard_stop_pct / 100.0)
            hit_hard_stop = (not tp1_hit) and (not early_be_hit) and (bar_l <= hard_stop_px)
            hit_stop = ((not tp1_hit) and (not early_be_hit) and is_confirmed and (bar_c < sl_level)) or (
                (tp1_hit or early_be_hit) and (bar_l <= sl_level)
            )
            hit_sell = is_confirmed and real_sell and tp1_hit

            if hit_hard_stop or hit_stop:
                exit_trig = True
                exec_sl = hard_stop_px if hit_hard_stop else (sl_level if (tp1_hit or early_be_hit) else bar_c)
                runner_pct = ((exec_sl - entry_price) / entry_price) * 100.0
                final_pct = (
                    (tp1_locked_gain * 0.5 + runner_pct * 0.5)
                    if (tp1_hit and tp1_partial_close)
                    else runner_pct
                )
                total_trades += 1
                total_profit_pct += final_pct
                if final_pct > 0:
                    win_trades += 1
                exit_reason = (
                    "TRAILING KÂR (%50)"
                    if tp1_hit
                    else ("KÂR KİLİDİ" if early_be_hit else ("ACİL STOP" if hit_hard_stop else "STOP"))
                )
                exit_price = exec_sl
                exit_pct = final_pct
                in_pos = False
                early_be_hit = False
                tp1_hit = False
                tp1_locked_gain = 0.0
                entry_price = tp1_level = sl_level = peak_price = entry_bar_idx = None
            elif hit_sell:
                exit_trig = True
                runner_pct = ((bar_c - entry_price) / entry_price) * 100.0
                final_pct = (
                    (tp1_locked_gain * 0.5 + runner_pct * 0.5)
                    if (tp1_hit and tp1_partial_close)
                    else runner_pct
                )
                total_trades += 1
                total_profit_pct += final_pct
                if final_pct > 0:
                    win_trades += 1
                exit_reason = "TREND BİTTİ (KAPAT)"
                exit_price = bar_c
                exit_pct = final_pct
                in_pos = False
                early_be_hit = False
                tp1_hit = False
                tp1_locked_gain = 0.0
                entry_price = tp1_level = sl_level = peak_price = entry_bar_idx = None

        if i == n - 2:
            prev_real_sell = real_sell
            prev_entry_fired = entry_fired
        if i == n - 1:
            last_entry_fired = entry_fired
            last_exit_trig = exit_trig
            last_exit_reason = exit_reason
            last_exit_price = exit_price
            last_exit_pct = exit_pct
            last_c1, last_c2, last_c3, last_c4, last_c5 = c1, c2, c3, c4, c5
            last_trend_ok = trend_ok and not_top_ok
            last_first3 = c1 and c2 and c3 and trend_ok and not_top_ok
            last_all5 = last_first3 and c4 and c5
            last_buy_score = buy_score
            last_vol_ratio = round(vol_ratio, 2)
            last_real_sell = real_sell
            last_ema200_bull = bool(not np.isnan(ema200_val) and bar_c > ema200_val)
            last_ema200_bear = bool(not np.isnan(ema200_val) and bar_c < ema200_val)

    last_close = float(closes.iloc[-1])
    last_open = float(opens.iloc[-1])
    last_low = float(lows.iloc[-1])
    prev_bar_ts = int(open_times.iloc[-2]) if n >= 2 else 0
    prev_bar_c = float(closes.iloc[-2]) if n >= 2 else last_close
    live_tp1 = last_close * (1.0 + tp1_pct / 100.0)
    live_sl = last_close * (1.0 - max_stop_pct / 100.0)
    win_rate = (win_trades / total_trades) * 100.0 if total_trades > 0 else 0.0
    bar_span_ms = (
        int(open_times.iloc[-1] - open_times.iloc[-2])
        if n >= 2 and int(open_times.iloc[-1] - open_times.iloc[-2]) > 0
        else 24 * 3600 * 1000
    )
    bar_close_ts = (
        int(df_ohlcv["close_time"].iloc[-1])
        if "close_time" in df_ohlcv.columns
        else int(open_times.iloc[-1]) + bar_span_ms - 1
    )

    return SystemEvaluation(
        bar_open_time=int(open_times.iloc[-1]),
        price=last_close,
        cond1_buy=last_c1,
        cond2_buy=last_c2,
        cond3_buy=last_c3,
        cond4_buy=last_c4,
        cond5_buy=last_c5,
        trend_ok=last_trend_ok,
        first_three_buy=last_first3,
        all_five_buy=last_all5,
        green_trigger=last_entry_fired,
        orange_trigger=last_entry_fired,
        exit_trigger=last_exit_trig,
        exit_reason=last_exit_reason,
        exit_price=last_exit_price,
        exit_trade_pct=last_exit_pct,
        in_green_pos=in_pos,
        in_orange_pos=in_pos,
        be_locked=(tp1_hit or early_be_hit),
        entry_price=entry_price,
        tp_level=tp1_level,
        sl_level=sl_level,
        next_res=live_tp1,
        prev_sup=live_sl,
        total_trades=total_trades,
        win_trades=win_trades,
        win_rate=round(win_rate, 2),
        total_profit_pct=round(total_profit_pct, 2),
        bar_close_time=bar_close_ts,
        ema200_bull=last_ema200_bull,
        ema200_bear=last_ema200_bear,
        real_sell_cond=last_real_sell,
        prev_bar_open_time=prev_bar_ts,
        prev_bar_close=prev_bar_c,
        prev_bar_real_sell=prev_real_sell,
        prev_bar_orange_trigger=prev_entry_fired,
        bar_open=last_open,
        bar_low=last_low,
        has_lower_wick=bool(last_low < last_open),
        buy_score=last_buy_score,
        vol_ratio=last_vol_ratio,
    )


def check_1h_short_zone(
    df_1h: pd.DataFrame,
    df_4h: pd.DataFrame | None = None,
    df_1m: pd.DataFrame | None = None,
    ema_touch_buffer: float = 2.0,
    pivot_len: int = 7,
) -> tuple[bool, str]:
    """
    Stage 1 (HTF Wall + Red Candle Screening for Top Gainers):
    Never short a Top Gainer just because RSI/WT is overbought ('çok yükselmiş diye değil').
    Require:
      1) Price hit/wicked a real 1H or 4H Major Wall (1H EMA200, 4H EMA200, 1H Pivot Resistance,
         or 4H Pivot / Monthly Fib Resistance) and rejected back below it, AND
      2) Lit a red rejection candle on 1H (current 1H close < open, or previous 1H closed red
         and current price remains below that rejection high).
    """
    if len(df_1h) < 60:
        return False, ""

    opens_1h = df_1h["open"].astype(float).reset_index(drop=True)
    highs_1h = df_1h["high"].astype(float).reset_index(drop=True)
    lows_1h = df_1h["low"].astype(float).reset_index(drop=True)
    closes_1h = df_1h["close"].astype(float).reset_index(drop=True)

    curr_open = float(opens_1h.iloc[-1])
    curr_close = float(closes_1h.iloc[-1])
    prev_red_1h = len(df_1h) >= 2 and (
        float(closes_1h.iloc[-2]) < float(opens_1h.iloc[-2])
        and curr_close <= float(highs_1h.iloc[-2])
    )
    curr_red_1h = curr_close < curr_open
    if not (curr_red_1h or prev_red_1h):
        return False, ""

    ema200_1h = pine_ema(closes_1h, 200)
    piv_h_1h, _ = compute_pivots(highs_1h, lows_1h, left=pivot_len, right=pivot_len)
    valid_pivs_1h = [float(x) for x in piv_h_1h[~np.isnan(piv_h_1h)][-8:]]

    recent_high4_1h = float(highs_1h.iloc[-4:].max())
    ema200_1h_val = float(ema200_1h.iloc[-1])

    reasons: list[str] = []
    # 1) 1H EMA 200 Wall Rejection
    if (
        not np.isnan(ema200_1h_val)
        and ema200_1h_val * (1.0 - ema_touch_buffer / 100.0) <= recent_high4_1h <= ema200_1h_val * 1.035
        and curr_close < ema200_1h_val
    ):
        reasons.append("1S EMA200 Reddi")

    # 2) 1H Major Pivot Resistance Rejection
    for res_1h in reversed(valid_pivs_1h):
        if res_1h * 0.988 <= recent_high4_1h <= res_1h * 1.03 and curr_close < res_1h:
            reasons.append("1S Ana Direnç Reddi")
            break

    # 3) 4H EMA 200 & 4H Major Pivot / Monthly Fib Resistance Rejection
    if df_4h is not None and len(df_4h) >= 60:
        highs_4h = df_4h["high"].astype(float).reset_index(drop=True)
        lows_4h = df_4h["low"].astype(float).reset_index(drop=True)
        closes_4h = df_4h["close"].astype(float).reset_index(drop=True)
        ema200_4h = pine_ema(closes_4h, 200)
        ema200_4h_val = float(ema200_4h.iloc[-1])
        recent_high2_4h = float(highs_4h.iloc[-2:].max())

        if (
            not np.isnan(ema200_4h_val)
            and ema200_4h_val * (1.0 - ema_touch_buffer / 100.0) <= recent_high2_4h <= ema200_4h_val * 1.035
            and curr_close < ema200_4h_val
        ):
            reasons.append("4S EMA200 Reddi")

        piv_h_4h, _ = compute_pivots(highs_4h, lows_4h, left=pivot_len, right=pivot_len)
        levels_4h = [float(x) for x in piv_h_4h[~np.isnan(piv_h_4h)][-8:]]
        if df_1m is not None and not df_1m.empty and "open_time" in df_4h.columns:
            fp, fr1, fr2, _, _ = _monthly_fib_for_bar(int(df_4h["open_time"].iloc[-1]), df_1m)
            for fl in (fp, fr1, fr2):
                if fl is not None:
                    levels_4h.append(float(fl))

        for res_4h in reversed(levels_4h):
            if res_4h * 0.988 <= recent_high2_4h <= res_4h * 1.03 and curr_close < res_4h:
                reasons.append("4S Ana Direnç Reddi")
                break

    if reasons:
        candle_tag = "1S Kırmızı Mum" if curr_red_1h else "1S Red Mumu Onayı"
        return True, f"{' + '.join(reasons)} ({candle_tag})"
    return False, ""


def evaluate_short_15m_system(
    df_15m: pd.DataFrame,
    in_1h_zone: bool = True,
    htf_reason: str = "",
    ema_len: int = 200,
    ema_touch_buffer: float = 2.5,
    max_stop_pct: float = 1.5,
    be_trigger_pct: float = 1.5,
) -> ShortPeakEvaluation | None:
    """
    Pine Script v5 'Kripto Erken Tepe & EMA200 Reddi SHORT (1S & 15dk)' state machine on 15m.
    - Fires `early_fired` on the very first reversal label (ERKEN SHORT / direct KESİN SHORT).
    - Tracks TP (-4.5%), SL (min(recentHigh4*1.002, +max_stop_pct%)), BE lock (+1.5% -> +0.4%),
      and confirmed-bar `KAPAT (Dönüş)` (`smi > smiEma9 and wt1 > wt2` on closed 15m bar).
    """
    if len(df_15m) < 60:
        return None

    opens = df_15m["open"].astype(float).reset_index(drop=True)
    highs = df_15m["high"].astype(float).reset_index(drop=True)
    lows = df_15m["low"].astype(float).reset_index(drop=True)
    closes = df_15m["close"].astype(float).reset_index(drop=True)
    open_times = df_15m["open_time"].astype("int64").reset_index(drop=True)

    k, d = stochastic_rsi(closes, smooth_k=3, smooth_d=3, rsi_length=14, stoch_length=14)
    rsi_main = wilder_rsi(closes, length=14)
    rsi_ma = rsi_main.rolling(window=14, min_periods=14).mean()
    fisher, fisher_trigger = fisher_transform(highs, lows, length=9)
    wt1, wt2 = wavetrend(highs, lows, closes, n1=10, n2=21)
    smi, smi_sig, smi_ema9 = stochastic_momentum_index(
        highs, lows, closes, k_len=10, d_len=3, ema_len=3, ema9_len=9
    )
    ema200 = pine_ema(closes, ema_len)

    high4_s = highs.rolling(window=4, min_periods=1).max()
    rsi5_s = rsi_main.rolling(window=5, min_periods=1).max()
    wt5_s = wt1.rolling(window=5, min_periods=1).max()

    in_short_pos = False
    in_full_short_pos = False
    be_locked = False
    entry_price: float | None = None
    tp_level: float | None = None
    sl_level: float | None = None
    entry_bar_idx: int | None = None

    last_c1 = last_c2 = last_c3 = last_c4 = last_c5 = False
    last_ema_rej = last_peak_rej = False
    last_early_cond = last_full_cond = False
    last_early_fired = last_full_fired = False

    n = len(df_15m)
    for i in range(n):
        if any(
            np.isnan(x)
            for x in (
                k.iloc[i],
                d.iloc[i],
                rsi_main.iloc[i],
                rsi_ma.iloc[i],
                wt1.iloc[i],
                wt2.iloc[i],
                smi.iloc[i],
                smi_sig.iloc[i],
                smi_ema9.iloc[i],
            )
        ):
            continue

        c1 = bool(k.iloc[i] < d.iloc[i])
        c2 = bool(rsi_main.iloc[i] < rsi_ma.iloc[i])
        c3 = bool(fisher.iloc[i] < fisher_trigger.iloc[i])
        c4 = bool(wt1.iloc[i] < wt2.iloc[i])
        c5 = bool((smi.iloc[i] < smi_sig.iloc[i]) and (smi.iloc[i] < smi_ema9.iloc[i]))

        bar_o = float(opens.iloc[i])
        bar_h = float(highs.iloc[i])
        bar_l = float(lows.iloc[i])
        bar_c = float(closes.iloc[i])
        rh4 = float(high4_s.iloc[i])
        ema_val = float(ema200.iloc[i])

        ema_reject = (
            not np.isnan(ema_val)
            and (rh4 >= ema_val * (1.0 - ema_touch_buffer / 100.0))
            and (bar_c < ema_val)
        )
        max_r5 = float(rsi5_s.iloc[i])
        max_w5 = float(wt5_s.iloc[i])
        peak_reject = (not np.isnan(max_r5) and max_r5 >= 68.0) or (
            not np.isnan(max_w5) and max_w5 >= 40.0
        )

        # On live bar (i == n - 1), also require 15m candle to be red (close < open) so we never short into a green push
        red_ok = True if i < n - 1 else (bar_c < bar_o)
        early_cond = c1 and c2 and c3 and (ema_reject or peak_reject) and red_ok
        full_cond = early_cond and c4 and c5

        early_fired = False
        full_fired = False

        if early_cond and not in_short_pos:
            in_short_pos = True
            early_fired = True
            be_locked = False
            entry_price = bar_c
            entry_bar_idx = i
            sl_level = min(rh4 * 1.002, entry_price * (1.0 + max_stop_pct / 100.0))
            tp_level = entry_price * 0.955

        if full_cond and not in_full_short_pos:
            in_full_short_pos = True
            in_short_pos = True
            full_fired = True
            be_locked = False
            if entry_price is None:
                entry_price = bar_c
                entry_bar_idx = i
                sl_level = min(rh4 * 1.002, entry_price * (1.0 + max_stop_pct / 100.0))
                tp_level = entry_price * 0.955

        if in_short_pos and entry_bar_idx is not None and i > entry_bar_idx:
            assert entry_price is not None and tp_level is not None and sl_level is not None
            if not be_locked and bar_l <= entry_price * (1.0 - be_trigger_pct / 100.0):
                be_locked = True
                sl_level = entry_price * 0.996

            hit_stop = bar_h >= sl_level
            hit_tp = bar_l <= tp_level
            is_confirmed = i < n - 1
            hit_cover = (
                is_confirmed
                and bool(smi.iloc[i] > smi_ema9.iloc[i])
                and bool(wt1.iloc[i] > wt2.iloc[i])
            )
            if hit_tp or hit_stop or hit_cover:
                in_short_pos = False
                in_full_short_pos = False
                be_locked = False
                entry_price = None
                tp_level = None
                sl_level = None
                entry_bar_idx = None

        if i == n - 1:
            last_c1, last_c2, last_c3, last_c4, last_c5 = c1, c2, c3, c4, c5
            last_ema_rej = ema_reject
            last_peak_rej = peak_reject
            last_early_cond = early_cond
            last_full_cond = full_cond
            last_early_fired = early_fired
            last_full_fired = full_fired

    prev_idx = n - 2
    prev_bar_ts = int(open_times.iloc[prev_idx])
    cover_prev = bool(
        not np.isnan(smi.iloc[prev_idx])
        and not np.isnan(smi_ema9.iloc[prev_idx])
        and not np.isnan(wt1.iloc[prev_idx])
        and not np.isnan(wt2.iloc[prev_idx])
        and (smi.iloc[prev_idx] > smi_ema9.iloc[prev_idx])
        and (wt1.iloc[prev_idx] > wt2.iloc[prev_idx])
    )
    bar_close_ts = (
        int(df_15m["close_time"].iloc[-1])
        if "close_time" in df_15m.columns
        else int(open_times.iloc[-1]) + 15 * 60 * 1000 - 1
    )
    last_close = float(closes.iloc[-1])
    last_rh4 = float(high4_s.iloc[-1])
    last_ema = float(ema200.iloc[-1]) if not np.isnan(ema200.iloc[-1]) else last_close

    eff_sl = (
        sl_level
        if sl_level is not None
        else min(last_rh4 * 1.002, last_close * (1.0 + max_stop_pct / 100.0))
    )
    eff_tp = tp_level if tp_level is not None else last_close * 0.955

    return ShortPeakEvaluation(
        bar_open_time=int(open_times.iloc[-1]),
        bar_close_time=bar_close_ts,
        prev_bar_open_time=prev_bar_ts,
        price=last_close,
        ema200=last_ema,
        recent_high4=last_rh4,
        cond1_dn=last_c1,
        cond2_dn=last_c2,
        cond3_dn=last_c3,
        cond4_dn=last_c4,
        cond5_dn=last_c5,
        ema200_reject=last_ema_rej,
        sharp_peak_reject=last_peak_rej,
        early_short_cond=last_early_cond,
        full_short_cond=last_full_cond,
        early_fired=last_early_fired,
        full_fired=last_full_fired,
        in_short_pos=in_short_pos,
        in_full_short_pos=in_full_short_pos,
        be_locked=be_locked,
        entry_price=entry_price,
        tp_level=eff_tp,
        sl_level=eff_sl,
        cover_confirmed_prev_bar=cover_prev,
        in_1h_zone=in_1h_zone,
        htf_reason=htf_reason,
    )


def _target_res_1h_15m(
    price: float,
    last_res: float | None,
    fib_p: float | None,
    fib_r1: float | None,
    fib_r2: float | None,
    h20: float,
    min_tp_pct: float,
) -> float:
    min_tp = price * (1.0 + min_tp_pct / 100.0)
    if last_res is not None and last_res >= min_tp:
        return last_res
    if fib_p is not None and fib_p >= min_tp:
        return fib_p
    if fib_r1 is not None and fib_r1 >= min_tp:
        return fib_r1
    if fib_r2 is not None and fib_r2 >= min_tp:
        return fib_r2
    if h20 >= min_tp:
        return h20
    return price * (1.0 + (min_tp_pct * 1.5) / 100.0)


def _dynamic_stop_1h_15m(
    price: float,
    last_sup: float | None,
    fib_s1: float | None,
    active_stop_pct: float,
) -> float:
    max_stop_floor = price * (1.0 - active_stop_pct / 100.0)
    min_safe_zone = price * (1.0 - (active_stop_pct * 0.55) / 100.0)
    if last_sup is not None and max_stop_floor <= last_sup <= min_safe_zone:
        return last_sup
    if fib_s1 is not None and max_stop_floor <= fib_s1 <= min_safe_zone:
        return fib_s1
    return max_stop_floor


def evaluate_1h_15m_system(
    df_ltf: pd.DataFrame,
    df_trend: pd.DataFrame,
    df_pivot: pd.DataFrame,
    timeframe: str = "1h",
    pivot_len: int = 6,
    use_trend_filter: bool = True,
    fee_buffer_pct: float = 0.20,
) -> SystemEvaluation | None:
    """
    Pine Script v5 'Kripto 1S & 15dk Optimize - 5'li Kademeli Sistem'.
    - 1h: stop=2.20%, be=2.00%, min_tp=2.40%, trend=4h EMA50, pivot=1d Fib
    - 15m: stop=1.50%, be=1.20%, min_tp=1.40%, trend=1h EMA50, pivot=4h Fib
    """
    if len(df_ltf) < 60 or len(df_trend) < 55:
        return None

    is15m = timeframe == "15m"
    is1h = timeframe == "1h"
    active_stop_pct = 1.50 if is15m else (2.20 if is1h else 2.50)
    active_be_pct = 1.20 if is15m else (2.00 if is1h else 2.20)
    min_tp_pct = 1.40 if is15m else (2.40 if is1h else 2.80)
    ltf_ms = (15 if is15m else (45 if timeframe == "45m" else 60)) * 60 * 1000

    opens = df_ltf["open"].astype(float).reset_index(drop=True)
    highs = df_ltf["high"].astype(float).reset_index(drop=True)
    lows = df_ltf["low"].astype(float).reset_index(drop=True)
    closes = df_ltf["close"].astype(float).reset_index(drop=True)
    open_times = df_ltf["open_time"].astype("int64").reset_index(drop=True)

    # HTF Trend EMA(50)
    dft = df_trend.sort_values("open_time").reset_index(drop=True)
    ema50_htf = pine_ema(dft["close"].astype(float), 50)
    tr_open_times = dft["open_time"].astype("int64").to_numpy()
    tr_ema_arr = ema50_htf.to_numpy(dtype=float)

    # HTF Fib Pivots (previous closed HTF bar)
    dfp = df_pivot.sort_values("open_time").reset_index(drop=True) if not df_pivot.empty else df_pivot
    pv_close_times = dfp["close_time"].astype("int64").to_numpy() if not dfp.empty else np.array([], dtype="int64")
    pv_h_arr = dfp["high"].astype(float).to_numpy() if not dfp.empty else np.array([], dtype=float)
    pv_l_arr = dfp["low"].astype(float).to_numpy() if not dfp.empty else np.array([], dtype=float)
    pv_c_arr = dfp["close"].astype(float).to_numpy() if not dfp.empty else np.array([], dtype=float)

    # 1. Stoch RSI (3, 3, 14, 14)
    k, d = stochastic_rsi(closes, smooth_k=3, smooth_d=3, rsi_length=14, stoch_length=14)
    # 2. RSI (14) + MA (14)
    rsi_main = wilder_rsi(closes, length=14)
    rsi_ma = rsi_main.rolling(window=14, min_periods=14).mean()
    # 3. Fisher (9)
    fisher, fisher_trigger = fisher_transform(highs, lows, length=9)
    # 4. WaveTrend (10, 21)
    wt1, wt2 = wavetrend(highs, lows, closes, n1=10, n2=21)
    # 5. Stoch MI (10, 3, 3) + EMA 9
    smi, smi_sig, smi_ema9 = stochastic_momentum_index(
        highs, lows, closes, k_len=10, d_len=3, ema_len=3, ema9_len=9
    )

    piv_h, piv_l = compute_pivots(highs, lows, left=pivot_len, right=pivot_len)
    h20_s = highs.rolling(window=20, min_periods=1).max()

    in_green_pos = False
    in_orange_pos = False
    be_locked = False
    entry_price: float | None = None
    tp_level: float | None = None
    sl_level: float | None = None
    total_trades = 0
    win_trades = 0
    total_profit_pct = 0.0

    last_res: float | None = None
    last_sup: float | None = None

    n = len(df_ltf)
    last_green_trig = False
    last_orange_trig = False
    last_exit_trig = False
    last_exit_reason: str | None = None
    last_exit_price: float | None = None
    last_exit_pct: float | None = None
    last_c1 = last_c2 = last_c3 = last_c4 = last_c5 = False
    last_trend_ok = True
    last_first3 = last_all5 = False
    last_fib_p = last_fib_r1 = last_fib_r2 = last_fib_s1 = None

    for i in range(n):
        if not np.isnan(piv_h[i]):
            last_res = float(piv_h[i])
        if not np.isnan(piv_l[i]):
            last_sup = float(piv_l[i])

        if any(
            np.isnan(x)
            for x in (
                k.iloc[i],
                d.iloc[i],
                rsi_main.iloc[i],
                rsi_ma.iloc[i],
                wt1.iloc[i],
                wt2.iloc[i],
                smi.iloc[i],
                smi_sig.iloc[i],
                smi_ema9.iloc[i],
            )
        ):
            continue

        bar_o = float(opens.iloc[i])
        bar_h = float(highs.iloc[i])
        bar_c = float(closes.iloc[i])
        bar_ts = int(open_times.iloc[i])

        # HTF Trend EMA(50) with lookahead_off (latest HTF bar <= bar close)
        bar_end_ts = bar_ts + ltf_ms - 1
        idx_tr = int(np.searchsorted(tr_open_times, bar_end_ts, side="right")) - 1
        ema50_val = float(tr_ema_arr[idx_tr]) if idx_tr >= 0 else np.nan
        cond_trend = (
            True
            if (not use_trend_filter or np.isnan(ema50_val))
            else (bar_c >= ema50_val)
        )

        # Previous closed HTF Pivot bar
        closed_idx = int(np.searchsorted(pv_close_times, bar_ts, side="left")) - 1
        if closed_idx >= 0:
            ph = pv_h_arr[closed_idx]
            pl = pv_l_arr[closed_idx]
            pc = pv_c_arr[closed_idx]
            fib_p = (ph + pl + pc) / 3.0
            fib_r1 = fib_p + 0.382 * (ph - pl)
            fib_r2 = fib_p + 0.618 * (ph - pl)
            fib_s1 = fib_p - 0.382 * (ph - pl)
        else:
            fib_p = fib_r1 = fib_r2 = fib_s1 = None

        c1 = bool(k.iloc[i] > d.iloc[i])
        c2 = bool(rsi_main.iloc[i] > rsi_ma.iloc[i])
        c3 = bool(fisher.iloc[i] > fisher_trigger.iloc[i])
        c4 = bool(wt1.iloc[i] > wt2.iloc[i])
        c5 = bool(
            (smi.iloc[i] > smi_sig.iloc[i])
            and (smi.iloc[i] > smi_ema9.iloc[i])
            and (smi_sig.iloc[i] > smi_ema9.iloc[i])
        )

        first3 = c1 and c2 and c3 and cond_trend
        all5 = first3 and c4 and c5
        real_sell = bool(
            (smi.iloc[i] < smi_ema9.iloc[i])
            or ((wt1.iloc[i] < wt2.iloc[i]) and (fisher.iloc[i] < fisher_trigger.iloc[i]))
        )

        exec_price = bar_c if i == n - 1 else (bar_o + bar_h) / 2.0
        h20 = float(h20_s.iloc[i])

        green_trig = False
        orange_trig = False
        exit_trig = False
        exit_reason: str | None = None
        exit_price: float | None = None
        exit_pct: float | None = None

        if first3 and not in_green_pos:
            green_trig = True
            in_green_pos = True
            be_locked = False
            if entry_price is None:
                entry_price = exec_price
                tp_level = _target_res_1h_15m(
                    entry_price, last_res, fib_p, fib_r1, fib_r2, h20, min_tp_pct
                )
                sl_level = _dynamic_stop_1h_15m(
                    entry_price, last_sup, fib_s1, active_stop_pct
                )

        if all5 and not in_orange_pos:
            orange_trig = True
            in_orange_pos = True
            in_green_pos = True
            be_locked = False
            if entry_price is None:
                entry_price = exec_price
                tp_level = _target_res_1h_15m(
                    entry_price, last_res, fib_p, fib_r1, fib_r2, h20, min_tp_pct
                )
                sl_level = _dynamic_stop_1h_15m(
                    entry_price, last_sup, fib_s1, active_stop_pct
                )

        any_pos = in_green_pos or in_orange_pos
        if any_pos and not green_trig and not orange_trig:
            assert entry_price is not None and tp_level is not None and sl_level is not None
            if not be_locked and bar_h >= entry_price * (1.0 + active_be_pct / 100.0):
                be_locked = True
                sl_level = entry_price * (1.0 + fee_buffer_pct / 100.0)

            hit_stop = bar_c < sl_level
            hit_tp = bar_h >= tp_level

            if hit_tp:
                exit_trig = True
                exec_tp = max(bar_o, tp_level)
                trade_pct = ((exec_tp - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "KÂR AL (Direnç)"
                exit_price = exec_tp
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None
            elif hit_stop:
                exit_trig = True
                exec_sl = sl_level if be_locked else bar_c
                trade_pct = ((exec_sl - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT (Kâr Kilidi)" if be_locked else "STOP"
                exit_price = exec_sl
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None
            elif real_sell:
                exit_trig = True
                trade_pct = ((bar_c - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT"
                exit_price = bar_c
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None

        if i == n - 1:
            last_green_trig = green_trig
            last_orange_trig = orange_trig
            last_exit_trig = exit_trig
            last_exit_reason = exit_reason
            last_exit_price = exit_price
            last_exit_pct = exit_pct
            last_c1, last_c2, last_c3, last_c4, last_c5 = c1, c2, c3, c4, c5
            last_trend_ok = cond_trend
            last_first3, last_all5 = first3, all5
            last_fib_p, last_fib_r1, last_fib_r2, last_fib_s1 = (
                fib_p,
                fib_r1,
                fib_r2,
                fib_s1,
            )

    last_close = float(closes.iloc[-1])
    next_res = (
        tp_level
        if tp_level is not None
        else _target_res_1h_15m(
            last_close,
            last_res,
            last_fib_p,
            last_fib_r1,
            last_fib_r2,
            float(h20_s.iloc[-1]),
            min_tp_pct,
        )
    )
    prev_sup = (
        sl_level
        if sl_level is not None
        else _dynamic_stop_1h_15m(last_close, last_sup, last_fib_s1, active_stop_pct)
    )
    win_rate = (win_trades / total_trades) * 100.0 if total_trades > 0 else 0.0

    return SystemEvaluation(
        bar_open_time=int(open_times.iloc[-1]),
        price=last_close,
        cond1_buy=last_c1,
        cond2_buy=last_c2,
        cond3_buy=last_c3,
        cond4_buy=last_c4,
        cond5_buy=last_c5,
        trend_ok=last_trend_ok,
        first_three_buy=last_first3,
        all_five_buy=last_all5,
        green_trigger=last_green_trig,
        orange_trigger=last_orange_trig,
        exit_trigger=last_exit_trig,
        exit_reason=last_exit_reason,
        exit_price=last_exit_price,
        exit_trade_pct=last_exit_pct,
        in_green_pos=in_green_pos,
        in_orange_pos=in_orange_pos,
        be_locked=be_locked,
        entry_price=entry_price,
        tp_level=tp_level,
        sl_level=sl_level,
        next_res=next_res,
        prev_sup=prev_sup,
        total_trades=total_trades,
        win_trades=win_trades,
        win_rate=round(win_rate, 2),
        total_profit_pct=round(total_profit_pct, 2),
    )


def _target_res_1h_15m(
    price: float,
    last_res: float | None,
    fib_p: float | None,
    fib_r1: float | None,
    fib_r2: float | None,
    h20: float,
    min_tp_pct: float,
) -> float:
    min_tp = price * (1.0 + min_tp_pct / 100.0)
    if last_res is not None and last_res >= min_tp:
        return last_res
    if fib_p is not None and fib_p >= min_tp:
        return fib_p
    if fib_r1 is not None and fib_r1 >= min_tp:
        return fib_r1
    if fib_r2 is not None and fib_r2 >= min_tp:
        return fib_r2
    if h20 >= min_tp:
        return h20
    return price * (1.0 + (min_tp_pct * 1.5) / 100.0)


def _dynamic_stop_1h_15m(
    price: float,
    last_sup: float | None,
    fib_s1: float | None,
    active_stop_pct: float,
) -> float:
    max_stop_floor = price * (1.0 - active_stop_pct / 100.0)
    min_safe_zone = price * (1.0 - (active_stop_pct * 0.55) / 100.0)
    if last_sup is not None and max_stop_floor <= last_sup <= min_safe_zone:
        return last_sup
    if fib_s1 is not None and max_stop_floor <= fib_s1 <= min_safe_zone:
        return fib_s1
    return max_stop_floor


def evaluate_1h_15m_system(
    df_ltf: pd.DataFrame,
    df_trend: pd.DataFrame,
    df_pivot: pd.DataFrame,
    timeframe: str = "1h",
    pivot_len: int = 6,
    use_trend_filter: bool = True,
    fee_buffer_pct: float = 0.20,
) -> SystemEvaluation | None:
    """
    Pine Script v5 'Kripto 1S & 15dk Optimize - 5'li Kademeli Sistem'.
    - 1h: stop=2.20%, be=2.00%, min_tp=2.40%, trend=4h EMA50, pivot=1d Fib
    - 15m: stop=1.50%, be=1.20%, min_tp=1.40%, trend=1h EMA50, pivot=4h Fib
    """
    if len(df_ltf) < 60 or len(df_trend) < 55:
        return None

    is15m = timeframe == "15m"
    is1h = timeframe == "1h"
    active_stop_pct = 1.50 if is15m else (2.20 if is1h else 2.50)
    active_be_pct = 1.20 if is15m else (2.00 if is1h else 2.20)
    min_tp_pct = 1.40 if is15m else (2.40 if is1h else 2.80)
    ltf_ms = (15 if is15m else (45 if timeframe == "45m" else 60)) * 60 * 1000

    opens = df_ltf["open"].astype(float).reset_index(drop=True)
    highs = df_ltf["high"].astype(float).reset_index(drop=True)
    lows = df_ltf["low"].astype(float).reset_index(drop=True)
    closes = df_ltf["close"].astype(float).reset_index(drop=True)
    open_times = df_ltf["open_time"].astype("int64").reset_index(drop=True)

    # HTF Trend EMA(50)
    dft = df_trend.sort_values("open_time").reset_index(drop=True)
    ema50_htf = pine_ema(dft["close"].astype(float), 50)
    tr_open_times = dft["open_time"].astype("int64").to_numpy()
    tr_ema_arr = ema50_htf.to_numpy(dtype=float)

    # HTF Fib Pivots (previous closed HTF bar)
    dfp = df_pivot.sort_values("open_time").reset_index(drop=True) if not df_pivot.empty else df_pivot
    pv_close_times = dfp["close_time"].astype("int64").to_numpy() if not dfp.empty else np.array([], dtype="int64")
    pv_h_arr = dfp["high"].astype(float).to_numpy() if not dfp.empty else np.array([], dtype=float)
    pv_l_arr = dfp["low"].astype(float).to_numpy() if not dfp.empty else np.array([], dtype=float)
    pv_c_arr = dfp["close"].astype(float).to_numpy() if not dfp.empty else np.array([], dtype=float)

    # 1. Stoch RSI (3, 3, 14, 14)
    k, d = stochastic_rsi(closes, smooth_k=3, smooth_d=3, rsi_length=14, stoch_length=14)
    # 2. RSI (14) + MA (14)
    rsi_main = wilder_rsi(closes, length=14)
    rsi_ma = rsi_main.rolling(window=14, min_periods=14).mean()
    # 3. Fisher (9)
    fisher, fisher_trigger = fisher_transform(highs, lows, length=9)
    # 4. WaveTrend (10, 21)
    wt1, wt2 = wavetrend(highs, lows, closes, n1=10, n2=21)
    # 5. Stoch MI (10, 3, 3) + EMA 9
    smi, smi_sig, smi_ema9 = stochastic_momentum_index(
        highs, lows, closes, k_len=10, d_len=3, ema_len=3, ema9_len=9
    )

    piv_h, piv_l = compute_pivots(highs, lows, left=pivot_len, right=pivot_len)
    h20_s = highs.rolling(window=20, min_periods=1).max()

    in_green_pos = False
    in_orange_pos = False
    be_locked = False
    entry_price: float | None = None
    tp_level: float | None = None
    sl_level: float | None = None
    total_trades = 0
    win_trades = 0
    total_profit_pct = 0.0

    last_res: float | None = None
    last_sup: float | None = None

    n = len(df_ltf)
    last_green_trig = False
    last_orange_trig = False
    last_exit_trig = False
    last_exit_reason: str | None = None
    last_exit_price: float | None = None
    last_exit_pct: float | None = None
    last_c1 = last_c2 = last_c3 = last_c4 = last_c5 = False
    last_trend_ok = True
    last_first3 = last_all5 = False
    last_fib_p = last_fib_r1 = last_fib_r2 = last_fib_s1 = None

    for i in range(n):
        if not np.isnan(piv_h[i]):
            last_res = float(piv_h[i])
        if not np.isnan(piv_l[i]):
            last_sup = float(piv_l[i])

        if any(
            np.isnan(x)
            for x in (
                k.iloc[i],
                d.iloc[i],
                rsi_main.iloc[i],
                rsi_ma.iloc[i],
                wt1.iloc[i],
                wt2.iloc[i],
                smi.iloc[i],
                smi_sig.iloc[i],
                smi_ema9.iloc[i],
            )
        ):
            continue

        bar_o = float(opens.iloc[i])
        bar_h = float(highs.iloc[i])
        bar_c = float(closes.iloc[i])
        bar_ts = int(open_times.iloc[i])

        # HTF Trend EMA(50) with lookahead_off (latest HTF bar <= bar close)
        bar_end_ts = bar_ts + ltf_ms - 1
        idx_tr = int(np.searchsorted(tr_open_times, bar_end_ts, side="right")) - 1
        ema50_val = float(tr_ema_arr[idx_tr]) if idx_tr >= 0 else np.nan
        cond_trend = (
            True
            if (not use_trend_filter or np.isnan(ema50_val))
            else (bar_c >= ema50_val)
        )

        # Previous closed HTF Pivot bar
        closed_idx = int(np.searchsorted(pv_close_times, bar_ts, side="left")) - 1
        if closed_idx >= 0:
            ph = pv_h_arr[closed_idx]
            pl = pv_l_arr[closed_idx]
            pc = pv_c_arr[closed_idx]
            fib_p = (ph + pl + pc) / 3.0
            fib_r1 = fib_p + 0.382 * (ph - pl)
            fib_r2 = fib_p + 0.618 * (ph - pl)
            fib_s1 = fib_p - 0.382 * (ph - pl)
        else:
            fib_p = fib_r1 = fib_r2 = fib_s1 = None

        c1 = bool(k.iloc[i] > d.iloc[i])
        c2 = bool(rsi_main.iloc[i] > rsi_ma.iloc[i])
        c3 = bool(fisher.iloc[i] > fisher_trigger.iloc[i])
        c4 = bool(wt1.iloc[i] > wt2.iloc[i])
        c5 = bool(
            (smi.iloc[i] > smi_sig.iloc[i])
            and (smi.iloc[i] > smi_ema9.iloc[i])
            and (smi_sig.iloc[i] > smi_ema9.iloc[i])
        )

        first3 = c1 and c2 and c3 and cond_trend
        all5 = first3 and c4 and c5
        real_sell = bool(
            (smi.iloc[i] < smi_ema9.iloc[i])
            or ((wt1.iloc[i] < wt2.iloc[i]) and (fisher.iloc[i] < fisher_trigger.iloc[i]))
        )

        exec_price = bar_c if i == n - 1 else (bar_o + bar_h) / 2.0
        h20 = float(h20_s.iloc[i])

        green_trig = False
        orange_trig = False
        exit_trig = False
        exit_reason: str | None = None
        exit_price: float | None = None
        exit_pct: float | None = None

        if first3 and not in_green_pos:
            green_trig = True
            in_green_pos = True
            be_locked = False
            if entry_price is None:
                entry_price = exec_price
                tp_level = _target_res_1h_15m(
                    entry_price, last_res, fib_p, fib_r1, fib_r2, h20, min_tp_pct
                )
                sl_level = _dynamic_stop_1h_15m(
                    entry_price, last_sup, fib_s1, active_stop_pct
                )

        if all5 and not in_orange_pos:
            orange_trig = True
            in_orange_pos = True
            in_green_pos = True
            be_locked = False
            if entry_price is None:
                entry_price = exec_price
                tp_level = _target_res_1h_15m(
                    entry_price, last_res, fib_p, fib_r1, fib_r2, h20, min_tp_pct
                )
                sl_level = _dynamic_stop_1h_15m(
                    entry_price, last_sup, fib_s1, active_stop_pct
                )

        any_pos = in_green_pos or in_orange_pos
        if any_pos and not green_trig and not orange_trig:
            assert entry_price is not None and tp_level is not None and sl_level is not None
            if not be_locked and bar_h >= entry_price * (1.0 + active_be_pct / 100.0):
                be_locked = True
                sl_level = entry_price * (1.0 + fee_buffer_pct / 100.0)

            hit_stop = bar_c < sl_level
            hit_tp = bar_h >= tp_level

            if hit_tp:
                exit_trig = True
                exec_tp = max(bar_o, tp_level)
                trade_pct = ((exec_tp - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "KÂR AL (Direnç)"
                exit_price = exec_tp
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None
            elif hit_stop:
                exit_trig = True
                exec_sl = sl_level if be_locked else bar_c
                trade_pct = ((exec_sl - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT (Kâr Kilidi)" if be_locked else "STOP"
                exit_price = exec_sl
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None
            elif real_sell:
                exit_trig = True
                trade_pct = ((bar_c - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT"
                exit_price = bar_c
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None

        if i == n - 1:
            last_green_trig = green_trig
            last_orange_trig = orange_trig
            last_exit_trig = exit_trig
            last_exit_reason = exit_reason
            last_exit_price = exit_price
            last_exit_pct = exit_pct
            last_c1, last_c2, last_c3, last_c4, last_c5 = c1, c2, c3, c4, c5
            last_trend_ok = cond_trend
            last_first3, last_all5 = first3, all5
            last_fib_p, last_fib_r1, last_fib_r2, last_fib_s1 = (
                fib_p,
                fib_r1,
                fib_r2,
                fib_s1,
            )

    last_close = float(closes.iloc[-1])
    next_res = (
        tp_level
        if tp_level is not None
        else _target_res_1h_15m(
            last_close,
            last_res,
            last_fib_p,
            last_fib_r1,
            last_fib_r2,
            float(h20_s.iloc[-1]),
            min_tp_pct,
        )
    )
    prev_sup = (
        sl_level
        if sl_level is not None
        else _dynamic_stop_1h_15m(last_close, last_sup, last_fib_s1, active_stop_pct)
    )
    win_rate = (win_trades / total_trades) * 100.0 if total_trades > 0 else 0.0

    return SystemEvaluation(
        bar_open_time=int(open_times.iloc[-1]),
        price=last_close,
        cond1_buy=last_c1,
        cond2_buy=last_c2,
        cond3_buy=last_c3,
        cond4_buy=last_c4,
        cond5_buy=last_c5,
        trend_ok=last_trend_ok,
        first_three_buy=last_first3,
        all_five_buy=last_all5,
        green_trigger=last_green_trig,
        orange_trigger=last_orange_trig,
        exit_trigger=last_exit_trig,
        exit_reason=last_exit_reason,
        exit_price=last_exit_price,
        exit_trade_pct=last_exit_pct,
        in_green_pos=in_green_pos,
        in_orange_pos=in_orange_pos,
        be_locked=be_locked,
        entry_price=entry_price,
        tp_level=tp_level,
        sl_level=sl_level,
        next_res=next_res,
        prev_sup=prev_sup,
        total_trades=total_trades,
        win_trades=win_trades,
        win_rate=round(win_rate, 2),
        total_profit_pct=round(total_profit_pct, 2),
    )


_45M_MS = 45 * 60 * 1000


def resample_15m_to_45m(df_15m: pd.DataFrame) -> pd.DataFrame:
    """Resample 15m OHLCV candles into 45m candles aligned to 45m UTC boundaries."""
    if df_15m.empty:
        return df_15m.copy()

    df = df_15m.sort_values("open_time").reset_index(drop=True).copy()
    df["_bucket"] = (df["open_time"].astype("int64") // _45M_MS) * _45M_MS
    grouped = (
        df.groupby("_bucket", sort=True, as_index=False)
        .agg(
            open_time=("open_time", "first"),
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
            close_time=("close_time", "last"),
        )
        .drop(columns=["_bucket"])
    )
    return grouped


_4H_MS = 4 * 3600 * 1000


def resample_1h_to_4h(df_1h: pd.DataFrame) -> pd.DataFrame:
    """Resample 1h OHLCV candles into 4h candles aligned to 4h UTC boundaries."""
    if df_1h.empty:
        return df_1h.copy()

    df = df_1h.sort_values("open_time").reset_index(drop=True).copy()
    df["_bucket"] = (df["open_time"].astype("int64") // _4H_MS) * _4H_MS
    grouped = df.groupby("_bucket", sort=True, as_index=False).agg(
        open_time=("open_time", "first"),
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
        close_time=("close_time", "last"),
    )
    grouped["open_time"] = grouped["_bucket"].astype("int64")
    grouped["close_time"] = grouped["_bucket"].astype("int64") + _4H_MS - 1
    return grouped.drop(columns=["_bucket"])


def _scalp_res_45m(
    price: float,
    last_res: float | None,
    fib_p: float | None,
    fib_r1: float | None,
    h12: float,
    min_tp_pct: float = 0.45,
) -> float:
    min_tp = price * (1.0 + min_tp_pct / 100.0)
    max_tp = price * 1.025
    if last_res is not None and min_tp <= last_res <= max_tp:
        return last_res
    if fib_p is not None and min_tp <= fib_p <= max_tp:
        return fib_p
    if fib_r1 is not None and min_tp <= fib_r1 <= max_tp:
        return fib_r1
    if min_tp <= h12 <= max_tp:
        return h12
    return price * (1.0 + min_tp_pct * 1.6 / 100.0)


def _tight_sup_45m(
    price: float,
    last_sup: float | None,
    fib_s1: float | None,
    max_stop_pct: float = 0.40,
) -> float:
    hard_floor = price * (1.0 - max_stop_pct / 100.0)
    min_buf = price * 0.9985
    if last_sup is not None and hard_floor < last_sup < min_buf:
        return last_sup
    if fib_s1 is not None and hard_floor < fib_s1 < min_buf:
        return fib_s1
    return hard_floor


def evaluate_45m_scalp_system(
    df_45m: pd.DataFrame,
    df_15m: pd.DataFrame,
    pivot_len: int = 4,
    be_trigger_pct: float = 0.35,
    fee_buffer_pct: float = 0.12,
    max_stop_pct: float = 0.40,
    min_tp_pct: float = 0.45,
    use_15m_trend_filter: bool = True,
) -> SystemEvaluation | None:
    """
    Pine Script v5 'Kripto 5dk Ultra Scalp - Dar Stop & 5'li Kademeli Sistem'
    applied to 45m candles with 15m EMA(50) trend filter & 15m Fib pivots.
    """
    if len(df_45m) < 60 or len(df_15m) < 55:
        return None

    opens = df_45m["open"].astype(float).reset_index(drop=True)
    highs = df_45m["high"].astype(float).reset_index(drop=True)
    lows = df_45m["low"].astype(float).reset_index(drop=True)
    closes = df_45m["close"].astype(float).reset_index(drop=True)
    open_times = df_45m["open_time"].astype("int64").reset_index(drop=True)

    # 15m EMA(50) & 15m Fib Pivots aligned to each 45m bar
    df15 = df_15m.sort_values("open_time").reset_index(drop=True)
    ema50_15m = pine_ema(df15["close"].astype(float), 50)
    m15_open_times = df15["open_time"].astype("int64").to_numpy()
    m15_close_times = df15["close_time"].astype("int64").to_numpy()
    m15_ema_arr = ema50_15m.to_numpy(dtype=float)
    m15_h_arr = df15["high"].astype(float).to_numpy()
    m15_l_arr = df15["low"].astype(float).to_numpy()
    m15_c_arr = df15["close"].astype(float).to_numpy()

    # 1. Stoch RSI (3, 3, 14, 14)
    k, d = stochastic_rsi(closes, smooth_k=3, smooth_d=3, rsi_length=14, stoch_length=14)
    # 2. RSI (14) + MA (14)
    rsi_main = wilder_rsi(closes, length=14)
    rsi_ma = rsi_main.rolling(window=14, min_periods=14).mean()
    # 3. Fisher (9)
    fisher, fisher_trigger = fisher_transform(highs, lows, length=9)
    # 4. WaveTrend (10, 21)
    wt1, wt2 = wavetrend(highs, lows, closes, n1=10, n2=21)
    # 5. Stoch MI (10, 3, 3) + EMA 9
    smi, smi_sig, smi_ema9 = stochastic_momentum_index(
        highs, lows, closes, k_len=10, d_len=3, ema_len=3, ema9_len=9
    )

    piv_h, piv_l = compute_pivots(highs, lows, left=pivot_len, right=pivot_len)
    h12_s = highs.rolling(window=12, min_periods=1).max()

    in_green_pos = False
    in_orange_pos = False
    be_locked = False
    entry_price: float | None = None
    tp_level: float | None = None
    sl_level: float | None = None
    total_trades = 0
    win_trades = 0
    total_profit_pct = 0.0

    last_res: float | None = None
    last_sup: float | None = None

    n = len(df_45m)
    last_green_trig = False
    last_orange_trig = False
    last_exit_trig = False
    last_exit_reason: str | None = None
    last_exit_price: float | None = None
    last_exit_pct: float | None = None
    last_c1 = last_c2 = last_c3 = last_c4 = last_c5 = False
    last_trend_ok = True
    last_first3 = last_all5 = False
    last_fib_p = last_fib_r1 = last_fib_s1 = None

    for i in range(n):
        if not np.isnan(piv_h[i]):
            last_res = float(piv_h[i])
        if not np.isnan(piv_l[i]):
            last_sup = float(piv_l[i])

        if any(
            np.isnan(x)
            for x in (
                k.iloc[i],
                d.iloc[i],
                rsi_main.iloc[i],
                rsi_ma.iloc[i],
                wt1.iloc[i],
                wt2.iloc[i],
                smi.iloc[i],
                smi_sig.iloc[i],
                smi_ema9.iloc[i],
            )
        ):
            continue

        bar_o = float(opens.iloc[i])
        bar_h = float(highs.iloc[i])
        bar_l = float(lows.iloc[i])
        bar_c = float(closes.iloc[i])
        bar_ts = int(open_times.iloc[i])

        # Latest 15m EMA50 at or before this 45m bar's close
        bar_end_ts = bar_ts + _45M_MS - 1
        idx_15 = int(np.searchsorted(m15_open_times, bar_end_ts, side="right")) - 1
        ema50_val = float(m15_ema_arr[idx_15]) if idx_15 >= 0 else np.nan
        cond_15m_trend = (
            True
            if (not use_15m_trend_filter or np.isnan(ema50_val))
            else (bar_c >= ema50_val)
        )

        # Previous closed 15m bar for Fib Pivots
        closed_idx = int(np.searchsorted(m15_close_times, bar_ts, side="left")) - 1
        if closed_idx >= 0:
            mh = m15_h_arr[closed_idx]
            ml = m15_l_arr[closed_idx]
            mc = m15_c_arr[closed_idx]
            fib_p = (mh + ml + mc) / 3.0
            fib_r1 = fib_p + 0.382 * (mh - ml)
            fib_s1 = fib_p - 0.382 * (mh - ml)
        else:
            fib_p = fib_r1 = fib_s1 = None

        c1 = bool(k.iloc[i] > d.iloc[i])
        c2 = bool(rsi_main.iloc[i] > rsi_ma.iloc[i])
        c3 = bool(fisher.iloc[i] > fisher_trigger.iloc[i])
        c4 = bool(wt1.iloc[i] > wt2.iloc[i])
        c5 = bool(
            (smi.iloc[i] > smi_sig.iloc[i])
            and (smi.iloc[i] > smi_ema9.iloc[i])
            and (smi_sig.iloc[i] > smi_ema9.iloc[i])
        )

        first3 = c1 and c2 and c3 and cond_15m_trend
        all5 = first3 and c4 and c5
        scalp_sell = bool(
            (smi.iloc[i] < smi_ema9.iloc[i])
            or ((wt1.iloc[i] < wt2.iloc[i]) and (fisher.iloc[i] < fisher_trigger.iloc[i]))
        )

        exec_price = bar_c if i == n - 1 else (bar_o + bar_h) / 2.0
        h12 = float(h12_s.iloc[i])

        green_trig = False
        orange_trig = False
        exit_trig = False
        exit_reason: str | None = None
        exit_price: float | None = None
        exit_pct: float | None = None

        if first3 and not in_green_pos:
            green_trig = True
            in_green_pos = True
            be_locked = False
            if entry_price is None:
                entry_price = exec_price
                tp_level = _scalp_res_45m(
                    entry_price, last_res, fib_p, fib_r1, h12, min_tp_pct
                )
                sl_level = _tight_sup_45m(entry_price, last_sup, fib_s1, max_stop_pct)

        if all5 and not in_orange_pos:
            orange_trig = True
            in_orange_pos = True
            in_green_pos = True
            be_locked = False
            if entry_price is None:
                entry_price = exec_price
                tp_level = _scalp_res_45m(
                    entry_price, last_res, fib_p, fib_r1, h12, min_tp_pct
                )
                sl_level = _tight_sup_45m(entry_price, last_sup, fib_s1, max_stop_pct)

        any_pos = in_green_pos or in_orange_pos
        if any_pos and not green_trig and not orange_trig:
            assert entry_price is not None and tp_level is not None and sl_level is not None
            if not be_locked and bar_h >= entry_price * (1.0 + be_trigger_pct / 100.0):
                be_locked = True
                sl_level = entry_price * (1.0 + fee_buffer_pct / 100.0)

            hit_stop = bar_l <= sl_level
            hit_tp = bar_h >= tp_level

            if hit_stop:
                exit_trig = True
                exec_sl = bar_c if i == n - 1 else sl_level
                trade_pct = ((exec_sl - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT (Kâr Kilidi)" if be_locked else "STOP"
                exit_price = exec_sl
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None
            elif hit_tp:
                exit_trig = True
                exec_tp = max(bar_o, tp_level)
                trade_pct = ((exec_tp - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "KÂR AL (Direnç)"
                exit_price = exec_tp
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None
            elif scalp_sell:
                exit_trig = True
                trade_pct = ((bar_c - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT"
                exit_price = bar_c
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None

        if i == n - 1:
            last_green_trig = green_trig
            last_orange_trig = orange_trig
            last_exit_trig = exit_trig
            last_exit_reason = exit_reason
            last_exit_price = exit_price
            last_exit_pct = exit_pct
            last_c1, last_c2, last_c3, last_c4, last_c5 = c1, c2, c3, c4, c5
            last_trend_ok = cond_15m_trend
            last_first3, last_all5 = first3, all5
            last_fib_p, last_fib_r1, last_fib_s1 = fib_p, fib_r1, fib_s1

    last_close = float(closes.iloc[-1])
    next_res = (
        tp_level
        if tp_level is not None
        else _scalp_res_45m(
            last_close, last_res, last_fib_p, last_fib_r1, float(h12_s.iloc[-1]), min_tp_pct
        )
    )
    prev_sup = (
        sl_level
        if sl_level is not None
        else _tight_sup_45m(last_close, last_sup, last_fib_s1, max_stop_pct)
    )
    win_rate = (win_trades / total_trades) * 100.0 if total_trades > 0 else 0.0

    return SystemEvaluation(
        bar_open_time=int(open_times.iloc[-1]),
        price=last_close,
        cond1_buy=last_c1,
        cond2_buy=last_c2,
        cond3_buy=last_c3,
        cond4_buy=last_c4,
        cond5_buy=last_c5,
        trend_ok=last_trend_ok,
        first_three_buy=last_first3,
        all_five_buy=last_all5,
        green_trigger=last_green_trig,
        orange_trigger=last_orange_trig,
        exit_trigger=last_exit_trig,
        exit_reason=last_exit_reason,
        exit_price=last_exit_price,
        exit_trade_pct=last_exit_pct,
        in_green_pos=in_green_pos,
        in_orange_pos=in_orange_pos,
        be_locked=be_locked,
        entry_price=entry_price,
        tp_level=tp_level,
        sl_level=sl_level,
        next_res=next_res,
        prev_sup=prev_sup,
        total_trades=total_trades,
        win_trades=win_trades,
        win_rate=round(win_rate, 2),
        total_profit_pct=round(total_profit_pct, 2),
    )


def _target_res_1h_15m(
    price: float,
    last_res: float | None,
    fib_p: float | None,
    fib_r1: float | None,
    fib_r2: float | None,
    h20: float,
    min_tp_pct: float,
) -> float:
    min_tp = price * (1.0 + min_tp_pct / 100.0)
    if last_res is not None and last_res >= min_tp:
        return last_res
    if fib_p is not None and fib_p >= min_tp:
        return fib_p
    if fib_r1 is not None and fib_r1 >= min_tp:
        return fib_r1
    if fib_r2 is not None and fib_r2 >= min_tp:
        return fib_r2
    if h20 >= min_tp:
        return h20
    return price * (1.0 + (min_tp_pct * 1.5) / 100.0)


def _dynamic_stop_1h_15m(
    price: float,
    last_sup: float | None,
    fib_s1: float | None,
    active_stop_pct: float,
) -> float:
    max_stop_floor = price * (1.0 - active_stop_pct / 100.0)
    min_safe_zone = price * (1.0 - (active_stop_pct * 0.55) / 100.0)
    if last_sup is not None and max_stop_floor <= last_sup <= min_safe_zone:
        return last_sup
    if fib_s1 is not None and max_stop_floor <= fib_s1 <= min_safe_zone:
        return fib_s1
    return max_stop_floor


def evaluate_1h_15m_system(
    df_ltf: pd.DataFrame,
    df_trend: pd.DataFrame,
    df_pivot: pd.DataFrame,
    timeframe: str = "1h",
    pivot_len: int = 6,
    use_trend_filter: bool = True,
    fee_buffer_pct: float = 0.20,
) -> SystemEvaluation | None:
    """
    Pine Script v5 'Kripto 1S & 15dk Optimize - 5'li Kademeli Sistem'.
    - 1h: stop=2.20%, be=2.00%, min_tp=2.40%, trend=4h EMA50, pivot=1d Fib
    - 15m: stop=1.50%, be=1.20%, min_tp=1.40%, trend=1h EMA50, pivot=4h Fib
    """
    if len(df_ltf) < 60 or len(df_trend) < 55:
        return None

    is15m = timeframe == "15m"
    is1h = timeframe == "1h"
    active_stop_pct = 1.50 if is15m else (2.20 if is1h else 2.50)
    active_be_pct = 1.20 if is15m else (2.00 if is1h else 2.20)
    min_tp_pct = 1.40 if is15m else (2.40 if is1h else 2.80)
    ltf_ms = (15 if is15m else (45 if timeframe == "45m" else 60)) * 60 * 1000

    opens = df_ltf["open"].astype(float).reset_index(drop=True)
    highs = df_ltf["high"].astype(float).reset_index(drop=True)
    lows = df_ltf["low"].astype(float).reset_index(drop=True)
    closes = df_ltf["close"].astype(float).reset_index(drop=True)
    open_times = df_ltf["open_time"].astype("int64").reset_index(drop=True)

    # HTF Trend EMA(50)
    dft = df_trend.sort_values("open_time").reset_index(drop=True)
    ema50_htf = pine_ema(dft["close"].astype(float), 50)
    tr_open_times = dft["open_time"].astype("int64").to_numpy()
    tr_ema_arr = ema50_htf.to_numpy(dtype=float)

    # HTF Fib Pivots (previous closed HTF bar)
    dfp = df_pivot.sort_values("open_time").reset_index(drop=True) if not df_pivot.empty else df_pivot
    pv_close_times = dfp["close_time"].astype("int64").to_numpy() if not dfp.empty else np.array([], dtype="int64")
    pv_h_arr = dfp["high"].astype(float).to_numpy() if not dfp.empty else np.array([], dtype=float)
    pv_l_arr = dfp["low"].astype(float).to_numpy() if not dfp.empty else np.array([], dtype=float)
    pv_c_arr = dfp["close"].astype(float).to_numpy() if not dfp.empty else np.array([], dtype=float)

    # 1. Stoch RSI (3, 3, 14, 14)
    k, d = stochastic_rsi(closes, smooth_k=3, smooth_d=3, rsi_length=14, stoch_length=14)
    # 2. RSI (14) + MA (14)
    rsi_main = wilder_rsi(closes, length=14)
    rsi_ma = rsi_main.rolling(window=14, min_periods=14).mean()
    # 3. Fisher (9)
    fisher, fisher_trigger = fisher_transform(highs, lows, length=9)
    # 4. WaveTrend (10, 21)
    wt1, wt2 = wavetrend(highs, lows, closes, n1=10, n2=21)
    # 5. Stoch MI (10, 3, 3) + EMA 9
    smi, smi_sig, smi_ema9 = stochastic_momentum_index(
        highs, lows, closes, k_len=10, d_len=3, ema_len=3, ema9_len=9
    )

    piv_h, piv_l = compute_pivots(highs, lows, left=pivot_len, right=pivot_len)
    h20_s = highs.rolling(window=20, min_periods=1).max()

    in_green_pos = False
    in_orange_pos = False
    be_locked = False
    entry_price: float | None = None
    tp_level: float | None = None
    sl_level: float | None = None
    total_trades = 0
    win_trades = 0
    total_profit_pct = 0.0

    last_res: float | None = None
    last_sup: float | None = None

    n = len(df_ltf)
    last_green_trig = False
    last_orange_trig = False
    last_exit_trig = False
    last_exit_reason: str | None = None
    last_exit_price: float | None = None
    last_exit_pct: float | None = None
    last_c1 = last_c2 = last_c3 = last_c4 = last_c5 = False
    last_trend_ok = True
    last_first3 = last_all5 = False
    last_fib_p = last_fib_r1 = last_fib_r2 = last_fib_s1 = None

    for i in range(n):
        if not np.isnan(piv_h[i]):
            last_res = float(piv_h[i])
        if not np.isnan(piv_l[i]):
            last_sup = float(piv_l[i])

        if any(
            np.isnan(x)
            for x in (
                k.iloc[i],
                d.iloc[i],
                rsi_main.iloc[i],
                rsi_ma.iloc[i],
                wt1.iloc[i],
                wt2.iloc[i],
                smi.iloc[i],
                smi_sig.iloc[i],
                smi_ema9.iloc[i],
            )
        ):
            continue

        bar_o = float(opens.iloc[i])
        bar_h = float(highs.iloc[i])
        bar_c = float(closes.iloc[i])
        bar_ts = int(open_times.iloc[i])

        # HTF Trend EMA(50) with lookahead_off (latest HTF bar <= bar close)
        bar_end_ts = bar_ts + ltf_ms - 1
        idx_tr = int(np.searchsorted(tr_open_times, bar_end_ts, side="right")) - 1
        ema50_val = float(tr_ema_arr[idx_tr]) if idx_tr >= 0 else np.nan
        cond_trend = (
            True
            if (not use_trend_filter or np.isnan(ema50_val))
            else (bar_c >= ema50_val)
        )

        # Previous closed HTF Pivot bar
        closed_idx = int(np.searchsorted(pv_close_times, bar_ts, side="left")) - 1
        if closed_idx >= 0:
            ph = pv_h_arr[closed_idx]
            pl = pv_l_arr[closed_idx]
            pc = pv_c_arr[closed_idx]
            fib_p = (ph + pl + pc) / 3.0
            fib_r1 = fib_p + 0.382 * (ph - pl)
            fib_r2 = fib_p + 0.618 * (ph - pl)
            fib_s1 = fib_p - 0.382 * (ph - pl)
        else:
            fib_p = fib_r1 = fib_r2 = fib_s1 = None

        c1 = bool(k.iloc[i] > d.iloc[i])
        c2 = bool(rsi_main.iloc[i] > rsi_ma.iloc[i])
        c3 = bool(fisher.iloc[i] > fisher_trigger.iloc[i])
        c4 = bool(wt1.iloc[i] > wt2.iloc[i])
        c5 = bool(
            (smi.iloc[i] > smi_sig.iloc[i])
            and (smi.iloc[i] > smi_ema9.iloc[i])
            and (smi_sig.iloc[i] > smi_ema9.iloc[i])
        )

        first3 = c1 and c2 and c3 and cond_trend
        all5 = first3 and c4 and c5
        real_sell = bool(
            (smi.iloc[i] < smi_ema9.iloc[i])
            or ((wt1.iloc[i] < wt2.iloc[i]) and (fisher.iloc[i] < fisher_trigger.iloc[i]))
        )

        exec_price = bar_c if i == n - 1 else (bar_o + bar_h) / 2.0
        h20 = float(h20_s.iloc[i])

        green_trig = False
        orange_trig = False
        exit_trig = False
        exit_reason: str | None = None
        exit_price: float | None = None
        exit_pct: float | None = None

        if first3 and not in_green_pos:
            green_trig = True
            in_green_pos = True
            be_locked = False
            if entry_price is None:
                entry_price = exec_price
                tp_level = _target_res_1h_15m(
                    entry_price, last_res, fib_p, fib_r1, fib_r2, h20, min_tp_pct
                )
                sl_level = _dynamic_stop_1h_15m(
                    entry_price, last_sup, fib_s1, active_stop_pct
                )

        if all5 and not in_orange_pos:
            orange_trig = True
            in_orange_pos = True
            in_green_pos = True
            be_locked = False
            if entry_price is None:
                entry_price = exec_price
                tp_level = _target_res_1h_15m(
                    entry_price, last_res, fib_p, fib_r1, fib_r2, h20, min_tp_pct
                )
                sl_level = _dynamic_stop_1h_15m(
                    entry_price, last_sup, fib_s1, active_stop_pct
                )

        any_pos = in_green_pos or in_orange_pos
        if any_pos and not green_trig and not orange_trig:
            assert entry_price is not None and tp_level is not None and sl_level is not None
            if not be_locked and bar_h >= entry_price * (1.0 + active_be_pct / 100.0):
                be_locked = True
                sl_level = entry_price * (1.0 + fee_buffer_pct / 100.0)

            hit_stop = bar_c < sl_level
            hit_tp = bar_h >= tp_level

            if hit_tp:
                exit_trig = True
                exec_tp = max(bar_o, tp_level)
                trade_pct = ((exec_tp - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "KÂR AL (Direnç)"
                exit_price = exec_tp
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None
            elif hit_stop:
                exit_trig = True
                exec_sl = sl_level if be_locked else bar_c
                trade_pct = ((exec_sl - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT (Kâr Kilidi)" if be_locked else "STOP"
                exit_price = exec_sl
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None
            elif real_sell:
                exit_trig = True
                trade_pct = ((bar_c - entry_price) / entry_price) * 100.0
                total_trades += 1
                total_profit_pct += trade_pct
                if trade_pct > 0:
                    win_trades += 1
                exit_reason = "SAT"
                exit_price = bar_c
                exit_pct = trade_pct
                in_green_pos = in_orange_pos = be_locked = False
                entry_price = tp_level = sl_level = None

        if i == n - 1:
            last_green_trig = green_trig
            last_orange_trig = orange_trig
            last_exit_trig = exit_trig
            last_exit_reason = exit_reason
            last_exit_price = exit_price
            last_exit_pct = exit_pct
            last_c1, last_c2, last_c3, last_c4, last_c5 = c1, c2, c3, c4, c5
            last_trend_ok = cond_trend
            last_first3, last_all5 = first3, all5
            last_fib_p, last_fib_r1, last_fib_r2, last_fib_s1 = (
                fib_p,
                fib_r1,
                fib_r2,
                fib_s1,
            )

    last_close = float(closes.iloc[-1])
    next_res = (
        tp_level
        if tp_level is not None
        else _target_res_1h_15m(
            last_close,
            last_res,
            last_fib_p,
            last_fib_r1,
            last_fib_r2,
            float(h20_s.iloc[-1]),
            min_tp_pct,
        )
    )
    prev_sup = (
        sl_level
        if sl_level is not None
        else _dynamic_stop_1h_15m(last_close, last_sup, last_fib_s1, active_stop_pct)
    )
    win_rate = (win_trades / total_trades) * 100.0 if total_trades > 0 else 0.0

    return SystemEvaluation(
        bar_open_time=int(open_times.iloc[-1]),
        price=last_close,
        cond1_buy=last_c1,
        cond2_buy=last_c2,
        cond3_buy=last_c3,
        cond4_buy=last_c4,
        cond5_buy=last_c5,
        trend_ok=last_trend_ok,
        first_three_buy=last_first3,
        all_five_buy=last_all5,
        green_trigger=last_green_trig,
        orange_trigger=last_orange_trig,
        exit_trigger=last_exit_trig,
        exit_reason=last_exit_reason,
        exit_price=last_exit_price,
        exit_trade_pct=last_exit_pct,
        in_green_pos=in_green_pos,
        in_orange_pos=in_orange_pos,
        be_locked=be_locked,
        entry_price=entry_price,
        tp_level=tp_level,
        sl_level=sl_level,
        next_res=next_res,
        prev_sup=prev_sup,
        total_trades=total_trades,
        win_trades=win_trades,
        win_rate=round(win_rate, 2),
        total_profit_pct=round(total_profit_pct, 2),
    )
