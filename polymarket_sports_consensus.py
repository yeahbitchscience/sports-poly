"""
Polymarket Sports Consensus Bot - Discord Notifier

Pulls top 200 traders by profit (30 days), analyzes their sports positions,
and sends hourly Discord updates with cumulative tracking.

Requirements:
    pip install httpx python-dotenv

Usage:
    1. Copy .env.example to .env and add your Discord webhook URL
    2. python polymarket_sports_consensus.py
"""

import httpx
import json
import os
from datetime import datetime, timedelta
from dataclasses import dataclass, field
from typing import Optional
from pathlib import Path
import time

# Load .env file if it exists
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # dotenv not installed, use environment variables directly


# =============================================================================
# Configuration
# =============================================================================

CONFIG = {
    "leaderboard_window": "30d",      # 30 day profit leaderboard
    "leaderboard_limit": 50,           # Top 50 traders (API limit)
    "min_position_size": 100,          # Minimum $100 position
    "min_traders_per_match": 2,        # Minimum traders to show a match
    "days_ahead": 7,                   # Look 7 days ahead
    "debug": False,                    # Show debug output
    "rate_limit_delay": 0.1,           # Delay between API calls (seconds)
    "state_file": "match_state.json",
    "poll_interval_hours": 1,
    "discord_webhook_url": os.environ.get("DISCORD_WEBHOOK_URL"),
}

# API Endpoints
ENDPOINTS = {
    "leaderboard": "https://lb-api.polymarket.com/profit",
    "positions": "https://data-api.polymarket.com/positions",
    "gamma_events": "https://gamma-api.polymarket.com/events",
    "gamma_markets": "https://gamma-api.polymarket.com/markets",
    "gamma_sports": "https://gamma-api.polymarket.com/sports",
}


# =============================================================================
# Data Classes
# =============================================================================

@dataclass
class Trader:
    address: str
    username: str
    profit: float
    volume: float
    rank: int


@dataclass
class Position:
    trader_address: str
    condition_id: str
    token_id: str
    outcome: str
    outcome_index: int
    size: float
    current_value: float
    title: str
    slug: str
    event_slug: str
    end_date: Optional[str]
    icon: Optional[str]


@dataclass
class MatchOutcome:
    outcome_name: str
    outcome_index: int
    token_id: str
    trader_count: int = 0
    total_value: float = 0.0
    traders: list = field(default_factory=list)


@dataclass
class Match:
    condition_id: str
    title: str
    slug: str
    event_slug: str
    end_date: Optional[str]
    icon: Optional[str]
    sport: Optional[str] = None
    outcomes: dict = field(default_factory=dict)
    
    def total_traders(self):
        return sum(o.trader_count for o in self.outcomes.values())
    
    def total_volume(self):
        return sum(o.total_value for o in self.outcomes.values())
    
    def polymarket_url(self):
        return f"https://polymarket.com/event/{self.event_slug}"
    
    def consensus_strength(self):
        """Returns the highest percentage any single outcome has."""
        total = self.total_traders()
        if total == 0:
            return 0
        return max((o.trader_count / total * 100) for o in self.outcomes.values())
    
    def has_real_consensus(self):
        """Check if match has traders on multiple outcomes (real consensus, not one-sided)."""
        outcomes_with_traders = sum(1 for o in self.outcomes.values() if o.trader_count > 0)
        return outcomes_with_traders >= 2
    
    def is_ended(self):
        """Check if the match has already ended."""
        if not self.end_date:
            return False
        try:
            # Parse end date (handle various formats)
            end_str = self.end_date.replace("Z", "+00:00")
            if "T" in end_str:
                end_dt = datetime.fromisoformat(end_str)
            else:
                # Just a date like "2026-01-28"
                end_dt = datetime.fromisoformat(end_str + "T23:59:59+00:00")
            
            # Compare with current UTC time
            now = datetime.utcnow().replace(tzinfo=None)
            end_naive = end_dt.replace(tzinfo=None)
            
            return end_naive < now
        except Exception:
            return False


# =============================================================================
# State Manager - Cumulative Match Tracking
# =============================================================================

class StateManager:
    """Manages persistent state for cumulative match tracking."""
    
    def __init__(self, filepath: str = "match_state.json"):
        self.filepath = Path(filepath)
        self.state = {"matches": {}, "last_update": None}
        self.load()
    
    def load(self):
        """Load state from JSON file."""
        if self.filepath.exists():
            try:
                with open(self.filepath, "r") as f:
                    self.state = json.load(f)
                print(f"📂 Loaded state with {len(self.state.get('matches', {}))} matches")
            except Exception as e:
                print(f"⚠️ Error loading state: {e}")
                self.state = {"matches": {}, "last_update": None}
    
    def save(self):
        """Save state to JSON file."""
        self.state["last_update"] = datetime.utcnow().isoformat()
        try:
            with open(self.filepath, "w") as f:
                json.dump(self.state, f, indent=2)
            print(f"💾 Saved state with {len(self.state.get('matches', {}))} matches")
        except Exception as e:
            print(f"⚠️ Error saving state: {e}")
    
    def get_match_state(self, condition_id: str) -> dict:
        """Get stored state for a match."""
        return self.state.get("matches", {}).get(condition_id, {})
    
    def update_match_state(self, match: Match) -> dict:
        """
        Update state for a match and return changes.
        Returns dict with new_traders per outcome.
        """
        condition_id = match.condition_id
        old_state = self.get_match_state(condition_id)
        
        # Build new state
        new_state = {
            "title": match.title,
            "slug": match.slug,
            "event_slug": match.event_slug,
            "end_date": match.end_date,
            "outcomes": {}
        }
        
        changes = {"has_changes": False, "outcomes": {}}
        
        for outcome_name, outcome in match.outcomes.items():
            old_outcome = old_state.get("outcomes", {}).get(outcome_name, {})
            old_traders = set(old_outcome.get("trader_addresses", []))
            
            current_traders = set(t["address"] for t in outcome.traders)
            new_traders = current_traders - old_traders
            
            new_state["outcomes"][outcome_name] = {
                "trader_count": outcome.trader_count,
                "total_value": outcome.total_value,
                "trader_addresses": list(current_traders)
            }
            
            changes["outcomes"][outcome_name] = {
                "new_count": len(new_traders),
                "total_count": outcome.trader_count,
                "total_value": outcome.total_value
            }
            
            if new_traders:
                changes["has_changes"] = True
        
        # Store updated state
        if "matches" not in self.state:
            self.state["matches"] = {}
        self.state["matches"][condition_id] = new_state
        
        return changes
    
    def cleanup_expired_matches(self):
        """Remove matches that have ended."""
        now = datetime.utcnow()
        to_remove = []
        
        for cid, match_data in self.state.get("matches", {}).items():
            end_date_str = match_data.get("end_date")
            if end_date_str:
                try:
                    end_date = datetime.fromisoformat(end_date_str.replace("Z", "+00:00"))
                    if end_date.replace(tzinfo=None) < now:
                        to_remove.append(cid)
                except:
                    pass
        
        for cid in to_remove:
            del self.state["matches"][cid]
        
        if to_remove:
            print(f"🗑️ Removed {len(to_remove)} expired matches from state")


# =============================================================================
# Discord Notifier
# =============================================================================

class DiscordNotifier:
    """Sends notifications to Discord webhook."""
    
    def __init__(self, webhook_url: str):
        self.webhook_url = webhook_url
        self.client = httpx.Client(timeout=30.0)
    
    def send_consensus_update(self, matches_with_changes: list[tuple[Match, dict]]):
        """Send a single summary message with all matches that have changes."""
        if not matches_with_changes:
            print("📭 No changes to report")
            return
        
        if not self.webhook_url:
            print("⚠️ Discord webhook URL not configured")
            return
        
        # Build embeds (max 10 per message)
        embeds = []
        
        for match, changes in matches_with_changes[:10]:
            embed = self._build_match_embed(match, changes)
            embeds.append(embed)
        
        # Send message
        payload = {
            "content": f"🎯 **Sports Consensus Update** — {datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC",
            "embeds": embeds
        }
        
        try:
            response = self.client.post(self.webhook_url, json=payload)
            response.raise_for_status()
            print(f"✅ Discord notification sent ({len(embeds)} matches)")
        except Exception as e:
            print(f"❌ Discord notification failed: {e}")
    
    def _build_match_embed(self, match: Match, changes: dict) -> dict:
        """Build a Discord embed for a match."""
        # Format end date
        end_str = "TBD"
        if match.end_date:
            try:
                end_dt = datetime.fromisoformat(match.end_date.replace("Z", "+00:00"))
                end_str = end_dt.strftime("%b %d, %H:%M UTC")
            except:
                pass
        
        # Build outcome lines
        total_traders = match.total_traders()
        outcome_lines = []
        
        sorted_outcomes = sorted(
            match.outcomes.items(),
            key=lambda x: x[1].trader_count,
            reverse=True
        )
        
        for i, (outcome_name, outcome) in enumerate(sorted_outcomes):
            pct = (outcome.trader_count / total_traders * 100) if total_traders > 0 else 0
            change_info = changes["outcomes"].get(outcome_name, {})
            new_count = change_info.get("new_count", 0)
            
            prefix = "├──" if i < len(sorted_outcomes) - 1 else "└──"
            line = f"{prefix} **{outcome_name}**: {pct:.0f}% ({outcome.trader_count} traders, ${outcome.total_value:,.0f})"
            
            if new_count > 0:
                line += f" 🆕 +{new_count} new"
            
            # Add trader details with links and ranks
            if outcome.traders:
                # Sort by rank (best first)
                sorted_traders = sorted(outcome.traders, key=lambda x: x.get("rank", 999))
                trader_links = []
                for t in sorted_traders[:5]:  # Limit to 5 traders per outcome
                    name = t.get("username", t.get("address", "")[:8])
                    addr = t.get("address", "")
                    rank = t.get("rank", "?")
                    value = t.get("value", 0)
                    profile_url = f"https://polymarket.com/profile/{addr}"
                    trader_links.append(f"[#{rank} {name}]({profile_url}) (${value:,.0f})")
                
                if trader_links:
                    line += "\n    └── " + " • ".join(trader_links)
            
            outcome_lines.append(line)
        
        # Consensus badge
        consensus = match.consensus_strength()
        num_outcomes = len([o for o in match.outcomes.values() if o.trader_count > 0])
        
        if num_outcomes == 1:
            # All traders on same side
            badge = "🎯 Unanimous (All traders agree)"
        elif consensus >= 80:
            badge = "🔥 Strong Consensus"
        elif consensus >= 60:
            badge = "📊 Moderate Consensus"
        else:
            badge = "⚖️ Split Opinion"
        
        description = f"⏰ Ends: {end_str}\n\n" + "\n".join(outcome_lines)
        
        return {
            "title": f"🏀 {match.title}",
            "description": description,
            "color": 0xeab308 if num_outcomes == 1 else (0x10b981 if consensus >= 80 else (0x3b82f6 if consensus >= 60 else 0x6b7280)),
            "footer": {"text": badge},
            "url": match.polymarket_url()
        }
    
    def close(self):
        self.client.close()


# =============================================================================
# API Client
# =============================================================================

class PolymarketClient:
    def __init__(self):
        self.client = httpx.Client(
            timeout=30.0,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
            }
        )
        self.sports_condition_ids: set[str] = set()
    
    def _get(self, url: str, params: dict = None):
        """Make GET request with rate limiting."""
        time.sleep(CONFIG["rate_limit_delay"])
        response = self.client.get(url, params=params)
        response.raise_for_status()
        return response.json()
    
    def get_sports_metadata(self):
        """Fetch sports metadata to identify sports markets."""
        try:
            data = self._get(ENDPOINTS["gamma_sports"])
            if isinstance(data, list):
                for sport in data:
                    if "events" in sport:
                        for event in sport["events"]:
                            if "markets" in event:
                                for market in event["markets"]:
                                    if "conditionId" in market:
                                        self.sports_condition_ids.add(market["conditionId"])
            print(f"🏈 Loaded {len(self.sports_condition_ids)} sports condition IDs")
        except Exception as e:
            print(f"⚠️ Could not load sports metadata: {e}")
    
    def get_top_traders(self, window: str = "30d", limit: int = 50) -> list[Trader]:
        """Fetch top traders from leaderboard. Note: API limit is 50 traders max."""
        print(f"\n📊 Fetching top {min(limit, 50)} traders ({window} window)...")
        
        # API only supports max 50 traders, pagination is ignored
        params = {
            "window": window,
            "limit": min(limit, 50),
        }
        
        data = self._get(ENDPOINTS["leaderboard"], params)
        
        if not data:
            print("   No traders found")
            return []
        
        # Debug: show first item structure
        if CONFIG.get("debug") and data:
            print(f"   📋 Sample response keys: {list(data[0].keys()) if data else 'empty'}")
        
        traders = []
        for i, item in enumerate(data):
            # API uses 'proxyWallet' for the wallet address
            address = item.get("proxyWallet", "")
            
            if not address:
                if CONFIG.get("debug"):
                    print(f"   ⚠️ Skipping trader with no address: {item}")
                continue
            
            traders.append(Trader(
                address=address,
                username=item.get("pseudonym") or item.get("name") or address[:8],
                profit=float(item.get("amount", 0)),  # API uses 'amount' for profit
                volume=float(item.get("volume", 0)),
                rank=i + 1,
            ))
        
        print(f"   Found {len(traders)} traders")
        return traders
    
    def get_trader_positions(self, trader_address: str, min_size: float = 100) -> list[Position]:
        """Fetch positions for a single trader."""
        params = {
            "user": trader_address,
            "sizeThreshold": min_size,
        }
        
        try:
            data = self._get(ENDPOINTS["positions"], params)
            if CONFIG.get("debug") and data:
                print(f"\n      📊 API returned {len(data)} positions")
        except Exception as e:
            if CONFIG.get("debug"):
                print(f"\n      ❌ API error: {e}")
            return []
        
        positions = []
        for item in data:
            if not isinstance(item, dict):
                continue
            
            size = float(item.get("size", 0))
            if size < min_size:
                continue
            
            positions.append(Position(
                trader_address=trader_address,
                condition_id=item.get("conditionId", ""),
                token_id=item.get("asset", ""),
                outcome=item.get("outcome", ""),
                outcome_index=int(item.get("outcomeIndex", 0)),
                size=size,
                current_value=float(item.get("currentValue", size)),
                title=item.get("title", ""),
                slug=item.get("slug", ""),
                event_slug=item.get("eventSlug", ""),
                end_date=item.get("endDate"),
                icon=item.get("icon"),
            ))
        
        return positions
    
    def get_sports_events(self, days_ahead: int = 7) -> set[str]:
        """Fetch sports event slugs to filter positions."""
        print(f"\n🏟️ Fetching sports events for next {days_ahead} days...")
        
        now = datetime.utcnow()
        end_date = now + timedelta(days=days_ahead)
        
        condition_ids = set()
        
        try:
            # Get from sports endpoint
            data = self._get(ENDPOINTS["gamma_sports"])
            
            if isinstance(data, list):
                for sport in data:
                    sport_name = sport.get("label", sport.get("name", "Unknown"))
                    
                    if "events" in sport:
                        for event in sport["events"]:
                            event_end_str = event.get("endDate")
                            if event_end_str:
                                try:
                                    event_end = datetime.fromisoformat(event_end_str.replace("Z", "+00:00"))
                                    if event_end.replace(tzinfo=None) < now:
                                        continue
                                    if event_end.replace(tzinfo=None) > end_date:
                                        continue
                                except:
                                    pass
                            
                            if "markets" in event:
                                for market in event["markets"]:
                                    cid = market.get("conditionId")
                                    if cid:
                                        condition_ids.add(cid)
            
            print(f"   Found {len(condition_ids)} sports markets")
        
        except Exception as e:
            print(f"⚠️ Error fetching sports events: {e}")
        
        return condition_ids
    
    def close(self):
        self.client.close()


# =============================================================================
# Data Aggregation
# =============================================================================

def aggregate_positions(
    traders: list[Trader],
    client: PolymarketClient,
    sports_condition_ids: set[str],
    min_position_size: float = 100,
    days_ahead: int = 7,
) -> dict[str, Match]:
    """Aggregate all trader positions into match consensus data."""
    
    print(f"\n📈 Analyzing positions for {len(traders)} traders...")
    
    matches: dict[str, Match] = {}
    now = datetime.utcnow()
    end_date_limit = now + timedelta(days=days_ahead)
    
    for i, trader in enumerate(traders):
        print(f"\r   Processing trader {i+1}/{len(traders)}: {trader.username[:20]:<20}", end="", flush=True)
        
        try:
            positions = client.get_trader_positions(trader.address, min_size=min_position_size)
        except Exception as e:
            continue
        
        for pos in positions:
            # Debug: show all positions
            if CONFIG.get("debug"):
                print(f"\n      📦 Position: {pos.title[:50]}..." if len(pos.title) > 50 else f"\n      📦 Position: {pos.title}")
            
            # Sports filtering
            is_sports = False
            
            # Check if in sports condition IDs from API
            if sports_condition_ids and pos.condition_id in sports_condition_ids:
                is_sports = True
            else:
                # Fallback: keyword matching
                title_lower = pos.title.lower()
                slug_lower = pos.slug.lower()
                
                sports_keywords = [
                    "nfl", "nba", "mlb", "nhl", "mls", "wnba",
                    "football", "basketball", "baseball", "hockey", "soccer",
                    "tennis", "golf", "boxing", "ufc", "mma", "cricket", "rugby",
                    "f1", "formula 1", "nascar", " vs ", " vs. ", " v ",
                    "lakers", "celtics", "warriors", "bulls", "heat", "knicks",
                    "chiefs", "eagles", "cowboys", "patriots", "49ers", "bills",
                    "yankees", "dodgers", "super bowl", "world series", "stanley cup",
                    "playoff", "playoffs", "championship", "premier league",
                    "win", "game", "match", "score", "points",
                ]
                
                exclude_keywords = [
                    "trump", "biden", "election", "president", "bitcoin", "ethereum",
                    "crypto", "btc", "eth", "price", "fed", "inflation", "recession",
                    "movie", "oscar", "grammy", "twitter", "elon", "musk", "ai", "openai",
                    "ukraine", "russia", "war", "covid", "vaccine", "spacex",
                ]
                
                has_exclusion = any(kw in title_lower or kw in slug_lower for kw in exclude_keywords)
                has_sports = any(kw in title_lower or kw in slug_lower for kw in sports_keywords)
                
                if has_sports and not has_exclusion:
                    is_sports = True
            
            if not is_sports:
                continue
            
            # Filter: end date in range
            if pos.end_date:
                try:
                    pos_end = datetime.fromisoformat(pos.end_date.replace("Z", "+00:00"))
                    if pos_end.replace(tzinfo=None) < now:
                        continue
                    if pos_end.replace(tzinfo=None) > end_date_limit:
                        continue
                except:
                    pass
            
            # Get or create match
            if pos.condition_id not in matches:
                matches[pos.condition_id] = Match(
                    condition_id=pos.condition_id,
                    title=pos.title,
                    slug=pos.slug,
                    event_slug=pos.event_slug,
                    end_date=pos.end_date,
                    icon=pos.icon,
                )
            
            match = matches[pos.condition_id]
            
            # Get or create outcome
            if pos.outcome not in match.outcomes:
                match.outcomes[pos.outcome] = MatchOutcome(
                    outcome_name=pos.outcome,
                    outcome_index=pos.outcome_index,
                    token_id=pos.token_id,
                )
            
            outcome = match.outcomes[pos.outcome]
            outcome.trader_count += 1
            outcome.total_value += pos.current_value
            outcome.traders.append({
                "address": trader.address,
                "username": trader.username,
                "rank": trader.rank,
                "value": pos.current_value,
            })
    
    print(f"\n   Found {len(matches)} matches with positions")
    
    return matches


# =============================================================================
# Main Execution
# =============================================================================

def run_once():
    """Run a single iteration of the consensus bot."""
    print("=" * 60)
    print("🎯 Polymarket Sports Consensus Bot - Discord Notifier")
    print("=" * 60)
    print(f"   Time: {datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC")
    print(f"   Leaderboard: Top {CONFIG['leaderboard_limit']} by profit ({CONFIG['leaderboard_window']})")
    print(f"   Min position: ${CONFIG['min_position_size']}")
    print("=" * 60)
    
    # Initialize
    client = PolymarketClient()
    state = StateManager(CONFIG["state_file"])
    notifier = DiscordNotifier(CONFIG["discord_webhook_url"])
    
    try:
        # Cleanup expired matches
        state.cleanup_expired_matches()
        
        # Get sports metadata
        client.get_sports_metadata()
        
        # Get top traders
        traders = client.get_top_traders(
            window=CONFIG["leaderboard_window"],
            limit=CONFIG["leaderboard_limit"]
        )
        
        if not traders:
            print("❌ No traders found")
            return
        
        # Get sports events
        sports_condition_ids = client.get_sports_events(days_ahead=CONFIG["days_ahead"])
        
        # Aggregate positions
        matches = aggregate_positions(
            traders=traders,
            client=client,
            sports_condition_ids=sports_condition_ids,
            min_position_size=CONFIG["min_position_size"],
            days_ahead=CONFIG["days_ahead"],
        )
        
        # Check for changes and build notification list
        matches_with_changes = []
        is_first_run = len(state.state.get("matches", {})) == 0
        skipped_ended = 0
        
        for match in matches.values():
            # Skip ended matches
            if match.is_ended():
                skipped_ended += 1
                continue
            
            if match.total_traders() >= CONFIG.get('min_traders_per_match', 2):
                changes = state.update_match_state(match)
                # On first run, send all matches. Otherwise only matches with new traders.
                if is_first_run or changes["has_changes"]:
                    matches_with_changes.append((match, changes))
        
        if skipped_ended > 0:
            print(f"   ⏭️ Skipped {skipped_ended} ended matches") 
        
        # Sort by consensus strength
        matches_with_changes.sort(key=lambda x: x[0].consensus_strength(), reverse=True)
        
        # Send Discord notification
        if is_first_run:
            print(f"\n📤 First run - sending all {len(matches_with_changes)} matches")
        else:
            print(f"\n📤 Matches with changes: {len(matches_with_changes)}")
        
        notifier.send_consensus_update(matches_with_changes)
        
        # Save state
        state.save()
        
    except httpx.HTTPStatusError as e:
        print(f"\n❌ API Error: {e.response.status_code}")
    except Exception as e:
        print(f"\n❌ Error: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
    finally:
        client.close()
        notifier.close()
    
    print("\n" + "=" * 60)
    print("✨ Run complete!")
    print("=" * 60)


def main():
    """Main entry point - runs continuously with hourly polling."""
    poll_interval = CONFIG["poll_interval_hours"] * 3600  # Convert to seconds
    
    print("🚀 Starting Polymarket Sports Consensus Bot")
    print(f"📅 Poll interval: {CONFIG['poll_interval_hours']} hour(s)")
    print(f"🔗 Discord webhook: {'Configured' if CONFIG['discord_webhook_url'] else 'NOT CONFIGURED'}")
    print()
    
    if not CONFIG["discord_webhook_url"]:
        print("⚠️ WARNING: DISCORD_WEBHOOK_URL environment variable not set!")
        print("   Set it with: export DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...")
        print()
    
    while True:
        try:
            run_once()
        except KeyboardInterrupt:
            print("\n👋 Shutting down...")
            break
        except Exception as e:
            print(f"❌ Unexpected error: {e}")
        
        print(f"\n⏰ Next run in {CONFIG['poll_interval_hours']} hour(s)...")
        print(f"   (Press Ctrl+C to stop)")
        
        try:
            time.sleep(poll_interval)
        except KeyboardInterrupt:
            print("\n👋 Shutting down...")
            break


if __name__ == "__main__":
    main()
