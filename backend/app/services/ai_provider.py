import json
import logging
from typing import Any, Callable

from google import genai
from google.genai import types
from groq import Groq

from app.config import GEMINI_API_KEY, GEMINI_MODEL, GROQ_API_KEY, GROQ_MODEL

_logger = logging.getLogger(__name__)

_GEMINI_FALLBACK_MODELS = ("gemini-flash-latest",)


def _gemini_models() -> list[str]:
    models = [GEMINI_MODEL] if GEMINI_MODEL else []
    for fallback in _GEMINI_FALLBACK_MODELS:
        if fallback not in models:
            models.append(fallback)
    return models


def _get_gemini_client() -> genai.Client | None:
    if not GEMINI_API_KEY:
        return None
    return genai.Client(api_key=GEMINI_API_KEY)


def _get_groq_client() -> Groq | None:
    if not GROQ_API_KEY:
        return None
    return Groq(api_key=GROQ_API_KEY)


def _to_json_safe(value: Any) -> Any:
    """Convert numpy/pandas scalars or non-JSON types into JSON-safe values."""
    return json.loads(json.dumps(value, default=str))


def normalize_chat_history(history: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """Keep only plain user/assistant text turns so history works across providers."""
    normalized: list[dict[str, str]] = []
    for item in history or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role == "model":
            role = "assistant"
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            normalized.append({"role": role, "content": content})
    return normalized


def generate_text(prompt: str, system_prompt: str | None = None) -> str:
    """Generate text using Gemini when configured, with automatic fallback to Groq."""
    errors: list[str] = []

    gemini_client = _get_gemini_client()
    if gemini_client is not None:
        config = types.GenerateContentConfig(system_instruction=system_prompt) if system_prompt else None
        for model in _gemini_models():
            try:
                response = gemini_client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=config,
                )
                if response.text:
                    return response.text
                errors.append(f"Gemini ({model}) returned an empty response")
            except Exception as exc:
                _logger.warning("Gemini generate_content failed for %s: %s", model, exc)
                errors.append(f"Gemini ({model}): {exc}")

    groq_client = _get_groq_client()
    if groq_client is not None:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        try:
            response = groq_client.chat.completions.create(
                model=GROQ_MODEL,
                messages=messages,
            )
            content = response.choices[0].message.content
            if content:
                return content
            errors.append("Groq returned an empty response")
        except Exception as exc:
            _logger.warning("Groq chat.completions failed: %s", exc)
            errors.append(f"Groq ({GROQ_MODEL}): {exc}")

    if not errors:
        raise RuntimeError("Neither GEMINI_API_KEY nor GROQ_API_KEY is configured.")
    raise RuntimeError("All AI providers failed: " + " | ".join(errors))


def _to_gemini_tool(tools: list[dict[str, Any]]) -> types.Tool:
    declarations = [
        types.FunctionDeclaration(
            name=tool["function"]["name"],
            description=tool["function"].get("description", ""),
            parameters_json_schema=tool["function"].get("parameters", {}),
        )
        for tool in tools
    ]
    return types.Tool(function_declarations=declarations)


def _run_tool_safe(execute_tool: Callable[[str, dict[str, Any]], Any], name: str, args: dict[str, Any]) -> Any:
    try:
        return execute_tool(name, args)
    except Exception as exc:
        return {"error": str(exc)}


def _chat_with_gemini(
    client: genai.Client,
    user_message: str,
    history: list[dict[str, str]],
    system_prompt: str,
    tools: list[dict[str, Any]],
    execute_tool: Callable[[str, dict[str, Any]], Any],
    max_loops: int = 5,
) -> str:
    gemini_tool = _to_gemini_tool(tools)
    contents: list[types.Content] = [
        types.Content(
            role="model" if msg["role"] == "assistant" else "user",
            parts=[types.Part.from_text(text=msg["content"])],
        )
        for msg in history
    ]
    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=user_message)]))

    last_error: Exception | None = None
    for model in _gemini_models():
        convo = list(contents)
        try:
            config = types.GenerateContentConfig(
                system_instruction=system_prompt,
                tools=[gemini_tool],
            )
            for _ in range(max_loops):
                response = client.models.generate_content(
                    model=model,
                    contents=convo,
                    config=config,
                )
                if not response.function_calls:
                    if response.text:
                        return response.text
                    raise RuntimeError(f"Gemini ({model}) returned an empty reply.")

                if response.candidates and response.candidates[0].content:
                    convo.append(response.candidates[0].content)

                response_parts = []
                for fc in response.function_calls:
                    args = dict(fc.args) if fc.args else {}
                    result = _to_json_safe(_run_tool_safe(execute_tool, fc.name, args))
                    response_parts.append(
                        types.Part.from_function_response(
                            name=fc.name,
                            response={"result": result},
                        )
                    )
                convo.append(types.Content(role="user", parts=response_parts))

            return "Sorry, I couldn't complete that request."
        except Exception as exc:
            _logger.warning("Gemini chat failed for %s: %s", model, exc)
            last_error = exc

    raise RuntimeError(str(last_error) if last_error else "Gemini chat failed.")


def _chat_with_groq(
    client: Groq,
    user_message: str,
    history: list[dict[str, str]],
    system_prompt: str,
    tools: list[dict[str, Any]],
    execute_tool: Callable[[str, dict[str, Any]], Any],
    max_loops: int = 5,
) -> str:
    messages: list[dict[str, Any]] = (
        [{"role": "system", "content": system_prompt}]
        + history
        + [{"role": "user", "content": user_message}]
    )

    for _ in range(max_loops):
        response = client.chat.completions.create(
            model=GROQ_MODEL,
            messages=messages,
            tools=tools,
            tool_choice="auto",
        )
        message = response.choices[0].message

        if not message.tool_calls:
            return message.content or "Sorry, I couldn't generate a response."

        messages.append({
            "role": "assistant",
            "content": message.content or "",
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in message.tool_calls
            ],
        })

        for tc in message.tool_calls:
            args = json.loads(tc.function.arguments) if tc.function.arguments else {}
            result = _run_tool_safe(execute_tool, tc.function.name, args)
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": json.dumps(result, default=str),
            })

    return "Sorry, I couldn't complete that request."


def chat_with_tools(
    user_message: str,
    history: list[dict[str, Any]] | None,
    system_prompt: str,
    tools: list[dict[str, Any]],
    execute_tool: Callable[[str, dict[str, Any]], Any],
) -> tuple[str, list[dict[str, str]]]:
    """Run a tool-calling chat turn via Gemini with automatic fallback to Groq."""
    clean_history = normalize_chat_history(history)
    errors: list[str] = []

    gemini_client = _get_gemini_client()
    if gemini_client is not None:
        try:
            reply = _chat_with_gemini(
                gemini_client,
                user_message,
                clean_history,
                system_prompt,
                tools,
                execute_tool,
            )
            updated = clean_history + [
                {"role": "user", "content": user_message},
                {"role": "assistant", "content": reply},
            ]
            return reply, updated
        except Exception as exc:
            errors.append(f"Gemini: {exc}")

    groq_client = _get_groq_client()
    if groq_client is not None:
        try:
            reply = _chat_with_groq(
                groq_client,
                user_message,
                clean_history,
                system_prompt,
                tools,
                execute_tool,
            )
            updated = clean_history + [
                {"role": "user", "content": user_message},
                {"role": "assistant", "content": reply},
            ]
            return reply, updated
        except Exception as exc:
            _logger.warning("Groq chat failed: %s", exc)
            errors.append(f"Groq: {exc}")

    if not errors:
        raise RuntimeError("Neither GEMINI_API_KEY nor GROQ_API_KEY is configured.")
    raise RuntimeError("All AI providers failed: " + " | ".join(errors))
