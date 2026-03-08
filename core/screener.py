"""
core/screener.py
Engine screening ARA Hunter — murni berbasis statistik.
Tidak butuh LLM sama sekali untuk filter awal.
Hasilkan skor 0–100 untuk setiap saham kandidat.
"""
import logging
from dataclasses import dataclass, field
from typing import List, Optional, Dict

import pandas as pd
import numpy as np

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────
#  RESULT DATACLASS
# ─────────────────────────────────────────────
@dataclass
class ScreenResult:
    ticker: str
    score: float                    # 0–100
    passes_filter: bool
    
    # Raw metrics
    last_close: float = 0.0
    last_volume: int = 0
    vol_ratio: float = 0.0          # Volume vs MA20
    ret_1d: float = 0.0             # Return hari ini (%)
    ret_5d: float = 0.0             # Kumulatif 5 hari (%)
    ret_20d: float = 0.0            # Kumulatif 20 hari (%)
    pct_vs_ma20: float = 0.0        # % di atas MA20
    pct_from_52w_high: float = 0.0  # % dari 52w high
    
    # Flags
    is_ara_today: bool = False      # Sudah ARA hari ini?
    was_ara_yesterday: bool = False # ARA kemarin? (streak signal)
    streak_count: int = 0           # Berapa hari ARA beruntun
    
    # Reasons
    filter_reasons: List[str] = field(default_factory=list)
    signals: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "ticker": self.ticker,
            "score": round(self.score, 1),
            "passes": self.passes_filter,
            "close": self.last_close,
            "vol_ratio": round(self.vol_ratio, 2),
            "ret_1d": round(self.ret_1d, 2),
            "ret_5d": round(self.ret_5d, 2),
            "ret_20d": round(self.ret_20d, 2),
            "pct_vs_ma20": round(self.pct_vs_ma20, 2),
            "is_ara_today": self.is_ara_today,
            "was_ara_yesterday": self.was_ara_yesterday,
            "streak_count": self.streak_count,
            "signals": self.signals,
            "filter_reasons": self.filter_reasons,
        }


# ─────────────────────────────────────────────
#  INDICATOR CALCULATOR
# ─────────────────────────────────────────────
def calc_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Hitung semua indikator teknikal dari OHLCV."""
    df = df.copy().sort_values("date").reset_index(drop=True)

    df["daily_ret"] = df["close"].pct_change() * 100
    df["ma20"] = df["close"].rolling(20).mean()
    df["ma60"] = df["close"].rolling(60).mean()
    df["vol_ma20"] = df["volume"].rolling(20).mean()
    df["vol_ratio"] = df["volume"] / df["vol_ma20"].replace(0, np.nan)
    df["ret_5d"] = df["daily_ret"].rolling(5).sum().shift(1)
    df["ret_20d"] = df["daily_ret"].rolling(20).sum().shift(1)
    df["pct_vs_ma20"] = (df["close"] / df["ma20"] - 1) * 100
    df["high_52w"] = df["high"].rolling(252).max().shift(1)
    df["pct_from_52w_high"] = (df["close"] / df["high_52w"] - 1) * 100

    # Streak ARA
    df["is_ara"] = (df["daily_ret"] >= 14).astype(int)
    # Hitung consecutive streak
    streak = []
    s = 0
    for v in df["is_ara"]:
        s = s + 1 if v == 1 else 0
        streak.append(s)
    df["ara_streak"] = streak

    return df


# ─────────────────────────────────────────────
#  SCREENER UTAMA
# ─────────────────────────────────────────────
class ARAScreener:
    """
    Screening engine berbasis pola statistik dari analisis 1,210 event ARA.
    Output: list ScreenResult diurutkan dari skor tertinggi.
    """

    def __init__(self, config: dict):
        self.cfg = config.get("screening", {})
        self.score_cfg = config.get("scoring", {})
        self.ara_thr = self.cfg.get("ara_threshold", 14.0)

    def screen_one(self, ticker: str, df: pd.DataFrame) -> ScreenResult:
        """Evaluasi satu saham."""
        result = ScreenResult(ticker=ticker, score=0, passes_filter=True)

        if df is None or len(df) < 25:
            result.passes_filter = False
            result.filter_reasons.append("Data insufficient (<25 rows)")
            return result

        df = calc_indicators(df)
        latest = df.iloc[-1]
        prev   = df.iloc[-2] if len(df) > 1 else latest

        # ── Ambil metrics ──
        result.last_close         = float(latest.get("close", 0))
        result.last_volume        = int(latest.get("volume", 0))
        result.vol_ratio          = float(latest.get("vol_ratio", 0) or 0)
        result.ret_1d             = float(latest.get("daily_ret", 0) or 0)
        result.ret_5d             = float(latest.get("ret_5d", 0) or 0)
        result.ret_20d            = float(latest.get("ret_20d", 0) or 0)
        result.pct_vs_ma20        = float(latest.get("pct_vs_ma20", 0) or 0)
        result.pct_from_52w_high  = float(latest.get("pct_from_52w_high", 0) or 0)
        result.is_ara_today       = result.ret_1d >= self.ara_thr
        result.was_ara_yesterday  = float(prev.get("daily_ret", 0) or 0) >= self.ara_thr
        result.streak_count       = int(latest.get("ara_streak", 0))

        # ── Filter hard rules ──
        min_price = self.cfg.get("min_price", 50)
        max_price = self.cfg.get("max_price", 2000)
        min_vol_ratio = self.cfg.get("min_vol_ratio", 2.0)
        min_abs_vol   = self.cfg.get("min_abs_volume", 1_000_000)
        min_ret_5d    = self.cfg.get("min_ret_5d", 3.0)
        min_ret_20d   = self.cfg.get("min_ret_20d", 5.0)
        min_ma20_dist = self.cfg.get("min_pct_above_ma20", 5.0)

        if not (min_price <= result.last_close <= max_price):
            result.passes_filter = False
            result.filter_reasons.append(f"Price Rp{result.last_close} out of range [{min_price}–{max_price}]")

        if result.vol_ratio < min_vol_ratio:
            result.passes_filter = False
            result.filter_reasons.append(f"Vol ratio {result.vol_ratio:.1f}x < min {min_vol_ratio}x")

        if result.last_volume < min_abs_vol:
            result.passes_filter = False
            result.filter_reasons.append(f"Abs volume {result.last_volume:,} < {min_abs_vol:,}")

        if result.ret_5d < min_ret_5d:
            result.passes_filter = False
            result.filter_reasons.append(f"5d return {result.ret_5d:.1f}% < {min_ret_5d}%")

        if result.ret_20d < min_ret_20d:
            result.passes_filter = False
            result.filter_reasons.append(f"20d return {result.ret_20d:.1f}% < {min_ret_20d}%")

        if result.pct_vs_ma20 < min_ma20_dist:
            result.passes_filter = False
            result.filter_reasons.append(f"MA20 distance {result.pct_vs_ma20:.1f}% < {min_ma20_dist}%")

        # ── Scoring (0–100) ──
        w_vol  = self.score_cfg.get("weight_vol_ratio", 35)
        w_m5   = self.score_cfg.get("weight_momentum_5d", 25)
        w_m20  = self.score_cfg.get("weight_momentum_20d", 20)
        w_ma   = self.score_cfg.get("weight_ma_distance", 20)

        # Normalize each component to 0–1
        vol_score  = min(result.vol_ratio / 10.0, 1.0)          # cap at 10x → 100%
        m5_score   = min(max(result.ret_5d / 30.0, 0), 1.0)     # cap at 30%
        m20_score  = min(max(result.ret_20d / 50.0, 0), 1.0)    # cap at 50%
        ma_score   = min(max(result.pct_vs_ma20 / 60.0, 0), 1.0)# cap at 60%

        result.score = (
            vol_score  * w_vol +
            m5_score   * w_m5 +
            m20_score  * w_m20 +
            ma_score   * w_ma
        )

        # Streak bonus
        if result.was_ara_yesterday and self.cfg.get("allow_streak_mode", True):
            bonus = self.cfg.get("streak_bonus_score", 30)
            result.score = min(result.score + bonus, 100)
            result.signals.append(f"⚡ STREAK! ARA kemarin (D{result.streak_count})")

        # Signals
        if result.vol_ratio >= 5:
            result.signals.append(f"🔥 Vol spike {result.vol_ratio:.1f}×")
        elif result.vol_ratio >= 2:
            result.signals.append(f"📊 Vol elevated {result.vol_ratio:.1f}×")

        if result.ret_20d >= 15:
            result.signals.append(f"📈 Strong 20d momentum +{result.ret_20d:.1f}%")

        if result.is_ara_today:
            result.signals.append(f"🚀 ARA HARI INI: +{result.ret_1d:.1f}%")

        if result.pct_from_52w_high > -5:
            result.signals.append("🏔️ Near 52w high — breakout zone")

        return result

    def screen_all(self, data: Dict[str, pd.DataFrame]) -> List[ScreenResult]:
        """Screen seluruh universe, return sorted by score."""
        results = []
        for ticker, df in data.items():
            try:
                r = self.screen_one(ticker, df)
                results.append(r)
            except Exception as e:
                logger.error(f"Screener error {ticker}: {e}")

        # Sort: yang pass dulu, lalu by score
        results.sort(key=lambda r: (r.passes_filter, r.score), reverse=True)
        logger.info(f"Screened {len(results)} stocks. "
                    f"Passed: {sum(r.passes_filter for r in results)}")
        return results
