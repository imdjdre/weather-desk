# Weather Desk

Practice forecasts for Kalshi's daily high-temperature markets in 20 US cities, graded in public.

Every night GitHub runs `weather_desk.py`, which:

1. grades finished days against Kalshi's official results
2. compares tomorrow's National Weather Service forecast with the market's prices
3. logs a practice pick where the gap is big enough after fees
4. updates the website and saves the record to `weather_log.csv`

It never places trades. Not financial advice. Not affiliated with Kalshi or the National Weather Service.

## Setup

1. Settings > Pages > Source: **GitHub Actions**
2. Actions > Nightly forecast > **Run workflow**

Python 3.9+, no other packages.
