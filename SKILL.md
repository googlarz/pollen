---
name: pollen
description: >
  Pollen & hay fever skill. Fetches real-time pollen + weather for any city, tracks
  attack history with symptom + medication logging, advises on window open/close
  times, computes cumulative 72h exposure, flags outdoor calendar events, and
  correlates attack patterns with Suunto HRV/resting heart rate data.
  Covers: grass, birch, alder, mugwort, ragweed, olive pollen.
triggers:
  - /pollen
  - "having an attack"
  - "hay fever"
  - "pollen attack"
  - "sneezing bad today"
  - "pollen today"
  - "open windows"
  - "close windows"
  - "window safe"
  - "correlate pollen"
  - "pollen and hrv"
---

# Allergy Skill

## Setup check

On every invocation, check whether `~/.claude/skills/pollen/profile.json` exists:

```bash
test -f ~/.claude/skills/pollen/profile.json && echo EXISTS || echo MISSING
```

If MISSING → run **Onboarding** flow. If EXISTS → proceed to the relevant flow.

---

## Flow: Normal check (`/pollen`)

1. Run the check script and display its output verbatim:
   ```bash
   python3 ~/.claude/skills/pollen/pollen.py check
   ```

2. Fetch outdoor calendar events for the next 7 days via GWS Calendar MCP:
   - Filter: location contains park/street/outdoor keyword, OR title contains
     walk, run, bike, jog, hike, picnic, outdoor, garden, market, sport, tennis, cycling
   - For each outdoor event: cross-reference the day's pollen forecast from the output above
   - Display:
     ```
     📅 Upcoming outdoor events:
        Thu 12pm — Morning run: Birch forecast High ⚠  Take antihistamine beforehand.
        Sat 10am — Prater picnic: Low pollen, good day ✓
     ```
   - Skip this section silently if no outdoor events found.

3. If `profile.json` allergens are all `confirmed: false` or empty, add:
   > "Profile has unconfirmed suspects — log attacks to validate them."

---

## Flow: Attack log

Triggered by: "I'm having an attack", "having an attack", "bad allergy", "sneezing",
"allergy is bad", or user explicitly asks to log an attack.

1. Ask in one message:
   > "Logging your attack — three quick questions:
   > **Severity**: mild / moderate / severe?
   > **Symptoms** (pick all that apply): sneezing, itchy eyes, runny nose, blocked nose, itchy skin, headache, breathing difficulty
   > **Antihistamine today?** yes (took at Xam) / no / not yet
   > Any notes? (e.g. 'after cycling', 'window was open all morning')"

2. Parse the response. Build the command:
   ```bash
   python3 ~/.claude/skills/pollen/pollen.py attack SEVERITY SYMPTOMS NOTES MEDICATION
   ```
   - SEVERITY = mild | moderate | severe
   - SYMPTOMS = comma-separated, e.g. `sneezing,itchy_eyes`
   - NOTES = quoted string or `""`
   - MEDICATION = `"antihistamine@08:30"` | `"none"` | `"not_yet"` | `""`

   Example:
   ```bash
   python3 ~/.claude/skills/pollen/pollen.py attack moderate "sneezing,itchy_eyes" "after cycling" "antihistamine@08:00"
   ```

3. Display script output verbatim.

4. If output contains "Pattern detected", ask:
   > "Want me to add [pollen] to your trigger profile? It was elevated in most of your attacks."
   If yes:
   ```bash
   python3 ~/.claude/skills/pollen/pollen.py add_trigger POLLEN_KEY medium
   ```
   Confirm: "✓ Added to your profile."

---

## Flow: Window question

Triggered by: "open windows?", "close windows", "windows safe", "can I open", "when to open"

Run the check and respond directly with just the window section output. Don't repeat
the full pollen table.

---

## Flow: Correlation with Suunto / wearable data

Triggered by: "correlate allergy", "allergy and HRV", "does pollen affect my recovery",
"Suunto correlation", `/pollen correlate`

1. Export attack data:
   ```bash
   python3 ~/.claude/skills/pollen/pollen.py correlate
   ```
   Parse the JSON output — it contains attack dates, severity, pollen levels, medication.

2. If no attacks logged yet:
   > "No attacks logged yet. Log your first attack to start building the correlation dataset."
   Stop here.

3. Fetch matching health metrics from the wearable MCP. Use the `start` and `end` dates
   from the correlate JSON output. Request:
   - `hrv` — HRV SDNN (ms); inflammation marker
   - `resting_heart_rate` — elevated on allergy/inflammation days
   - `sleep_duration` — poor sleep both causes and is caused by allergy symptoms

   Call: `mcp__cca39927-dbf7-4a56-839d-b62d517f944d__query_metrics` with:
   - `metrics: ["hrv", "resting_heart_rate", "sleep_duration"]`
   - `start`: date_range.start from correlate output
   - `end`: date_range.end

   If no Suunto data available yet, offer:
   > "No wearable data found. Connect your Suunto with: /pollen connect-suunto"

4. Overlay the two datasets. For each attack date:
   - Was HRV below average on that day or the day before?
   - Was resting HR above average?
   - Was sleep worse than usual?

5. Display:
   ```
   📊 Allergy × Suunto correlation (N attacks, DATE–DATE)

   Attack days vs your baseline:
     HRV:              −12% on attack days (baseline 58ms → 51ms)
     Resting HR:       +8% on attack days (baseline 52bpm → 56bpm)
     Sleep:            −0.4h on attack days

   Pattern: HRV drops start 1 day BEFORE attacks — elevated cumulative pollen
   load is detectable in your biometrics before symptoms appear.

   Actionable: When HRV drops >10% AND cumulative birch is Elevated → pre-emptive
   antihistamine likely reduces attack severity.
   ```

6. If too few attacks for meaningful stats (< 5), say so clearly.

---

## Flow: Connect Suunto (`/pollen connect-suunto`)

Call: `mcp__cca39927-dbf7-4a56-839d-b62d517f944d__connect_wearable` with `provider: "SUUNTO"`
This returns an OAuth URL. Show it to the user: "Open this link to authorise Suunto access."

---

## Flow: Calendar check (`/pollen calendar`)

Fetch events for the next 14 days via GWS Calendar MCP. For each outdoor event:
- State event name, date, time
- Report pollen forecast for that day
- Give recommendation: "Take antihistamine 30min before" / "Good day ✓"

---

## Flow: Onboarding (no profile.json)

1. Explain in 2 sentences what the skill does.
2. Run: `python3 ~/.claude/skills/pollen/pollen.py onboard` (interactive — the script handles geocoding and seasonal suggestions)
3. After the script completes, tell the user:
   > "Profile created. Say 'I'm having an attack' any time to log symptoms — pollen
   > levels are captured automatically. The skill learns your real triggers over time."
4. Ask: "Set up a daily 8am summary with macOS notification? (yes/no)"
   If yes → set up routines (see below).

---

## Routines setup

### Morning summary (8am daily, local)
Create a local scheduled task to fire the macOS notification:

Use `mcp__scheduled-tasks__create_scheduled_task` with:
- **Schedule**: `0 8 * * *`
- **Command**: `python3 /Users/dawid/.claude/skills/pollen/pollen.py morning`
- **Label**: "Allergy morning summary"

Confirm: "✓ Morning summary scheduled for 8am daily."

### Ambient threshold check (every 2h during daytime, local)
Fires a macOS notification **only** when conditions cross a risk threshold — silent otherwise.
Won't re-alert within 4 hours (throttled via `threshold_state.json`).

Use `mcp__scheduled-tasks__create_scheduled_task` with:
- **Schedule**: `0 7,9,11,13,15,17,19 * * *` (every 2h, 7am–7pm)
- **Command**: `python3 /Users/dawid/.claude/skills/pollen/pollen.py threshold-check`
- **Label**: "Allergy ambient threshold check"

### Weekly correlation report (Monday 9am, remote agent)
Use the `/schedule` skill to create a weekly remote agent routine:
- **When**: Every Monday at 9am
- **Task**: Run `/pollen correlate` — fetch attack log + Suunto HRV data for the past week,
  generate a correlation summary, store to `~/.claude/skills/pollen/weekly_report.md`
- **Label**: "Weekly pollen × HRV report"

---

## Flow: Insights (`/pollen insights`)

```bash
python3 ~/.claude/skills/pollen/pollen.py insights
```
Display verbatim. Shows: monthly trend, top trigger pollens, medication effectiveness,
symptom frequency, cumulative load correlation.

## Flow: Doctor export (`/pollen export`)

```bash
python3 ~/.claude/skills/pollen/pollen.py export
```
Generates `~/.claude/skills/pollen/doctor_export.md` — a formatted table of all
attacks with severity, symptoms, medication, peak pollen, and cumulative load.
Tell the user the file path so they can share it with their doctor.

## Attack history (`/pollen history`)

```bash
python3 ~/.claude/skills/pollen/pollen.py history
```
Display verbatim.

---

## Key paths

```
~/.claude/skills/pollen/pollen.py      — main script
~/.claude/skills/pollen/profile.json   — allergen profile (geocoded city, confirmed/unconfirmed triggers)
~/.claude/skills/pollen/attacks.json   — attack log: symptoms + medication + pollen/weather snapshots
~/.claude/skills/pollen/weekly_report.md — latest weekly correlation report (written by routine)
```
