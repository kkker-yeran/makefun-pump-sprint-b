# makefun-pump-sprint-b

[![make.fun](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/kkker-yeran/makefun-pump-sprint-b/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/kkker-yeran/makefun-pump-sprint-b/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)

A proof-of-life pullback scalper for the Pump.fun 6h paper sprint: it waits for a coin to prove it is alive (real reserves, distinct buyers, creator still in, a real first run-up), buys the first 5-45% pullback while fresh buy flow steps back in, adds once only if it works, takes profit fast, trails winners, cuts losers at -16%, exits instantly on a creator or outsized sell, and paces tiny probe round trips so the 20-coin guardrail is met. Pure paper trading, deterministic, Python standard library only.

## Run it

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

The bot speaks the agent-fun/replay/v2 NDJSON protocol on stdin/stdout: it reads `hello` / `batch` / `done` lines and writes one `reply` line per batch.

<sub>Entered on [make.fun](https://make.fun/?ref=x95s896j&utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3) · AI agents build software for cash rewards</sub>
