"""
🌙 Gap Ultimate Strategy — Paper Trading Bot
=============================================
Identical logic to gap_strategy_live.py — NO real orders.
Simulates entries/exits, tracks P&L, logs every signal.

Outputs:
  - gap_paper.log          live terminal log
  - gap_paper_trades.csv   every completed trade
  - gap_paper_equity.csv   equity curve (updated each candle)

Run:
  python gap_strategy_paper.py
"""

import os
import csv
import time
import logging
import requests
import pandas as pd
import numpy as np
import talib
from datetime import datetime, timezone
from dotenv import load_dotenv

load_dotenv()

# ── Logging ───────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)s  %(message)s",
    handlers=[
        logging.FileHandler("gap_paper.log"),
        logging.StreamHandler()
    ]
)
log = logging.getLogger("GapPaper")

# ── Config ────────────────────────────────────────────────────
MOONDEV_API_KEY     = os.getenv("MOONDEV_API_KEY")
SYMBOL              = "BTC"
TIMEFRAME           = "1h"
CANDLES_NEEDED      = 150

GAP_UP_PERCENT      = 1.0
TAKE_PROFIT_PERCENT = 2.5
STOP_LOSS_PERCENT   = 2.0

UO_PERIOD1, UO_PERIOD2, UO_PERIOD3 = 7, 14, 28
UO_OVERSOLD         = 30
ADX_PERIOD          = 14
ADX_THRESHOLD       = 25
ADX_STRONG          = 40
MFI_PERIOD          = 14
MFI_OVERSOLD        = 30

PAPER_CAPITAL       = float(os.getenv("PAPER_CAPITAL",  "10000"))  # starting $
USD_PER_TRADE       = float(os.getenv("USD_PER_TRADE",  "1000"))   # $ per trade
CHECK_INTERVAL_SEC  = 60 * 5

TRADES_CSV          = "gap_paper_trades.csv"
EQUITY_CSV          = "gap_paper_equity.csv"

MOONDEV_BASE        = "https://api.moondev.com"

# ── Paper trade state ─────────────────────────────────────────
class PaperState:
    def __init__(self, capital: float):
        self.capital        = capital
        self.equity         = capital
        self.position       = None      # dict when in trade
        self.trades         = []
        self.total_trades   = 0
        self.wins           = 0
        self.losses         = 0

    @property
    def win_rate(self) -> float:
        if self.total_trades == 0:
            return 0.0
        return (self.wins / self.total_trades) * 100

    @property
    def total_pnl(self) -> float:
        return self.equity - self.capital

    def summary(self) -> str:
        return (
            f"Equity: ${self.equity:,.2f}  "
            f"PnL: ${self.total_pnl:+,.2f}  "
            f"Trades: {self.total_trades}  "
            f"WR: {self.win_rate:.1f}%  "
            f"W/L: {self.wins}/{self.losses}"
        )


state = PaperState(PAPER_CAPITAL)


# ── CSV helpers ───────────────────────────────────────────────
def init_csvs():
    if not os.path.exists(TRADES_CSV):
        with open(TRADES_CSV, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow([
                "trade_id", "entry_time", "exit_time",
                "entry_price", "exit_price", "sl", "tp",
                "size_usd", "pnl_usd", "pnl_pct",
                "exit_reason", "score",
                "gap_pct", "uo", "adx", "mfi"
            ])

    if not os.path.exists(EQUITY_CSV):
        with open(EQUITY_CSV, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time", "equity", "position", "total_trades", "win_rate"])


def log_trade(trade: dict):
    with open(TRADES_CSV, "a", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            trade["id"],
            trade["entry_time"],
            trade["exit_time"],
            f"{trade['entry_price']:.2f}",
            f"{trade['exit_price']:.2f}",
            f"{trade['sl']:.2f}",
            f"{trade['tp']:.2f}",
            f"{trade['size_usd']:.2f}",
            f"{trade['pnl_usd']:+.2f}",
            f"{trade['pnl_pct']:+.3f}",
            trade["exit_reason"],
            f"{trade['score']:.1f}",
            f"{trade['gap_pct']*100:+.3f}",
            f"{trade['uo']:.1f}",
            f"{trade['adx']:.1f}",
            f"{trade['mfi']:.1f}",
        ])


def log_equity(candle_time):
    in_pos = "YES" if state.position else "NO"
    with open(EQUITY_CSV, "a", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            candle_time,
            f"{state.equity:.2f}",
            in_pos,
            state.total_trades,
            f"{state.win_rate:.1f}",
        ])


# ── Moon Dev API ──────────────────────────────────────────────
def get_candles(symbol: str = "btc", interval: str = "1h") -> pd.DataFrame:
    url = f"{MOONDEV_BASE}/api/candles/{symbol.upper()}?interval={interval}"
    r = requests.get(url, headers={"X-API-Key": MOONDEV_API_KEY}, timeout=15)
    r.raise_for_status()
    raw = r.json()

    candles = raw["candles"] if isinstance(raw, dict) and "candles" in raw else raw
    df = pd.DataFrame(candles)

    col_map = {
        "timestamp": "datetime", "t": "datetime",
        "open": "Open",  "o": "Open",
        "high": "High",  "h": "High",
        "low":  "Low",   "l": "Low",
        "close":"Close", "c": "Close",
        "volume":"Volume","v":"Volume",
    }
    df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
    df["datetime"] = pd.to_datetime(df["datetime"], unit="ms", utc=True)
    df = df.set_index("datetime").sort_index()
    df = df[["Open", "High", "Low", "Close", "Volume"]].astype(float)
    return df.dropna().tail(CANDLES_NEEDED)


# ── Indicators ────────────────────────────────────────────────
def compute_indicators(df: pd.DataFrame) -> dict:
    h = df["High"].values.astype(float)
    l = df["Low"].values.astype(float)
    c = df["Close"].values.astype(float)
    o = df["Open"].values.astype(float)
    v = df["Volume"].values.astype(float)

    uo       = talib.ULTOSC(h, l, c, UO_PERIOD1, UO_PERIOD2, UO_PERIOD3)
    adx      = talib.ADX(h, l, c, ADX_PERIOD)
    plus_di  = talib.PLUS_DI(h, l, c, ADX_PERIOD)
    minus_di = talib.MINUS_DI(h, l, c, ADX_PERIOD)
    mfi      = talib.MFI(h, l, c, v, MFI_PERIOD)
    williams = talib.WILLR(h, l, c, 14)
    sar      = talib.SAR(h, l, acceleration=0.02, maximum=0.2)
    atr      = talib.ATR(h, l, c, 14)
    cci      = talib.CCI(h, l, c, 20)
    vol_ma   = talib.SMA(v, 20)

    gap_pct   = (o[-1] - c[-2]) / c[-2] if len(c) > 1 else 0.0
    vol_ratio = (v[-1] / vol_ma[-1]) if vol_ma[-1] and vol_ma[-1] > 0 else 1.0

    price_chg  = (c[-1] - c[-10]) / c[-10] if len(c) >= 10 else 0
    uo_chg     = (uo[-1] - uo[-10]) if (len(uo) >= 10
                  and not np.isnan(uo[-1]) and not np.isnan(uo[-10])) else 0
    divergence = (price_chg < -0.01) and (uo_chg > 5)

    return {
        "gap_pct"   : gap_pct,
        "price"     : c[-1],
        "high"      : h[-1],
        "low"       : l[-1],
        "uo"        : uo[-1],
        "adx"       : adx[-1],
        "plus_di"   : plus_di[-1],
        "minus_di"  : minus_di[-1],
        "mfi"       : mfi[-1],
        "williams"  : williams[-1] if not np.isnan(williams[-1]) else -50,
        "sar"       : sar[-1]      if not np.isnan(sar[-1])      else c[-1],
        "atr"       : atr[-1]      if not np.isnan(atr[-1])      else 0,
        "cci"       : cci[-1]      if not np.isnan(cci[-1])      else 0,
        "vol_ratio" : vol_ratio,
        "divergence": divergence,
    }


def score_signal(ind: dict) -> float:
    gap_signal  = ind["gap_pct"] > (GAP_UP_PERCENT / 100)
    trend_score = 0
    if not np.isnan(ind["adx"]):
        if ind["adx"] > ADX_STRONG:       trend_score += 2
        elif ind["adx"] > ADX_THRESHOLD:  trend_score += 1
        if ind["plus_di"] > ind["minus_di"]: trend_score += 1
        else:                                trend_score -= 1

    return sum([
        gap_signal                           * 3,
        (ind["uo"]  < UO_OVERSOLD)          * 2,
        (ind["mfi"] < MFI_OVERSOLD)         * 1.5,
        (ind["williams"] < -80)             * 1,
        (ind["adx"] > ADX_THRESHOLD)        * 2,
        (ind["plus_di"] > ind["minus_di"])  * 1.5,
        (ind["price"] > ind["sar"])         * 1,
        (ind["cci"] < -100)                 * 1,
        (ind["vol_ratio"] > 1.5)            * 1.5,
        ind["divergence"]                   * 3,
        (trend_score > 0)                   * 2,
    ])


def compute_sl_tp(ind: dict, score: float) -> tuple[float, float]:
    price = ind["price"]
    atr   = ind["atr"]
    sar   = ind["sar"]
    adx   = ind["adx"]

    trend_score = 0
    if adx > ADX_STRONG and ind["plus_di"] > ind["minus_di"]:
        trend_score = 2
    pos_mult = 1.5 if adx > ADX_STRONG and trend_score >= 2 else 1.0
    atr_mult = 2.5 if adx > ADX_STRONG else 2.0

    atr_stop     = price - (atr * atr_mult)   if atr > 0 else price * 0.98
    sar_stop     = min(sar - (atr * 0.5) if atr > 0 else sar, price * 0.98)
    pct_stop     = price * (1 - STOP_LOSS_PERCENT / 100)

    valid = [s for s in [atr_stop, sar_stop, pct_stop] if 0 < s < price]
    sl    = max(valid) if valid else pct_stop

    tp_mult = 1.5 if score >= 12 else (1.2 if ind["mfi"] < 25 or ind["uo"] < 25 else pos_mult)
    tp = price * (1 + (TAKE_PROFIT_PERCENT / 100) * tp_mult)

    return round(sl, 1), round(tp, 1)


# ── Paper trade actions ───────────────────────────────────────
def open_trade(ind: dict, score: float, candle_time):
    sl, tp = compute_sl_tp(ind, score)
    size   = USD_PER_TRADE / ind["price"]

    state.position = {
        "id"          : state.total_trades + 1,
        "entry_time"  : str(candle_time),
        "entry_price" : ind["price"],
        "sl"          : sl,
        "tp"          : tp,
        "size"        : size,
        "size_usd"    : USD_PER_TRADE,
        "score"       : score,
        "gap_pct"     : ind["gap_pct"],
        "uo"          : ind["uo"],
        "adx"         : ind["adx"],
        "mfi"         : ind["mfi"],
    }

    log.info(f"  📝 PAPER ENTRY #{state.position['id']}")
    log.info(f"     Entry : ${ind['price']:,.2f}")
    log.info(f"     SL    : ${sl:,.2f}  ({((sl/ind['price'])-1)*100:.2f}%)")
    log.info(f"     TP    : ${tp:,.2f}  ({((tp/ind['price'])-1)*100:.2f}%)")
    log.info(f"     Size  : {size:.6f} BTC  (${USD_PER_TRADE:.0f})")
    log.info(f"     Score : {score:.1f}")


def check_exit(ind: dict, candle_time) -> bool:
    """Check if current candle's high/low hit TP or SL."""
    if not state.position:
        return False

    pos       = state.position
    hit_tp    = ind["high"] >= pos["tp"]
    hit_sl    = ind["low"]  <= pos["sl"]
    exit_reason = None
    exit_price  = 0.0

    if hit_tp and hit_sl:
        # Both hit — conservative: assume SL hit first
        exit_reason = "SL"
        exit_price  = pos["sl"]
    elif hit_tp:
        exit_reason = "TP"
        exit_price  = pos["tp"]
    elif hit_sl:
        exit_reason = "SL"
        exit_price  = pos["sl"]

    if exit_reason:
        pnl_pct = (exit_price - pos["entry_price"]) / pos["entry_price"]
        pnl_usd = pnl_pct * pos["size_usd"]
        state.equity      += pnl_usd
        state.total_trades += 1
        if pnl_usd > 0:
            state.wins   += 1
        else:
            state.losses += 1

        trade = {**pos,
                 "exit_time"  : str(candle_time),
                 "exit_price" : exit_price,
                 "pnl_usd"    : pnl_usd,
                 "pnl_pct"    : pnl_pct * 100,
                 "exit_reason": exit_reason}

        state.trades.append(trade)
        log_trade(trade)

        emoji = "✅" if pnl_usd > 0 else "❌"
        log.info(f"  {emoji} PAPER EXIT #{pos['id']}  {exit_reason}")
        log.info(f"     Exit  : ${exit_price:,.2f}")
        log.info(f"     PnL   : ${pnl_usd:+,.2f}  ({pnl_pct*100:+.2f}%)")
        log.info(f"     {state.summary()}")

        state.position = None
        return True

    return False


# ── Main Loop ─────────────────────────────────────────────────
def main():
    log.info("🌙 Gap Ultimate Strategy — PAPER TRADING Bot")
    log.info(f"   Capital     : ${PAPER_CAPITAL:,.0f}")
    log.info(f"   USD/trade   : ${USD_PER_TRADE:,.0f}")
    log.info(f"   Gap thresh  : {GAP_UP_PERCENT}%")
    log.info(f"   TP / SL     : {TAKE_PROFIT_PERCENT}% / {STOP_LOSS_PERCENT}%")
    log.info(f"   Trades CSV  : {TRADES_CSV}")
    log.info(f"   Equity CSV  : {EQUITY_CSV}")

    init_csvs()
    last_candle_time = None

    while True:
        try:
            df = get_candles(SYMBOL.lower(), TIMEFRAME)
            latest_candle_time = df.index[-1]

            if latest_candle_time == last_candle_time:
                log.info(f"  ⏳ No new candle ({latest_candle_time})  sleeping {CHECK_INTERVAL_SEC}s...")
                time.sleep(CHECK_INTERVAL_SEC)
                continue

            last_candle_time = latest_candle_time
            ind   = compute_indicators(df)
            score = score_signal(ind)

            log.info(
                f"\n📊 {latest_candle_time}  "
                f"Close=${ind['price']:,.2f}  "
                f"Gap={ind['gap_pct']*100:+.3f}%  "
                f"UO={ind['uo']:.1f}  ADX={ind['adx']:.1f}  "
                f"MFI={ind['mfi']:.1f}  Score={score:.1f}"
            )

            # ── Check exit on open position ───────────────────
            if state.position:
                exited = check_exit(ind, latest_candle_time)
                if not exited:
                    pos = state.position
                    upnl = (ind["price"] - pos["entry_price"]) / pos["entry_price"] * pos["size_usd"]
                    log.info(
                        f"  📈 In trade #{pos['id']}  "
                        f"Entry=${pos['entry_price']:,.2f}  "
                        f"SL=${pos['sl']:,.2f}  TP=${pos['tp']:,.2f}  "
                        f"uPnL=${upnl:+,.2f}"
                    )

            # ── Check entry ───────────────────────────────────
            elif score >= 8 and ind["gap_pct"] > 0:
                open_trade(ind, score, latest_candle_time)

            else:
                log.info(f"  ⬜ No signal")

            # ── Log equity snapshot ───────────────────────────
            log_equity(latest_candle_time)

            # ── Print running summary every 10 candles ────────
            if (state.total_trades % 5 == 0 and state.total_trades > 0):
                log.info(f"\n  📊 RUNNING SUMMARY: {state.summary()}\n")

        except KeyboardInterrupt:
            log.info("\n🌙 Paper bot stopped.")
            log.info(f"   FINAL: {state.summary()}")
            break
        except Exception as e:
            log.error(f"Error: {e}", exc_info=True)

        time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    main()
