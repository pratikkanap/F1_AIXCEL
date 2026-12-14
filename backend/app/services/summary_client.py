from fastf1.ergast import Ergast
from fastf1.exceptions import DataNotLoadedError

from app.services.ai_provider import generate_text
from app.services.fastf1_client import can_load_fastf1_laps, extract_event_info, fastf1
from app.services.openf1_client import get_session_fastest_lap_openf1
from app.utils.cache import ttl_cache


def _fastest_lap_from_ergast(year: int, round_number: int) -> tuple[str, str] | None:
    try:
        ergast = Ergast()
        resp = ergast.get_race_results(season=year, round=round_number)
        if not resp.content:
            return None
        df = resp.content[0]
        if "fastestLapRank" not in df.columns or "fastestLapTime" not in df.columns:
            return None
        ranked = df[df["fastestLapRank"].astype(str) == "1"]
        if ranked.empty:
            return None
        row = ranked.iloc[0]
        driver = row.get("driverCode") or row.get("familyName") or "N/A"
        lap_time = str(row["fastestLapTime"]) if row["fastestLapTime"] is not None else "N/A"
        return str(driver), lap_time
    except Exception:
        return None


def _resolve_fastest_lap(session, year: int, gp: str, session_type: str, event_info: dict) -> tuple[str, str]:
    try:
        fastest_lap = session.laps.pick_fastest()
        if fastest_lap is not None:
            return str(fastest_lap["Driver"]), str(fastest_lap["LapTime"])
    except (DataNotLoadedError, Exception):
        pass

    round_number = event_info.get("RoundNumber")
    if session_type.upper() == "R" and round_number:
        ergast_fl = _fastest_lap_from_ergast(year, int(round_number))
        if ergast_fl:
            return ergast_fl

    try:
        return get_session_fastest_lap_openf1(year, gp, session_type, event_info=event_info)
    except Exception:
        return "N/A", "N/A"


def build_race_facts(year: int, gp: str, session_type: str = "R"):
    """Build factual race summary inputs from FastF1 results plus Ergast/OpenF1 fastest-lap fallbacks."""
    session = fastf1.get_session(year, gp, session_type)
    event_info = extract_event_info(session)
    load_laps = can_load_fastf1_laps(session)
    session.load(laps=load_laps, telemetry=False, weather=False, messages=False)

    results = session.results[["Position", "Abbreviation", "TeamName", "Status", "Points"]].fillna("")
    if results.empty:
        raise RuntimeError(f"No race results found for {year} {gp}.")

    winner = results.iloc[0]
    podium = results.iloc[0:3]
    fastest_driver, fastest_time = _resolve_fastest_lap(session, year, gp, session_type, event_info)
    retirements = results[results["Status"] != "Finished"]

    return {
        "year": year,
        "gp": gp,
        "winner": winner["Abbreviation"],
        "winner_team": winner["TeamName"],
        "podium": podium[["Abbreviation", "TeamName"]].to_dict(orient="records"),
        "fastest_lap_driver": fastest_driver,
        "fastest_lap_time": fastest_time,
        "retirements": retirements["Abbreviation"].tolist(),
        "total_finishers": int((results["Status"] == "Finished").sum()),
    }


@ttl_cache()
def generate_race_summary(year: int, gp: str, session_type: str = "R"):
    """Generate a natural-language race recap grounded in fetched race facts."""
    facts = build_race_facts(year, gp, session_type)

    prompt = f"""Write a short, engaging 3-4 sentence race summary for a Formula 1 fan, based on these facts:

{facts}

Write it like a knowledgeable F1 commentator recapping the race. Be specific with driver names and teams.
Don't just list the facts as bullet points — turn them into a natural narrative."""

    summary = generate_text(prompt)
    return {"facts": facts, "summary": summary}
