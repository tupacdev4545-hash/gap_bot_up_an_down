"""
🌙 Gap Ultimate Strategy — DUAL DIRECTION Live Trading Bot
===========================================================
Behemoth edition. Long AND Short. One position at a time.

LONG  → Gap UP   > +0.5% + bullish confluence score >= 8
SHORT → Gap DOWN < -0.5% + bearish confluence score >= 8

Optimised parameters from 10-year BTC backtest (2015–2025):
  Gap threshold : ±0.5%   (default was ±1.0%)
  UO oversold   : 25      (default was 30)
  UO overbought : 70      (mirror)
  ADX threshold : 30      (default was 25)
  MFI oversold  : 35      (default was 30)
  MFI overbought: 65      (mirror)
  Take Profit   : 5.0%    (default was 2.5%) — ALWAYS SET BOTH DIRECTIONS
  Stop Loss     : 2.0%    (unchanged)        — ALWAYS SET BOTH DIRECTIONS

No naked positions. Ever.

Run:
  python gap_strategy_dual.py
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
        logging.FileHandler("gap_dual.log"),
        logging.StreamHandler()
    ]
)
log = logging.getLogger("GapDual")

# ── Config ────────────────────────────────────────────────────
MOONDEV_API_KEY    = os.getenv("MOONDEV_API_KEY")
HL_PRIVATE_KEY     = os.getenv("HL_PRIVATE_KEY")
HL_ACCOUNT_ADDRESS = os.getenv("HL_ACCOUNT_ADDRESS")

SYMBOL             = os.getenv("SYMBOL", "BTC")
TIMEFRAME          = "1h"
CANDLES_NEEDED     = 150

# ── OPTIMISED PARAMETERS (10yr backtest winner) ───────────────
GAP_THRESHOLD      = 0.5    # % both directions
TAKE_PROFIT_PCT    = 5.0    # % always set, both directions
STOP_LOSS_PCT      = 2.0    # % always set, both directions

# Long side thresholds (oversold = bounce incoming)
UO_OVERSOLD        = 25
MFI_OVERSOLD       = 35
WILLIAMS_OVERSOLD  = -80
CCI_OVERSOLD       = -100

# Short side thresholds — perfect mirror (overbought = dump incoming)
UO_OVERBOUGHT      = 70
MFI_OVERBOUGHT     = 65
WILLIAMS_OVERBOUGHT= -20
CCI_OVERBOUGHT     = 100

# ADX — same for both (measures trend strength regardless of direction)
ADX_THRESHOLD      = 30
ADX_STRONG         = 40

# UO periods
UO_PERIOD1, UO_PERIOD2, UO_PERIOD3 = 7, 14, 28

# MFI period
MFI_PERIOD         = 14

# Volume surge — same both directions (panic selling also spikes volume)
VOL_SURGE          = 1.5

# Risk
USD_PER_TRADE      = float(os.getenv("USD_PER_TRADE", "100"))
LEVERAGE           = int(os.getenv("LEVERAGE", "1"))
CHECK_INTERVAL_SEC = 60 * 5

# Network
HL_MAINNET         = os.getenv("HL_MAINNET", "true").lower() == "true"
MOONDEV_BASE       = "https://api.moondev.com"


# ── Moon Dev API ──────────────────────────────────────────────
def get_candles(symbol: str = "BTC", interval: str = "1h") -> pd.DataFrame:
    url = f"{MOONDEV_BASE}/api/candles/{symbol.upper()}?interval={interval}"
    r = requests.get(url, headers={"X-API-Key": MOONDEV_API_KEY}, timeout=15)
    r.raise_for_status()
    raw = r.json()

    candles = raw["candles"] if isinstance(raw, dict) and "candles" in raw else raw
    df = pd.DataFrame(candles)

    col_map = {
        "timestamp": "datetime", "t": "datetime",
        "open":  "Open",  "o": "Open",
        "high":  "High",  "h": "High",
        "low":   "Low",   "l": "Low",
        "close": "Close", "c": "Close",
        "volume":"Volume","v": "Volume",
    }
    df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
    df["datetime"] = pd.to_datetime(df["datetime"], unit="ms", utc=True)
    df = df.set_index("datetime").sort_index()
    df = df[["Open", "High", "Low", "Close", "Volume"]].astype(float)
    return df.dropna().tail(CANDLES_NEEDED)


# ── Indicator Engine ──────────────────────────────────────────
def compute_indicators(df: pd.DataFrame) -> dict:
    h = df["High"].values.astype(float)
    l = df["Low"].values.astype(float)
    c = df["Close"].values.astype(float)
    o = df["Open"].values.astype(float)
    v = df["Volume"].values.astype(float)

    uo       = talib.ULTOSC(h, l, c, UO_PERIOD1, UO_PERIOD2, UO_PERIOD3)
    adx      = talib.ADX(h, l, c, 14)
    plus_di  = talib.PLUS_DI(h, l, c, 14)
    minus_di = talib.MINUS_DI(h, l, c, 14)
    mfi      = talib.MFI(h, l, c, v, MFI_PERIOD)
    williams = talib.WILLR(h, l, c, 14)
    sar      = talib.SAR(h, l, acceleration=0.02, maximum=0.2)
    atr      = talib.ATR(h, l, c, 14)
    cci      = talib.CCI(h, l, c, 20)
    vol_ma   = talib.SMA(v, 20)

    gap_pct   = (o[-1] - c[-2]) / c[-2] if len(c) > 1 else 0.0
    vol_ratio = (v[-1] / vol_ma[-1]) if vol_ma[-1] and vol_ma[-1] > 0 else 1.0

    # Bullish divergence: price down 10 bars, UO up → long signal
    price_chg = (c[-1] - c[-10]) / c[-10] if len(c) >= 10 else 0
    uo_chg    = (
        uo[-1] - uo[-10]
        if len(uo) >= 10 and not np.isnan(uo[-1]) and not np.isnan(uo[-10])
        else 0
    )
    bull_div = (price_chg < -0.01) and (uo_chg > 5)

    # Bearish divergence: price up 10 bars, UO down → short signal
    bear_div = (price_chg > 0.01) and (uo_chg < -5)

    return {
        "gap_pct"   : gap_pct,
        "price"     : c[-1],
        "open"      : o[-1],
        "high"      : h[-1],
        "low"       : l[-1],
        "uo"        : uo[-1]       if not np.isnan(uo[-1])       else 50,
        "adx"       : adx[-1]      if not np.isnan(adx[-1])      else 0,
        "plus_di"   : plus_di[-1]  if not np.isnan(plus_di[-1])  else 0,
        "minus_di"  : minus_di[-1] if not np.isnan(minus_di[-1]) else 0,
        "mfi"       : mfi[-1]      if not np.isnan(mfi[-1])      else 50,
        "williams"  : williams[-1] if not np.isnan(williams[-1]) else -50,
        "sar"       : sar[-1]      if not np.isnan(sar[-1])      else c[-1],
        "atr"       : atr[-1]      if not np.isnan(atr[-1])      else 0,
        "cci"       : cci[-1]      if not np.isnan(cci[-1])      else 0,
        "vol_ratio" : vol_ratio,
        "bull_div"  : bull_div,
        "bear_div"  : bear_div,
    }


# ── Scoring — LONG ────────────────────────────────────────────
def score_long(ind: dict) -> float:
    """
    Bullish confluence. Gap UP > +0.5% is the foundation (3pts).
    All thresholds from optimised 10yr backtest.
    Max possible score: 19.0
    Entry threshold: 8.0
    """
    gap_signal  = ind["gap_pct"] > (GAP_THRESHOLD / 100)

    trend_score = 0
    if ind["adx"] > ADX_STRONG:
        trend_score += 2
    elif ind["adx"] > ADX_THRESHOLD:
        trend_score += 1
    if ind["plus_di"] > ind["minus_di"]:
        trend_score += 1
    else:
        trend_score -= 1

    return sum([
        gap_signal                              * 3,    # Gap up — primary trigger
        (ind["uo"]      < UO_OVERSOLD)         * 2,    # Oversold oscillator → bounce
        (ind["mfi"]     < MFI_OVERSOLD)        * 1.5,  # Money flow oversold
        (ind["williams"]< WILLIAMS_OVERSOLD)   * 1,    # Williams oversold
        (ind["adx"]     > ADX_THRESHOLD)       * 2,    # Trending market
        (ind["plus_di"] > ind["minus_di"])     * 1.5,  # Bullish directional
        (ind["price"]   > ind["sar"])          * 1,    # Price above parabolic SAR
        (ind["cci"]     < CCI_OVERSOLD)        * 1,    # CCI oversold
        (ind["vol_ratio"]> VOL_SURGE)          * 1.5,  # Volume surge confirmation
        ind["bull_div"]                        * 3,    # Bullish divergence bonus
        (trend_score    > 0)                   * 2,    # Net bullish trend strength
    ])


# ── Scoring — SHORT ───────────────────────────────────────────
def score_short(ind: dict) -> float:
    """
    Bearish confluence. Gap DOWN < -0.5% is the foundation (3pts).
    Perfect mirror of long scoring — all thresholds flipped.
    Max possible score: 19.0
    Entry threshold: 8.0
    """
    gap_signal  = ind["gap_pct"] < -(GAP_THRESHOLD / 100)

    trend_score = 0
    if ind["adx"] > ADX_STRONG:
        trend_score += 2
    elif ind["adx"] > ADX_THRESHOLD:
        trend_score += 1
    if ind["minus_di"] > ind["plus_di"]:   # FLIPPED vs long
        trend_score += 1
    else:
        trend_score -= 1

    return sum([
        gap_signal                              * 3,    # Gap down — primary trigger
        (ind["uo"]      > UO_OVERBOUGHT)       * 2,    # Overbought oscillator → dump
        (ind["mfi"]     > MFI_OVERBOUGHT)      * 1.5,  # Money flow overbought
        (ind["williams"]> WILLIAMS_OVERBOUGHT) * 1,    # Williams overbought
        (ind["adx"]     > ADX_THRESHOLD)       * 2,    # Trending market
        (ind["minus_di"]> ind["plus_di"])      * 1.5,  # Bearish directional
        (ind["price"]   < ind["sar"])          * 1,    # Price below parabolic SAR
        (ind["cci"]     > CCI_OVERBOUGHT)      * 1,    # CCI overbought
        (ind["vol_ratio"]> VOL_SURGE)          * 1.5,  # Volume surge (panic selling)
        ind["bear_div"]                        * 3,    # Bearish divergence bonus
        (trend_score    > 0)                   * 2,    # Net bearish trend strength
    ])


# ── SL / TP — LONG ────────────────────────────────────────────
def compute_sl_tp_long(ind: dict, score: float) -> tuple:
    """SL below entry, TP above entry. Always both set."""
    price = ind["price"]
    atr   = ind["atr"]
    sar   = ind["sar"]
    adx   = ind["adx"]

    trend_score = 2 if (adx > ADX_STRONG and ind["plus_di"] > ind["minus_di"]) else 0
    pos_mult = 1.5 if trend_score >= 2 else 1.0
    atr_mult = 2.5 if adx > ADX_STRONG else 2.0

    # Three SL candidates — take highest valid (tightest safe stop below price)
    atr_stop = price - (atr * atr_mult) if atr > 0 else price * 0.98
    sar_stop = min(sar - (atr * 0.5) if atr > 0 else sar, price * 0.98)
    pct_stop = price * (1 - STOP_LOSS_PCT / 100)
    valid    = [s for s in [atr_stop, sar_stop, pct_stop] if 0 < s < price]
    sl       = max(valid) if valid else pct_stop

    # Dynamic TP multiplier
    if score >= 12:
        tp_mult = 1.5                              # Very strong signal — aim higher
    elif ind["mfi"] < 25 or ind["uo"] < 25:
        tp_mult = 1.2                              # Extreme oversold — tighter bounce
    else:
        tp_mult = pos_mult

    tp = price * (1 + (TAKE_PROFIT_PCT / 100) * tp_mult)
    return round(sl, 2), round(tp, 2)


# ── SL / TP — SHORT ───────────────────────────────────────────
def compute_sl_tp_short(ind: dict, score: float) -> tuple:
    """SL above entry, TP below entry. Always both set. Mirror of long."""
    price = ind["price"]
    atr   = ind["atr"]
    sar   = ind["sar"]
    adx   = ind["adx"]

    trend_score = 2 if (adx > ADX_STRONG and ind["minus_di"] > ind["plus_di"]) else 0
    pos_mult = 1.5 if trend_score >= 2 else 1.0
    atr_mult = 2.5 if adx > ADX_STRONG else 2.0

    # Three SL candidates — take lowest valid (tightest safe stop above price)
    atr_stop = price + (atr * atr_mult) if atr > 0 else price * 1.02
    sar_stop = max(sar + (atr * 0.5) if atr > 0 else sar, price * 1.02)
    pct_stop = price * (1 + STOP_LOSS_PCT / 100)
    valid    = [s for s in [atr_stop, sar_stop, pct_stop] if s > price]
    sl       = min(valid) if valid else pct_stop   # tightest stop above price

    # Dynamic TP multiplier — mirror of long
    if score >= 12:
        tp_mult = 1.5                              # Very strong signal — aim lower
    elif ind["mfi"] > 75 or ind["uo"] > 75:
        tp_mult = 1.2                              # Extreme overbought — tighter dump
    else:
        tp_mult = pos_mult

    tp = price * (1 - (TAKE_PROFIT_PCT / 100) * tp_mult)
    return round(sl, 2), round(tp, 2)


# ── Hyperliquid Client ────────────────────────────────────────
def build_hl_client():
    wallet   = eth_account.Account.from_key(HL_PRIVATE_KEY)
    base_url = constants.MAINNET_API_URL if HL_MAINNET else constants.TESTNET_API_URL
    info     = Info(base_url, skip_ws=True)
    exchange = Exchange(wallet, base_url, account_address=HL_ACCOUNT_ADDRESS)
    return info, exchange, wallet.address


def get_position(info: Info, address: str, symbol: str) -> dict:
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


def place_long(exchange: Exchange, symbol: str, usd_size: float,
               sl: float, tp: float, price: float):
    """Market long → SL + TP immediately. No naked position."""
    size = round(usd_size / price, 4)
    log.info(f"🟢 LONG  {size} {symbol} @ ~${price:,.2f}")
    log.info(f"   SL = ${sl:,.2f}  ({((sl/price)-1)*100:.2f}%)")
    log.info(f"   TP = ${tp:,.2f}  ({((tp/price)-1)*100:.2f}%)")

    order = exchange.market_open(symbol, True, size)
    log.info(f"   Entry: {order}")

    sl_order = exchange.order(
        symbol, False, size, sl,
        {"limit": {"tif": "Gtc"},
         "trigger": {"isMarket": True, "triggerPx": sl, "tpsl": "sl"}},
        reduce_only=True
    )
    log.info(f"   SL  : {sl_order}")

    tp_order = exchange.order(
        symbol, False, size, tp,
        {"limit": {"tif": "Gtc"}},
        reduce_only=True
    )
    log.info(f"   TP  : {tp_order}")


def place_short(exchange: Exchange, symbol: str, usd_size: float,
                sl: float, tp: float, price: float):
    """Market short → SL + TP immediately. No naked position."""
    size = round(usd_size / price, 4)
    log.info(f"🔴 SHORT {size} {symbol} @ ~${price:,.2f}")
    log.info(f"   SL = ${sl:,.2f}  ({((sl/price)-1)*100:+.2f}%)")
    log.info(f"   TP = ${tp:,.2f}  ({((tp/price)-1)*100:+.2f}%)")

    order = exchange.market_open(symbol, False, size)   # False = short
    log.info(f"   Entry: {order}")

    # SL for short — trigger ABOVE price, buy to close
    sl_order = exchange.order(
        symbol, True, size, sl,
        {"limit": {"tif": "Gtc"},
         "trigger": {"isMarket": True, "triggerPx": sl, "tpsl": "sl"}},
        reduce_only=True
    )
    log.info(f"   SL  : {sl_order}")

    # TP for short — limit BELOW price, buy to close
    tp_order = exchange.order(
        symbol, True, size, tp,
        {"limit": {"tif": "Gtc"}},
        reduce_only=True
    )
    log.info(f"   TP  : {tp_order}")


# ── Main Loop ─────────────────────────────────────────────────
def main():
    log.info("=" * 60)
    log.info("🌙 Gap Ultimate — DUAL DIRECTION Bot")
    log.info("=" * 60)
    log.info(f"   Symbol        : {SYMBOL}")
    log.info(f"   Gap threshold : ±{GAP_THRESHOLD}%")
    log.info(f"   Take Profit   : {TAKE_PROFIT_PCT}%  ← always set")
    log.info(f"   Stop Loss     : {STOP_LOSS_PCT}%   ← always set")
    log.info(f"   USD/trade     : ${USD_PER_TRADE}")
    log.info(f"   Leverage      : {LEVERAGE}x")
    log.info(f"   Network       : {'MAINNET ⚡' if HL_MAINNET else 'TESTNET 🧪'}")

    info, exchange, address = build_hl_client()
    log.info(f"   Wallet        : {address}")

    try:
        exchange.update_leverage(LEVERAGE, SYMBOL)
        log.info(f"   Leverage set  : {LEVERAGE}x ✓")
    except Exception as e:
        log.warning(f"   Leverage warning: {e}")

    log.info("=" * 60)
    last_candle_time = None

    while True:
        try:
            df = get_candles(SYMBOL, TIMEFRAME)
            latest_candle_time = df.index[-1]

            if latest_candle_time == last_candle_time:
                log.info(f"  ⏳ No new candle ({latest_candle_time})  "
                         f"sleeping {CHECK_INTERVAL_SEC}s...")
                time.sleep(CHECK_INTERVAL_SEC)
                continue

            last_candle_time = latest_candle_time
            log.info(f"\n{'─'*60}")
            log.info(f"📊 Candle: {latest_candle_time}  "
                     f"O={df['Open'].iloc[-1]:,.2f}  "
                     f"C={df['Close'].iloc[-1]:,.2f}")

            # ── Check existing position ───────────────────────
            pos = get_position(info, address, SYMBOL)
            if pos:
                szi   = float(pos.get("szi", 0))
                side  = "🟢 LONG" if szi > 0 else "🔴 SHORT"
                entry = float(pos.get("entryPx", 0))
                upnl  = float(pos.get("unrealizedPnl", 0))
                log.info(f"   {side} open: {abs(szi)} {SYMBOL} "
                         f"@ ${entry:,.2f}  uPnL=${upnl:+.2f}")
                log.info(f"   ⏸  Holding — waiting for TP or SL to close")
                time.sleep(CHECK_INTERVAL_SEC)
                continue

            # ── Compute indicators ────────────────────────────
            ind         = compute_indicators(df)
            long_score  = score_long(ind)
            short_score = score_short(ind)

            log.info(
                f"   Gap    : {ind['gap_pct']*100:+.3f}%  "
                f"UO={ind['uo']:.1f}  ADX={ind['adx']:.1f}  "
                f"MFI={ind['mfi']:.1f}  CCI={ind['cci']:.1f}  "
                f"W%={ind['williams']:.1f}  Vol×{ind['vol_ratio']:.2f}"
            )
            log.info(
                f"   DI     : +{ind['plus_di']:.1f} / -{ind['minus_di']:.1f}  "
                f"SAR={'↑above' if ind['price'] < ind['sar'] else '↓below'}  "
                f"BullDiv={ind['bull_div']}  BearDiv={ind['bear_div']}"
            )
            log.info(
                f"   Scores : LONG={long_score:.1f}  SHORT={short_score:.1f}  "
                f"(need ≥8.0 to fire)"
            )

            # ── LONG signal ───────────────────────────────────
            if long_score >= 8 and ind["gap_pct"] > (GAP_THRESHOLD / 100):
                sl, tp = compute_sl_tp_long(ind, long_score)
                log.info(f"   🚀 LONG SIGNAL — Score={long_score:.1f}")
                place_long(exchange, SYMBOL, USD_PER_TRADE, sl, tp, ind["price"])

            # ── SHORT signal ──────────────────────────────────
            elif short_score >= 8 and ind["gap_pct"] < -(GAP_THRESHOLD / 100):
                sl, tp = compute_sl_tp_short(ind, short_score)
                log.info(f"   🚀 SHORT SIGNAL — Score={short_score:.1f}")
                place_short(exchange, SYMBOL, USD_PER_TRADE, sl, tp, ind["price"])

            # ── No signal ─────────────────────────────────────
            else:
                direction = (
                    f"↑{ind['gap_pct']*100:+.3f}%" if ind["gap_pct"] > 0
                    else f"↓{ind['gap_pct']*100:+.3f}%" if ind["gap_pct"] < 0
                    else "FLAT"
                )
                log.info(f"   ⬜ No signal  Gap={direction}  "
                         f"L={long_score:.1f}  S={short_score:.1f}")

        except KeyboardInterrupt:
            log.info("\n🌙 Dual bot stopped.")
            break
        except Exception as e:
            log.error(f"Main loop error: {e}", exc_info=True)

        time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    main()
