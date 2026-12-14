from datetime import date

from app.services.ai_provider import chat_with_tools as run_tool_chat
from app.services.fastf1_client import get_event_schedule, get_session_results
from app.services.standings_client import get_constructor_standings, get_driver_standings

CURRENT_YEAR = date.today().year

SYSTEM_PROMPT = f"""You are an expert Formula 1 analyst assistant built into an F1 telemetry app.
Today's date context: the current F1 season is {CURRENT_YEAR}.

You have tools to fetch real session results, championship standings, and season schedules — ALWAYS use them for
any question involving results, standings, points, race calendars, or "this season" /
"current season" (which means {CURRENT_YEAR}), for ANY year including {CURRENT_YEAR} itself,
even if it's the current in-progress season. Never say you don't have data before trying
the tool first — the tools pull live, current data, not just historical data.

For general F1 knowledge questions (rules, history, how strategies work), answer directly
from your own knowledge.

Keep answers concise and conversational, like a knowledgeable friend, not a wall of text."""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_session_results",
            "description": "Get race/qualifying/practice results for a specific F1 session: driver positions, teams, finishing times, and points scored.",
            "parameters": {
                "type": "object",
                "properties": {
                    "year": {"type": "integer", "description": "Season year, e.g. 2024"},
                    "gp": {"type": "string", "description": "Grand Prix name, e.g. 'Monza' or 'Italian Grand Prix'"},
                    "session_type": {
                        "type": "string",
                        "description": "R = Race, Q = Qualifying, FP1/FP2/FP3 = Practice. Defaults to R.",
                    },
                },
                "required": ["year", "gp"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_event_schedule",
            "description": "Get the full list of Grand Prix races for a given F1 season.",
            "parameters": {
                "type": "object",
                "properties": {
                    "year": {"type": "integer", "description": "Season year, e.g. 2024"},
                },
                "required": ["year"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_driver_standings",
            "description": "Get the Formula 1 World Drivers' Championship standings for a given season.",
            "parameters": {
                "type": "object",
                "properties": {
                    "year": {"type": "integer", "description": "Season year, e.g. 2026"},
                },
                "required": ["year"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_constructor_standings",
            "description": "Get the Formula 1 World Constructors' Championship standings for a given season.",
            "parameters": {
                "type": "object",
                "properties": {
                    "year": {"type": "integer", "description": "Season year, e.g. 2026"},
                },
                "required": ["year"],
            },
        },
    },
]


def execute_tool(name: str, args: dict):
    """Execute a requested F1 data tool by name."""
    if name == "get_session_results":
        return get_session_results(args["year"], args["gp"], args.get("session_type", "R"))
    if name == "get_event_schedule":
        return get_event_schedule(args["year"])
    if name == "get_driver_standings":
        return get_driver_standings(args["year"])
    if name == "get_constructor_standings":
        return get_constructor_standings(args["year"])
    return {"error": f"Unknown tool: {name}"}


def chat_with_tools(user_message: str, history: list):
    """Run an F1 analyst chat turn with tool-calling support."""
    return run_tool_chat(user_message, history, SYSTEM_PROMPT, TOOLS, execute_tool)
