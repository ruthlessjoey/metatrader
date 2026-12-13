import os
from dataclasses import dataclass
from typing import Dict, List, Tuple


@dataclass
class SymbolSpec:
    name: str
    aliases: Tuple[str, ...]
    contract_size: float  # XAUUSD = 100 oz, BTCUSD = 1 BTC
    min_lot: float = 0.01
    max_lot: float = 0.50
    lot_step: float = 0.01
    default_leverage: int = 2000
    hmr_leverage: int = 200  # High Margin Requirement / Crypto / News
    max_spread_points: float = 450.0


SYMBOLS: Dict[str, SymbolSpec] = {
    "XAUUSD": SymbolSpec(
        name="XAUUSD",
        aliases=("XAUUSD", "XAUUSDm", "XAUUSDc"),
        contract_size=100.0,
        default_leverage=2000,
        hmr_leverage=200,
        max_spread_points=60.0,
    ),
    "BTCUSD": SymbolSpec(
        name="BTCUSD",
        aliases=("BTCUSD", "BTCUSDm", "BTCUSDc"),
        contract_size=1.0,
        default_leverage=400,
        hmr_leverage=200,
        max_spread_points=800.0,
    ),
}

# Equity-Gated Dynamic Lot Ladder (prevents $10 instant stop-out while unlocking 0.01 -> 0.50 as equity grows)
# Format: (min_equity_usd, max_lot_allowed, max_concurrent_live_trades)
EQUITY_LOT_LADDER: List[Tuple[float, float, int]] = [
    (0.0, 0.01, 1),       # $10 - $24.99: strictly 0.01 lot, 1 live trade
    (25.0, 0.02, 2),      # $25 - $49.99: up to 0.02 lot
    (50.0, 0.04, 2),      # $50 - $99.99: up to 0.04 lot
    (100.0, 0.08, 3),     # $100 - $249.99: up to 0.08 lot
    (250.0, 0.15, 4),     # $250 - $499.99: up to 0.15 lot
    (500.0, 0.30, 5),     # $500 - $999.99: up to 0.30 lot
    (1000.0, 0.50, 6),    # $1000+: full 0.50 lot ceiling unlocked
]


@dataclass
class LabConfig:
    max_arms: int = 1000
    initial_deposit_usd: float = float(os.getenv("INITIAL_DEPOSIT_USD", "10.0"))
    daily_target_profit_usd: float = float(os.getenv("DAILY_TARGET_USD", "250.0"))

    # Probation -> Live Graduation Rules
    probation_min_trades: int = 30
    graduation_min_winrate: float = 0.70
    graduation_min_profit_factor: float = 1.60
    demotion_winrate_floor: float = 0.60
    demotion_rolling_window: int = 20

    # Debate Council Consensus Thresholds
    open_consensus_threshold: float = 72.0
    close_consensus_threshold: float = 68.0

    # Risk & Profit Guards
    max_daily_drawdown_pct: float = 0.25       # Pause live trading if daily equity drops 25%
    profit_guard_activation_pct: float = 0.15  # Activate trailing equity lock after +15% daily gain
    profit_guard_retain_ratio: float = 0.55    # Lock at least 55% of peak daily profit
    max_risk_per_trade_pct: float = 0.15       # Cap SL risk at 15% of equity (min $1.50 on $10)

    # News Guard
    news_poll_interval_sec: int = 120
    news_blackout_minutes: int = 10

    # Server & Bridge
    api_secret: str = os.getenv("LAB_API_SECRET", "change-me-exness-lab-secret")
    db_path: str = os.getenv("LAB_DB_PATH", "lab_state.db")


CONFIG = LabConfig()
