import json
import math
import random
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from config import CONFIG, SYMBOLS
from lab.database import LabDatabase
from lab.market_brain import MarketFeatures

ARCHETYPES = ("EMA_RIBBON", "SMC_SWEEP", "VOL_BREAKOUT", "MEAN_REVERT", "NEWS_IMPULSE")
TIMEFRAMES = ("M1", "M5", "M15", "H1")


@dataclass
class StrategyArm:
    arm_id: str
    symbol: str
    archetype: str
    timeframe: str
    params: Dict[str, float]
    status: str = "PROBATION"  # PROBATION or LIVE
    shadow_wins: int = 0
    shadow_losses: int = 0
    shadow_gross_profit: float = 0.0
    shadow_gross_loss: float = 0.0
    live_wins: int = 0
    live_losses: int = 0
    live_pnl: float = 0.0
    recent_outcomes: List[int] = field(default_factory=list)
    alpha: float = 1.0
    beta: float = 1.0

    @property
    def shadow_total(self) -> int:
        return self.shadow_wins + self.shadow_losses

    @property
    def shadow_winrate(self) -> float:
        return (self.shadow_wins / self.shadow_total) if self.shadow_total > 0 else 0.0

    @property
    def profit_factor(self) -> float:
        if self.shadow_gross_loss <= 1e-9:
            return 3.0 if self.shadow_gross_profit > 0 else 0.0
        return self.shadow_gross_profit / self.shadow_gross_loss

    @property
    def wilson_lower_bound(self) -> float:
        n = self.shadow_total
        if n == 0:
            return 0.0
        z = 1.645  # 95% one-sided confidence
        p = self.shadow_winrate
        denom = 1.0 + (z * z) / n
        center = p + (z * z) / (2.0 * n)
        margin = z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)
        return (center - margin) / denom

    def thompson_sample(self) -> float:
        return random.betavariate(max(self.alpha, 0.5), max(self.beta, 0.5))

    def to_db_row(self) -> Dict:
        return {
            "arm_id": self.arm_id,
            "symbol": self.symbol,
            "archetype": self.archetype,
            "timeframe": self.timeframe,
            "params_json": json.dumps(self.params),
            "status": self.status,
            "shadow_wins": self.shadow_wins,
            "shadow_losses": self.shadow_losses,
            "shadow_gross_profit": self.shadow_gross_profit,
            "shadow_gross_loss": self.shadow_gross_loss,
            "live_wins": self.live_wins,
            "live_losses": self.live_losses,
            "live_pnl": self.live_pnl,
            "recent_outcomes_json": json.dumps(self.recent_outcomes[-CONFIG.demotion_rolling_window :]),
            "alpha": self.alpha,
            "beta": self.beta,
        }


@dataclass
class ShadowPosition:
    trade_id: str
    arm_id: str
    symbol: str
    side: str
    entry_price: float
    sl_price: float
    tp_price: float
    opened_at: float


class ArmsLabEngine:
    """
    Manages up to 1,000 authorized Strategy Arms.
    - All arms start in PROBATION (shadow-only paper execution on live MT5 ticks).
    - Graduates to LIVE only when:
        1) shadow_total >= 30
        2) shadow_winrate >= 70%
        3) profit_factor >= 1.60
    - Auto-demotes back to PROBATION if rolling 20-trade winrate drops < 60%.
    """

    def __init__(self, db: LabDatabase, max_arms: int = CONFIG.max_arms) -> None:
        self.db = db
        self.max_arms = max_arms
        self.arms: Dict[str, StrategyArm] = {}
        self.shadow_positions: Dict[str, ShadowPosition] = {}  # keyed by arm_id
        self._load_or_seed()

    def _load_or_seed(self) -> None:
        rows = self.db.load_arms()
        if rows:
            for r in rows:
                self.arms[r["arm_id"]] = StrategyArm(
                    arm_id=r["arm_id"],
                    symbol=r["symbol"],
                    archetype=r["archetype"],
                    timeframe=r["timeframe"],
                    params=json.loads(r["params_json"]),
                    status=r["status"],
                    shadow_wins=r["shadow_wins"],
                    shadow_losses=r["shadow_losses"],
                    shadow_gross_profit=r["shadow_gross_profit"],
                    shadow_gross_loss=r["shadow_gross_loss"],
                    live_wins=r["live_wins"],
                    live_losses=r["live_losses"],
                    live_pnl=r["live_pnl"],
                    recent_outcomes=json.loads(r["recent_outcomes_json"]),
                    alpha=r["alpha"],
                    beta=r["beta"],
                )
            return

        # Seed 1,000 diverse arms (500 XAUUSD + 500 BTCUSD)
        sl_mults = (1.0, 1.3, 1.6, 2.0, 2.5)
        tp_mults = (1.2, 1.6, 2.2, 2.8, 3.5)
        rsi_lows = (25.0, 30.0, 35.0, 40.0, 45.0)
        idx = 0
        for symbol in ("XAUUSD", "BTCUSD"):
            for archetype in ARCHETYPES:
                for tf in TIMEFRAMES:
                    for sl_m in sl_mults:
                        for tp_m in tp_mults:
                            if idx >= self.max_arms:
                                break
                            rsi_l = rsi_lows[idx % len(rsi_lows)]
                            arm_id = f"ARM_{idx:04d}_{symbol[:3]}_{archetype[:3]}_{tf}"
                            self.arms[arm_id] = StrategyArm(
                                arm_id=arm_id,
                                symbol=symbol,
                                archetype=archetype,
                                timeframe=tf,
                                params={
                                    "sl_atr_mult": sl_m,
                                    "tp_atr_mult": tp_m,
                                    "rsi_buy_max": 100.0 - rsi_l,
                                    "rsi_sell_min": rsi_l,
                                    "news_weight": 0.20 + (idx % 5) * 0.10,
                                },
                            )
                            idx += 1
        self.persist_all()

    def persist_all(self) -> None:
        self.db.upsert_arms_bulk([a.to_db_row() for a in self.arms.values()])

    def evaluate_signal(
        self, arm: StrategyArm, feat: MarketFeatures, news_sentiment: float
    ) -> Optional[str]:
        p = arm.params
        if arm.archetype == "EMA_RIBBON":
            if feat.ema_fast > feat.ema_slow > feat.ema_trend and feat.rsi < p["rsi_buy_max"]:
                return "BUY"
            if feat.ema_fast < feat.ema_slow < feat.ema_trend and feat.rsi > p["rsi_sell_min"]:
                return "SELL"
        elif arm.archetype == "SMC_SWEEP":
            if feat.sweep_low and feat.rsi < 55.0:
                return "BUY"
            if feat.sweep_high and feat.rsi > 45.0:
                return "SELL"
        elif arm.archetype == "VOL_BREAKOUT":
            if feat.price > feat.bb_upper and feat.ema_fast > feat.ema_slow:
                return "BUY"
            if feat.price < feat.bb_lower and feat.ema_fast < feat.ema_slow:
                return "SELL"
        elif arm.archetype == "MEAN_REVERT":
            if feat.vwap_dist_atr < -1.3 and feat.rsi < 35.0:
                return "BUY"
            if feat.vwap_dist_atr > 1.3 and feat.rsi > 65.0:
                return "SELL"
        elif arm.archetype == "NEWS_IMPULSE":
            if news_sentiment >= 0.25 and feat.ema_fast > feat.ema_slow:
                return "BUY"
            if news_sentiment <= -0.25 and feat.ema_fast < feat.ema_slow:
                return "SELL"
        return None

    def step_shadow_probation(
        self,
        features_by_symbol_tf: Dict[Tuple[str, str], MarketFeatures],
        news_by_symbol: Dict[str, float],
        bid_ask: Dict[str, Tuple[float, float]],
    ) -> int:
        """Updates open shadow trades and opens new shadow trades for probation/all arms."""
        closed_count = 0
        now = time.time()

        # 1. Check exits on active shadow positions
        for arm_id, pos in list(self.shadow_positions.items()):
            if pos.symbol not in bid_ask:
                continue
            bid, ask = bid_ask[pos.symbol]
            arm = self.arms[arm_id]
            spec = SYMBOLS[pos.symbol]

            exit_price: Optional[float] = None
            if pos.side == "BUY":
                if bid <= pos.sl_price:
                    exit_price = pos.sl_price
                elif bid >= pos.tp_price:
                    exit_price = pos.tp_price
            else:
                if ask >= pos.sl_price:
                    exit_price = pos.sl_price
                elif ask <= pos.tp_price:
                    exit_price = pos.tp_price

            if exit_price is not None:
                raw_diff = (
                    (exit_price - pos.entry_price)
                    if pos.side == "BUY"
                    else (pos.entry_price - exit_price)
                )
                pnl_usd = raw_diff * 0.01 * spec.contract_size
                self._record_arm_outcome(arm, pnl_usd, is_live=False)
                del self.shadow_positions[arm_id]
                closed_count += 1

        # 2. Open new shadow positions where flat
        for arm_id, arm in self.arms.items():
            if arm_id in self.shadow_positions:
                continue
            key = (arm.symbol, arm.timeframe)
            if key not in features_by_symbol_tf or arm.symbol not in bid_ask:
                continue
            feat = features_by_symbol_tf[key]
            side = self.evaluate_signal(arm, feat, news_by_symbol.get(arm.symbol, 0.0))
            if side is None:
                continue

            bid, ask = bid_ask[arm.symbol]
            entry = ask if side == "BUY" else bid
            sl_dist = feat.atr * arm.params["sl_atr_mult"]
            tp_dist = feat.atr * arm.params["tp_atr_mult"]
            sl = entry - sl_dist if side == "BUY" else entry + sl_dist
            tp = entry + tp_dist if side == "BUY" else entry - tp_dist

            self.shadow_positions[arm_id] = ShadowPosition(
                trade_id=f"SHD_{uuid.uuid4().hex[:10]}",
                arm_id=arm_id,
                symbol=arm.symbol,
                side=side,
                entry_price=entry,
                sl_price=sl,
                tp_price=tp,
                opened_at=now,
            )

        if closed_count > 0:
            self.persist_all()
        return closed_count

    def _record_arm_outcome(self, arm: StrategyArm, pnl_usd: float, is_live: bool) -> None:
        won = pnl_usd > 0
        if is_live:
            if won:
                arm.live_wins += 1
                arm.alpha += 1.5
            else:
                arm.live_losses += 1
                arm.beta += 1.5
            arm.live_pnl += pnl_usd
        else:
            if won:
                arm.shadow_wins += 1
                arm.shadow_gross_profit += pnl_usd
                arm.alpha += 1.0
            else:
                arm.shadow_losses += 1
                arm.shadow_gross_loss += abs(pnl_usd)
                arm.beta += 1.0

        arm.recent_outcomes.append(1 if won else 0)
        arm.recent_outcomes = arm.recent_outcomes[-CONFIG.demotion_rolling_window :]

        # Evaluate Probation -> Live Graduation
        if arm.status == "PROBATION":
            if (
                arm.shadow_total >= CONFIG.probation_min_trades
                and arm.shadow_winrate >= CONFIG.graduation_min_winrate
                and arm.profit_factor >= CONFIG.graduation_min_profit_factor
            ):
                arm.status = "LIVE"
        elif arm.status == "LIVE":
            if len(arm.recent_outcomes) >= CONFIG.demotion_rolling_window:
                rolling_wr = sum(arm.recent_outcomes) / len(arm.recent_outcomes)
                if rolling_wr < CONFIG.demotion_winrate_floor:
                    arm.status = "PROBATION"
                    arm.shadow_wins = 0
                    arm.shadow_losses = 0
                    arm.shadow_gross_profit = 0.0
                    arm.shadow_gross_loss = 0.0
                    arm.recent_outcomes = []

    def record_live_outcome(self, arm_id: str, pnl_usd: float) -> None:
        if arm_id in self.arms:
            self._record_arm_outcome(self.arms[arm_id], pnl_usd, is_live=True)
            self.persist_all()

    def select_best_live_candidate(
        self,
        symbol: str,
        features_by_symbol_tf: Dict[Tuple[str, str], MarketFeatures],
        news_by_symbol: Dict[str, float],
    ) -> Optional[Tuple[StrategyArm, str, MarketFeatures]]:
        live_arms = [a for a in self.arms.values() if a.symbol == symbol and a.status == "LIVE"]
        if not live_arms:
            return None

        # Rank by Thompson Sampling + Winrate
        live_arms.sort(key=lambda a: (a.thompson_sample() * 0.5 + a.shadow_winrate * 0.5), reverse=True)
        for arm in live_arms[:25]:
            feat = features_by_symbol_tf.get((symbol, arm.timeframe))
            if not feat:
                continue
            side = self.evaluate_signal(arm, feat, news_by_symbol.get(symbol, 0.0))
            if side is not None:
                return arm, side, feat
        return None

    def get_summary_counts(self) -> Dict[str, int]:
        live_count = sum(1 for a in self.arms.values() if a.status == "LIVE")
        return {
            "total_arms": len(self.arms),
            "live_arms": live_count,
            "probation_arms": len(self.arms) - live_count,
            "active_shadow_positions": len(self.shadow_positions),
        }
