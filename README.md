# NSE Options Agent: when to buy, when to sell

An agent for **NSE index and stock options** (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, F&O stocks). It answers two questions:

1. **"Should I trade now, and what?"** The answer is BUY CE, BUY PE, a defined-risk spread, or **WAIT**. Each trade comes with exact strikes, lots, max loss in ₹, stop-loss, target and exit rules.
2. **"Should I exit my position?"** The answer is EXIT, BOOK PARTIAL or HOLD, with the reason and a trailing stop.

**Fully automatic.** There are no files to upload:
- It fetches the option chain by itself: Groww's official API, then the NSE website, then the last good copy.
- It re-scans your watchlist every 5 minutes in market hours.
- It logs every new trade signal as a paper trade and closes it when an exit rule hits.
- It alerts you on Telegram.

**Live dashboard:** https://03divyasharma.github.io/nse-options-agent/
- Works on any phone or laptop. Nothing to install, nothing to press.
- A scheduled GitHub job (`.github/workflows/live-data.yml`) fetches the NSE option chains every 5 minutes in market hours (09:20-15:25 IST), decides, paper-trades, and publishes the result next to the page. GitHub's schedule often runs a few minutes late, so prices can be 5-15 minutes old. The banner says LIVE, Market closed, or Updates are late.
- The hosted job uses only the free NSE website. Groww keys are never put on GitHub. Capital for sizing comes from the repository variable `NSE_CAPITAL` (default 300000).
- Everything the job publishes (prices, signals, paper trades) is public, like the page.
- Want up-to-the-minute data, Groww, Telegram or your own settings? Run `python -m nse_options_agent start` on your PC and open `http://127.0.0.1:8765`.
- Open the link with `?demo=1` at the end to see sample prices, clearly marked DEMO.

It **never places real orders**. You read the signal and place the order yourself in your broker app.

```bash
pip install -r requirements.txt
python -m nse_options_agent setup      # once: capital, risk, Groww API keys (optional), Telegram (optional)
python -m nse_options_agent start      # dashboard + autopilot at http://127.0.0.1:8765, keep it running
```

```
>>> TRADE: Bull Call Spread (buy CE, sell higher CE)
    BUY  1 lot NIFTY 26200 CE @ ~174.31
    SELL 1 lot NIFTY 26500 CE @ ~61.01
    Net debit (you pay): 113.30 per unit  = Rs 7,364 total
    Max loss Rs 7,364 | Max profit Rs 12,136 | Breakeven 26,313
  WHEN TO EXIT:
    - Exit if spread value falls to 56.65 (half the debit)
    - Book profit when spread value reaches 225.32 (60% of max profit)
WHY (each analyst, -1 bearish .. +1 bullish):
    trend     +1.00  price 26080 vs EMA20 25704 / EMA50 25143; Supertrend up; RSI 64; ADX 35
    fresh_oi  +1.00  puts being written (+415,405) while calls unwind (-8,736)
    ...
```
*(from `python -m nse_options_agent --capital 300000 demo`, on synthetic sample data)*

---

## Skill or bot? Both, built on one engine

| Part | What it is | Use it for |
|---|---|---|
| **Engine** (`nse_options_agent/`) | Python rules. Same input always gives the same answer. Testable. | The brain |
| **Claude skill** (`skill/nse-options-agent`) | Claude runs the engine, adds a quick news/event check and explains in Hinglish | On-demand: "NIFTY mein aaj kya karu?", "mera 26200 CE exit karu?", or upload an NSE option-chain CSV |
| **Autopilot + dashboard** (`python -m nse_options_agent start`) | Scans the watchlist every 5 min in market hours. Paper-trades by itself. Live web page. | Leave it running on your PC during market hours |
| **Telegram bot** (`python -m nse_options_agent bot`) | The same autopilot, without the page, plus phone commands | Alerts on your phone; good on a small always-on machine |

**Recommendation:** run `start` and let the autopilot paper-trade for 3-4 weeks. Use the skill for questions in between.

Why not a fully automatic bot that places orders?
- Since **1 April 2026**, SEBI's retail algo rules require automated API orders to come from a broker-registered algo, a whitelisted static IP, and an exchange algo-ID.
- Unofficial web-API trading (the way the DEV_14 repo trades on Groww) is fragile and risky.
- So the autopilot decides and paper-trades on its own, alerts you, and you place real orders yourself. Real-money auto-orders through Groww's official order API can be added once you have the static IP and the broker's algo registration.

---

## How it decides (short version; full rules in [docs/how-it-decides.md](docs/how-it-decides.md))

1. **Six analysts score −1 to +1:**
   - trend: EMA, Supertrend, RSI, ADX
   - PCR
   - fresh OI near ATM
   - OI build-up: long build-up, short covering, writing, unwinding
   - position inside the OI support/resistance walls
   - max pain, only in the last 3 days

   Their weighted score gives **BULLISH / BEARISH / NEUTRAL** plus a confidence. Below 60 confidence the answer is WAIT.
2. **Volatility regime** (India VIX IV-rank, or ATM IV vs realised volatility) decides **buy options when IV is cheap, sell defined-risk spreads when IV is expensive**. Neutral with high IV gives an iron condor. Neutral with low or normal IV gives WAIT.
3. **Risk layer** (cannot be overridden):
   - Lots are sized so a stop-out costs at most 2% of capital.
   - No naked selling.
   - No buying with fewer than 2 days to expiry.
   - No selling into RBI/Budget event days.
   - Liquidity checks.
   - Realistic fills (bid/ask) and Indian charges, including STT of 0.15% from Apr 2026.
4. **Exits:**
   - Bought options: −30% stop, book half at 1:2, then trail.
   - Debit spreads: stop at half the debit, target at 60% of max profit.
   - Credit spreads: book at 50% of credit, stop at 2× credit, exit if a short strike is crossed.
   - Everything: exit if the view flips or expiry is close.

---

## Where the data comes from (automatic)

| Order | Source | Needs | Notes |
|---|---|---|---|
| 1 | **Groww Trade API** (official) | A Groww account, the **Live Data subscription** (about Rs 499 + GST a month), and a TOTP API key | Most reliable. With the TOTP key and secret the agent logs in again every morning by itself (tokens expire at 6 AM). |
| 2 | **NSE website** | Nothing (free) | Works from home or mobile internet. NSE sometimes blocks or changes it. |
| 3 | **Last good copy** | - | Used only when both fail. Marked **STALE** on screen; never trade on it. |

- **Change in OI.** The Groww chain may not include it. The agent saves its own snapshots and computes it: since the previous session's last scan, or since the first scan today.
- **Price history and India VIX.** These come from Yahoo Finance (`yfinance`), once a day.

## Dashboard and autopilot

```bash
python -m nse_options_agent start            # opens http://127.0.0.1:8765
python -m nse_options_agent start --demo     # same page on bundled sample data: no internet, no keys
```

- **Watchlist cards** (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY by default) show spot and the current call (trade or wait) for each symbol. The page updates itself; **Scan now** forces a scan.
- **Signal:** for the selected card you get:
  - the trade ticket: legs, lots, max loss/profit, breakeven, charges, exit rules
  - the open-interest ladder, with spot, max pain and your strikes marked
  - the payoff at expiry
  - the six analysts' scores
  - the option-chain reading
- **Activity:** what the autopilot did. New signals, paper trades opened and closed, exit warnings, data problems.
- **Exit check:** type a position you took in your broker app and get EXIT / BOOK PARTIAL / HOLD. Prices are fetched by themselves.
- **Paper trades:** opened and closed automatically. Shows win rate, P&L and profit factor.
- **Settings:** capital, risk %, style, scan interval, watchlist, auto paper-trade. Groww and Telegram keys can also be entered here.
  - Settings are saved to `~/.nse-options-agent/config.json`.
  - Keys are saved to `~/.nse-options-agent/secrets.json`, readable by you only. They never leave your PC.

The autopilot runs Monday to Friday, 09:20 to 15:25 India time. Outside those hours it shows the last data and waits for the next open. It does not know NSE holidays: on a holiday it just finds no fresh data.

The server uses only the Python standard library. It listens on your computer only and refuses requests from other websites. `python -m nse_options_agent start --export-preview preview.html` writes a static copy with one demo scan built in.

## Command line (same engine, one-off)

```bash
python -m nse_options_agent demo                                  # sample data, offline
python -m nse_options_agent --capital 200000 signal NIFTY         # fetched automatically
python -m nse_options_agent review NIFTY --position "BUY 26200 CE @ 140 x 1"
python -m nse_options_agent review NIFTY --position "SELL 25900 PE @ 80 x 1; BUY 25700 PE @ 35 x 1"
python -m nse_options_agent paper stats                           # win rate, profit factor, P&L by strategy
```

If live data is blocked where you are, a CSV downloaded from nseindia.com still works: `signal NIFTY --csv option-chain.csv --expiry 2026-12-15`. You don't need it in normal use.

On an Android phone you can use Termux (`pkg install python`) and the same commands.

### Settings

`setup` and the Settings tab cover the usual settings. For everything else, copy `config.example.json` to `~/.nse-options-agent/config.json` and set:
- capital and risk %
- `style` (`auto` or `buyer_only`)
- `event_dates` (RBI policy, Budget, results days)
- thresholds and fees

**Lot sizes** (NIFTY 65, BANKNIFTY 30, FINNIFTY 60, MIDCPNIFTY 120, from the Jan 2026 series) and **Tuesday expiries** are built in. Re-check them against NSE circulars when they change. Add F&O stocks under `symbols`.

### Telegram

1. Create a bot with @BotFather and send it one message.
2. Get your chat id.
3. Enter both in `setup` or in the dashboard's Settings tab.

After that:
- The dashboard's autopilot sends every new signal and paper exit to your phone.
- `python -m nse_options_agent bot` runs the same autopilot without the page and answers commands: `/signal NIFTY`, `/review NIFTY BUY 26200 CE @ 140 x 1`, `/paper`, `/stats`, `/help`.
- `bot --once` runs one scan now. Messages from other chats are ignored.

### Claude skill

```bash
./build_skill.sh     # creates dist/nse-options-agent.zip with the engine, samples and rules inside
```

Upload the zip in Claude: Settings → Capabilities → Skills. Then ask in plain words or upload an option-chain CSV.

---

## Research: what existing repos do, and what was taken from each

| Repo | How it's built | Used here |
|---|---|---|
| [TauricResearch/TradingAgents](https://github.com/tauricresearch/tradingagents) | TypeScript CLI. A lead agent plus Equity/Macro/Quant/Risk specialist agents, with sourced numbers. Research only. | Separate "analysts" combined into one decision. Explain every number. |
| [lshariprasad/Stock-Trading-Agent](https://github.com/lshariprasad/Stock-Trading-Agent) (DEV_14) | Python and Telegram. 4 LLMs vote. Auto-trades on Groww through an unofficial web API. Equity only. | Telegram alerts, hard capital-protection rules, retail focus. **Not** the unofficial-API auto-trading or LLM voting. |
| [VarunS2002/Python-NSE-Option-Chain-Analyzer](https://github.com/VarunS2002/Python-NSE-Option-Chain-Analyzer) | Tkinter app. Cookies, then `option-chain-contract-info`, then `option-chain-v3`. PCR, OI boundaries. | NSE live-data flow and v3 endpoints. Max call/put OI as resistance/support. |
| [BennyThadikaran/NseIndiaApi](https://github.com/BennyThadikaran/NseIndiaApi) | Python NSE library. v3 option chain, max pain (prefix sums), VIX history. Notes NSE's move to `nseindia.in`. | Both domains tried. JSON format. VIX history endpoint. |
| [marketcalls/openalgo](https://github.com/marketcalls/openalgo) and [openalgo-skills](https://github.com/marketcalls/openalgo-skills) | Broker-agnostic Indian platform. **Black-76 on the synthetic future**, GEX, OI tracker, Indian fee table. Skill packaging. Static-IP note. | Black-76 Greeks/IV on the forward. Gamma exposure. Fees model. Skill layout. |
| [marketcalls/Agentic-Trader](https://github.com/marketcalls/Agentic-Trader) | One LLM agent with tools (OpenAI Agents SDK). Market orders on NSE equities. | Lesson: keep the decision in deterministic code. The LLM explains. |
| [virattt/ai-hedge-fund](https://github.com/virattt/ai-hedge-fund) | Analysts, then portfolio construction, then a **risk model with hard limits**, then a paper/sim broker, then a ledger. | Hard risk limits. Paper journal before live trading. |

**The gap this fills:** none of the repos above combines an NSE options chain reading with trend and IV regime, a strategy choice, exits and position sizing in one tested tool.

---

## Honest limits

- **Not backtested on real history yet.** The 30 tests use synthetic chains to check that each rule does what it says. They don't prove the rules make money. Use paper mode and `paper stats` to find out on real markets first.
- **Live data could not be tested from the build machine** (a cloud server; NSE and Groww were not reachable from it).
  - The NSE code follows the current v3 flow used by two maintained libraries, but NSE changes it often.
  - The Groww code follows Groww's official SDK (v1.5.0). Its option-chain parser accepts small field-name differences because the exact response could not be checked against a live account.
  - If something breaks, the Activity tab shows the exact error.
- Bank Nifty and other indices use NIFTY's India VIX as the volatility gauge.
- OI data from NSE updates roughly every 3 minutes and lags during fast moves.
- Educational tool, **not SEBI-registered investment advice**. SEBI's studies found about 9 in 10 individual F&O traders lose money.

## Run the tests

```bash
python -m pytest -q tests
```
