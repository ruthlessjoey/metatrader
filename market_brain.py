from dataclasses import dataclass
from typing import Dict, List

import numpy as np


@dataclass
class MarketFeatures:
    symbol: str
    timeframe: str
    price: float
    ema_fast: float
    ema_slow: float
    ema_trend: float
    rsi: float
    atr: float
    bb_upper: float
    bb_lower: float
    bb_mid: float
    vwap_dist_atr: float
    sweep_high: bool
    sweep_low: bool
    regime: str  # TRENDING_UP, TRENDING_DOWN, RANGING, HIGH_VOL
    volatility_pct: float


def _ema(arr: np.ndarray, period: int) -> np.ndarray:
    if len(arr) == 0:
        return arr
    alpha = 2.0 / (period + 1.0)
    out = np.empty_like(arr, dtype=float)
    out[0] = arr[0]
    for i in range(1, len(arr)):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def _rsi(closes: np.ndarray, period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    deltas = np.diff(closes[-(period + 15) :])
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_gain = float(np.mean(gains[-period:]))
    avg_loss = float(np.mean(losses[-period:]))
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return float(100.0 - (100.0 / (1.0 + rs)))


def _atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> float:
    if len(closes) < 2:
        return float(highs[-1] - lows[-1]) if len(highs) else 1.0
    n = min(len(closes) - 1, period + 10)
    h = highs[-n:]
    l = lows[-n:]
    prev_c = closes[-(n + 1) : -1]
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    return float(np.mean(tr[-period:]))


class MarketAnalystBrain:
    """Reads multi-timeframe OHLCV market structure for BTCUSD and XAUUSD."""

    def analyze(self, symbol: str, timeframe: str, bars: List[Dict[str, float]]) -> MarketFeatures:
        if len(bars) < 25:
            last = bars[-1] if bars else {"close": 1.0, "high": 1.0, "low": 1.0}
            p = float(last["close"])
            return MarketFeatures(
                symbol=symbol,
                timeframe=timeframe,
                price=p,
                ema_fast=p,
                ema_slow=p,
                ema_trend=p,
                rsi=50.0,
                atr=max(p * 0.002, 0.01),
                bb_upper=p * 1.005,
                bb_lower=p * 0.995,
                bb_mid=p,
                vwap_dist_atr=0.0,
                sweep_high=False,
                sweep_low=False,
                regime="RANGING",
                volatility_pct=0.2,
            )

        closes = np.array([float(b["close"]) for b in bars], dtype=float)
        highs = np.array([float(b["high"]) for b in bars], dtype=float)
        lows = np.array([float(b["low"]) for b in bars], dtype=float)
        vols = np.array([max(float(b.get("volume", 1.0)), 1.0) for b in bars], dtype=float)

        price = float(closes[-1])
        ema_fast = float(_ema(closes, 9)[-1])
        ema_slow = float(_ema(closes, 21)[-1])
        ema_trend = float(_ema(closes, min(50, len(closes)))[-1])
        rsi_val = _rsi(closes, 14)
        atr_val = max(_atr(highs, lows, closes, 14), price * 1e-5)

        bb_window = closes[-20:]
        bb_mid = float(np.mean(bb_window))
        bb_std = float(np.std(bb_window))
        bb_upper = bb_mid + 2.0 * bb_std
        bb_lower = bb_mid - 2.0 * bb_std

        typical = (highs[-24:] + lows[-24:] + closes[-24:]) / 3.0
        vwap = float(np.sum(typical * vols[-24:]) / np.sum(vols[-24:]))
        vwap_dist_atr = (price - vwap) / atr_val

        # Liquidity sweep detection: current wick pokes beyond prior 12-bar high/low and closes back inside
        prior_high = float(np.max(highs[-13:-1]))
        prior_low = float(np.min(lows[-13:-1]))
        sweep_high = bool(highs[-1] > prior_high and closes[-1] < prior_high)
        sweep_low = bool(lows[-1] < prior_low and closes[-1] > prior_low)

        vol_pct = (atr_val / price) * 100.0
        if vol_pct > (0.75 if "BTC" in symbol else 0.35):
            regime = "HIGH_VOL"
        elif ema_fast > ema_slow > ema_trend:
            regime = "TRENDING_UP"
        elif ema_fast < ema_slow < ema_trend:
            regime = "TRENDING_DOWN"
        else:
            regime = "RANGING"

        return MarketFeatures(
            symbol=symbol,
            timeframe=timeframe,
            price=price,
            ema_fast=ema_fast,
            ema_slow=ema_slow,
            ema_trend=ema_trend,
            rsi=rsi_val,
            atr=atr_val,
            bb_upper=bb_upper,
            bb_lower=bb_lower,
            bb_mid=bb_mid,
            vwap_dist_atr=vwap_dist_atr,
            sweep_high=sweep_high,
            sweep_low=sweep_low,
            regime=regime,
            volatility_pct=vol_pct,
        )
