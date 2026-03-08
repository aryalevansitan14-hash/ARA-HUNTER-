"""
main.py  (v2 — SQLite edition)
Entry point ARA Hunter Paper Trading System.

Cara jalankan:
  python main.py                        # Run harian sekali
  python main.py --mode dry-run         # Screen only, no trade
  python main.py --mode schedule        # Loop otomatis (cron internal)
  python main.py --mode report          # Summary portfolio
  python main.py --mode dashboard       # Full analytics dashboard
  python main.py --mode export          # Export trades ke CSV
  python main.py --mode monthly         # PnL per bulan
  python main.py --mode ticker          # Stats per saham
"""
import argparse
import json
import logging
import sys
import time
from datetime import datetime, date
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))

from core.data_fetcher import get_fetcher
from core.screener import ARAScreener
from core.portfolio_db import PaperPortfolio
from agent.ara_agent import ARAAgent


def setup_logging(level: str = "INFO"):
    log_dir = Path("./logs")
    log_dir.mkdir(exist_ok=True)
    log_file = log_dir / f"ara_{date.today()}.log"
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
        handlers=[
            logging.FileHandler(log_file),
            logging.StreamHandler(sys.stdout),
        ]
    )

logger = logging.getLogger("main")


def load_config(path: str = "config.yaml") -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def load_watchlist(config: dict) -> list:
    mode = config.get("watchlist_mode", "manual")
    if mode == "file":
        fpath = Path(config.get("watchlist_file", "./data/watchlist.txt"))
        if fpath.exists():
            tickers = [l.strip() for l in fpath.read_text().splitlines()
                       if l.strip() and not l.startswith("#")]
            logger.info(f"Watchlist: {len(tickers)} tickers")
            return tickers
    tickers = config.get("watchlist_manual", [])
    logger.info(f"Watchlist manual: {len(tickers)} tickers")
    return tickers


def generate_report(portfolio, screen_results, decisions, config) -> str:
    s     = portfolio.summary()
    today = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        "=" * 58,
        f"  ARA HUNTER — DAILY REPORT  {today}",
        "=" * 58, "",
        "📊 PORTFOLIO",
        f"  Total Value   : Rp{s['total_value']:>14,.0f}",
        f"  Cash          : Rp{s['cash']:>14,.0f}",
        f"  Total P&L     : Rp{s['total_pnl']:>+14,.0f}  ({s['total_pnl_pct']:+.2f}%)",
        f"  Profit Factor : {s['profit_factor']:.2f}x",
        f"  Win Rate      : {s['win_rate']:.1f}%  ({s['total_trades']} closed trades)",
        f"  Open Pos      : {s['open_positions']} / {config['portfolio']['max_open_positions']}",
        "",
    ]

    positions = portfolio.positions
    if positions:
        lines.append("OPEN POSITIONS")
        for ticker, pos in positions.items():
            lines.append(
                f"  {ticker:<12} {pos['shares']:>6} lbr @ Rp{pos['entry_price']:.0f}"
                f"  |  Unreal: {pos['unrealized_pnl_pct']:+.1f}%  |  Hold: {pos['days_held']}d"
            )
        lines.append("")

    passed = [r for r in screen_results if r.passes_filter]
    lines.append(f"SCREENING  ({len(passed)} passed / {len(screen_results)} total)")
    for r in screen_results[:10]:
        st  = "OK" if r.passes_filter else "--"
        sig = " | ".join(r.signals[:2]) if r.signals else ""
        lines.append(f"  [{st}] {r.ticker:<12} Score:{r.score:>5.1f}  "
                     f"Vol:{r.vol_ratio:>4.1f}x  5d:{r.ret_5d:>+5.1f}%  {sig}")
    lines.append("")

    if decisions.get("decisions"):
        lines.append("AI DECISIONS")
        for d in decisions["decisions"]:
            lines.append(f"  [{d['action']:<5}] {d['ticker']:<12} "
                         f"conf:{d.get('confidence',0)}/10 — {d.get('reason','')}")
        note = decisions.get("daily_note", "")
        if note:
            lines.append(f"  Note: {note}")
        lines.append("")

    lines.append("=" * 58)
    return "\n".join(lines)


def run_daily(config: dict, execute_trades: bool = True) -> dict:
    logger.info("ARA HUNTER — Daily Run Started")

    watchlist = load_watchlist(config)
    watchlist = watchlist[:config.get("agent", {}).get("max_tickers_per_run", 50)]

    fetcher = get_fetcher(config)
    data    = fetcher.fetch_batch(watchlist, period="3mo")
    if not data:
        logger.error("No data fetched. Abort.")
        return {}

    screener  = ARAScreener(config)
    results   = screener.screen_all(data)
    portfolio = PaperPortfolio(config)
    prices    = {t: float(df.iloc[-1]["close"]) for t, df in data.items()}
    portfolio.update_prices(prices)

    if execute_trades:
        for ticker, reason in portfolio.get_exit_candidates(prices):
            if prices.get(ticker, 0) > 0:
                portfolio.sell(ticker, prices[ticker], reason=reason)

    agent     = ARAAgent(config)
    decisions = agent.decide(results, portfolio.summary())

    if execute_trades:
        for d in [x for x in decisions.get("decisions", []) if x["action"] == "BUY"][:2]:
            ticker = d["ticker"]
            price  = prices.get(ticker, 0)
            if price > 0:
                r = next((x for x in results if x.ticker == ticker), None)
                portfolio.buy(ticker=ticker, price=price,
                              score=r.score if r else 0,
                              streak_count=r.streak_count if r else 0,
                              reason=d.get("reason", ""))

    report = generate_report(portfolio, results, decisions, config)
    print(report)

    out_cfg = config.get("output", {})
    if out_cfg.get("daily_report", True):
        rdir = Path(out_cfg.get("report_path", "./reports/"))
        rdir.mkdir(exist_ok=True)
        (rdir / f"report_{date.today()}.txt").write_text(report)

    logger.info("Daily run complete.")
    return decisions


def run_scheduled(config: dict):
    try:
        import schedule, pytz
    except ImportError:
        print("pip install schedule pytz")
        return

    run_time = config.get("agent", {}).get("schedule", "08:00")
    tz       = pytz.timezone(config.get("agent", {}).get("timezone", "Asia/Jakarta"))

    def job():
        if datetime.now(tz).weekday() >= 5 and \
           not config.get("agent", {}).get("run_on_weekends", False):
            logger.info("Weekend — skip.")
            return
        run_daily(config)

    schedule.every().day.at(run_time).do(job)
    logger.info(f"Scheduler aktif — run setiap hari kerja jam {run_time} WIB")
    while True:
        schedule.run_pending()
        time.sleep(30)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=[
        "run", "dry-run", "schedule",
        "report", "dashboard", "export", "monthly", "ticker"
    ], default="run")
    p.add_argument("--config",  default="config.yaml")
    p.add_argument("--ticker",  default="", help="Filter stats untuk 1 saham")
    p.add_argument("--output",  default="./reports/trades_export.csv")
    args = p.parse_args()

    config = load_config(args.config)
    setup_logging(config.get("output", {}).get("log_level", "INFO"))
    portfolio = PaperPortfolio(config)

    if args.mode in ("run", "dry-run"):
        run_daily(config, execute_trades=(args.mode == "run"))

    elif args.mode == "schedule":
        run_scheduled(config)

    elif args.mode == "report":
        print(json.dumps(portfolio.summary(), indent=2, default=str))

    elif args.mode == "dashboard":
        portfolio.print_dashboard()

    elif args.mode == "export":
        path = portfolio.export_trades(args.output)
        print(f"Export: {path}")

    elif args.mode == "monthly":
        for m in portfolio.monthly_pnl():
            sign = "+" if m["pnl"] >= 0 else ""
            print(f"{m['month']}  trades:{m['trades']:>3}  "
                  f"pnl:{sign}{m['pnl']:>12,.0f}  avg:{m['avg_pnl_pct']:>+5.1f}%  wins:{m['wins']}")

    elif args.mode == "ticker":
        for s in portfolio.ticker_stats(args.ticker or None):
            print(f"{s['ticker']:<12} trades:{s['total_trades']:>3}  "
                  f"win:{s['win_rate']:>5.1f}%  pnl:{s['total_pnl']:>+12,.0f}  "
                  f"avg:{s['avg_pnl_pct']:>+5.1f}%  hold:{s['avg_hold']}d")
