# Exness AI Trading Lab (MT5 • XAUUSD & BTCUSD)

Multi-agent **1,000-Arm AI Trading Lab** built for **MetaTrader 5 + Exness Standard** (`XAUUSD` / `BTCUSD`), designed for **iPhone-only management** via GitHub + zero-budget cloud hosting (Render) + MT5 VPS.

## Architecture
- **1,000-Arm Strategy Lab (`lab/arms_engine.py`)**: Seeds 1,000 parameterized strategy arms across 5 archetypes (`EMA_RIBBON`, `SMC_SWEEP`, `VOL_BREAKOUT`, `MEAN_REVERT`, `NEWS_IMPULSE`) and 4 timeframes (`M1`, `M5`, `M15`, `H1`).
- **Shadow Probation Gate**: Every arm trades in **Shadow (Paper) Mode** first on live MT5 ticks. An arm graduates to **LIVE** only after `>= 30` shadow trades, `>= 70%` winrate, and `>= 1.60` profit factor. Live arms auto-demote back to Probation if rolling 20-trade winrate drops `< 60%`.
- **5-Bot Debate Council (`lab/debate_council.py`)**: Bull Advocate, Bear/Skeptic Bot, News & Macro Bot, Quant Brain, and Risk & Profit Guard debate **before opening** (`PRE_OPEN`) and **before closing/trailing** (`PRE_CLOSE`).
- **Live Internet News Brain (`lab/news_brain.py`)**: Zero-API-key RSS macro & crypto sentiment scanner + high-impact event caution (CPI, FOMC, NFP).
- **Equity-Gated Lot Ladder & Profit Guards (`lab/risk_guard.py`)**:
  - `$10 – $24.99`: `0.01` lot max (protects against instant 0% stop-out)
  - `$25 – $49.99`: `0.02` lot max
  - `$50 – $99.99`: `0.04` lot max
  - `$100 – $249.99`: `0.08` lot max
  - `$250 – $499.99`: `0.15` lot max
  - `$500 – $999.99`: `0.30` lot max
  - `$1,000+`: `0.50` lot max
  - **Daily Drawdown Guard**: Pauses live trading at `-25%` daily equity.
  - **Trailing Profit Guard**: Locks `55%` of peak daily profit once up `+15%`.

## iPhone-Only Deployment (GitHub + Render + MT5)
1. **Upload to GitHub**: Extract this ZIP and push/upload the folder to a private GitHub repository.
2. **Deploy AI Brain on Render (Free Tier)**:
   - Connect your GitHub repo to Render → Web Service.
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
   - Set Env Vars: `LAB_API_SECRET=<your-strong-secret>`, `INITIAL_DEPOSIT_USD=10`, `DAILY_TARGET_USD=250`.
   - Open your Render URL on iPhone Safari for the dark-mode live dashboard & Kill Switch.
3. **Connect MetaTrader 5 (Exness Standard)**:
   - Note: MT5 iOS mobile app cannot run custom EAs. Run MT5 Desktop on **Exness Free VPS** (or a Windows VPS) accessible from your iPhone via the **Microsoft Remote Desktop (Windows App)** iOS app.
   - Copy `mt5/ExnessAILabBridge.mq5` into `MQL5/Experts/`, compile in MetaEditor, whitelist your Render URL in MT5 (`Tools → Options → Expert Advisors → Allow WebRequest`), and attach to any `XAUUSDm` or `BTCUSDm` chart.
