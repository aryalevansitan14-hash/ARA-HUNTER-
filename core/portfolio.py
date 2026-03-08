"""
core/portfolio.py
Paper trading engine — simulasi beli/jual tanpa uang nyata.
Semua posisi dan histori disimpan ke JSON lokal.
"""
import json
import logging
from datetime import datetime, date
from pathlib import Path
from typing import List, Dict, Optional
from dataclasses import dataclass, asdict, field

logger = logging.getLogger(__name__)


@dataclass
class Trade:
    id: str
    ticker: str
    action: str                 # "BUY" | "SELL"
    date: str                   # ISO format
    price: float
    shares: int
    gross_value: float
    commission: float
    net_value: float
    reason: str = ""
    pnl: float = 0.0            # Diisi saat SELL
    pnl_pct: float = 0.0


@dataclass
class Position:
    ticker: str
    shares: int
    entry_price: float
    entry_date: str
    entry_score: float = 0.0
    days_held: int = 0
    current_price: float = 0.0
    unrealized_pnl: float = 0.0
    unrealized_pnl_pct: float = 0.0
    streak_count: int = 0       # Untuk tracking streak ARA


class PaperPortfolio:
    """
    Portfolio simulasi yang persist ke file JSON.
    Thread-safe untuk single-process.
    """

    def __init__(self, config: dict):
        cfg_pt  = config.get("paper_trading", {})
        cfg_pf  = config.get("portfolio", {})
        out_cfg = config.get("output", {})

        self.initial_capital    = cfg_pf.get("initial_capital", 100_000_000)
        self.max_pos_pct        = cfg_pf.get("max_position_per_stock", 0.10)
        self.max_open           = cfg_pf.get("max_open_positions", 5)
        self.commission_pct     = cfg_pt.get("commission_pct", 0.2) / 100
        self.slippage_pct       = cfg_pt.get("slippage_pct", 0.5) / 100
        self.max_hold_days      = cfg_pt.get("max_hold_days", 3)
        self.exit_strategy      = cfg_pt.get("exit_strategy", "next_open")
        self.trailing_stop_pct  = cfg_pt.get("trailing_stop_pct", 7.0) / 100

        self._trades_path    = Path(out_cfg.get("save_trades_to", "./data/trades.json"))
        self._portfolio_path = Path(out_cfg.get("save_portfolio_to", "./data/portfolio.json"))
        self._trades_path.parent.mkdir(parents=True, exist_ok=True)

        self._load()

    # ── Persistence ──────────────────────────────────────────────
    def _load(self):
        if self._portfolio_path.exists():
            with open(self._portfolio_path) as f:
                data = json.load(f)
            self.cash = data.get("cash", self.initial_capital)
            self.positions: Dict[str, Position] = {
                k: Position(**v) for k, v in data.get("positions", {}).items()
            }
            self.trade_count = data.get("trade_count", 0)
        else:
            self.cash = self.initial_capital
            self.positions = {}
            self.trade_count = 0

        if self._trades_path.exists():
            with open(self._trades_path) as f:
                raw = json.load(f)
            self.trades: List[Trade] = [Trade(**t) for t in raw]
        else:
            self.trades = []

    def _save(self):
        portfolio_data = {
            "cash": self.cash,
            "initial_capital": self.initial_capital,
            "positions": {k: asdict(v) for k, v in self.positions.items()},
            "trade_count": self.trade_count,
            "last_updated": datetime.now().isoformat(),
        }
        with open(self._portfolio_path, "w") as f:
            json.dump(portfolio_data, f, indent=2, default=str)

        with open(self._trades_path, "w") as f:
            json.dump([asdict(t) for t in self.trades], f, indent=2, default=str)

    # ── Portfolio Stats ───────────────────────────────────────────
    @property
    def total_value(self) -> float:
        pos_value = sum(p.current_price * p.shares for p in self.positions.values())
        return self.cash + pos_value

    @property
    def total_pnl(self) -> float:
        return self.total_value - self.initial_capital

    @property
    def total_pnl_pct(self) -> float:
        return (self.total_pnl / self.initial_capital) * 100

    @property
    def open_slots(self) -> int:
        return self.max_open - len(self.positions)

    def can_buy(self, ticker: str) -> bool:
        if ticker in self.positions:
            return False  # Sudah punya
        if self.open_slots <= 0:
            return False
        return True

    def max_buy_value(self) -> float:
        return min(self.cash, self.initial_capital * self.max_pos_pct)

    # ── Actions ──────────────────────────────────────────────────
    def buy(self, ticker: str, price: float, score: float = 0,
            streak_count: int = 0, reason: str = "") -> Optional[Trade]:
        if not self.can_buy(ticker):
            logger.info(f"SKIP BUY {ticker}: {'already held' if ticker in self.positions else 'no slots'}")
            return None

        max_val = self.max_buy_value()
        if max_val < 100_000:
            logger.warning("Insufficient capital")
            return None

        # Apply slippage (beli lebih mahal sedikit)
        exec_price = price * (1 + self.slippage_pct)
        shares = int(max_val / exec_price / 100) * 100  # Round ke lot (100 lembar)
        if shares <= 0:
            logger.warning(f"Cannot buy even 1 lot of {ticker} at Rp{exec_price:.0f}")
            return None

        gross = shares * exec_price
        commission = gross * self.commission_pct
        net = gross + commission

        if net > self.cash:
            shares = int((self.cash / exec_price / (1 + self.commission_pct)) / 100) * 100
            if shares <= 0:
                return None
            gross = shares * exec_price
            commission = gross * self.commission_pct
            net = gross + commission

        self.cash -= net
        self.trade_count += 1
        trade = Trade(
            id=f"T{self.trade_count:05d}",
            ticker=ticker,
            action="BUY",
            date=datetime.now().isoformat(),
            price=exec_price,
            shares=shares,
            gross_value=gross,
            commission=commission,
            net_value=net,
            reason=reason,
        )
        self.trades.append(trade)

        self.positions[ticker] = Position(
            ticker=ticker,
            shares=shares,
            entry_price=exec_price,
            entry_date=datetime.now().date().isoformat(),
            entry_score=score,
            current_price=exec_price,
            streak_count=streak_count,
        )

        self._save()
        logger.info(f"✅ BUY  {ticker}: {shares} lembar @ Rp{exec_price:.0f} | Net: Rp{net:,.0f}")
        return trade

    def sell(self, ticker: str, price: float, reason: str = "") -> Optional[Trade]:
        if ticker not in self.positions:
            logger.warning(f"Cannot sell {ticker}: not in portfolio")
            return None

        pos = self.positions[ticker]
        exec_price = price * (1 - self.slippage_pct)  # Jual lebih murah
        gross = pos.shares * exec_price
        commission = gross * self.commission_pct
        net = gross - commission

        pnl = net - (pos.entry_price * pos.shares) - (pos.entry_price * pos.shares * self.commission_pct)
        pnl_pct = pnl / (pos.entry_price * pos.shares) * 100

        self.cash += net
        self.trade_count += 1
        trade = Trade(
            id=f"T{self.trade_count:05d}",
            ticker=ticker,
            action="SELL",
            date=datetime.now().isoformat(),
            price=exec_price,
            shares=pos.shares,
            gross_value=gross,
            commission=commission,
            net_value=net,
            reason=reason,
            pnl=pnl,
            pnl_pct=pnl_pct,
        )
        self.trades.append(trade)
        del self.positions[ticker]

        self._save()
        emoji = "💰" if pnl >= 0 else "💸"
        logger.info(f"{emoji} SELL {ticker}: @ Rp{exec_price:.0f} | PnL: {pnl_pct:+.1f}% (Rp{pnl:+,.0f})")
        return trade

    def update_prices(self, prices: Dict[str, float]):
        """Update harga dan unrealized PnL untuk semua posisi open."""
        for ticker, pos in self.positions.items():
            if ticker in prices:
                pos.current_price = prices[ticker]
                pos.unrealized_pnl = (pos.current_price - pos.entry_price) * pos.shares
                pos.unrealized_pnl_pct = (pos.current_price / pos.entry_price - 1) * 100
                pos.days_held += 1
        self._save()

    def get_exit_candidates(self, current_data: Dict[str, float]) -> List[str]:
        """
        Return list ticker yang harus di-SELL berdasarkan exit strategy.
        """
        to_sell = []
        for ticker, pos in self.positions.items():
            price = current_data.get(ticker, pos.current_price)

            # Rule 1: Max hold days
            if pos.days_held >= self.max_hold_days:
                to_sell.append((ticker, "max_hold_days"))
                continue

            # Rule 2: Trailing stop
            if self.exit_strategy == "trailing_stop":
                loss_pct = (price - pos.entry_price) / pos.entry_price * 100
                if loss_pct <= -self.trailing_stop_pct * 100:
                    to_sell.append((ticker, f"trailing_stop_{loss_pct:.1f}%"))
                    continue

        return to_sell

    # ── Reporting ────────────────────────────────────────────────
    def summary(self) -> dict:
        sell_trades = [t for t in self.trades if t.action == "SELL"]
        winners = [t for t in sell_trades if t.pnl >= 0]
        win_rate = len(winners) / len(sell_trades) * 100 if sell_trades else 0

        return {
            "cash": self.cash,
            "total_value": self.total_value,
            "total_pnl": self.total_pnl,
            "total_pnl_pct": round(self.total_pnl_pct, 2),
            "open_positions": len(self.positions),
            "total_trades": len(sell_trades),
            "win_rate": round(win_rate, 1),
            "avg_win": sum(t.pnl for t in winners) / len(winners) if winners else 0,
            "avg_loss": sum(t.pnl for t in sell_trades if t.pnl < 0) / max(1, len(sell_trades) - len(winners)),
        }
