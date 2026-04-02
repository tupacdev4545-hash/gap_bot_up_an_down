# 🌙 Gap Strategy Live Bot — VPS Setup Guide

## 1. Upload files to VPS

```bash
# From your Mac (same folder as your liquidation bot)
scp -r gap_strategy_live/ user@YOUR_VPS_IP:~/
```

## 2. SSH into VPS

```bash
ssh user@YOUR_VPS_IP
cd gap_strategy_live
```

## 3. Install TA-Lib (system dependency — do this first)

```bash
# Ubuntu/Debian
sudo apt-get update
sudo apt-get install -y build-essential wget

wget http://prdownloads.sourceforge.net/ta-lib/ta-lib-0.4.0-src.tar.gz
tar -xzf ta-lib-0.4.0-src.tar.gz
cd ta-lib
./configure --prefix=/usr
make
sudo make install
cd ..
```

## 4. Install Python dependencies

```bash
# If your liquidation bot already has a venv, activate it first:
# source ~/your_liq_bot_venv/bin/activate

pip install -r requirements.txt
```

## 5. Set up .env

```bash
cp .env.example .env
nano .env
# Fill in:
#   MOONDEV_API_KEY   (same as your terminal bot)
#   HL_PRIVATE_KEY    (your Hyperliquid wallet key)
#   HL_ACCOUNT_ADDRESS
#   USD_PER_TRADE=100
#   LEVERAGE=1
#   HL_MAINNET=false  ← TESTNET FIRST
```

## 6. Test run (foreground — make sure it works)

```bash
python gap_strategy_live.py
```

You should see:
```
🌙 Gap Ultimate Strategy — Live Bot Starting
   Symbol      : BTC
   USD/trade   : $100
   Network     : TESTNET
   Wallet      : 0x...
   Leverage set to 1x
📊 New candle: 2026-03-25 ...
   Gap: +0.023%  UO: 42.1  ADX: 18.3  MFI: 55.2  Score: 2.0
   ⬜ No signal  (score 2.0 < 8)
```

## 7. Run in background (same pattern as your liquidation bot)

```bash
# Using nohup (simplest — same as plain python script.py pattern)
nohup python gap_strategy_live.py > gap_strategy.out 2>&1 &
echo $! > gap_strategy.pid

# Check it's running
cat gap_strategy.pid
ps aux | grep gap_strategy

# Watch live logs
tail -f gap_strategy.log

# Stop it
kill $(cat gap_strategy.pid)
```

## 8. Verify on Testnet first

- Let it run 24-48h on testnet (HL_MAINNET=false)
- Check gap_strategy.log for signals firing correctly
- Confirm orders appear in Hyperliquid testnet UI
- Then switch HL_MAINNET=true and restart

---

## Both bots running together

```
~/
├── liquidation_cascade/
│   └── liquidation_cascade.py   ← already running
└── gap_strategy_live/
    ├── gap_strategy_live.py     ← new bot
    ├── gap_strategy.log         ← auto-created
    └── .env
```

They are completely independent — no conflicts.
Both can share the same MOONDEV_API_KEY.

---

## Quick status check script

```bash
# Save as ~/check_bots.sh
echo "=== Liquidation Bot ===" 
ps aux | grep liquidation_cascade | grep -v grep

echo "=== Gap Strategy Bot ===" 
ps aux | grep gap_strategy_live | grep -v grep

echo "=== Gap Strategy Last 10 Logs ===" 
tail -10 ~/gap_strategy_live/gap_strategy.log
```
