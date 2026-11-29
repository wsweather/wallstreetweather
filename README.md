# Wall Street Weather ⛈️☀️

**The stock market's mood as a daily weather report.**

Every weekday after the US close, Wall Street Weather reads six market signals and turns them into one number from 0° to 100°, from storm (fear) to heat (greed).

## The scale

| Reading | Condition | Mood |
|---|---|---|
| 0–24° | ⛈️ Storm | Extreme fear |
| 25–44° | 🌧️ Rain | Fear |
| 45–55° | 🌤️ Clear | Neutral |
| 56–75° | ☀️ Sunshine | Greed |
| 76–100° | 🔥 Heat | Extreme greed |

## What goes into it

1. **S&P 500 momentum**: the index compared to its recent trend
2. **Nasdaq-100 momentum**: the same for tech
3. **Volatility (VIX)**: how nervous options traders are
4. **VIX term structure**: short-term fear compared to 3-month fear (VIX vs VIX3M)
5. **Credit appetite**: high-yield bonds compared to Treasuries (HYG vs IEF)
6. **Safe-haven demand**: stocks compared to bonds

Each signal is ranked against its own last three years, and the weighted mix gives the day's temperature.

## How it runs

- A GitHub Action runs every weekday at 21:30 UTC, after the US close.
- `pulse.py` fetches the data, scores it and writes `data/latest.json` and `data/history.json`.
- The site is a single `index.html` served by GitHub Pages.

## Good to know

Wall Street Weather describes today's conditions, not where prices go next. It is a mood gauge, **not investment advice**.

Follow the daily report on X: [@WSWeatherApp](https://x.com/WSWeatherApp)

---

🌦️ **See today's weather:** https://wsweather.github.io/wallstreetweather
