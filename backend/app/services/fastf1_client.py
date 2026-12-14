import importlib
import os

from fastf1.exceptions import DataNotLoadedError

from app.services.openf1_client import (
    get_driver_telemetry_comparison_openf1,
    get_session_drivers_openf1,
    get_track_map_openf1,
)
from app.utils.cache import ttl_cache

try:
    fastf1 = importlib.import_module("fastf1")
except ImportError as exc:
    raise RuntimeError(
        "FastF1 is required. Install it with: pip install fastf1"
    ) from exc

CACHE_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "fastf1_cache")
os.makedirs(CACHE_DIR, exist_ok=True)
fastf1.Cache.enable_cache(CACHE_DIR)


def extract_event_info(session) -> dict:
    """Safely extract basic event metadata from a FastF1 Session object."""
    event = getattr(session, "event", None)
    if event is None:
        return {}
    info = {}
    for key in ("Location", "Country", "EventName", "OfficialEventName", "RoundNumber"):
        if key in event:
            info[key] = event[key]
    if "EventDate" in event and event["EventDate"] is not None:
        try:
            info["EventDate"] = str(event["EventDate"].date())
        except Exception:
            info["EventDate"] = str(event["EventDate"])
    return info


@ttl_cache(ttl=3600)
def _livetiming_available(api_path: str) -> bool:
    """Check once per session whether F1's live-timing archive is reachable."""
    if not api_path:
        return False
    try:
        from fastf1 import _api

        return _api.fetch_page(api_path, "session_info") is not None
    except Exception:
        return False


def can_load_fastf1_laps(session) -> bool:
    """Return True if laps are cached locally or F1 live-timing archive responds."""
    api_path = getattr(session, "api_path", "") or ""
    if api_path.startswith("/static/"):
        cached_laps = os.path.join(CACHE_DIR, api_path[8:], "_extended_timing_data.ff1pkl")
        if os.path.isfile(cached_laps):
            return True
    return _livetiming_available(api_path)


@ttl_cache()
def get_session_results(year: int, gp: str, session_type: str = "R"):
    """Return session classification results via FastF1/Ergast."""
    session = fastf1.get_session(year, gp, session_type)
    session.load(laps=False, telemetry=False, weather=False, messages=False)

    results = session.results[
        ["Position", "Abbreviation", "TeamName", "Time", "Points"]
    ]
    results = results.fillna("")
    results["Time"] = results["Time"].astype(str)

    return results.to_dict(orient="records")


@ttl_cache(ttl=86400)
def get_event_schedule(year: int):
    """Return list of Grand Prix names for a given season."""
    schedule = fastf1.get_event_schedule(year, include_testing=False)

    if schedule.empty:
        raise RuntimeError(f"No schedule data available for {year} yet.")

    schedule = schedule.dropna(subset=["EventName"])
    events = schedule[["RoundNumber", "EventName", "Country"]].to_dict(orient="records")
    return events


@ttl_cache()
def get_track_map(year: int, gp: str, session_type: str = "R"):
    """Return the circuit outline, corner markers, and circuit facts (with OpenF1 fallback)."""
    session = fastf1.get_session(year, gp, session_type)
    event_info = extract_event_info(session)

    try:
        if not can_load_fastf1_laps(session):
            raise DataNotLoadedError("F1 live-timing archive is unavailable; using fallback.")
        session.load(telemetry=True, laps=True, weather=False, messages=False)
        fastest_lap = session.laps.pick_fastest()
        if fastest_lap is None:
            raise RuntimeError("No fastest lap available.")
        telemetry = fastest_lap.get_telemetry()
        track_points = telemetry[["X", "Y"]].dropna().to_dict(orient="records")

        circuit_info = session.get_circuit_info()
        corners = circuit_info.corners[["X", "Y", "Number"]].to_dict(orient="records")

        track_length_m = float(telemetry["Distance"].max())
        lap_record = fastest_lap["LapTime"]
        lap_record_driver = fastest_lap["Driver"]

        details = {
            "circuit_name": session.event["Location"],
            "country": session.event["Country"],
            "official_event_name": session.event["OfficialEventName"],
            "corner_count": len(corners),
            "track_length_km": round(track_length_m / 1000, 3),
            "fastest_lap_time": str(lap_record),
            "fastest_lap_driver": lap_record_driver,
            "event_date": str(session.event["EventDate"].date()),
        }
        return {"track_points": track_points, "corners": corners, "details": details}
    except (DataNotLoadedError, Exception):
        return get_track_map_openf1(year, gp, session_type, event_info=event_info)


@ttl_cache()
def get_driver_telemetry_comparison(year: int, gp: str, session_type: str, driver1: str, driver2: str):
    """Return aligned telemetry for two drivers' fastest laps, falling back to OpenF1 if FastF1 archive is blocked."""
    session = fastf1.get_session(year, gp, session_type)
    event_info = extract_event_info(session)

    try:
        if not can_load_fastf1_laps(session):
            raise DataNotLoadedError("F1 live-timing archive is unavailable; using fallback.")
        session.load(telemetry=True, laps=True, weather=False, messages=False)

        def get_driver_lap_telemetry(driver_code):
            driver_laps = session.laps.pick_drivers(driver_code)
            fastest = driver_laps.pick_fastest()
            if fastest is None:
                raise RuntimeError(f"No lap data found for driver {driver_code}.")
            tel = fastest.get_car_data().add_distance()
            return fastest, tel

        lap1, tel1 = get_driver_lap_telemetry(driver1)
        lap2, tel2 = get_driver_lap_telemetry(driver2)

        def to_points(tel, max_points=300):
            df = tel[["Distance", "Speed", "Throttle", "Brake", "nGear", "RPM"]].dropna()
            if len(df) > max_points:
                step = len(df) // max_points
                df = df.iloc[::step]
            return df.to_dict(orient="records")

        delta_time = []
        try:
            from fastf1.utils import delta_time as f1_delta_time

            delta, ref_tel, _ = f1_delta_time(lap1, lap2)
            delta_time = [
                {"distance": float(d), "delta": float(v)}
                for d, v in zip(ref_tel["Distance"], delta)
                if v == v
            ]
            if len(delta_time) > 300:
                step = len(delta_time) // 300
                delta_time = delta_time[::step]
        except Exception:
            delta_time = []

        return {
            "driver1": {
                "code": driver1,
                "lap_time": str(lap1["LapTime"]),
                "telemetry": to_points(tel1),
            },
            "driver2": {
                "code": driver2,
                "lap_time": str(lap2["LapTime"]),
                "telemetry": to_points(tel2),
            },
            "delta_time": delta_time,
        }
    except (DataNotLoadedError, Exception):
        return get_driver_telemetry_comparison_openf1(
            year, gp, session_type, driver1, driver2, event_info=event_info
        )


@ttl_cache()
def get_session_drivers(year: int, gp: str, session_type: str = "R"):
    """Return sorted driver codes for a session from results, laps, or OpenF1."""
    session = fastf1.get_session(year, gp, session_type)
    event_info = extract_event_info(session)

    try:
        session.load(telemetry=False, laps=False, weather=False, messages=False)
        if "Abbreviation" in session.results.columns:
            drivers = [d for d in session.results["Abbreviation"].dropna().tolist() if d]
            if drivers:
                return sorted(set(drivers))
    except Exception:
        pass

    try:
        if can_load_fastf1_laps(session):
            session.load(telemetry=False, laps=True, weather=False, messages=False)
            drivers = session.laps["Driver"].dropna().unique().tolist()
            if drivers:
                return sorted(drivers)
    except Exception:
        pass

    return get_session_drivers_openf1(year, gp, session_type, event_info=event_info)


def get_braking_points(tel_df):
    """Detect braking zones: where Brake goes from 0 to 1, return distance + speed at that point."""
    braking_points = []
    prev_brake = 0
    for _, row in tel_df.iterrows():
        if row["Brake"] == 1 and prev_brake == 0:
            braking_points.append({"distance": float(row["Distance"]), "speed": float(row["Speed"])})
        prev_brake = row["Brake"]
    return braking_points
