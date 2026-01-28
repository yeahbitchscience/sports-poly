# Polymarket Sports Consensus Bot 🎯

> Get Discord alerts showing where the **top 50 most profitable Polymarket traders** are placing their sports bets.

![Updates](https://img.shields.io/badge/Updates-Hourly-green)
![Python](https://img.shields.io/badge/Python-3.8+-blue)

## What This Does

1. **Pulls leaderboard** - Gets top 50 traders by profit (last 30 days)
2. **Scans positions** - Finds their sports bets ≥$100 on events in next 7 days
3. **Tracks changes** - Detects new traders added to each match
4. **Sends Discord alerts** - Notifies with trader rankings and profile links

## Example Discord Notification

```
🎯 Sports Consensus Update — 2026-01-28 10:00 UTC

🏀 Lakers vs Celtics
⏰ Ends: Jan 29, 03:00 UTC

├── Lakers: 100% (8 traders, $245,000)
    └── #1 kch123 ($45,000) • #8 gopatriots ($32,000) • #17 sovereign2013 ($28,000)

🎯 Unanimous (All traders agree) | View on Polymarket →
```

Each trader shows:
- **Leaderboard rank** (#1, #8, #17...)
- **Username** with clickable profile link
- **Position value** in USD

## Quick Start

### 1. Create Discord Webhook

1. Discord server → Settings → Integrations → Webhooks
2. Click "New Webhook" → Copy URL

### 2. Configure

```bash
cp .env.example .env
# Edit .env and add your webhook URL
```

### 3. Install & Run

```bash
pip install httpx python-dotenv
python polymarket_sports_consensus.py
```

Bot runs continuously, polling every hour.

## Configuration

Edit `CONFIG` in the Python script:

```python
CONFIG = {
    "leaderboard_window": "30d",      # Time window for profit ranking
    "leaderboard_limit": 50,           # Top 50 traders (API limit)
    "min_position_size": 100,          # Minimum $100 position
    "min_traders_per_match": 2,        # Minimum traders to show match
    "days_ahead": 7,                   # Days ahead to look for matches
    "poll_interval_hours": 1,          # How often to poll
}
```

## Features

- **State persistence** - Tracks which traders already counted in `match_state.json`
- **Change detection** - Only notifies when new traders join a match
- **Ended match filtering** - Skips matches that have already finished
- **Consensus badges**:
  - 🎯 **Unanimous** - All traders on same side
  - 🔥 **Strong** - 80%+ on one side
  - 📊 **Moderate** - 60%+ on one side
  - ⚖️ **Split** - Less than 60%

## Disclaimer

For informational purposes only. Not financial advice. DYOR.

---

Built for tracking smart money on Polymarket sports markets.
