from datetime import datetime, timedelta, timezone
import time
import unicodedata

import numpy as np
import pandas as pd
import requests

from app.utils.cache import ttl_cache

OPENF1_BASE = "https://api.openf1.org/v1"
MULTIVIEWER_BASE = "https://api.multiviewer.app/api/v1"

_SESSION_NAME_MAP = {
    "R": "Race",
    "Q": "Qualifying",
    "S": "Sprint",
    "SQ": "Sprint Qualifying",
    "SS": "Sprint Shootout",
    "FP1": "Practice 1",
    "FP2": "Practice 2",
    "FP3": "Practice 3",
}


def _normalize_text(value: str | None) -> str:
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(value))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower().strip()


def _parse_iso(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_openf1_dt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")


def _format_timedelta(seconds: float) -> str:
    return str(pd.to_timedelta(seconds, unit="s"))


def _openf1_get(path: str, query: str | None = None, params: dict | None = None):
    url = f"{OPENF1_BASE}{path}"
    if query:
        url = f"{url}?{query}"
    for attempt in range(3):
        resp = requests.get(url, params=params, timeout=20)
        if resp.status_code == 429 and attempt < 2:
            time.sleep(1.0 * (attempt + 1))
            continue
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and "detail" in data:
            raise RuntimeError(data["detail"])
        return data
    raise RuntimeError("OpenF1 rate limit exceeded.")


@ttl_cache(ttl=86400)
def _list_year_sessions(year: int, session_name: str):
    return _openf1_get("/sessions", params={"year": year, "session_name": session_name})


@ttl_cache(ttl=86400)
def _get_session_drivers_map(session_key: int) -> dict[str, int]:
    drivers = _openf1_get("/drivers", params={"session_key": session_key})
    mapping: dict[str, int] = {}
    for d in drivers:
        code = (d.get("name_acronym") or "").upper()
        num = d.get("driver_number")
        if code and num is not None:
            mapping[code] = int(num)
    return mapping


@ttl_cache(ttl=86400)
def _get_driver_laps(session_key: int, driver_number: int):
    return _openf1_get("/laps", params={"session_key": session_key, "driver_number": driver_number})


@ttl_cache(ttl=86400)
def _get_circuit_corners(circuit_key: int, year: int) -> list[dict]:
    try:
        resp = requests.get(
            f"{MULTIVIEWER_BASE}/circuits/{circuit_key}/{year}",
            headers={"User-Agent": "F1TelemetryApp/1.0"},
            timeout=10,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        corners = []
        for entry in data.get("corners") or []:
            pos = entry.get("trackPosition") or {}
            if "x" in pos and "y" in pos and "number" in entry:
                corners.append({
                    "X": float(pos["x"]),
                    "Y": float(pos["y"]),
                    "Number": int(entry["number"]),
                })
        return corners
    except Exception:
        return []


def resolve_openf1_session(year: int, gp: str, session_type: str, event_info: dict | None = None) -> dict:
    """Find the matching OpenF1 session object for a given FastF1 GP/session."""
    session_name = _SESSION_NAME_MAP.get(session_type.upper(), session_type)
    sessions = _list_year_sessions(year, session_name)
    if not sessions:
        raise RuntimeError(f"No OpenF1 sessions found for {year} {session_name}.")

    target_date = None
    candidates_text = [_normalize_text(gp)]
    if event_info:
        for key in ("Location", "Country", "EventName", "OfficialEventName"):
            val = _normalize_text(event_info.get(key))
            if val:
                candidates_text.append(val)
        if event_info.get("EventDate"):
            try:
                target_date = _parse_iso(str(event_info["EventDate"])[:10] + "T00:00:00+00:00")
            except Exception:
                target_date = None

    best_score = -1
    best_session = None
    for s in sessions:
        score = 0
        s_loc = _normalize_text(s.get("location"))
        s_circuit = _normalize_text(s.get("circuit_short_name"))
        s_country = _normalize_text(s.get("country_name"))

        for term in candidates_text:
            if not term:
                continue
            if term == s_loc or term == s_circuit:
                score += 10
            elif s_loc and (s_loc in term or term in s_loc):
                score += 6
            elif s_circuit and (s_circuit in term or term in s_circuit):
                score += 6
            elif s_country and (s_country in term or term in s_country):
                score += 3

        if target_date and s.get("date_start"):
            try:
                s_dt = _parse_iso(s["date_start"])
                day_diff = abs((s_dt.date() - target_date.date()).days)
                if day_diff <= 3:
                    score += 8 - day_diff
            except Exception:
                pass

        if score > best_score:
            best_score = score
            best_session = s

    if not best_session or best_score <= 0:
        raise RuntimeError(f"Could not match {year} {gp} ({session_type}) in OpenF1.")
    return best_session


def get_session_drivers_openf1(year: int, gp: str, session_type: str, event_info: dict | None = None) -> list[str]:
    """Return sorted driver codes for a session using OpenF1."""
    session = resolve_openf1_session(year, gp, session_type, event_info=event_info)
    mapping = _get_session_drivers_map(int(session["session_key"]))
    if not mapping:
        raise RuntimeError(f"No driver list found in OpenF1 for {year} {gp}.")
    return sorted(mapping.keys())


def _pick_fastest_driver_lap(laps: list[dict]) -> dict | None:
    valid = [
        lap for lap in laps
        if lap.get("lap_duration") and lap.get("date_start") and float(lap["lap_duration"]) > 0
    ]
    if not valid:
        return None
    non_pit = [lap for lap in valid if not lap.get("is_pit_out_lap")]
    pool = non_pit if non_pit else valid
    return min(pool, key=lambda lap: float(lap["lap_duration"]))


def _fetch_lap_car_telemetry(session_key: int, driver_number: int, lap: dict, max_points: int = 300) -> pd.DataFrame:
    start_dt = _parse_iso(lap["date_start"])
    duration = float(lap["lap_duration"])
    end_dt = start_dt + timedelta(seconds=duration)

    query = (
        f"session_key={session_key}"
        f"&driver_number={driver_number}"
        f"&date>={_format_openf1_dt(start_dt)}"
        f"&date<={_format_openf1_dt(end_dt)}"
    )
    samples = _openf1_get("/car_data", query=query)
    if not samples:
        raise RuntimeError("No car telemetry samples returned by OpenF1 for this lap.")

    df = pd.DataFrame(samples)
    df["dt"] = pd.to_datetime(df["date"], format="ISO8601", utc=True)
    df = df.sort_values("dt").reset_index(drop=True)

    start_pd = pd.Timestamp(start_dt)
    elapsed = (df["dt"] - start_pd).dt.total_seconds().to_numpy()
    dt_steps = np.diff(elapsed, prepend=0.0)
    dt_steps = np.clip(dt_steps, 0.0, None)
    speeds_ms = df["speed"].astype(float).to_numpy() / 3.6
    distances = np.cumsum(speeds_ms * dt_steps)

    tel = pd.DataFrame({
        "TimeSec": elapsed,
        "Distance": distances,
        "Speed": df["speed"].astype(float),
        "Throttle": df["throttle"].astype(float),
        "Brake": (df["brake"].astype(float) > 0).astype(int),
        "nGear": df["n_gear"].astype(int),
        "RPM": df["rpm"].astype(float),
    }).dropna()

    return tel


def _downsample_points(tel: pd.DataFrame, max_points: int = 300) -> list[dict]:
    cols = tel[["Distance", "Speed", "Throttle", "Brake", "nGear", "RPM"]]
    if len(cols) > max_points:
        step = len(cols) // max_points
        cols = cols.iloc[::step]
    return cols.to_dict(orient="records")


def _compute_delta_time(ref: pd.DataFrame, comp: pd.DataFrame, max_points: int = 300) -> list[dict]:
    if ref.empty or comp.empty or float(comp["Distance"].iloc[-1]) <= 0:
        return []
    multiplier = float(ref["Distance"].iloc[-1]) / float(comp["Distance"].iloc[-1])
    comp_dist = comp["Distance"].to_numpy() * multiplier
    comp_time = comp["TimeSec"].to_numpy()
    interp_time = np.interp(ref["Distance"].to_numpy(), comp_dist, comp_time)
    delta = interp_time - ref["TimeSec"].to_numpy()

    points = [
        {"distance": float(d), "delta": float(v)}
        for d, v in zip(ref["Distance"], delta)
        if v == v
    ]
    if len(points) > max_points:
        step = len(points) // max_points
        points = points[::step]
    return points


def get_driver_telemetry_comparison_openf1(
    year: int,
    gp: str,
    session_type: str,
    driver1: str,
    driver2: str,
    event_info: dict | None = None,
) -> dict:
    """Fetch fastest-lap telemetry comparison for two drivers from OpenF1."""
    session = resolve_openf1_session(year, gp, session_type, event_info=event_info)
    session_key = int(session["session_key"])
    drivers_map = _get_session_drivers_map(session_key)

    code1 = driver1.upper()
    code2 = driver2.upper()
    if code1 not in drivers_map:
        raise RuntimeError(f"Driver {driver1} not found in OpenF1 session.")
    if code2 not in drivers_map:
        raise RuntimeError(f"Driver {driver2} not found in OpenF1 session.")

    lap1 = _pick_fastest_driver_lap(_get_driver_laps(session_key, drivers_map[code1]))
    lap2 = _pick_fastest_driver_lap(_get_driver_laps(session_key, drivers_map[code2]))
    if not lap1:
        raise RuntimeError(f"No timed lap found for driver {driver1}.")
    if not lap2:
        raise RuntimeError(f"No timed lap found for driver {driver2}.")

    tel1 = _fetch_lap_car_telemetry(session_key, drivers_map[code1], lap1)
    tel2 = _fetch_lap_car_telemetry(session_key, drivers_map[code2], lap2)

    return {
        "driver1": {
            "code": driver1,
            "lap_time": _format_timedelta(float(lap1["lap_duration"])),
            "telemetry": _downsample_points(tel1),
        },
        "driver2": {
            "code": driver2,
            "lap_time": _format_timedelta(float(lap2["lap_duration"])),
            "telemetry": _downsample_points(tel2),
        },
        "delta_time": _compute_delta_time(tel1, tel2),
    }


def get_session_fastest_lap_openf1(
    year: int,
    gp: str,
    session_type: str,
    event_info: dict | None = None,
) -> tuple[str, str]:
    """Return (driver_code, formatted_lap_time) for the fastest lap in an OpenF1 session."""
    session = resolve_openf1_session(year, gp, session_type, event_info=event_info)
    session_key = int(session["session_key"])
    drivers_map = _get_session_drivers_map(session_key)
    num_to_code = {num: code for code, num in drivers_map.items()}

    all_laps = _openf1_get("/laps", params={"session_key": session_key})
    fastest = _pick_fastest_driver_lap(all_laps)
    if not fastest:
        return "N/A", "N/A"

    code = num_to_code.get(int(fastest["driver_number"]), str(fastest["driver_number"]))
    return code, _format_timedelta(float(fastest["lap_duration"]))


def get_track_map_openf1(
    year: int,
    gp: str,
    session_type: str,
    event_info: dict | None = None,
) -> dict:
    """Build track outline, corner markers, and circuit details via OpenF1 + MultiViewer."""
    session = resolve_openf1_session(year, gp, session_type, event_info=event_info)
    session_key = int(session["session_key"])
    circuit_key = int(session["circuit_key"])
    drivers_map = _get_session_drivers_map(session_key)
    num_to_code = {num: code for code, num in drivers_map.items()}

    all_laps = _openf1_get("/laps", params={"session_key": session_key})
    fastest = _pick_fastest_driver_lap(all_laps)
    if not fastest:
        raise RuntimeError(f"No timed laps available in OpenF1 for {year} {gp}.")

    start_dt = _parse_iso(fastest["date_start"])
    end_dt = start_dt + timedelta(seconds=float(fastest["lap_duration"]))
    driver_num = int(fastest["driver_number"])

    query = (
        f"session_key={session_key}"
        f"&driver_number={driver_num}"
        f"&date>={_format_openf1_dt(start_dt)}"
        f"&date<={_format_openf1_dt(end_dt)}"
    )
    locations = _openf1_get("/location", query=query)
    if not locations:
        raise RuntimeError(f"No track GPS coordinates available in OpenF1 for {year} {gp}.")

    loc_df = pd.DataFrame(locations)
    loc_df["dt"] = pd.to_datetime(loc_df["date"], format="ISO8601", utc=True)
    loc_df = loc_df.sort_values("dt").dropna(subset=["x", "y"])
    track_points = [{"X": float(r["x"]), "Y": float(r["y"])} for _, r in loc_df.iterrows()]

    # FastF1/OpenF1 X/Y coordinates are in tenths of a metre; fall back to car telemetry if available.
    try:
        tel = _fetch_lap_car_telemetry(session_key, driver_num, fastest)
        track_length_m = float(tel["Distance"].max())
    except Exception:
        coords = loc_df[["x", "y"]].to_numpy(dtype=float)
        diffs = np.diff(coords, axis=0)
        track_length_m = float(np.sum(np.hypot(diffs[:, 0], diffs[:, 1])) / 10.0)

    corners = _get_circuit_corners(circuit_key, year)
    driver_code = num_to_code.get(driver_num, str(driver_num))
    event_date = str(event_info["EventDate"])[:10] if event_info and event_info.get("EventDate") else str(session.get("date_start", ""))[:10]

    details = {
        "circuit_name": (event_info or {}).get("Location") or session.get("location") or session.get("circuit_short_name", ""),
        "country": (event_info or {}).get("Country") or session.get("country_name", ""),
        "official_event_name": (event_info or {}).get("OfficialEventName") or gp,
        "corner_count": len(corners),
        "track_length_km": round(track_length_m / 1000, 3),
        "fastest_lap_time": _format_timedelta(float(fastest["lap_duration"])),
        "fastest_lap_driver": driver_code,
        "event_date": event_date,
    }

    return {"track_points": track_points, "corners": corners, "details": details}
