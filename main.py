import asyncio
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import CONFIG, SYMBOLS
from lab.arms_engine import ArmsLabEngine
from lab.database import LabDatabase
from lab.debate_council import DebateCouncil
from lab.market_brain import MarketAnalystBrain, MarketFeatures
from lab.news_brain import NewsBrain
from lab.risk_guard import RiskAndProfitGuard

app = FastAPI(title="Exness AI Trading Lab", version="1.0.0")
app.mount("/static", StaticFiles(directory="static"), name="static")

db = LabDatabase(CONFIG.db_path)
arms_engine = ArmsLabEngine(db, max_arms=CONFIG.max_arms)
analyst = MarketAnalystBrain()
news_brain = NewsBrain()
risk_guard = RiskAndProfitGuard(start_equity=CONFIG.initial_deposit_usd)
council = DebateCouncil()

# Runtime state
LAST_STATE: Dict[str, Any] = {
    "balance": CONFIG.initial_deposit_usd,
    "equity": CONFIG.initial_deposit_usd,
    "free_margin": CONFIG.initial_deposit_usd,
    "leverage": 2000,
    "open_positions": [],
    "bid_ask": {},
    "last_mt5_ping": 0.0,
}


class BarItem(BaseModel):
    open: float
    high: float
    low: float
    close: float
    volume: float = 1.0


class OpenPositionItem(BaseModel):
    ticket: int
    symbol: str
    side: str
    lot: float
    open_price: float
    sl: float
    tp: float
    profit: float
    comment: str = ""


class MT5TickPayload(BaseModel):
    balance: float
    equity: float
    free_margin: float
    leverage: int = 2000
    bid_ask: Dict[str, List[float]]  # {"XAUUSD": [bid, ask, spread_pts], "BTCUSD": [...]}
    bars: Dict[str, Dict[str, List[BarItem]]]  # {"XAUUSD": {"M1": [...], "M5": [...]}}
    open_positions: List[OpenPositionItem] = []


class MT5ResultPayload(BaseModel):
    arm_id: str
    ticket: int
    symbol: str
    side: str
    lot: float
    entry_price: float
    exit_price: float
    pnl_usd: float
    reason: str = "SL/TP"


def _normalize_symbol(raw: str) -> Optional[str]:
    up = raw.upper()
    for canon, spec in SYMBOLS.items():
        if up in [a.upper() for a in spec.aliases] or canon in up:
            return canon
    return None


def _verify_secret(x_lab_secret: Optional[str]) -> None:
    if CONFIG.api_secret and x_lab_secret != CONFIG.api_secret:
        raise HTTPException(status_code=401, detail="Invalid X-Lab-Secret")


@app.on_event("startup")
async def startup_event() -> None:
    async def news_loop() -> None:
        while True:
            news_brain.poll()
            await asyncio.sleep(CONFIG.news_poll_interval_sec)

    asyncio.create_task(news_loop())


@app.get("/")
def serve_dashboard() -> FileResponse:
    return FileResponse("static/index.html")


@app.post("/api/mt5/tick")
def handle_mt5_tick(
    payload: MT5TickPayload,
    x_lab_secret: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _verify_secret(x_lab_secret)

    LAST_STATE["balance"] = payload.balance
    LAST_STATE["equity"] = payload.equity
    LAST_STATE["free_margin"] = payload.free_margin
    LAST_STATE["leverage"] = payload.leverage
    LAST_STATE["open_positions"] = [p.dict() for p in payload.open_positions]
    LAST_STATE["last_mt5_ping"] = time.time()

    bid_ask_clean: Dict[str, Any] = {}
    spread_pts_map: Dict[str, float] = {}
    for raw_sym, vals in payload.bid_ask.items():
        sym = _normalize_symbol(raw_sym)
        if sym and len(vals) >= 2:
            bid_ask_clean[sym] = (float(vals[0]), float(vals[1]))
            spread_pts_map[sym] = float(vals[2]) if len(vals) >= 3 else 0.0
    LAST_STATE["bid_ask"] = bid_ask_clean

    # 1. Analyze all incoming market timeframes
    features_map: Dict[Any, MarketFeatures] = {}
    for raw_sym, tf_dict in payload.bars.items():
        sym = _normalize_symbol(raw_sym)
        if not sym:
            continue
        for tf, bar_list in tf_dict.items():
            bars_dicts = [b.dict() for b in bar_list]
            features_map[(sym, tf)] = analyst.analyze(sym, tf, bars_dicts)

    news_by_sym = {
        "XAUUSD": news_brain.get_sentiment("XAUUSD"),
        "BTCUSD": news_brain.get_sentiment("BTCUSD"),
    }

    # 2. Step all 1,000 Shadow Probation Arms on live ticks
    arms_engine.step_shadow_probation(features_map, news_by_sym, bid_ask_clean)

    # 3. Evaluate Risk & Profit Guards
    guard = risk_guard.evaluate_guards(
        equity=payload.equity,
        free_margin=payload.free_margin,
        open_live_count=len(payload.open_positions),
    )

    commands: List[Dict[str, Any]] = []

    # 4. Pre-Close Debate on open live positions
    for pos in payload.open_positions:
        sym = _normalize_symbol(pos.symbol)
        if not sym:
            continue
        feat = features_map.get((sym, "M5")) or features_map.get((sym, "M1"))
        if not feat:
            continue
        verdict = council.debate_close(sym, pos.side, pos.profit, feat, news_brain.latest)
        if verdict.action in ("CLOSE", "TRAIL_SL"):
            db.log_debate(
                sym, "PRE_CLOSE", pos.comment or "LIVE", verdict.action,
                verdict.consensus_score, verdict.approved, verdict.transcript
            )
            commands.append({
                "cmd": verdict.action,
                "ticket": pos.ticket,
                "symbol": sym,
                "consensus": verdict.consensus_score,
            })

    # 5. Pre-Open Debate for graduated LIVE arms (>= 70% winrate)
    if guard.can_trade_live:
        for sym in ("XAUUSD", "BTCUSD"):
            if sym not in bid_ask_clean:
                continue
            spread_ok, _ = risk_guard.check_spread(sym, spread_pts_map.get(sym, 0.0))
            candidate = arms_engine.select_best_live_candidate(sym, features_map, news_by_sym)
            if not candidate:
                continue
            arm, side, feat = candidate
            verdict = council.debate_open(arm, side, feat, news_brain.latest, guard, spread_ok)
            db.log_debate(
                sym, "PRE_OPEN", arm.arm_id, verdict.action,
                verdict.consensus_score, verdict.approved, verdict.transcript
            )
            if verdict.approved:
                bid, ask = bid_ask_clean[sym]
                entry = ask if side == "BUY" else bid
                sl_dist = feat.atr * arm.params["sl_atr_mult"]
                tp_dist = feat.atr * arm.params["tp_atr_mult"]
                lot = risk_guard.compute_position_lot(
                    sym, payload.equity, payload.free_margin, entry,
                    sl_dist, payload.leverage, verdict.consensus_score,
                )
                if lot >= SYMBOLS[sym].min_lot:
                    sl_price = round(entry - sl_dist if side == "BUY" else entry + sl_dist, 2)
                    tp_price = round(entry + tp_dist if side == "BUY" else entry - tp_dist, 2)
                    commands.append({
                        "cmd": "OPEN",
                        "arm_id": arm.arm_id,
                        "symbol": sym,
                        "side": side,
                        "lot": lot,
                        "sl": sl_price,
                        "tp": tp_price,
                        "consensus": verdict.consensus_score,
                    })
                    break  # 1 new live order per tick cycle

    counts = arms_engine.get_summary_counts()
    db.log_equity(
        payload.balance,
        payload.equity,
        payload.equity - risk_guard.daily_start_equity,
        counts["live_arms"],
        counts["probation_arms"],
    )

    return {
        "status": "ok",
        "guard": {
            "can_trade_live": guard.can_trade_live,
            "reason": guard.reason,
            "max_lot_allowed": guard.max_lot_allowed,
            "profit_guard_active": guard.profit_guard_active,
            "profit_guard_floor": round(guard.profit_guard_floor, 2),
        },
        "counts": counts,
        "commands": commands,
    }


@app.post("/api/mt5/result")
def handle_mt5_result(
    payload: MT5ResultPayload,
    x_lab_secret: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _verify_secret(x_lab_secret)
    arms_engine.record_live_outcome(payload.arm_id, payload.pnl_usd)
    db.record_trade({
        "trade_id": f"LIVE_{payload.ticket}_{uuid.uuid4().hex[:6]}",
        "arm_id": payload.arm_id,
        "mode": "LIVE",
        "symbol": payload.symbol,
        "side": payload.side,
        "lot": payload.lot,
        "entry_price": payload.entry_price,
        "sl_price": 0.0,
        "tp_price": 0.0,
        "exit_price": payload.exit_price,
        "pnl_usd": payload.pnl_usd,
        "status": "CLOSED",
        "open_consensus": 0.0,
        "close_reason": payload.reason,
        "opened_at": time.time(),
        "closed_at": time.time(),
    })
    return {"status": "recorded"}


@app.post("/api/kill-switch")
def toggle_kill_switch(active: bool = True) -> Dict[str, Any]:
    risk_guard.emergency_kill = active
    return {"emergency_kill": risk_guard.emergency_kill}


@app.get("/api/status")
def get_status() -> Dict[str, Any]:
    counts = arms_engine.get_summary_counts()
    top_arms = sorted(
        arms_engine.arms.values(),
        key=lambda a: (a.status == "LIVE", a.shadow_winrate, a.shadow_total),
        reverse=True,
    )[:15]
    return {
        "account": LAST_STATE,
        "daily_start_equity": risk_guard.daily_start_equity,
        "daily_peak_equity": risk_guard.daily_peak_equity,
        "daily_target_usd": CONFIG.daily_target_profit_usd,
        "emergency_kill": risk_guard.emergency_kill,
        "counts": counts,
        "news": {
            "btc_sentiment": news_brain.latest.btc_sentiment,
            "gold_sentiment": news_brain.latest.gold_sentiment,
            "high_impact_alert": news_brain.latest.high_impact_alert,
            "headlines": news_brain.latest.headlines[:6],
        },
        "top_arms": [
            {
                "arm_id": a.arm_id,
                "symbol": a.symbol,
                "archetype": a.archetype,
                "timeframe": a.timeframe,
                "status": a.status,
                "shadow_total": a.shadow_total,
                "shadow_winrate": round(a.shadow_winrate * 100, 1),
                "profit_factor": round(a.profit_factor, 2),
                "live_pnl": round(a.live_pnl, 2),
            }
            for a in top_arms
        ],
        "debates": db.get_recent_debates(limit=8),
    }
