"""
🌙 Gap Ultimate Strategy — Live Trading Bot
=============================================
Based on gap_strategy_long_ultimate_og.py by Moon Dev
Adapted for live Hyperliquid trading using Moon Dev API candle data.

Logic (unchanged from OG):
  - Wait for new hourly candle at daily open
  - Gap up > 1% from previous close
  - Score 8+ points from: UO, MFI, ADX, Williams, SAR, CCI, Volume, Divergence
  - Dynamic SL (ATR/SAR/percent) + dynamic TP
  - Long only

Run:
  python gap_strategy_live.py
"""

import os
import time
import logging
import requests
import pandas as pd
import numpy as np
import talib
from datetime import datetime, timezone
from dotenv import load_dotenv
from hyperliquid.exchange import Exchange
from hyperliquid.info import Info
from hyperliquid.utils import constants
import eth_account

load_dotenv()

# ── Logging ───────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)s  %(message)s",
    handlers=[
        logging.FileHandler("gap_strategy.log"),
        logging.StreamHandler()
    ]
)
log = logging.getLogger("GapBot")

# ── Config ────────────────────────────────────────────────────
MOONDEV_API_KEY     = os.getenv("MOONDEV_API_KEY")
HL_PRIVATE_KEY      = os.getenv("HL_PRIVATE_KEY")       # Hyperliquid wallet private key
HL_ACCOUNT_ADDRESS  = os.getenv("HL_ACCOUNT_ADDRESS")   # Wallet address

SYMBOL              = "BTC"
TIMEFRAME           = "1h"
CANDLES_NEEDED      = 150           # enough for all indicators

# Strategy parameters (OG defaults — proven)
GAP_UP_PERCENT      = 1.0
TAKE_PROFIT_PERCENT = 2.5
STOP_LOSS_PERCENT   = 2.0

# Ultimate indicator parameters (OG defaults)
UO_PERIOD1, UO_PERIOD2, UO_PERIOD3 = 7, 14, 28
UO_OVERSOLD         = 30
ADX_PERIOD          = 14
ADX_THRESHOLD       = 25
ADX_STRONG          = 40
MFI_PERIOD          = 14
MFI_OVERSOLD        = 30

# Risk
USD_PER_TRADE       = float(os.getenv("USD_PER_TRADE", "100"))   # $ size per trade
LEVERAGE            = int(os.getenv("LEVERAGE", "1"))             # keep low — 1-3x
CHECK_INTERVAL_SEC  = 60 * 5       # check every 5 min (hourly candle, no rush)

# Hyperliquid network
HL_MAINNET          = os.getenv("HL_MAINNET", "true").lower() == "true"

# ── Moon Dev API ──────────────────────────────────────────────
MOONDEV_BASE = "https://api.moondev.com"

def get_candles(symbol: str = "btc", interval: str = "1h", limit: int = CANDLES_NEEDED) -> pd.DataFrame:
    """Fetch OHLCV candles from Moon Dev API."""
    url = f"{MOONDEV_BASE}/api/candles/{symbol.upper()}?interval={interval}"
    r = requests.get(url, headers={"X-API-Key": MOONDEV_API_KEY}, timeout=15)
    r.raise_for_status()
    raw = r.json()

    # Moon Dev candle format: list of {timestamp, open, high, low, close, volume, trades}
    if isinstance(raw, dict) and "candles" in raw:
        candles = raw["candles"]
    else:
        candles = raw   # sometimes returns list directly

    df = pd.DataFrame(candles)

    # Normalise column names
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
    df = df.dropna()
    return df.tail(limit)


# ── Indicator Engine ──────────────────────────────────────────
def compute_indicators(df: pd.DataFrame) -> dict:
    """Compute all indicators and return last-bar values."""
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

    gap_pct = (o[-1] - c[-2]) / c[-2] if len(c) > 1 else 0.0

    vol_ratio = (v[-1] / vol_ma[-1]) if vol_ma[-1] and vol_ma[-1] > 0 else 1.0

    # Bullish divergence: price down last 10 bars, UO up
    price_chg = (c[-1] - c[-10]) / c[-10] if len(c) >= 10 else 0
    uo_chg    = (uo[-1] - uo[-10]) if len(uo) >= 10 and not np.isnan(uo[-1]) and not np.isnan(uo[-10]) else 0
    divergence = (price_chg < -0.01) and (uo_chg > 5)

    return {
        "gap_pct"    : gap_pct,
        "price"      : c[-1],
        "open"       : o[-1],
        "uo"         : uo[-1],
        "adx"        : adx[-1],
        "plus_di"    : plus_di[-1],
        "minus_di"   : minus_di[-1],
        "mfi"        : mfi[-1],
        "williams"   : williams[-1] if not np.isnan(williams[-1]) else -50,
        "sar"        : sar[-1]      if not np.isnan(sar[-1])      else c[-1],
        "atr"        : atr[-1]      if not np.isnan(atr[-1])      else 0,
        "cci"        : cci[-1]      if not np.isnan(cci[-1])      else 0,
        "vol_ratio"  : vol_ratio,
        "divergence" : divergence,
    }


def score_signal(ind: dict) -> float:
    """Reproduce OG scoring system exactly."""
    gap_signal   = ind["gap_pct"] > (GAP_UP_PERCENT / 100)

    # Trend strength
    trend_score = 0
    if not np.isnan(ind["adx"]):
        if ind["adx"] > ADX_STRONG:
            trend_score += 2
        elif ind["adx"] > ADX_THRESHOLD:
            trend_score += 1
        if ind["plus_di"] > ind["minus_di"]:
            trend_score += 1
        else:
            trend_score -= 1

    long_score = sum([
        gap_signal                              * 3,
        (ind["uo"]  < UO_OVERSOLD)             * 2,
        (ind["mfi"] < MFI_OVERSOLD)            * 1.5,
        (ind["williams"] < -80)                * 1,
        (ind["adx"] > ADX_THRESHOLD)           * 2,
        (ind["plus_di"] > ind["minus_di"])     * 1.5,
        (ind["price"] > ind["sar"])            * 1,
        (ind["cci"] < -100)                    * 1,
        (ind["vol_ratio"] > 1.5)               * 1.5,
        ind["divergence"]                      * 3,
        (trend_score > 0)                      * 2,
    ])
    return long_score


def compute_sl_tp(ind: dict) -> tuple[float, float]:
    """Reproduce OG dynamic SL/TP calculation exactly."""
    price    = ind["price"]
    atr      = ind["atr"]
    sar      = ind["sar"]
    adx      = ind["adx"]
    score    = score_signal(ind)

    # Position multiplier
    trend_score = 0
    if adx > ADX_STRONG and ind["plus_di"] > ind["minus_di"]:
        trend_score = 2
    position_multiplier = 1.5 if adx > ADX_STRONG and trend_score >= 2 else 1.0

    # ATR multiplier
    atr_mult = 2.5 if adx > ADX_STRONG else 2.0

    # Three stop candidates
    atr_stop     = price - (atr * atr_mult) if atr > 0 else price * 0.98
    sar_stop     = min(sar - (atr * 0.5) if atr > 0 else sar, price * 0.98)
    percent_stop = price * (1 - STOP_LOSS_PERCENT / 100)

    valid = [s for s in [atr_stop, sar_stop, percent_stop] if s < price and s > 0]
    sl    = max(valid) if valid else price * (1 - STOP_LOSS_PERCENT / 100)

    # TP multiplier
    if score >= 12:
        tp_mult = 1.5
    elif ind["mfi"] < 25 or ind["uo"] < 25:
        tp_mult = 1.2
    else:
        tp_mult = position_multiplier

    tp = price * (1 + (TAKE_PROFIT_PERCENT / 100) * tp_mult)

    return round(sl, 1), round(tp, 1)


# ── Hyperliquid Client ────────────────────────────────────────
def build_hl_client():
    wallet   = eth_account.Account.from_key(HL_PRIVATE_KEY)
    base_url = constants.MAINNET_API_URL if HL_MAINNET else constants.TESTNET_API_URL
    info     = Info(base_url, skip_ws=True)
    exchange = Exchange(wallet, base_url, account_address=HL_ACCOUNT_ADDRESS)
    return info, exchange, wallet.address


def get_position(info: "Info", address: str, symbol: str) -> dict | None:
    """Return current open position for symbol, or None."""
    try:
        state = info.user_state(address)
        for pos in state.get("assetPositions", []):
            p = pos.get("position", {})
            if p.get("coin") == symbol:
                szi = float(p.get("szi", 0))
                if szi != 0:
                    return p
    except Exception as e:
        log.warning(f"get_position error: {e}")
    return None


def place_long(exchange: "Exchange", symbol: str, usd_size: float,
               sl_price: float, tp_price: float, current_price: float):
    """Market buy → set SL and TP as separate orders."""
    size = round(usd_size / current_price, 4)
    log.info(f"🟢 BUY {size} {symbol} @ ~${current_price:,.2f}  SL={sl_price}  TP={tp_price}")

    # Market order
    order = exchange.market_open(symbol, True, size)
    log.info(f"Order response: {order}")

    # SL — trigger order (stop market)
    sl_order = exchange.order(
        symbol, False, size,
        sl_price,
        {"limit": {"tif": "Gtc"}, "trigger": {"isMarket": True, "triggerPx": sl_price, "tpsl": "sl"}},
        reduce_only=True
    )
    log.info(f"SL order: {sl_order}")

    # TP — limit order
    tp_order = exchange.order(
        symbol, False, size,
        tp_price,
        {"limit": {"tif": "Gtc"}},
        reduce_only=True
    )
    log.info(f"TP order: {tp_order}")


def close_position(exchange: "Exchange", info: "Info", address: str, symbol: str):
    """Close any open position at market."""
    pos = get_position(info, address, symbol)
    if pos:
        szi = float(pos["szi"])
        log.info(f"🔴 Closing position: {szi} {symbol}")
        exchange.market_close(symbol)


# ── Main Loop ─────────────────────────────────────────────────
def main():
    log.info("🌙 Gap Ultimate Strategy — Live Bot Starting")
    log.info(f"   Symbol      : {SYMBOL}")
    log.info(f"   USD/trade   : ${USD_PER_TRADE}")
    log.info(f"   Leverage    : {LEVERAGE}x")
    log.info(f"   Gap thresh  : {GAP_UP_PERCENT}%")
    log.info(f"   TP / SL     : {TAKE_PROFIT_PERCENT}% / {STOP_LOSS_PERCENT}%")
    log.info(f"   Network     : {'MAINNET' if HL_MAINNET else 'TESTNET'}")

    info, exchange, address = build_hl_client()
    log.info(f"   Wallet      : {address}")

    # Set leverage
    try:
        exchange.update_leverage(LEVERAGE, SYMBOL)
        log.info(f"   Leverage set to {LEVERAGE}x")
    except Exception as e:
        log.warning(f"Leverage set failed (may already be set): {e}")

    last_candle_time = None

    while True:
        try:
            now = datetime.now(timezone.utc)

            # ── Fetch candles ──────────────────────────────────
            df = get_candles(SYMBOL.lower(), TIMEFRAME, CANDLES_NEEDED)
            latest_candle_time = df.index[-1]

            # Only act on a new candle (hourly)
            if latest_candle_time == last_candle_time:
                log.info(f"  ⏳ No new candle yet ({latest_candle_time})  sleeping {CHECK_INTERVAL_SEC}s...")
                time.sleep(CHECK_INTERVAL_SEC)
                continue

            last_candle_time = latest_candle_time
            log.info(f"\n📊 New candle: {latest_candle_time}  Close=${df['Close'].iloc[-1]:,.2f}")

            # ── Check existing position ───────────────────────
            pos = get_position(info, address, SYMBOL)
            if pos:
                entry = float(pos.get("entryPx", 0))
                szi   = float(pos.get("szi", 0))
                upnl  = float(pos.get("unrealizedPnl", 0))
                log.info(f"   📈 Position open: {szi} {SYMBOL} entry=${entry}  uPnL=${upnl:+.2f}")
                time.sleep(CHECK_INTERVAL_SEC)
                continue

            # ── Compute indicators ────────────────────────────
            ind   = compute_indicators(df)
            score = score_signal(ind)

            log.info(f"   Gap: {ind['gap_pct']*100:+.3f}%  "
                     f"UO: {ind['uo']:.1f}  ADX: {ind['adx']:.1f}  "
                     f"MFI: {ind['mfi']:.1f}  Score: {score:.1f}")

            # ── Entry signal ──────────────────────────────────
            if score >= 8:
                sl, tp = compute_sl_tp(ind)
                log.info(f"   🚀 SIGNAL! Score={score:.1f}  Entry≈${ind['price']:,.2f}  SL=${sl}  TP=${tp}")

                # Confirm gap is real (sanity check)
                if ind["gap_pct"] <= 0:
                    log.warning("   ⚠️  Score passed but gap_pct <= 0 — skipping")
                else:
                    place_long(exchange, SYMBOL, USD_PER_TRADE, sl, tp, ind["price"])
            else:
                log.info(f"   ⬜ No signal  (score {score:.1f} < 8)")

        except KeyboardInterrupt:
            log.info("\n🌙 Bot stopped by user.")
            break
        except Exception as e:
            log.error(f"Main loop error: {e}", exc_info=True)

        time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    main()
