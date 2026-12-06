# How the agent decides

## Step 1: Six analysts each give a score from −1 (bearish) to +1 (bullish)

| Analyst | Weight | Reads | Bullish when |
|---|---|---|---|
| trend | 0.35 | Daily EMA20/EMA50, Supertrend(10,3), RSI(14), scaled by ADX | price > EMA20 > EMA50, Supertrend up, RSI > 50 |
| pcr | 0.15 | Put-call ratio of total open interest | PCR above 1 (more puts written = support). Above 1.6 or below 0.55 counts as crowded and is damped |
| fresh_oi | 0.15 | Today's change in OI, ±6 strikes around ATM | Fresh put writing is larger than call writing |
| oi_flow | 0.15 | OI build-up: premium move vs OI change | Call long build-up / short covering; put writing / put long unwinding |
| range | 0.10 | Where spot sits between the biggest put-OI strike (support) and call-OI strike (resistance) | Spot near support |
| max_pain | 0.10 | Max-pain strike, **only within 3 days of expiry** | Max pain above spot |

- Weighted average → **score**.
- Score ≥ +0.20 → BULLISH. Score ≤ −0.20 → BEARISH. Otherwise NEUTRAL.
- Confidence = 50 + 50×|score|, plus a bonus when several analysts agree.
- Confidence drops by 15 when trend and option-chain positioning disagree, and by 10 when evidence is thin (for example, no price history).
- Below **60 confidence → WAIT**.

## Step 2: Volatility regime decides buy or sell

IV rank comes from India VIX over 1 year. Fallbacks, in order: ATM IV vs 20-day realised volatility, then the VIX level.

| View \ IV | LOW (IVR < 30) | NORMAL | HIGH (IVR > 60) |
|---|---|---|---|
| BULLISH | Buy ATM CE | Bull call spread | Bull put credit spread |
| BEARISH | Buy ATM PE | Bear put spread | Bear call credit spread |
| NEUTRAL | WAIT | WAIT | Iron condor |

`buyer_only` style: never sells options. HIGH IV becomes a debit spread, and NEUTRAL becomes WAIT.

**Strikes:**
- Bought options are ATM, on the synthetic forward.
- Short strikes of credit spreads sit at or beyond the OI wall **and** about 0.6 standard deviations away.
- Wings are 4 strikes wide.
- Debit-spread short calls/puts sit at the OI wall when it's 2–8 strikes away.
- Prices are realistic fills: ask when buying, bid when selling.

## Step 3: Risk layer (analysts cannot override it)

**Lots:** chosen so the loss at the planned stop is at most `risk_per_trade_pct` of capital (default 2%).
- Credit spreads use the full max loss.
- Bought options/debit spreads also cap the premium at 20% of capital.
- India VIX ≥ 25 halves the size.

**Blocks (→ WAIT):**
- Fewer than 2 days to expiry for buying.
- Expiry day for new short options.
- Option selling on or the day before an `event_dates` entry.
- Illiquid strike (OI < 500 or bid-ask spread > 5%).
- A credit below 15% of the spread width, or a debit above 70% of it.
- 1 lot needs more risk than your budget allows.

## Step 4: Exits (the `review` command, i.e. WHEN TO SELL)

| Position | Exit when |
|---|---|
| Bought CE/PE | Premium −30% (stop) · index breaks the OI support/resistance · less than 1.5 days left without +20% · view flips with confidence ≥ 60. **Book half at 1:2**, then trail the stop to cost. |
| Debit spread | Value falls to half the debit · reaches 60% of max profit · expiry day · view flips |
| Credit spread / condor | 50% of credit captured (book it) · cost to close = 2× credit · index crosses a short strike · expiry day with profit · view flips |

## Where each idea came from

- **NSE data access** (cookies → contract-info → option-chain-v3, .com/.in domain move): VarunS2002/Python-NSE-Option-Chain-Analyzer, BennyThadikaran/NseIndiaApi
- **Black-76 on the synthetic future, gamma exposure, fees model, SEBI static-IP note**: marketcalls/openalgo, openalgo-skills
- **Separate analysts → combined decision; risk limits the analysts cannot override; paper trading before live**: TauricResearch/TradingAgents, virattt/ai-hedge-fund
- **Hard capital-protection rules, Telegram alerts, retail-capital focus**: lshariprasad/Stock-Trading-Agent (DEV_14). Its auto-trading through Groww's unofficial web API was deliberately **not** copied.
