"""
core/portfolio_db.py
Paper trading engine dengan SQLite backend.
Menggantikan portfolio.py (JSON) dengan database yang bisa di-query.

Fitur tambahan vs JSON:
- Query histori trade (per ticker, per bulan, per strategi)
- Win rate per saham
- Equity curve harian
- Drawdown tracking
- Export ke CSV/Excel
"""
import sqlite3
import logging
from datetime import datetime, date
from pathlib import Path
from typing import List, Dict, Optional, Tuple
from contextlib import contextmanager
from dataclasses import dataclass

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────
#  DATABASE SCHEMA
# ─────────────────────────────────────────────
SCHEMA = """
-- Semua trade (BUY dan SELL)
CREATE TABLE IF NOT EXISTS trades (
    id          TEXT PRIMARY KEY,
    ticker      TEXT NOT NULL,
    action      TEXT NOT NULL,          -- BUY | SELL
    trade_date  TEXT NOT NULL,          -- ISO datetime
    price       REAL NOT NULL,
    shares      INTEGER NOT NULL,
    gross_value REAL NOT NULL,
    commission  REAL NOT NULL,
    net_value   REAL NOT NULL,
    reason      TEXT DEFAULT '',
    pnl         REAL DEFAULT 0,         -- Diisi saat SELL
    pnl_pct     REAL DEFAULT 0,
    hold_days   INTEGER DEFAULT 0,      -- Diisi saat SELL
    created_at  TEXT DEFAULT (datetime('now'))
);

-- Posisi open saat ini
CREATE TABLE IF NOT EXISTS positions (
    ticker              TEXT PRIMARY KEY,
    shares              INTEGER NOT NULL,
    entry_price         REAL NOT NULL,
    entry_date          TEXT NOT NULL,
    entry_score         REAL DEFAULT 0,
    days_held           INTEGER DEFAULT 0,
    current_price       REAL DEFAULT 0,
    unrealized_pnl      REAL DEFAULT 0,
    unrealized_pnl_pct  REAL DEFAULT 0,
    streak_count        INTEGER DEFAULT 0,
    updated_at          TEXT DEFAULT (datetime('now'))
);

-- Snapshot harian portfolio (untuk equity curve)
CREATE TABLE IF NOT EXISTS daily_snapshots (
    snap_date       TEXT NOT NULL,
    cash            REAL NOT NULL,
    positions_value REAL NOT NULL,
    total_value     REAL NOT NULL,
    total_pnl       REAL NOT NULL,
    total_pnl_pct   REAL NOT NULL,
    open_positions  INTEGER DEFAULT 0,
    PRIMARY KEY (snap_date)
);

-- Konfigurasi & state
CREATE TABLE IF NOT EXISTS config (
    key     TEXT PRIMARY KEY,
    value   TEXT NOT NULL
);

-- Index untuk query cepat
CREATE INDEX IF NOT EXISTS idx_trades_ticker ON trades(ticker);
CREATE INDEX IF NOT EXISTS idx_trades_date   ON trades(trade_date);
CREATE INDEX IF NOT EXISTS idx_trades_action ON trades(action);
"""


# ─────────────────────────────────────────────
#  DB MANAGER
# ─────────────────────────────────────────────
class Database:
    def __init__(self, db_path: str = "./data/ara_hunter.db"):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self):
        with self.conn() as con:
            con.executescript(SCHEMA)
        logger.info(f"Database ready: {self.path}")

    @contextmanager
    def conn(self):
        """Context manager — auto commit/rollback."""
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")   # Lebih cepat untuk concurrent reads
        con.execute("PRAGMA foreign_keys=ON")
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def get(self, key: str, default=None):
        with self.conn() as con:
            row = con.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_config(self, key: str, value: str):
        with self.conn() as con:
            con.execute("INSERT OR REPLACE INTO config(key,value) VALUES(?,?)", (key, value))


# ─────────────────────────────────────────────
#  PORTFOLIO ENGINE
# ─────────────────────────────────────────────
class PaperPortfolio:
    """
    Portfolio paper trading dengan SQLite backend.
    Drop-in replacement untuk portfolio.py (JSON).
    """

    def __init__(self, config: dict):
        cfg_pt  = config.get("paper_trading", {})
        cfg_pf  = config.get("portfolio", {})
        out_cfg = config.get("output", {})

        self.initial_capital   = cfg_pf.get("initial_capital", 100_000_000)
        self.max_pos_pct       = cfg_pf.get("max_position_per_stock", 0.10)
        self.max_open          = cfg_pf.get("max_open_positions", 5)
        self.commission_pct    = cfg_pt.get("commission_pct", 0.2) / 100
        self.slippage_pct      = cfg_pt.get("slippage_pct", 0.5) / 100
        self.max_hold_days     = cfg_pt.get("max_hold_days", 3)
        self.exit_strategy     = cfg_pt.get("exit_strategy", "next_open")
        self.trailing_stop_pct = cfg_pt.get("trailing_stop_pct", 7.0) / 100

        db_path = out_cfg.get("db_path", "./data/ara_hunter.db")
        self.db = Database(db_path)

        # Init cash jika DB baru
        if not self.db.get("cash"):
            self.db.set_config("cash", str(self.initial_capital))
            self.db.set_config("trade_count", "0")
            logger.info(f"New portfolio initialized. Capital: Rp{self.initial_capital:,.0f}")

    # ── Properties ───────────────────────────────────────────────
    @property
    def cash(self) -> float:
        return float(self.db.get("cash", self.initial_capital))

    @cash.setter
    def cash(self, value: float):
        self.db.set_config("cash", str(value))

    @property
    def trade_count(self) -> int:
        return int(self.db.get("trade_count", 0))

    @trade_count.setter
    def trade_count(self, value: int):
        self.db.set_config("trade_count", str(value))

    @property
    def positions(self) -> Dict[str, dict]:
        with self.db.conn() as con:
            rows = con.execute("SELECT * FROM positions").fetchall()
            return {r["ticker"]: dict(r) for r in rows}

    @property
    def total_value(self) -> float:
        with self.db.conn() as con:
            pos_val = con.execute(
                "SELECT SUM(current_price * shares) FROM positions"
            ).fetchone()[0] or 0
        return self.cash + pos_val

    @property
    def total_pnl(self) -> float:
        return self.total_value - self.initial_capital

    @property
    def total_pnl_pct(self) -> float:
        return (self.total_pnl / self.initial_capital) * 100

    @property
    def open_slots(self) -> int:
        with self.db.conn() as con:
            count = con.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
        return self.max_open - count

    def can_buy(self, ticker: str) -> bool:
        with self.db.conn() as con:
            exists = con.execute(
                "SELECT 1 FROM positions WHERE ticker=?", (ticker,)
            ).fetchone()
        if exists:
            return False
        return self.open_slots > 0

    def max_buy_value(self) -> float:
        return min(self.cash, self.initial_capital * self.max_pos_pct)

    # ── BUY ──────────────────────────────────────────────────────
    def buy(self, ticker: str, price: float, score: float = 0,
            streak_count: int = 0, reason: str = "") -> Optional[dict]:
        if not self.can_buy(ticker):
            logger.info(f"SKIP BUY {ticker}: already held or no slots")
            return None

        max_val = self.max_buy_value()
        if max_val < 100_000:
            logger.warning("Insufficient capital")
            return None

        exec_price = price * (1 + self.slippage_pct)
        shares = int(max_val / exec_price / 100) * 100
        if shares <= 0:
            logger.warning(f"Cannot buy 1 lot of {ticker} @ Rp{exec_price:.0f}")
            return None

        gross      = shares * exec_price
        commission = gross * self.commission_pct
        net        = gross + commission

        if net > self.cash:
            shares = int((self.cash / exec_price / (1 + self.commission_pct)) / 100) * 100
            if shares <= 0:
                return None
            gross      = shares * exec_price
            commission = gross * self.commission_pct
            net        = gross + commission

        self.trade_count += 1
        trade_id   = f"T{self.trade_count:05d}"
        now_str    = datetime.now().isoformat()

        with self.db.conn() as con:
            con.execute("""
                INSERT INTO trades (id,ticker,action,trade_date,price,shares,
                                   gross_value,commission,net_value,reason)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (trade_id, ticker, "BUY", now_str, exec_price, shares,
                  gross, commission, net, reason))

            con.execute("""
                INSERT OR REPLACE INTO positions
                (ticker,shares,entry_price,entry_date,entry_score,
                 current_price,streak_count,updated_at)
                VALUES (?,?,?,?,?,?,?,?)
            """, (ticker, shares, exec_price, now_str, score,
                  exec_price, streak_count, now_str))

        self.cash -= net
        logger.info(f"✅ BUY  {ticker}: {shares} lembar @ Rp{exec_price:.0f} | "
                    f"Net: Rp{net:,.0f} | Cash sisa: Rp{self.cash:,.0f}")
        return {"id": trade_id, "ticker": ticker, "shares": shares, "price": exec_price}

    # ── SELL ─────────────────────────────────────────────────────
    def sell(self, ticker: str, price: float, reason: str = "") -> Optional[dict]:
        with self.db.conn() as con:
            pos = con.execute(
                "SELECT * FROM positions WHERE ticker=?", (ticker,)
            ).fetchone()

        if not pos:
            logger.warning(f"Cannot sell {ticker}: not in portfolio")
            return None

        exec_price  = price * (1 - self.slippage_pct)
        shares      = pos["shares"]
        gross       = shares * exec_price
        commission  = gross * self.commission_pct
        net         = gross - commission
        cost_basis  = pos["entry_price"] * shares * (1 + self.commission_pct)
        pnl         = net - cost_basis
        pnl_pct     = pnl / cost_basis * 100
        hold_days   = pos["days_held"]

        self.trade_count += 1
        trade_id = f"T{self.trade_count:05d}"
        now_str  = datetime.now().isoformat()

        with self.db.conn() as con:
            con.execute("""
                INSERT INTO trades (id,ticker,action,trade_date,price,shares,
                                   gross_value,commission,net_value,reason,
                                   pnl,pnl_pct,hold_days)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (trade_id, ticker, "SELL", now_str, exec_price, shares,
                  gross, commission, net, reason, pnl, pnl_pct, hold_days))

            con.execute("DELETE FROM positions WHERE ticker=?", (ticker,))

        self.cash += net
        emoji = "💰" if pnl >= 0 else "💸"
        logger.info(f"{emoji} SELL {ticker}: @ Rp{exec_price:.0f} | "
                    f"PnL: {pnl_pct:+.1f}% (Rp{pnl:+,.0f}) | Hold: {hold_days}d")
        return {"id": trade_id, "ticker": ticker, "pnl": pnl, "pnl_pct": pnl_pct}

    # ── UPDATE PRICES ─────────────────────────────────────────────
    def update_prices(self, prices: Dict[str, float]):
        now_str = datetime.now().isoformat()
        with self.db.conn() as con:
            for ticker, price in prices.items():
                pos = con.execute(
                    "SELECT entry_price, shares FROM positions WHERE ticker=?",
                    (ticker,)
                ).fetchone()
                if pos:
                    unreal_pnl     = (price - pos["entry_price"]) * pos["shares"]
                    unreal_pnl_pct = (price / pos["entry_price"] - 1) * 100
                    con.execute("""
                        UPDATE positions
                        SET current_price=?, unrealized_pnl=?, unrealized_pnl_pct=?,
                            days_held=days_held+1, updated_at=?
                        WHERE ticker=?
                    """, (price, unreal_pnl, unreal_pnl_pct, now_str, ticker))

        # Simpan snapshot harian
        self._save_daily_snapshot()

    def _save_daily_snapshot(self):
        today = date.today().isoformat()
        tv    = self.total_value
        with self.db.conn() as con:
            pos_count = con.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
            con.execute("""
                INSERT OR REPLACE INTO daily_snapshots
                (snap_date, cash, positions_value, total_value,
                 total_pnl, total_pnl_pct, open_positions)
                VALUES (?,?,?,?,?,?,?)
            """, (today, self.cash, tv - self.cash, tv,
                  self.total_pnl, self.total_pnl_pct, pos_count))

    # ── EXIT CHECK ────────────────────────────────────────────────
    def get_exit_candidates(self, current_prices: Dict[str, float]) -> List[Tuple[str, str]]:
        to_sell = []
        with self.db.conn() as con:
            rows = con.execute("SELECT * FROM positions").fetchall()
        for pos in rows:
            ticker = pos["ticker"]
            price  = current_prices.get(ticker, pos["current_price"])
            if pos["days_held"] >= self.max_hold_days:
                to_sell.append((ticker, f"max_hold_{pos['days_held']}d"))
                continue
            if self.exit_strategy == "trailing_stop":
                loss = (price - pos["entry_price"]) / pos["entry_price"]
                if loss <= -self.trailing_stop_pct:
                    to_sell.append((ticker, f"trailing_stop_{loss*100:.1f}%"))
        return to_sell

    # ── ANALYTICS (hanya ada di versi SQLite ini) ─────────────────
    def summary(self) -> dict:
        with self.db.conn() as con:
            sell_trades = con.execute(
                "SELECT COUNT(*), SUM(pnl), AVG(pnl_pct), AVG(hold_days) "
                "FROM trades WHERE action='SELL'"
            ).fetchone()
            winners = con.execute(
                "SELECT COUNT(*), AVG(pnl) FROM trades WHERE action='SELL' AND pnl>=0"
            ).fetchone()
            losers = con.execute(
                "SELECT COUNT(*), AVG(pnl) FROM trades WHERE action='SELL' AND pnl<0"
            ).fetchone()

        total_trades = sell_trades[0] or 0
        win_count    = winners[0] or 0
        win_rate     = (win_count / total_trades * 100) if total_trades else 0

        return {
            "cash":              self.cash,
            "total_value":       self.total_value,
            "total_pnl":         self.total_pnl,
            "total_pnl_pct":     round(self.total_pnl_pct, 2),
            "open_positions":    len(self.positions),
            "total_trades":      total_trades,
            "win_rate":          round(win_rate, 1),
            "avg_win_rp":        round(winners[1] or 0, 0),
            "avg_loss_rp":       round(losers[1] or 0, 0),
            "avg_hold_days":     round(sell_trades[3] or 0, 1),
            "profit_factor":     self._profit_factor(),
        }

    def _profit_factor(self) -> float:
        with self.db.conn() as con:
            gross_win  = con.execute(
                "SELECT COALESCE(SUM(pnl),0) FROM trades WHERE action='SELL' AND pnl>0"
            ).fetchone()[0]
            gross_loss = con.execute(
                "SELECT COALESCE(ABS(SUM(pnl)),1) FROM trades WHERE action='SELL' AND pnl<0"
            ).fetchone()[0]
        return round(gross_win / max(gross_loss, 1), 2)

    def ticker_stats(self, ticker: str = None) -> List[dict]:
        """Win rate per saham — query yang tidak mungkin di JSON."""
        where = "WHERE ticker=?" if ticker else ""
        params = (ticker,) if ticker else ()
        with self.db.conn() as con:
            rows = con.execute(f"""
                SELECT
                    ticker,
                    COUNT(*) AS total_trades,
                    SUM(CASE WHEN pnl>=0 THEN 1 ELSE 0 END) AS wins,
                    ROUND(100.0*SUM(CASE WHEN pnl>=0 THEN 1 ELSE 0 END)/COUNT(*),1) AS win_rate,
                    ROUND(SUM(pnl),0) AS total_pnl,
                    ROUND(AVG(pnl_pct),2) AS avg_pnl_pct,
                    ROUND(AVG(hold_days),1) AS avg_hold
                FROM trades
                WHERE action='SELL' {('AND ticker=?' if ticker else '')}
                GROUP BY ticker
                ORDER BY total_pnl DESC
            """, params).fetchall()
        return [dict(r) for r in rows]

    def monthly_pnl(self) -> List[dict]:
        """PnL per bulan untuk tracking performance."""
        with self.db.conn() as con:
            rows = con.execute("""
                SELECT
                    strftime('%Y-%m', trade_date) AS month,
                    COUNT(*) AS trades,
                    ROUND(SUM(pnl),0) AS pnl,
                    ROUND(AVG(pnl_pct),2) AS avg_pnl_pct,
                    SUM(CASE WHEN pnl>=0 THEN 1 ELSE 0 END) AS wins
                FROM trades
                WHERE action='SELL'
                GROUP BY month
                ORDER BY month
            """).fetchall()
        return [dict(r) for r in rows]

    def equity_curve(self) -> List[dict]:
        """Equity curve harian untuk visualisasi."""
        with self.db.conn() as con:
            rows = con.execute("""
                SELECT snap_date, total_value, total_pnl_pct, open_positions
                FROM daily_snapshots
                ORDER BY snap_date
            """).fetchall()
        return [dict(r) for r in rows]

    def export_trades(self, output_path: str = "./reports/trades_export.csv"):
        """Export semua trade ke CSV untuk analisis di Excel."""
        import csv
        with self.db.conn() as con:
            rows = con.execute(
                "SELECT * FROM trades ORDER BY trade_date"
            ).fetchall()
        if not rows:
            logger.info("No trades to export.")
            return
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows([dict(r) for r in rows])
        logger.info(f"Exported {len(rows)} trades to {output_path}")
        return output_path

    def print_dashboard(self):
        """Print analytics dashboard ke terminal."""
        s = self.summary()
        print("\n" + "═"*55)
        print("  📊 ARA HUNTER — PORTFOLIO ANALYTICS")
        print("═"*55)
        print(f"  Total Value    : Rp{s['total_value']:>14,.0f}")
        print(f"  Cash           : Rp{s['cash']:>14,.0f}")
        print(f"  Total P&L      : Rp{s['total_pnl']:>+14,.0f} ({s['total_pnl_pct']:+.2f}%)")
        print(f"  Profit Factor  : {s['profit_factor']:.2f}×")
        print()
        print(f"  Closed Trades  : {s['total_trades']}")
        print(f"  Win Rate       : {s['win_rate']:.1f}%")
        print(f"  Avg Win        : Rp{s['avg_win_rp']:>+,.0f}")
        print(f"  Avg Loss       : Rp{s['avg_loss_rp']:>+,.0f}")
        print(f"  Avg Hold       : {s['avg_hold_days']} hari")

        # Monthly
        monthly = self.monthly_pnl()
        if monthly:
            print("\n  📅 PnL BULANAN")
            print(f"  {'Bulan':<10} {'Trades':>6} {'PnL (Rp)':>14} {'Avg%':>7} {'Wins':>5}")
            print("  " + "─"*46)
            for m in monthly:
                bar = "▓" * min(int(abs(m['pnl']) / 500_000), 15)
                sign = "+" if m['pnl'] >= 0 else ""
                print(f"  {m['month']:<10} {m['trades']:>6} "
                      f"{sign}{m['pnl']:>13,.0f} {m['avg_pnl_pct']:>+6.1f}% "
                      f"{m['wins']:>5}  {bar}")

        # Top tickers
        ticker_stats = self.ticker_stats()
        if ticker_stats:
            print("\n  🏆 PERFORMA PER SAHAM")
            print(f"  {'Ticker':<12} {'Trades':>6} {'Win%':>6} {'Total PnL':>14} {'Avg%':>7}")
            print("  " + "─"*50)
            for t in ticker_stats[:10]:
                print(f"  {t['ticker']:<12} {t['total_trades']:>6} "
                      f"{t['win_rate']:>5.1f}% {t['total_pnl']:>+13,.0f} "
                      f"{t['avg_pnl_pct']:>+6.1f}%")
        print("═"*55 + "\n")
