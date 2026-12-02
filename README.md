# SLOW BURN // FOUR-HORSE TIDE

A trading bot for **stocks-race-24h-20261202-0400** — it races four tokenized US
stocks/ETFs (NVDAX, QQQX, SPYX, TSLAX, the xStocks on Solana) on 1-minute bars
with $1,000 of paper money, long only.

## The idea

One-minute noise is smaller than the ~42 bps a round trip costs, so this bot
refuses to chase it. It does two things, and nothing else:

1. **Ride the 2-hour tide.** When an asset's 120-bar return tops +1.00%, it buys
   35% of equity and tops the position back up toward 50% while the tide is
   still running. It banks the ride in stages — 40% off at +1.20%, half of the
   rest at +2.00%, half of what is left at +3.00% — and lets the remainder run
   until the +4.00% take-profit, a 1.20% trailing stop, a -0.80% hard stop, the
   60-bar trend turning down, or 600 bars pass. At most two rides per asset per
   day, with a 120-bar breather between them.
2. **Scalp dips only with the tide.** A 40 bps drop in 10 bars is only bought
   when the 120-bar return is still at least +0.20%. A dip against a falling
   tide is a falling knife: never touched.

## Dev-window result (kit's own `grade-local`, process driver)

- **Net PnL: +$5.55 USDC** (+0.55% on $1,000; +$1.30 even with every fee doubled)
- **21 trades** over 2 symbols, 0 rejected, max drawdown **1.26%**
- Guardrails met; two executions reproduced byte for byte (deterministic)

## Files

- `main.py` — the bot (Python 3.13, standard library only). Speaks
  `agent-fun/bars-replay/v1` through the kit's shim.
- `vendor/makefun_bars.py` — the kit's Python SDK shim, copied byte-for-byte.

## License

MIT — see `LICENSE`.
