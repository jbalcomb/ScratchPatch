"""Work out the listening context at a moment from the raw signals.

Rules, not a model: these labels are features for the recommender (step 3), and the raw
signals stay in the store, so the rules can be changed and re-run over old data.

The settings file ($RECOMMENDER_HOME/context.json, see context.example.json) names the
places, the home Wi-Fi networks and what each machine is for:

  {"places": {"home": {"lat": .., "lon": .., "radius_m": 150},
              "gym":  {"lat": .., "lon": .., "radius_m": 120}},
   "home_ssids": ["MyWifi", "MyWifi-5G"],
   "machines": {"coding-ws": "lab", "ai-ws": "lab", "htpc": "couch", "laptop-1": "laptop"},
   "driving_kmh": 15}

Labels, first match wins:

  driving   moving at driving speed (phone speed, or distance between two reports)
  gym       inside the gym place
  lab       at home and a "lab" machine (coding or AI workstation) is in use
  couch     at home and a "couch" machine (home theater PC) is in use
  home      at home otherwise ("at home" = on home Wi-Fi, or inside the home place)
  <place>   inside any other named place
  out       somewhere else, not driving (stores on an Instacart day, for one)
  unknown   no recent location and no machine activity
  laptop    unknown location but a laptop is in use
"""

import json
import math
from pathlib import Path

from ..spotify.store import to_ms, utc

LOCATION_FRESH_S = 20 * 60   # a location report counts for this long
SPEED_WINDOW_S = 10 * 60     # two reports this close give a speed
WIFI_FRESH_S = 30 * 60
MACHINE_GRACE_S = 90         # an active stretch counts until this long after its last heartbeat
DEFAULTS = {"places": {}, "home_ssids": [], "machines": {}, "driving_kmh": 15}


def load_settings(path):
    path = Path(path)
    settings = dict(DEFAULTS)
    if path.exists():
        settings.update(json.loads(path.read_text()))
    return settings


def distance_m(lat1, lon1, lat2, lon2):
    r = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def place_of(lat, lon, acc_m, places):
    """The closest named place the fix falls in (its accuracy counts in its favour, up to 100 m)."""
    best = None
    for name, p in places.items():
        d = distance_m(lat, lon, p["lat"], p["lon"])
        if d <= p.get("radius_m", 150) + min(acc_m or 0, 100) and (best is None or d < best[1]):
            best = (name, d)
    return best[0] if best else None


def context_at(db, at, settings):
    """The signals and the label at `at` (any time utc() takes). Returns a dict."""
    at = utc(at)
    t = to_ms(at)
    out = {"at": at}

    loc = db.execute("SELECT * FROM locations WHERE at <= ? AND at >= ? ORDER BY at DESC LIMIT 1",
                     (at, utc(t - LOCATION_FRESH_S * 1000))).fetchone()
    place = speed = None
    if loc is not None:
        place = place_of(loc["lat"], loc["lon"], loc["acc_m"], settings["places"])
        speed = loc["vel_kmh"]
        prev = db.execute("SELECT * FROM locations WHERE at < ? AND at >= ? AND device IS ? ORDER BY at DESC LIMIT 1",
                          (loc["at"], utc(to_ms(loc["at"]) - SPEED_WINDOW_S * 1000), loc["device"])).fetchone()
        if prev is not None:
            seconds = (to_ms(loc["at"]) - to_ms(prev["at"])) / 1000
            moved = distance_m(prev["lat"], prev["lon"], loc["lat"], loc["lon"])
            # Only trust the distance if it's well beyond the fixes' combined error.
            if seconds > 0 and moved > (loc["acc_m"] or 0) + (prev["acc_m"] or 0) + 50:
                speed = max(speed or 0, moved / seconds * 3.6)
        out.update(place=place or "elsewhere", speed_kmh=round(speed, 1) if speed is not None else None,
                   location_age_s=round((t - to_ms(loc["at"])) / 1000))
    else:
        out.update(place="unknown", speed_kmh=None, location_age_s=None)

    out["home_wifi"] = _home_wifi(db, at, t, loc, place, settings)

    rows = db.execute("SELECT machine, app FROM machine_sessions WHERE state = 'active' AND started_at <= ? "
                      "AND last_seen >= ?", (at, utc(t - MACHINE_GRACE_S * 1000))).fetchall()
    active = sorted({r["machine"] for r in rows})
    roles = {settings["machines"].get(m, "other") for m in active}
    out["active_machines"] = active
    apps = sorted({r["app"] for r in rows if r["app"]})
    if apps:
        out["active_apps"] = apps

    at_home = out["home_wifi"] is True or place == "home"
    if speed is not None and speed >= settings["driving_kmh"] and out["home_wifi"] is not True:
        label = "driving"
    elif place == "gym":
        label = "gym"
    elif at_home:
        label = "lab" if "lab" in roles else "couch" if "couch" in roles else "home"
    elif place:
        label = place
    elif loc is not None:
        label = "out"
    elif "laptop" in roles:
        label = "laptop"
    elif roles & {"lab", "couch"}:  # a machine that lives at home is in use, even without a phone report
        label = "lab" if "lab" in roles else "couch"
    else:
        label = "unknown"
    out["label"] = label
    return out


def _home_wifi(db, at, t, loc, place, settings):
    """True / False / None (don't know)."""
    ssids = set(settings["home_ssids"])
    since = utc(t - WIFI_FRESH_S * 1000)
    event = db.execute("SELECT * FROM wifi_events WHERE at <= ? AND at >= ? ORDER BY at DESC LIMIT 1",
                       (at, since)).fetchone()
    # The newer of the explicit Wi-Fi event and the location report wins.
    if event is not None and (loc is None or event["at"] >= loc["at"]):
        if not event["connected"]:
            return False
        return event["ssid"] in ssids if event["ssid"] and ssids else None
    if loc is None:
        return None
    if loc["ssid"]:
        return loc["ssid"] in ssids if ssids else None
    if loc["conn"] == "m":
        return False
    if loc["conn"] == "w":
        # On some Wi-Fi but the phone didn't say which (Android often doesn't): home if at home.
        return True if place == "home" else None
    return None
