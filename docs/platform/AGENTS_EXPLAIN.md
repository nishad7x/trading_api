# Analysis agents (Phase 6)

The agents are advisory only. They explain a signal that the deterministic strategy already
produced. They cannot create, size, send, modify or close orders. Nothing in `algotrade/agents`
imports the execution gate, the risk engine or a broker backend, and a test enforces this.

| Agent | Looks at |
|---|---|
| trend | Close and EMA50 vs EMA200, ADX |
| momentum | RSI14, the MACD histogram slope |
| structure | The last BOS/CHoCH, premium/discount within the swing range, liquidity sweeps |
| volatility | ATR percentile, trend regime, session |
| volume | Relative **tick** volume for the time of day. This is broker activity, not exchange volume |
| costs | The spread vs its median, and the spread as a share of the stop distance |

Each agent says whether it **supports**, **opposes** or is **neutral** on the trade direction, and
lists the facts behind its view. The grade is:
- **A\***: none opposing and at least 4 supporting
- **A**: supporting minus opposing is 3 or more
- **B**: supporting minus opposing is 1 or more
- **C**: anything else

The explanation also includes the strategy's research verdict and the risk engine's status.

Shadow trading attaches the grade and the explanation to every signal in `logs/shadow/signals.jsonl`,
and the dashboard shows them.

## Optional LLM narrator
`ALGOTRADE_LLM_NARRATOR=1` asks Claude (`ALGOTRADE_LLM_MODEL`, default `claude-opus-5-5`, low effort)
to rewrite those facts as a short paragraph. It needs the `anthropic` package and credentials
(`ant auth login`, or `ANTHROPIC_API_KEY` in your environment, never in the repo).
- Only the computed facts are sent. No account number, balance, positions or credentials.
- The text is for display only. It is never parsed or fed back into a decision.
- Any failure falls back to the deterministic summary.
