# 🤖 Millionaire Trading Bot

A production-ready, semi-automated algorithmic trading assistant for Indian equity and F&O markets. Connects with **Zerodha KiteConnect**, runs **multi-strategy analysis**, scores signals with an **AI confidence engine**, and notifies you via **Telegram** before placing any trade.

---

## 🏗️ Architecture Overview

```
User
 └── Telegram Interface
      └── Trading Engine
           ├── Market Scanner (continuous)
           │    └── Universe Builder (F&O stocks)
           ├── Strategy Engine
           │    ├── EMA Pullback Strategy
           │    ├── Momentum Breakout Strategy
           │    └── Swing Fibonacci Strategy
           ├── AI Confidence Engine (0–100 score)
           ├── Signal Generator (>75% threshold)
           ├── User Confirmation (Telegram reply)
           └── Trade Executor (Zerodha API)
```

---

## 📁 Project Structure

```
millionaire_trading_bot/
├── main.py                   ← Entry point
├── token_generator.py        ← Daily Zerodha token helper
├── requirements.txt
├── .env.example              ← Environment template
│
├── core/
│   ├── config.py             ← Centralized configuration
│   └── logger.py             ← Colored rotating logger
│
├── data/
│   ├── zerodha_client.py     ← KiteConnect API wrapper (rate-limited)
│   ├── historical_loader.py  ← OHLCV data with disk cache
│   └── websocket_feed.py     ← Real-time tick data (auto-reconnect)
│
├── scanner/
│   ├── universe_builder.py   ← F&O symbol → token mapping
│   └── market_scanner.py     ← Continuous multi-symbol scanner
│
├── strategies/
│   ├── ema_strategy.py       ← EMA 9/21/50/200 pullback logic
│   ├── momentum_strategy.py  ← Volume breakout + RSI
│   └── swing_strategy.py     ← Fibonacci retracement + trend
│
├── ai/
│   └── confidence_engine.py  ← Multi-factor scoring (0–100)
│
├── execution/
│   ├── telegram_bot.py       ← Signal sender + command listener
│   └── trade_executor.py     ← Order placement + position monitor
│
├── risk/
│   └── position_size.py      ← Capital-based + risk-based sizing
│
├── reports/
│   ├── trade_logger.py       ← CSV + JSON trade persistence
│   └── performance_report.py ← Daily/monthly analytics
│
└── engine/
    └── trading_engine.py     ← Central orchestrator
```

---

## ⚡ Quick Start

### 1. Install Dependencies

```bash
# Python 3.10+ required
pip install -r requirements.txt
```

### 2. Configure Environment

```bash
cp .env.example .env
```

Edit `.env` with your credentials:

```env
ZERODHA_API_KEY=your_api_key
ZERODHA_API_SECRET=your_api_secret
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id
TRADING_MODE=PAPER          # Start with PAPER mode!
```

### 3. Generate Daily Access Token

> **Run this every trading day before market opens (9:00 AM IST)**

```bash
python token_generator.py
```

This will:
1. Generate a Zerodha login URL
2. Open your browser
3. After login, paste the request token
4. Save the access token to `.env` automatically

### 4. Start the Bot

```bash
python main.py
```

---

## 📱 Telegram Commands

Once running, control the bot from Telegram:

| Command | Description |
|---|---|
| `EXECUTE RELIANCE` | Execute the pending signal for RELIANCE |
| `SKIP HINDALCO` | Skip/dismiss the signal for HINDALCO |
| `/status` | Show bot status and mode |
| `/pending` | List all pending signals |
| `/help` | Show all commands |

### Example Signal Message

```
========================================
🎯 TRADE SETUP DETECTED
========================================

📈 HINDALCO | BUY
📋 Strategy: Momentum_Breakout
⏱ Timeframe: 5minute

💰 Trade Parameters:
  Entry:      ₹956.00
  Stop Loss:  ₹944.00
  Target:     ₹990.00
  Quantity:   104 shares

📊 Risk/Reward:
  R/R Ratio:  1:2.8
  Max Risk:   ₹1,248
  Max Profit: ₹3,536

🧠 AI Confidence: 84.0%
[████████░░]

─────────────────────────────────────────
✅ Reply: EXECUTE HINDALCO
❌ Reply: SKIP HINDALCO
─────────────────────────────────────────
```

---

## 🧠 Strategy Details

### 1. EMA Pullback Strategy
| Condition | Rule |
|---|---|
| Trend Filter | Price > EMA 200 |
| Intermediate Trend | EMA 21 > EMA 50 |
| Entry Trigger | Price pulls back to EMA 21 (±0.3%) |
| Confirmation | Bullish candle (close > open) |
| Volume | ≥ 0.8× 20-period average |

### 2. Momentum Breakout Strategy
| Condition | Rule |
|---|---|
| Breakout | Price > recent 20-bar resistance |
| Volume Spike | ≥ 1.5× 20-period average |
| Trend Filter | Price > EMA 50 |
| RSI Zone | 55–80 (strong, not overbought) |
| Candle Strength | Close in upper 40% of range |

### 3. Swing Fibonacci Strategy
| Condition | Rule |
|---|---|
| Major Trend | Price > EMA 200 |
| EMA Alignment | EMA 21 > EMA 50 |
| Fibonacci Zone | Price in 38.2%–61.8% retracement |
| Volume Pattern | Contraction during pullback |
| Breakout | Volume expansion on signal candle |

---

## 🔢 AI Confidence Scoring

| Factor | Weight |
|---|---|
| Trend Strength (EMA alignment) | 25% |
| Volume Confirmation | 25% |
| Momentum Strength (RSI/candle) | 25% |
| Support/Resistance Alignment | 25% |
| Multi-strategy consensus bonus | +5% each |

Signals with **confidence < 75%** are silently discarded. Only high-quality setups reach Telegram.

---

## ⚖️ Risk Management

| Rule | Value |
|---|---|
| Max capital per trade | ₹1,00,000 |
| Max concurrent trades | 5 |
| Max risk per trade | 2% of allocated capital |
| Minimum risk/reward | 1:2 |
| Stop loss | Mandatory (ATR-based) |
| Futures | 1 lot only |

---

## 🔧 Configuration Reference

All settings in `.env`:

```env
# Zerodha
ZERODHA_API_KEY=           # From Zerodha Developer Console
ZERODHA_API_SECRET=        # From Zerodha Developer Console
ZERODHA_ACCESS_TOKEN=      # Auto-set by token_generator.py

# Telegram
TELEGRAM_BOT_TOKEN=        # From @BotFather
TELEGRAM_CHAT_ID=          # Your personal chat ID

# Trading
TRADING_MODE=PAPER         # PAPER (safe) or LIVE (real money)
MAX_CAPITAL_PER_TRADE=100000
MIN_CONFIDENCE_SCORE=75
MAX_OPEN_TRADES=5
RISK_REWARD_RATIO=2

# Strategies (true/false)
ENABLE_INTRADAY=true
ENABLE_MOMENTUM=true
ENABLE_SWING=true

# Scanner
SCAN_INTERVAL_SECONDS=60
HISTORICAL_DAYS=60
CANDLE_TIMEFRAME=5minute
```

---

## 📊 Reports

All reports are saved to `reports_output/`:
- `trades_YYYY_MM.csv` – Monthly trade log (Excel-compatible)
- `trades_YYYY_MM.json` – JSON trade data
- `signals_YYYY_MM_DD.jsonl` – All generated signals (including skipped)

Daily performance report is auto-sent to Telegram at 3:35 PM IST.

---

## 🛡️ Safety Features

- **PAPER mode** – Default mode simulates trades without placing real orders
- **Human confirmation** – Every trade requires explicit Telegram reply
- **Stop loss mandatory** – No trade executes without a stop loss
- **Max trade limit** – Prevents over-exposure
- **Rate limiting** – Respects Zerodha's 3 req/sec API limit
- **Auto-reconnect** – WebSocket reconnects with exponential backoff
- **Disk cache** – Historical data cached to survive restarts

---

## ⚠️ Important Disclaimers

1. **Always start in PAPER mode** (`TRADING_MODE=PAPER`) until you're confident
2. This bot requires a **Zerodha account with API access** (₹2000/month subscription)
3. **Past performance does not guarantee future results**
4. Algorithmic trading carries significant financial risk
5. The authors are not responsible for any trading losses
6. Consult a SEBI-registered advisor before live trading

---

## 🔑 Getting API Credentials

### Zerodha KiteConnect
1. Login to [Zerodha Developer Console](https://developers.kite.trade/)
2. Create a new app
3. Set redirect URL (can be `https://127.0.0.1`)
4. Copy API Key and Secret to `.env`

### Telegram Bot
1. Message [@BotFather](https://t.me/botfather) on Telegram
2. Send `/newbot` and follow instructions
3. Copy the bot token to `.env`
4. Message [@userinfobot](https://t.me/userinfobot) to get your Chat ID

---

## 🐛 Troubleshooting

| Problem | Solution |
|---|---|
| `TokenException` | Run `token_generator.py` to refresh token |
| `No signals generated` | Check market hours (9:15–15:30 IST) |
| WebSocket disconnect | Auto-reconnects; check internet |
| `Universe: 0 symbols` | Check Zerodha API credentials |
| Telegram not responding | Verify BOT_TOKEN and CHAT_ID |
