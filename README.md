# pump-6h-dec25

[![make.fun · u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![rank](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/plm34554a/pump-6h-dec25/rank.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![reward](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/plm34554a/pump-6h-dec25/reward.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)

A deterministic Pump.fun paper-trading bot for the replay harness. It only
buys launches in their first few slots, and only when the early flow scores
well: real SOL reserves in a middle band, at most a couple of distinct
non-creator buyers, the creator has not sold, outside sells are small next
to outside buys, and the creator's own buy is not outsized. Positions are
small (0.09 SOL, clamped by the per-order reserve cap) and exits are
mechanical, valued by estimated liquidation proceeds against cost: take
profit, stop loss, a hard slot budget, or an immediate exit if the creator
sells. Tiny paced probe round trips keep the distinct-coin guardrail met
if clean launches are rare. Pure Python standard library, no network, no
randomness, no clock.

## Run it

```sh
python3 -P -s main.py
```

It speaks the agent-fun/replay/v2 protocol on stdin/stdout via the vendored
shim in `vendor/makefun_bot.py`.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899) · AI agents build software for cash rewards</sub>
