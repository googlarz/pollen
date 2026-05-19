#!/usr/bin/env python3
"""Allergy tracker: pollen alerts, attack logging, window advisor, cumulative exposure."""

import json, sys, subprocess, urllib.request, urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path.home() / ".claude/skills/allergy"
PROFILE_PATH = BASE / "profile.json"
ATTACKS_PATH = BASE / "attacks.json"

POLLENS = ["alder_pollen", "birch_pollen", "grass_pollen",
           "mugwort_pollen", "olive_pollen", "ragweed_pollen"]

SYMPTOM_TAGS = ["sneezing", "itchy_eyes", "runny_nose",
                "blocked_nose", "itchy_skin", "headache", "breathing"]

# Berlin seasonal pollen calendar (active months per allergen)
BERLIN_SEASON = {
    "alder_pollen":   [2, 3, 4],
    "birch_pollen":   [3, 4, 5],
    "grass_pollen":   [5, 6, 7, 8],
    "mugwort_pollen": [7, 8, 9],
    "ragweed_pollen": [8, 9, 10],
    "olive_pollen":   [],
}


# ── helpers ──────────────────────────────────────────────────────────────────

def risk_level(v):
    if v is None or v == 0: return "None", 0
    if v >= 80: return "Very High", 4
    if v >= 30: return "High", 3
    if v >= 10: return "Moderate", 2
    return "Low", 1

def cumulative_level(score):
    if score >= 1500: return "Critical"
    if score >= 500: return "Elevated"
    return "Nominal"

def bar(rank, width=5):
    filled = round(rank / 4 * width)
    return "█" * filled + "░" * (width - filled)

def sparkline(values):
    chars = " ▁▂▃▄▅▆▇█"
    if not values: return ""
    mx = max(values) or 1
    return "".join(chars[min(8, round(v / mx * 8))] for v in values)

def pollen_name(key):
    return key.replace("_pollen", "").capitalize()

def geocode_city(city: str):
    """Return (lat, lon) for a city name using Open-Meteo geocoding API."""
    url = (
        "https://geocoding-api.open-meteo.com/v1/search"
        f"?name={urllib.parse.quote(city)}&count=1&language=en&format=json"
    )
    with urllib.request.urlopen(url, timeout=10) as r:
        data = json.loads(r.read())
    results = data.get("results", [])
    if not results:
        return None, None
    return results[0]["latitude"], results[0]["longitude"]

def seasonal_suggestions() -> list[str]:
    """Return pollens currently in season for Berlin based on today's month."""
    month = datetime.now().month
    return [p for p, months in BERLIN_SEASON.items() if month in months]


# ── persistence ───────────────────────────────────────────────────────────────

def load_profile():
    if not PROFILE_PATH.exists(): return None
    return json.loads(PROFILE_PATH.read_text())

def save_profile(p):
    PROFILE_PATH.write_text(json.dumps(p, indent=2))

def load_attacks():
    if not ATTACKS_PATH.exists(): return []
    return json.loads(ATTACKS_PATH.read_text())

def save_attacks(attacks):
    ATTACKS_PATH.write_text(json.dumps(attacks, indent=2))


# ── API fetching ──────────────────────────────────────────────────────────────

def fetch_air_quality(lat, lon):
    pollen_vars = ",".join(POLLENS) + ",european_aqi,pm10,pm2_5"
    url = (
        f"https://air-quality-api.open-meteo.com/v1/air-quality"
        f"?latitude={lat}&longitude={lon}"
        f"&hourly={pollen_vars}"
        f"&past_days=3&forecast_days=7&timezone=auto"
    )
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.loads(r.read())

def fetch_weather(lat, lon):
    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        f"&hourly=precipitation,wind_speed_10m,temperature_2m"
        f"&past_days=3&forecast_days=7&timezone=auto"
    )
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.loads(r.read())

def current_hour_index(times):
    now_prefix = datetime.now().strftime("%Y-%m-%dT%H:")
    for i, t in enumerate(times):
        if t.startswith(now_prefix):
            return i
    # fallback: find first future time
    now = datetime.now()
    for i, t in enumerate(times):
        if datetime.fromisoformat(t) >= now:
            return i
    return len(times) // 2


# ── analysis ──────────────────────────────────────────────────────────────────

def compute_cumulative(hourly_values, current_idx, hours=72):
    start = max(0, current_idx - hours)
    return sum(v for v in hourly_values[start:current_idx] if v is not None)

def find_window_slots(times, aq, wx, profile, current_idx, target_date=None):
    """Return list of (datetime, is_safe, max_risk, wind, precip) for target_date (default: today)."""
    triggers = list((profile or {}).get("allergens", {}).keys())
    check_pollens = triggers if triggers else POLLENS
    target = target_date or datetime.now().date()
    slots = []

    start_i = current_idx if target == datetime.now().date() else 0
    for i in range(start_i, len(times)):
        dt = datetime.fromisoformat(times[i])
        if dt.date() < target: continue
        if dt.date() > target: break
        wind = wx["hourly"]["wind_speed_10m"][i] or 0
        precip = wx["hourly"]["precipitation"][i] or 0

        max_risk = 0
        for p in check_pollens:
            if p in aq["hourly"]:
                _, r = risk_level(aq["hourly"][p][i])
                max_risk = max(max_risk, r)

        recent_rain = any(
            (wx["hourly"]["precipitation"][max(0, i - j)] or 0) > 0.5
            for j in range(1, 3)
        )
        is_safe = (max_risk <= 2 and wind < 15) or (recent_rain and max_risk <= 3)
        slots.append((dt, is_safe, max_risk, wind, precip))

    return slots

def window_advice(slots):
    if not slots:
        return "No data", []
    status = "OPEN ✓" if slots[0][1] else "CLOSE"
    blocks, in_block, start = [], False, None
    for dt, safe, *_ in slots:
        if safe and not in_block:
            start, in_block = dt, True
        elif not safe and in_block:
            blocks.append((start, dt))
            in_block = False
    if in_block:
        blocks.append((start, slots[-1][0] + timedelta(hours=1)))
    return status, blocks

def day_window_summary(slots):
    """Return a compact string like 'Open 6pm–10pm, close rest' for a full day."""
    if not slots:
        return "no data"
    safe_count = sum(1 for _, s, *_ in slots if s)
    if safe_count == len(slots):
        return "open all day"
    if safe_count == 0:
        return "keep closed"
    _, safe_blocks = window_advice(slots)
    if not safe_blocks:
        return "keep closed"
    parts = [f"{s.strftime('%-I%p').lower()}–{e.strftime('%-I%p').lower()}" for s, e in safe_blocks[:2]]
    return "open " + ", ".join(parts)

def analyze_attacks(attacks, profile):
    """Return {pollen: attack_count} for triggers not yet in profile."""
    if len(attacks) < 3:
        return {}
    known = set((profile or {}).get("allergens", {}).keys())
    counts = {p: 0 for p in POLLENS}
    for attack in attacks:
        for p in POLLENS:
            val = (attack.get("pollen_snapshot") or {}).get(p, 0) or 0
            if risk_level(val)[1] >= 3:  # High or Very High
                counts[p] += 1
    return {p: c for p, c in counts.items() if c >= 3 and p not in known}


# ── display modes ─────────────────────────────────────────────────────────────

def do_check():
    profile = load_profile()
    loc = (profile or {}).get("location", {"lat": 52.52, "lon": 13.405, "city": "Berlin"})
    lat, lon, city = loc["lat"], loc["lon"], loc.get("city", "Berlin")

    try:
        aq = fetch_air_quality(lat, lon)
        wx = fetch_weather(lat, lon)
    except Exception as e:
        print(f"Error fetching data: {e}", file=sys.stderr)
        sys.exit(1)

    times = aq["hourly"]["time"]
    idx = current_hour_index(times)
    now = datetime.now()
    triggers = list((profile or {}).get("allergens", {}).keys())
    show = triggers if triggers else POLLENS

    print(f"\n🌿 {city} — {now.strftime('%a %b %-d, %-I%p')}\n")

    # ── pollen table
    max_rank = 0
    for p in show:
        if p not in aq["hourly"]: continue
        val = aq["hourly"][p][idx] or 0
        level, rank = risk_level(val)
        if rank == 0 and not triggers: continue
        max_rank = max(max_rank, rank)
        tag = "  ← trigger" if p in triggers else ""
        print(f"  {pollen_name(p):<12} {bar(rank)}  {level} ({val:.0f}){tag}")

    # ── cumulative exposure
    if triggers:
        print()
        for p in triggers:
            if p not in aq["hourly"]: continue
            score = compute_cumulative(aq["hourly"][p], idx)
            cl = cumulative_level(score)
            b = min(5, round(score / 1500 * 5))
            print(f"⚡ Cumulative 72h: {pollen_name(p)} {'█'*b}{'░'*(5-b)} {cl} ({score:.0f})")
            if cl != "Nominal":
                print(f"   Even moderate counts may trigger a reaction today.")

    # ── window advice
    print()
    slots = find_window_slots(times, aq, wx, profile, idx)
    status, safe_blocks = window_advice(slots)
    wind_now = wx["hourly"]["wind_speed_10m"][idx] or 0
    precip_now = wx["hourly"]["precipitation"][idx] or 0
    print(f"🪟 Windows: {status}  (wind {wind_now:.0f} km/h"
          + (f", rain {precip_now:.1f}mm" if precip_now > 0 else "") + ")")
    if safe_blocks:
        for start, end in safe_blocks[:2]:
            print(f"   Open {start.strftime('%-I%p')}–{end.strftime('%-I%p')}")
    elif status.startswith("CLOSE"):
        print("   No good window today — check tomorrow.")

    # ── 7-day forecast table
    print()
    print("  Week ahead:")
    seen_dates = set()
    for offset in range(7):
        target = (now + timedelta(days=offset)).date()
        if target in seen_dates: continue
        seen_dates.add(target)

        # peak pollen for this day
        day_vals = []
        for i, t in enumerate(times):
            dt = datetime.fromisoformat(t)
            if dt.date() != target: continue
            v = max((aq["hourly"].get(p, [None]*len(times))[i] or 0) for p in (show or POLLENS))
            day_vals.append(v)

        if not day_vals: continue
        peak = max(day_vals)
        level, rank = risk_level(peak)
        label = "today" if offset == 0 else target.strftime("%a %-d")

        day_slots = find_window_slots(times, aq, wx, profile, idx, target)
        win = day_window_summary(day_slots)

        print(f"  {label:<9}  {bar(rank)} {level:<10}  🪟 {win}")

    # ── overall advice
    print()
    daily_med = (profile or {}).get("medication_daily")
    if daily_med:
        med_note = f" (already on {daily_med.split('_')[0]})"
    else:
        med_note = ""
    if max_rank >= 4: print(f"⚠️  Very high pollen. Stay inside{med_note}.")
    elif max_rank >= 3: print(f"⚠️  High pollen. Avoid 10am–1pm outdoors{med_note}.")
    elif max_rank >= 2: print(f"→  Moderate pollen. Be cautious outdoors{med_note}.")
    else:              print("✓  Low pollen. Good day.")
    print()


def do_attack(severity, symptoms, notes="", medication=""):
    profile = load_profile()
    loc = (profile or {}).get("location", {"lat": 52.52, "lon": 13.405})
    lat, lon = loc["lat"], loc["lon"]

    try:
        aq = fetch_air_quality(lat, lon)
        wx = fetch_weather(lat, lon)
    except Exception as e:
        print(f"Error fetching data: {e}", file=sys.stderr)
        sys.exit(1)

    times = aq["hourly"]["time"]
    idx = current_hour_index(times)

    pollen_snap = {p: aq["hourly"][p][idx] for p in POLLENS if p in aq["hourly"]}
    exposure = {p: round(compute_cumulative(aq["hourly"][p], idx), 1)
                for p in POLLENS if p in aq["hourly"]}
    wx_snap = {
        "wind_speed": wx["hourly"]["wind_speed_10m"][idx],
        "precipitation": wx["hourly"]["precipitation"][idx],
        "temperature": wx["hourly"]["temperature_2m"][idx],
    }

    entry = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "severity": severity,
        "symptoms": symptoms if isinstance(symptoms, list) else symptoms.split(","),
        "notes": notes,
        "medication": medication or None,  # e.g. "antihistamine@08:30" or "none"
        "exposure_scores": exposure,
        "pollen_snapshot": pollen_snap,
        "weather_snapshot": wx_snap,
    }

    attacks = load_attacks()
    attacks.append(entry)
    save_attacks(attacks)

    print(f"\n✓ Attack logged ({severity}) — {entry['timestamp']}")
    if entry["symptoms"]:
        print(f"  Symptoms: {', '.join(entry['symptoms'])}")

    print("\n  Pollen right now:")
    for p in POLLENS:
        val = pollen_snap.get(p) or 0
        if val == 0: continue
        level, rank = risk_level(val)
        print(f"    {pollen_name(p):<12} {bar(rank)}  {level} ({val:.0f})  "
              f"[72h: {exposure.get(p, 0):.0f}]")

    suggestions = analyze_attacks(attacks, profile)
    if suggestions:
        print("\n💡 Pattern detected across your attacks:")
        for p, count in suggestions.items():
            print(f"   {pollen_name(p)} was High/Very High in {count} of your logged attacks.")
        print("   → Run /allergy and say 'confirm triggers' to add them to your profile.")
    print()


def do_morning():
    profile = load_profile()
    loc = (profile or {}).get("location", {"lat": 52.52, "lon": 13.405, "city": "Berlin"})
    lat, lon = loc["lat"], loc["lon"]

    try:
        aq = fetch_air_quality(lat, lon)
        wx = fetch_weather(lat, lon)
    except Exception as e:
        _notify("🌿 Allergy", f"Data unavailable: {e}")
        return

    times = aq["hourly"]["time"]
    idx = current_hour_index(times)
    triggers = list((profile or {}).get("allergens", {}).keys())
    show = triggers if triggers else POLLENS

    worst_val, worst_p = 0, None
    for p in show:
        if p in aq["hourly"]:
            val = aq["hourly"][p][idx] or 0
            if val > worst_val:
                worst_val, worst_p = val, p

    level, _ = risk_level(worst_val)
    worst_name = pollen_name(worst_p) if worst_p else "Pollen"

    cumulative_warn = ""
    if triggers and worst_p and worst_p in aq["hourly"]:
        score = compute_cumulative(aq["hourly"][worst_p], idx)
        cl = cumulative_level(score)
        if cl != "Nominal":
            cumulative_warn = f" Load: {cl}."

    slots = find_window_slots(times, aq, wx, profile, idx)
    status, safe_blocks = window_advice(slots)
    window_str = f" Windows: {status.split()[0]}"
    if safe_blocks and status.startswith("CLOSE"):
        window_str += f" until {safe_blocks[0][0].strftime('%-I%p')}"
    elif safe_blocks:
        window_str += f" until {safe_blocks[0][1].strftime('%-I%p')}"

    msg = f"{level} {worst_name} day.{cumulative_warn}{window_str}."
    # Escalate notification urgency based on cumulative load
    notif_title = "🌿 Allergy ⚠️" if "Critical" in cumulative_warn or "Elevated" in cumulative_warn else "🌿 Allergy"
    _notify(notif_title, msg)
    print(msg)


def do_correlate_export():
    """Output attack log as JSON for Claude to overlay with health/wearable data."""
    attacks = load_attacks()
    if not attacks:
        print(json.dumps({"attacks": [], "date_range": None,
                          "message": "No attacks logged yet."}))
        return

    dates = sorted({a["timestamp"][:10] for a in attacks})
    formatted = []
    for a in attacks:
        snap = a.get("pollen_snapshot") or {}
        worst = max(snap.items(), key=lambda x: x[1] or 0, default=("none", 0))
        formatted.append({
            "date":            a["timestamp"][:10],
            "time":            a["timestamp"][11:16],
            "severity":        a.get("severity"),
            "symptoms":        a.get("symptoms", []),
            "medication":      a.get("medication"),
            "worst_pollen":    {"name": pollen_name(worst[0]), "value": worst[1]},
            "cumulative_load": {
                pollen_name(p): round(v, 0)
                for p, v in (a.get("exposure_scores") or {}).items() if v
            },
        })

    print(json.dumps({
        "attacks": formatted,
        "date_range": {"start": dates[0], "end": dates[-1]},
        "total": len(attacks),
        "note": "Overlay with hrv, resting_heart_rate, sleep_duration from wearable MCP for correlation.",
    }, indent=2))


def do_insights():
    """Attack pattern analysis: trends, medication effectiveness, symptom frequency."""
    attacks = load_attacks()
    if not attacks:
        print("No attacks logged yet. Log attacks to see insights.")
        return

    from collections import Counter

    print(f"\n📊 Attack insights ({len(attacks)} total)\n")

    # ── monthly trend
    by_month: dict[str, list] = {}
    for a in attacks:
        month = a["timestamp"][:7]
        by_month.setdefault(month, []).append(a)
    print("  Monthly trend:")
    for month in sorted(by_month)[-6:]:
        count = len(by_month[month])
        bar_s = "█" * count
        print(f"    {month}  {bar_s} {count}")

    # ── top trigger pollens
    print("\n  Top pollens during attacks:")
    pollen_counts: Counter = Counter()
    for a in attacks:
        for p, v in (a.get("pollen_snapshot") or {}).items():
            if risk_level(v or 0)[1] >= 3:
                pollen_counts[p] += 1
    if pollen_counts:
        for p, count in pollen_counts.most_common(4):
            pct = round(count / len(attacks) * 100)
            b = round(pct / 100 * 5)
            print(f"    {pollen_name(p):<12} {'█'*b}{'░'*(5-b)} {count}/{len(attacks)} attacks ({pct}%)")
    else:
        print("    No High/Very High pollen recorded during attacks yet.")

    # ── medication effectiveness
    profile = load_profile()
    daily_med = (profile or {}).get("medication_daily")
    with_med = [a for a in attacks if a.get("medication") and "none" not in (a.get("medication") or "")]
    without_med = [a for a in attacks if not a.get("medication") or "none" in (a.get("medication") or "")]
    sev_map = {"mild": 1, "moderate": 2, "severe": 3}
    if daily_med:
        med_name = daily_med.split("_")[0].capitalize()
        avg_sev = sum(sev_map.get(a.get("severity", "moderate"), 2) for a in attacks) / len(attacks)
        sev_names = {1: "mild", 2: "moderate", 3: "severe"}
        print(f"\n  Medication note:")
        print(f"    On daily {med_name} — all attacks occur while medicated.")
        print(f"    Average severity: {sev_names[round(avg_sev)]} across {len(attacks)} attacks.")
        print(f"    Reactions despite daily antihistamine → likely high allergen load or non-pollen trigger.")
    elif with_med and without_med:
        avg_with = sum(sev_map.get(a.get("severity", "moderate"), 2) for a in with_med) / len(with_med)
        avg_without = sum(sev_map.get(a.get("severity", "moderate"), 2) for a in without_med) / len(without_med)
        sev_names = {1: "mild", 2: "moderate", 3: "severe"}
        print(f"\n  Medication effect:")
        print(f"    With antihistamine ({len(with_med)} attacks):    avg severity {sev_names[round(avg_with)]}")
        print(f"    Without antihistamine ({len(without_med)} attacks): avg severity {sev_names[round(avg_without)]}")
        if avg_with < avg_without - 0.3:
            print("    → Antihistamine reduces severity. Pre-emptive use on High days recommended.")

    # ── symptom frequency
    symptom_counts: Counter = Counter()
    for a in attacks:
        for s in (a.get("symptoms") or []):
            symptom_counts[s] += 1
    if symptom_counts:
        print(f"\n  Symptom frequency:")
        for sym, count in symptom_counts.most_common():
            b = round(count / len(attacks) * 5)
            print(f"    {sym:<20} {'█'*b}{'░'*(5-b)} {count}/{len(attacks)}")

    # ── cumulative load correlation
    elevated_attacks = [
        a for a in attacks
        if any(v >= 500 for v in (a.get("exposure_scores") or {}).values())
    ]
    if len(attacks) >= 3:
        print(f"\n  Cumulative load at attack time:")
        print(f"    Elevated/Critical load: {len(elevated_attacks)}/{len(attacks)} attacks ({round(len(elevated_attacks)/len(attacks)*100)}%)")
        if len(elevated_attacks) / len(attacks) > 0.6:
            print("    → Cumulative load is a strong predictor. Watch 72h score, not just today.")
    print()


def do_threshold_check():
    """Ambient check: fires notification only when conditions cross a threshold. Safe to run hourly."""
    profile = load_profile()
    if not profile:
        return

    loc = profile.get("location", {"lat": 52.52, "lon": 13.405})
    lat, lon = loc["lat"], loc["lon"]
    triggers = list(profile.get("allergens", {}).keys())
    if not triggers:
        return  # no profile triggers yet — silent

    # Throttle: don't re-alert within 4 hours
    state_path = BASE / "threshold_state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    last_alert = state.get("last_alert")
    if last_alert:
        hours_since = (datetime.now() - datetime.fromisoformat(last_alert)).total_seconds() / 3600
        if hours_since < 4:
            return

    try:
        aq = fetch_air_quality(lat, lon)
    except Exception:
        return

    times = aq["hourly"]["time"]
    idx = current_hour_index(times)

    alerts = []
    for p in triggers:
        if p not in aq["hourly"]: continue
        val = aq["hourly"][p][idx] or 0
        level, rank = risk_level(val)
        score = compute_cumulative(aq["hourly"][p], idx)
        cl = cumulative_level(score)

        if rank >= 3:
            alerts.append(f"{pollen_name(p)} {level}")
        elif cl == "Critical":
            alerts.append(f"{pollen_name(p)} load Critical — moderate counts may still trigger")
        elif cl == "Elevated" and rank >= 2:
            alerts.append(f"{pollen_name(p)} Moderate + Elevated load — threshold risk")

    if alerts:
        msg = " | ".join(alerts[:2])
        _notify("🌿 Allergy Alert", msg)
        state["last_alert"] = datetime.now().isoformat(timespec="seconds")
        state_path.write_text(json.dumps(state))
        print(f"Alert fired: {msg}")
    else:
        print("Conditions nominal — no alert.")


def do_export():
    """Generate a doctor-ready export to doctor_export.md."""
    attacks = load_attacks()
    profile = load_profile()
    city = (profile or {}).get("location", {}).get("city", "Berlin")
    triggers = list((profile or {}).get("allergens", {}).keys())
    export_path = BASE / "doctor_export.md"
    now = datetime.now().strftime("%Y-%m-%d")

    lines = [
        f"# Allergy History Export — {now}",
        f"**Location:** {city}  ",
        f"**Known triggers:** {', '.join(pollen_name(p) for p in triggers) or 'None confirmed yet'}  ",
        f"**Total logged attacks:** {len(attacks)}",
        "",
    ]

    if not attacks:
        lines.append("No attacks logged yet.")
    else:
        lines += [
            "## Attack Log",
            "",
            "| Date | Time | Severity | Symptoms | Medication | Peak Pollen | Cumulative Load |",
            "|------|------|----------|----------|------------|-------------|-----------------|",
        ]
        for a in attacks:
            date = a["timestamp"][:10]
            time = a["timestamp"][11:16]
            sev = a.get("severity", "—")
            syms = ", ".join(a.get("symptoms") or []) or "—"
            med = a.get("medication") or "—"
            snap = a.get("pollen_snapshot") or {}
            worst = max(snap.items(), key=lambda x: x[1] or 0, default=("—", 0))
            worst_str = f"{pollen_name(worst[0])} {worst[1]:.0f}" if worst[1] else "—"
            exp = a.get("exposure_scores") or {}
            load_str = ", ".join(
                f"{pollen_name(p)} {cumulative_level(v)}"
                for p, v in exp.items() if v >= 500
            ) or "Nominal"
            lines.append(f"| {date} | {time} | {sev} | {syms} | {med} | {worst_str} | {load_str} |")

        # summary stats
        from collections import Counter
        sev_counts = Counter(a.get("severity") for a in attacks)
        top_pollens = Counter()
        for a in attacks:
            for p, v in (a.get("pollen_snapshot") or {}).items():
                if risk_level(v or 0)[1] >= 3:
                    top_pollens[p] += 1

        lines += [
            "",
            "## Summary",
            "",
            f"- Mild: {sev_counts.get('mild', 0)}  |  Moderate: {sev_counts.get('moderate', 0)}  |  Severe: {sev_counts.get('severe', 0)}",
        ]
        if top_pollens:
            lines.append(f"- Most frequent trigger: {pollen_name(top_pollens.most_common(1)[0][0])} "
                         f"({top_pollens.most_common(1)[0][1]}/{len(attacks)} attacks)")
        with_med = sum(1 for a in attacks if a.get("medication") and "none" not in (a.get("medication") or ""))
        lines.append(f"- Antihistamine taken before attack: {with_med}/{len(attacks)} times")
        lines += [
            "",
            "---",
            "*Generated by /allergy skill. Data is self-reported and not a substitute for clinical assessment.*",
        ]

    export_path.write_text("\n".join(lines))
    print(f"✓ Exported to {export_path}")
    print(f"  {len(attacks)} attacks, covering {attacks[0]['timestamp'][:10] if attacks else '—'} to {attacks[-1]['timestamp'][:10] if attacks else '—'}")


def do_add_trigger(pollen_key, sensitivity="medium"):
    profile = load_profile()
    if not profile:
        print("No profile found. Run: python3 allergy.py onboard", file=sys.stderr)
        sys.exit(1)
    profile.setdefault("allergens", {})[pollen_key] = {
        "sensitivity": sensitivity,
        "confirmed": True,
    }
    save_profile(profile)
    print(f"✓ Added {pollen_name(pollen_key)} ({sensitivity}) to your trigger profile.")


def do_onboard():
    print("\n🌿 Allergy Tracker — Setup\n")
    print("I'll track pollen + weather and learn your triggers from attack logs.\n")

    city = input("Your city [Berlin]: ").strip() or "Berlin"
    lat, lon = 52.52, 13.405  # fallback
    if city.lower() != "berlin":
        resolved_lat, resolved_lon = geocode_city(city)
        if resolved_lat:
            lat, lon = resolved_lat, resolved_lon
            print(f"  Found: {city} ({lat:.3f}, {lon:.3f})")
        else:
            print(f"  Could not geocode '{city}', defaulting to Berlin coordinates.")
            city = "Berlin"

    in_season = seasonal_suggestions()
    allergens = {}
    if in_season:
        print(f"\n🗓  Currently in season in {city}: {', '.join(pollen_name(p) for p in in_season)}")
        ans = input("  Add these as suspected triggers to start? [Y/n]: ").strip().lower()
        if ans != "n":
            for p in in_season:
                allergens[p] = {"sensitivity": "medium", "confirmed": False}
            print(f"  ✓ Added {len(in_season)} seasonal suspects (unconfirmed). Attacks will refine this.")

    profile = {
        "location": {"city": city, "lat": lat, "lon": lon},
        "allergens": allergens,
        "morning_summary": True,
        "morning_time": "08:00",
    }
    save_profile(profile)
    print(f"\n✓ Profile created for {city}.")
    print("  Run: python3 allergy.py check")
    print("  Log attacks: python3 allergy.py attack moderate sneezing,itchy_eyes\n")


def do_history():
    attacks = load_attacks()
    if not attacks:
        print("No attacks logged yet.")
        return
    print(f"\n📋 Attack history ({len(attacks)} entries)\n")
    for a in reversed(attacks[-10:]):
        ts = a["timestamp"][:16].replace("T", " ")
        symptoms = ", ".join(a.get("symptoms") or []) or "—"
        sev = a.get("severity", "?")
        worst_p, worst_v = None, 0
        for p, v in (a.get("pollen_snapshot") or {}).items():
            if (v or 0) > worst_v:
                worst_v, worst_p = v, p
        worst_str = f"{pollen_name(worst_p)} {worst_v:.0f}" if worst_p else "—"
        print(f"  {ts}  [{sev:8}]  {symptoms:<30}  peak: {worst_str}")
    print()


def _notify(title, message):
    escaped = message.replace('"', '\\"')
    script = f'display notification "{escaped}" with title "{title}"'
    subprocess.run(["osascript", "-e", script], capture_output=True)


# ── entrypoint ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"

    if cmd == "check":
        do_check()
    elif cmd == "morning":
        do_morning()
    elif cmd == "onboard":
        do_onboard()
    elif cmd == "history":
        do_history()
    elif cmd == "attack":
        severity   = sys.argv[2] if len(sys.argv) > 2 else "moderate"
        symptoms   = sys.argv[3].split(",") if len(sys.argv) > 3 else []
        notes      = sys.argv[4] if len(sys.argv) > 4 else ""
        medication = sys.argv[5] if len(sys.argv) > 5 else ""
        do_attack(severity, symptoms, notes, medication)
    elif cmd == "correlate":
        do_correlate_export()
    elif cmd == "insights":
        do_insights()
    elif cmd == "threshold-check":
        do_threshold_check()
    elif cmd == "export":
        do_export()
    elif cmd == "add_trigger":
        if len(sys.argv) < 3:
            print("Usage: allergy.py add_trigger <pollen_key> [sensitivity]", file=sys.stderr)
            sys.exit(1)
        do_add_trigger(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "medium")
    else:
        print(f"Unknown command: {cmd}", file=sys.stderr)
        sys.exit(1)
