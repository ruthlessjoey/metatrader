from dataclasses import dataclass
from typing import Dict, Tuple

from config import CONFIG, EQUITY_LOT_LADDER, SYMBOLS


@dataclass
class GuardStatus:
    can_trade_live: bool
    reason: str
    max_lot_allowed: float
    max_concurrent_trades: int
    daily_start_equity: float
    daily_peak_equity: float
    profit_guard_floor: float
    profit_guard_active: bool


class RiskAndProfitGuard:
    """
    Enforces Exness Standard survival math on a $10+ deposit:
    - Equity-gated lot ladder (0.01 at $10 up to 0.50 at $1,000+)
    - Margin & 0% Stop-Out buffer checks
    - Daily Drawdown Guard (-25% hard pause)
    - Trailing Profit Guard (locks 55% of peak daily gain once >= +15%)
    - Spread Spike Filter
    """

    def __init__(self, start_equity: float = CONFIG.initial_deposit_usd) -> None:
        self.daily_start_equity = max(start_equity, 1.0)
        self.daily_peak_equity = self.daily_start_equity
        self.emergency_kill = False

    def reset_daily(self, current_equity: float) -> None:
        self.daily_start_equity = max(current_equity, 1.0)
        self.daily_peak_equity = self.daily_start_equity

    def get_lot_cap(self, equity: float) -> Tuple[float, int]:
        allowed_lot = 0.01
        max_concurrent = 1
        for min_eq, lot_cap, max_trades in EQUITY_LOT_LADDER:
            if equity >= min_eq:
                allowed_lot = lot_cap
                max_concurrent = max_trades
        return allowed_lot, max_concurrent

    def estimate_required_margin(
        self, symbol: str, lot: float, price: float, leverage: int
    ) -> float:
        spec = SYMBOLS[symbol]
        notional = lot * spec.contract_size * price
        return notional / max(leverage, 1)

    def evaluate_guards(
        self,
        equity: float,
        free_margin: float,
        open_live_count: int,
    ) -> GuardStatus:
        if equity > self.daily_peak_equity:
            self.daily_peak_equity = equity

        lot_cap, max_concurrent = self.get_lot_cap(equity)
        daily_pnl = equity - self.daily_start_equity
        daily_peak_gain = self.daily_peak_equity - self.daily_start_equity

        # Daily Drawdown Guard
        dd_floor = self.daily_start_equity * (1.0 - CONFIG.max_daily_drawdown_pct)

        # Profit Guard activation (+15% above daily start)
        pg_active = daily_peak_gain >= (
            self.daily_start_equity * CONFIG.profit_guard_activation_pct
        )
        pg_floor = (
            self.daily_start_equity
            + (daily_peak_gain * CONFIG.profit_guard_retain_ratio)
            if pg_active
            else dd_floor
        )

        if self.emergency_kill:
            return GuardStatus(
                False,
                "Emergency Kill Switch active",
                lot_cap,
                max_concurrent,
                self.daily_start_equity,
                self.daily_peak_equity,
                pg_floor,
                pg_active,
            )

        if equity <= dd_floor:
            return GuardStatus(
                False,
                f"Daily drawdown guard triggered (${equity:.2f} <= ${dd_floor:.2f})",
                lot_cap,
                max_concurrent,
                self.daily_start_equity,
                self.daily_peak_equity,
                pg_floor,
                pg_active,
            )

        if pg_active and equity <= pg_floor:
            return GuardStatus(
                False,
                f"Profit Guard locked gains (${equity:.2f} <= ${pg_floor:.2f})",
                lot_cap,
                max_concurrent,
                self.daily_start_equity,
                self.daily_peak_equity,
                pg_floor,
                pg_active,
            )

        if open_live_count >= max_concurrent:
            return GuardStatus(
                False,
                f"Max concurrent live trades reached ({open_live_count}/{max_concurrent})",
                lot_cap,
                max_concurrent,
                self.daily_start_equity,
                self.daily_peak_equity,
                pg_floor,
                pg_active,
            )

        if free_margin < 2.0:
            return GuardStatus(
                False,
                f"Insufficient free margin (${free_margin:.2f} < $2.00)",
                lot_cap,
                max_concurrent,
                self.daily_start_equity,
                self.daily_peak_equity,
                pg_floor,
                pg_active,
            )

        if daily_pnl >= CONFIG.daily_target_profit_usd:
            return GuardStatus(
                False,
                f"24h Net Profit Target reached (${daily_pnl:.2f} >= ${CONFIG.daily_target_profit_usd:.2f})",
                lot_cap,
                max_concurrent,
                self.daily_start_equity,
                self.daily_peak_equity,
                pg_floor,
                pg_active,
            )

        return GuardStatus(
            True,
            "All Risk & Profit Guards clear",
            lot_cap,
            max_concurrent,
            self.daily_start_equity,
            self.daily_peak_equity,
            pg_floor,
            pg_active,
        )

    def compute_position_lot(
        self,
        symbol: str,
        equity: float,
        free_margin: float,
        price: float,
        sl_distance_price: float,
        leverage: int,
        confidence_score: float,
    ) -> float:
        spec = SYMBOLS[symbol]
        lot_cap, _ = self.get_lot_cap(equity)

        # Risk budget per trade (e.g. 15% of equity; on $10 = $1.50)
        risk_budget = max(equity * CONFIG.max_risk_per_trade_pct, 0.50)
        if sl_distance_price <= 0:
            return spec.min_lot

        dollar_risk_per_lot = sl_distance_price * spec.contract_size
        risk_lot = risk_budget / max(dollar_risk_per_lot, 1e-6)

        # Scale slightly by debate consensus (72..100 -> 0.7x..1.0x)
        conf_mult = min(max((confidence_score - 50.0) / 50.0, 0.5), 1.0)
        raw_lot = min(risk_lot * conf_mult, lot_cap, spec.max_lot)

        # Margin safety check (never use > 45% of free margin on 1 position)
        while raw_lot >= spec.min_lot:
            req_margin = self.estimate_required_margin(symbol, raw_lot, price, leverage)
            if req_margin <= free_margin * 0.45:
                break
            raw_lot -= spec.lot_step

        final_lot = max(spec.min_lot, round(raw_lot / spec.lot_step) * spec.lot_step)
        # Final check even for min_lot
        if self.estimate_required_margin(symbol, final_lot, price, leverage) > free_margin * 0.85:
            return 0.0
        return round(min(final_lot, lot_cap, spec.max_lot), 2)

    def check_spread(self, symbol: str, spread_points: float) -> Tuple[bool, str]:
        spec = SYMBOLS[symbol]
        if spread_points > spec.max_spread_points:
            return False, f"Spread spike on {symbol}: {spread_points:.1f} > {spec.max_spread_points:.1f}"
        return True, "Spread normal"
