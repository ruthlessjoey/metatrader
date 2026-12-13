from dataclasses import dataclass
from typing import Any, Dict, List

from config import CONFIG
from lab.arms_engine import StrategyArm
from lab.market_brain import MarketFeatures
from lab.news_brain import NewsSnapshot
from lab.risk_guard import GuardStatus


@dataclass
class DebateVerdict:
    approved: bool
    action: str  # BUY, SELL, HOLD, CLOSE, TRAIL_SL
    consensus_score: float
    transcript: List[Dict[str, Any]]


class DebateCouncil:
    """
    Multi-Agent Debate Engine:
    5 independent bots debate before OPENING a trade and before CLOSING a trade:
      1. Bull Advocate
      2. Bear / Skeptic Advocate
      3. News & Macro Bot
      4. Quant Brain
      5. Risk & Profit Guard
    """

    def debate_open(
        self,
        arm: StrategyArm,
        proposed_side: str,
        feat: MarketFeatures,
        news: NewsSnapshot,
        guard: GuardStatus,
        spread_ok: bool,
    ) -> DebateVerdict:
        transcript: List[Dict[str, Any]] = []
        news_score = news.btc_sentiment if "BTC" in feat.symbol else news.gold_sentiment

        # 1. Bull Advocate
        bull_score = 50.0
        if feat.ema_fast > feat.ema_slow:
            bull_score += 20.0
        if feat.sweep_low or feat.rsi < 45.0:
            bull_score += 15.0
        if feat.regime == "TRENDING_UP":
            bull_score += 10.0
        bull_vote = bull_score if proposed_side == "BUY" else (100.0 - bull_score)
        transcript.append({
            "agent": "Bull Advocate",
            "stance": "SUPPORT" if bull_vote >= 60 else "OPPOSE",
            "score": round(bull_vote, 1),
            "argument": f"EMA9={feat.ema_fast:.2f} vs EMA21={feat.ema_slow:.2f}, RSI={feat.rsi:.1f}, Regime={feat.regime}.",
        })

        # 2. Bear / Skeptic Advocate (hunts traps, exhaustion, and fakeouts)
        bear_penalty = 0.0
        if proposed_side == "BUY" and (feat.rsi > 72.0 or feat.sweep_high):
            bear_penalty += 30.0
        if proposed_side == "SELL" and (feat.rsi < 28.0 or feat.sweep_low):
            bear_penalty += 30.0
        if not spread_ok:
            bear_penalty += 40.0
        skeptic_score = max(10.0, 90.0 - bear_penalty)
        transcript.append({
            "agent": "Bear/Skeptic Bot",
            "stance": "PASS" if skeptic_score >= 65 else "VETO_WARN",
            "score": round(skeptic_score, 1),
            "argument": f"Checked exhaustion/sweep traps & spread health (ok={spread_ok}).",
        })

        # 3. News & Macro Bot
        aligned_news = news_score if proposed_side == "BUY" else -news_score
        news_vote = 65.0 + (aligned_news * 30.0)
        if news.high_impact_alert:
            news_vote -= 25.0
        news_vote = max(10.0, min(100.0, news_vote))
        transcript.append({
            "agent": "News & Macro Bot",
            "stance": "CLEAR" if not news.high_impact_alert else "CAUTION_NEWS",
            "score": round(news_vote, 1),
            "argument": f"Sentiment={news_score:+.2f}, HighImpactAlert={news.high_impact_alert}.",
        })

        # 4. Quant Brain (Arm statistical edge)
        quant_score = min(100.0, (arm.shadow_winrate * 100.0) * 0.7 + min(arm.profit_factor, 3.0) * 10.0)
        transcript.append({
            "agent": "Quant Brain",
            "stance": "QUALIFIED",
            "score": round(quant_score, 1),
            "argument": f"{arm.arm_id} WR={arm.shadow_winrate*100:.1f}% ({arm.shadow_total} shadow trades), PF={arm.profit_factor:.2f}.",
        })

        # 5. Risk & Profit Guard
        risk_score = 95.0 if guard.can_trade_live else 0.0
        transcript.append({
            "agent": "Risk & Profit Guard",
            "stance": "APPROVED" if guard.can_trade_live else "BLOCKED",
            "score": round(risk_score, 1),
            "argument": guard.reason,
        })

        consensus = (
            bull_vote * 0.20
            + skeptic_score * 0.25
            + news_vote * 0.15
            + quant_score * 0.25
            + risk_score * 0.15
        )
        approved = bool(
            guard.can_trade_live
            and spread_ok
            and consensus >= CONFIG.open_consensus_threshold
        )

        return DebateVerdict(
            approved=approved,
            action=proposed_side if approved else "HOLD",
            consensus_score=round(consensus, 2),
            transcript=transcript,
        )

    def debate_close(
        self,
        symbol: str,
        side: str,
        unrealized_pnl: float,
        feat: MarketFeatures,
        news: NewsSnapshot,
    ) -> DebateVerdict:
        """Debates whether to HOLD, TRAIL_SL, or CLOSE an open live position."""
        transcript: List[Dict[str, Any]] = []
        close_pressure = 0.0

        # Momentum reversal check
        if (side == "BUY" and feat.ema_fast < feat.ema_slow) or (
            side == "SELL" and feat.ema_fast > feat.ema_slow
        ):
            close_pressure += 35.0
            transcript.append({
                "agent": "Quant Brain",
                "stance": "CLOSE",
                "score": 80.0,
                "argument": "EMA ribbon flipped against open position.",
            })
        else:
            transcript.append({
                "agent": "Quant Brain",
                "stance": "HOLD",
                "score": 75.0,
                "argument": "Trend alignment still intact.",
            })

        # Profit protection check
        if unrealized_pnl > 0 and ((side == "BUY" and feat.rsi > 74) or (side == "SELL" and feat.rsi < 26)):
            close_pressure += 40.0
            transcript.append({
                "agent": "Risk & Profit Guard",
                "stance": "LOCK_PROFIT",
                "score": 85.0,
                "argument": f"RSI extreme ({feat.rsi:.1f}) while in profit (${unrealized_pnl:.2f}).",
            })
        else:
            transcript.append({
                "agent": "Risk & Profit Guard",
                "stance": "TRAIL",
                "score": 70.0,
                "argument": f"Unrealized PnL ${unrealized_pnl:.2f}; trail stop if in profit.",
            })

        # News shock check
        news_score = news.btc_sentiment if "BTC" in symbol else news.gold_sentiment
        if (side == "BUY" and news_score < -0.45) or (side == "SELL" and news_score > 0.45):
            close_pressure += 35.0
            transcript.append({
                "agent": "News & Macro Bot",
                "stance": "EXIT_NEWS",
                "score": 90.0,
                "argument": f"Adverse news sentiment ({news_score:+.2f}) against {side}.",
            })
        else:
            transcript.append({
                "agent": "News & Macro Bot",
                "stance": "NEUTRAL",
                "score": 60.0,
                "argument": "No adverse macro shock detected.",
            })

        if close_pressure >= CONFIG.close_consensus_threshold:
            action = "CLOSE"
            approved = True
        elif unrealized_pnl > 0.50:
            action = "TRAIL_SL"
            approved = True
        else:
            action = "HOLD"
            approved = False

        return DebateVerdict(
            approved=approved,
            action=action,
            consensus_score=round(min(100.0, close_pressure), 2),
            transcript=transcript,
        )
