# Spec: Allergy Alert Skill

## Objective

A Claude Code skill (`/pollen`) that fetches real-time pollen and air quality data
for the user's location, cross-references it against their allergen profile, and
delivers actionable risk alerts. On first run it onboards the user to build a profile.
A daily morning summary runs via the scheduled tasks MCP and fires a macOS notification.

**User:** Developer in Berlin with unknown but suspected seasonal/environmental allergies.
**Success:** User can say `/pollen` and immediately know if today is a risky day for them,
without needing to remember what to check or where.

## Tech Stack

- Python 3 (stdlib + `urllib`) — no pip installs required
- Open-Meteo Air Quality API — free, no auth, covers Berlin
- osascript — macOS system notifications
- `mcp__scheduled-tasks__create_scheduled_task` — morning cron
- GWS Calendar MCP (`mcp__*__list_events`) — outdoor event detection

## Commands

```bash
# Run skill
python3 ~/.claude/skills/pollen/pollen.py check

# Onboarding (first run or re-run)
python3 ~/.claude/skills/pollen/pollen.py onboard

# Morning summary (called by scheduled task)
python3 ~/.claude/skills/pollen/pollen.py morning

# Set up scheduled morning task (called once by skill)
# Uses scheduled-tasks MCP — invoked by Claude, not directly
```

## Project Structure

```
~/.claude/skills/pollen/
  SKILL.md        → Claude Code skill entrypoint
  SPEC.md         → This document
  pollen.py      → Core script: fetch, analyze, notify, onboard, log attacks, calendar
  profile.json    → User allergen profile (grows from attack logs)
  attacks.json    → Time-series log: symptoms + pollen/weather snapshots + cumulative scores
```

## Data Sources

### Open-Meteo Air Quality API
Endpoint: `https://air-quality-api.open-meteo.com/v1/air-quality`

Pollen: `alder_pollen`, `birch_pollen`, `grass_pollen`, `mugwort_pollen`, `olive_pollen`, `ragweed_pollen`
Air quality: `european_aqi`, `pm10`, `pm2_5`

### Open-Meteo Weather API
Endpoint: `https://api.open-meteo.com/v1/forecast`

Variables: `precipitation`, `wind_speed_10m`, `temperature_2m`

Both fetched together for today + 3-day hourly forecast.
Lat/lon for Berlin: `52.52, 13.405`

Pollen risk levels (grains/m³ — roughly):
- 0–10: Low
- 10–30: Moderate  
- 30–80: High
- 80+: Very High

## Cumulative Exposure Score

Single-day pollen levels don't tell the full story. Consecutive high-pollen days build up
a "pollen bank" — the body's histamine threshold gets depleted and moderate exposure can
trigger a reaction that wouldn't on day one.

**Score calculation** (run in `pollen.py` using historical hourly data):

```
exposure_score[allergen] = sum of hourly pollen values over last 72h
```

Thresholds (approximate, based on 72h sum):
- < 500: Nominal — threshold intact
- 500–1500: Elevated — body may be sensitised
- 1500+: Critical — even low counts may trigger reaction

**Displayed as:**
```
⚡ Cumulative load (72h):  Birch ████░ Elevated (820)
   Today's moderate level may still trigger a reaction.
```

**Stored in attack log** as `exposure_scores` so attacks can be correlated against
cumulative load, not just point-in-time pollen.

## Window Advisor Logic

Windows are safe to open when ALL of these hold:
1. User's trigger pollens are Low or Moderate
2. Wind speed < 15 km/h (higher wind = more pollen dispersal)
3. No active rain (rain washes pollen down — good) OR rain just stopped in last 2h

Windows should be closed when ANY of these apply:
- Trigger pollen is High or Very High
- Wind speed > 20 km/h
- Dry + warm + sunny (peak dispersal conditions)

Time-of-day rules (Berlin seasonal norms):
- 6am–10am: pollen counts rising — keep closed
- 10am–2pm: peak pollen — keep closed on high-risk days
- 2pm–6pm: counts start falling, check levels
- After rain: best window time regardless of hour
- Evening / overnight: generally safer

Output format:
```
🪟 Windows right now: OPEN ✓
   Birch: Moderate (14), wind: 8 km/h, no rain
   Best window time today: 6pm–9pm (pollen drops, light rain at 5pm)
   Close by: 7am tomorrow (birch peaks forecast)
```

## Profile Schema

```json
{
  "name": "Dawid",
  "location": { "city": "Berlin", "lat": 52.52, "lon": 13.405 },
  "allergens": {
    "birch_pollen": { "sensitivity": "high", "confirmed": true },
    "grass_pollen": { "sensitivity": "medium", "confirmed": false }
  },
  "morning_summary": true,
  "morning_time": "08:00"
}
```

`confirmed: true` = manually set or confirmed from attack correlation.
`confirmed: false` = inferred from attacks, not yet validated by user.

Sensitivity levels: `"high"` | `"medium"` | `"low"` | `null` (not sensitive)

## Attack Log Schema

Stored in `~/.claude/skills/pollen/attacks.json` — a list of events:

```json
[
  {
    "timestamp": "2026-05-19T08:30:00",
    "severity": "moderate",
    "symptoms": ["sneezing", "itchy_eyes"],
    "notes": "after cycling to work",
    "exposure_scores": {
      "birch_pollen": 142.5,
      "grass_pollen": 38.3
    },
    "pollen_snapshot": {
      "birch_pollen": 45.2,
      "grass_pollen": 12.1,
      "alder_pollen": 2.0,
      "mugwort_pollen": 0.5
    },
    "weather_snapshot": {
      "wind_speed": 18.0,
      "precipitation": 0.0,
      "temperature": 21.3
    }
  }
]
```

Symptom tags (multi-select during attack log):
`sneezing` | `itchy_eyes` | `runny_nose` | `blocked_nose` | `itchy_skin` | `headache` | `breathing`

These enable future allergen → symptom correlation:
e.g. "Birch attacks always hit your eyes. Grass attacks hit your nose."

After each new attack log entry, run `analyze_attacks()` to look for patterns:
- Which pollens were consistently elevated (> "Moderate") during attacks?
- Threshold: 3+ attacks where a pollen was High/Very High → add to profile as `confirmed: false`
- Surface suggestion: "Birch pollen was high in 4 of your 5 attacks. Add to your profile?"

## Skill Flow

### First Run (no profile.json)
1. Greet user, explain what the skill does
2. Confirm location (default: Berlin)
3. Create minimal profile (location only, no allergens yet)
4. Fetch current pollen counts, show what's active right now in Berlin
5. Tell user: "I'll learn your triggers as you log attacks. Say 'I'm having an attack' anytime."
6. Offer to set up morning scheduled task
7. Profile starts empty — grows from attack logs

### Attack Log (`/pollen attack` or natural language "I'm having an attack")
1. Ask severity: mild / moderate / severe
2. Ask symptoms (multi-select): sneezing / itchy eyes / runny nose / blocked nose / itchy skin / headache / breathing
3. Ask optional free-text notes (or skip)
4. Fetch current pollen snapshot + weather snapshot
5. Compute current cumulative exposure scores
6. Append all to attacks.json
7. Run `analyze_attacks()`:
   - Count attacks where each pollen was High or Very High
   - Also flag if cumulative score was Elevated/Critical at attack time
   - Any pollen appearing in 3+ attacks → candidate trigger
   - If new candidates found: "Birch pollen was elevated in 4 of your 5 attacks. Mark as trigger?"
8. If user confirms → add to profile with `confirmed: true`
9. Show: "Attack logged. Current levels: [table]. Cumulative load: [bar]."

### Normal Run (`/pollen`)
1. Load profile.json
2. Fetch pollen + weather (hourly, today + 3 days) from both Open-Meteo endpoints
3. Compute cumulative exposure scores from 72h historical hourly data
4. For each trigger allergen: map current count → risk level
5. Run window advisor: current status + best open/close times today
6. Check calendar for outdoor events this week (via GWS MCP)
7. Display:
   - Today's risk per allergen (table)
   - Cumulative load bar + warning if Elevated/Critical
   - Window advice: open now? best times? close-by time?
   - Upcoming outdoor events with pollen forecast
   - Overall advice line ("Good day / Take antihistamine / Stay inside")
   - 3-day forecast (text sparkline)
8. If no profile triggers yet: show all pollen counts + generic advice

### Morning Summary (scheduled, 8am)
1. Fetch pollen + weather data
2. Compute cumulative exposure scores (72h lookback via Open-Meteo historical hourly)
3. Check GWS Calendar for outdoor events today and tomorrow (keywords: "walk", "run", "bike",
   "outdoor", "park", "sport", "lunch" in event title/location with non-indoor location)
4. Compose notification:
   - "[Risk] pollen day. Cumulative load: [Nominal/Elevated/Critical]."
   - "Windows: open [time]–[time]."
   - If outdoor event found: "⚠ [Event] at [time] — birch forecast High. Take antihistamine first."
5. Fire macOS notification via osascript
6. Print full summary to stdout (captured in task log)

### Calendar Integration
Invoked during morning summary and on-demand via `/pollen calendar`:
1. Fetch calendar events for next 7 days via GWS Calendar MCP
2. Score each event for outdoor likelihood:
   - Location field contains park/outdoor/street address → outdoor
   - Title keywords: walk, run, bike, jog, hike, picnic, outdoor, garden, market
3. For outdoor events: fetch pollen forecast for that day + time window
4. Compute expected cumulative exposure by that date
5. Output: "Thursday 12pm — Outdoor lunch (Prater). Birch forecast: High, cumulative: Elevated. Recommend antihistamine."

## Code Style

```python
import json, urllib.request
from pathlib import Path

PROFILE_PATH = Path.home() / ".claude/skills/pollen/profile.json"

def load_profile() -> dict:
    return json.loads(PROFILE_PATH.read_text())

def fetch_pollen(lat: float, lon: float) -> dict:
    url = (
        "https://air-quality-api.open-meteo.com/v1/air-quality"
        f"?latitude={lat}&longitude={lon}"
        "&hourly=birch_pollen,grass_pollen,alder_pollen"
        "&forecast_days=3"
    )
    with urllib.request.urlopen(url) as r:
        return json.loads(r.read())
```

No classes unless state is complex. Functions named by action. No comments on obvious code.

## Testing Strategy

Manual verification only (no test framework — it's a personal utility script).

Verify:
- `pollen.py check` runs without error when profile exists
- `pollen.py onboard` creates a valid profile.json
- `pollen.py morning` fires a macOS notification
- API call returns expected structure with pollen keys

## Boundaries

- **Always:** Load profile before fetching; handle missing profile gracefully (trigger onboarding)
- **Ask first:** Changing Berlin coordinates, adding new data sources, changing notification method
- **Never:** Store location data outside `~/.claude/skills/pollen/`, make API calls with auth tokens

## Success Criteria

1. `/pollen` invoked → today's risk, cumulative load, window advice, outdoor events — all visible
2. "I'm having an attack" → symptom tags + pollen/weather snapshot captured in one flow
3. After 3 attacks with birch consistently high → skill suggests adding birch to profile
4. No allergens in profile yet → raw Berlin counts + generic advice, still useful
5. Morning notification includes: risk level + cumulative load + window times + outdoor event warnings
6. Calendar event "run in Tiergarten Thursday" → skill flags pollen forecast for that slot
7. Open-Meteo API failure → graceful error, no crash
8. attacks.json accumulates across sessions; symptom tags visible in history

## Open Questions

- ~~Platform?~~ macOS, Claude Code skill
- ~~Notification method?~~ osascript + scheduled task
- ~~Location?~~ Berlin default, onboarding can override
- Should the skill also suggest which days to schedule outdoor activities? (Nice-to-have, skip for v1)
- How many attacks before auto-suggesting a trigger? (Spec says 3 — adjust if too aggressive)
- Should attack history be exportable for a doctor? (Nice-to-have, skip for v1)
