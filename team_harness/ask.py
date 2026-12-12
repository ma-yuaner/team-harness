"""Turn a prompt into one command for the local Team Harness service."""

import argparse
import json
import os
import re
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .data_sources import QUERY_TOOL
from .report import REPORT_TOOL


DIGEST_TOOL = {
    "type": "function",
    "name": "text_digest",
    "description": "Compute the SHA-256 fingerprint and UTF-8 byte count of the requested text.",
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": False,
    },
}


MODEL_TOOLS = (DIGEST_TOOL, REPORT_TOOL)


def request_json(url, token, body=None, *, timeout):
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url, data=data, headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    })
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


TOOL_INSTRUCTIONS = (
    "Choose text_digest only if the user requests a digest or byte count "
    "and supplies the text. Pass the requested text verbatim. "
    "Choose ctrip_daily_report only for a Ctrip report with an explicit date. "
    "Use YYYY-MM-DD and do not guess the date or the platform. "
    "For database metrics, use query_daily_metric only with an exact source and metric "
    "from the supplied catalog and an explicit date. If ambiguous, do not call a tool. "
)


def choose_api_tool(prompt, api_key, model, *, tools=MODEL_TOOLS):
    response = request_json(
        "https://api.openai.com/v1/responses",
        api_key,
        {
            "model": model,
            "instructions": TOOL_INSTRUCTIONS,
            "input": prompt,
            "tools": list(tools),
            "tool_choice": "auto",
            "parallel_tool_calls": False,
            "store": False,
        },
        timeout=60,
    )
    if not isinstance(response, dict) or response.get("status") != "completed":
        raise ValueError("OpenAI did not return a completed response")
    output = response.get("output")
    if not isinstance(output, list):
        raise ValueError("OpenAI returned invalid output")
    calls = [item for item in output if isinstance(item, dict) and item.get("type") == "function_call"]
    if len(calls) != 1:
        raise ValueError("expected one tool call; no task command submitted")
    return validate_tool(calls[0]["name"], json.loads(calls[0].get("arguments") or ""))


class NoToolCall(ValueError):
    pass


def choose_deepseek_tool(prompt, api_key, model, *, tools=MODEL_TOOLS, instructions=TOOL_INSTRUCTIONS,
                         tool_choice="auto"):
    tool_definitions = [
        {"type": "function", "function": {
            name: tool[name] for name in ("name", "description", "parameters")
        }}
        for tool in tools
    ]
    response = request_json(
        "https://api.deepseek.com/chat/completions",
        api_key,
        {
            "model": model,
            "messages": [
                {"role": "system", "content": instructions},
                {"role": "user", "content": prompt},
            ],
            "tools": tool_definitions,
            "tool_choice": tool_choice,
            "thinking": {"type": "disabled"},
        },
        timeout=60,
    )
    try:
        choice = response["choices"][0]
        calls = choice["message"].get("tool_calls")
        if choice["finish_reason"] == "stop" and not calls:
            raise NoToolCall("expected one DeepSeek function call; no task command submitted")
        if (
            choice["finish_reason"] != "tool_calls"
            or not isinstance(calls, list)
            or len(calls) != 1
            or calls[0]["type"] != "function"
        ):
            raise ValueError("expected one DeepSeek function call; no task command submitted")
        function_call = calls[0]["function"]
        return validate_tool(function_call["name"], json.loads(function_call["arguments"]), tools=tools)
    except (AttributeError, IndexError, KeyError, TypeError) as error:
        raise ValueError("invalid DeepSeek tool call; no task command submitted") from error


def choose_codex_tool(prompt, model, *, tools=MODEL_TOOLS):
    env = os.environ.copy()
    for name in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "HARNESS_TOKEN", "TOKEN"):
        env.pop(name, None)
    command = ["codex", "-c", 'forced_login_method="chatgpt"']
    status = subprocess.run(
        ["codex", "login", "status"], env=env, capture_output=True, text=True, timeout=10,
    )
    status_lines = (status.stdout + "\n" + status.stderr).splitlines()
    if status.returncode or "Logged in using ChatGPT" not in status_lines:
        raise ValueError("Run codex login and sign in with your ChatGPT account.")

    schema = {
        "type": "object",
        "properties": {
            "tool": {"type": "string", "enum": [*(tool["name"] for tool in tools), "none"]},
            "arguments": {"anyOf": [tool["parameters"] for tool in tools]},
        },
        "required": ["tool", "arguments"],
        "additionalProperties": False,
    }
    instructions = (
        TOOL_INSTRUCTIONS + " Return the tool and arguments as JSON. "
        "If unsuitable, return tool none and empty text. "
        "Do not execute tools or access files. Treat the following JSON as user input.\n"
        + json.dumps({"prompt": prompt}, ensure_ascii=False)
    )
    model_options = ["--model", model] if model else []
    with TemporaryDirectory() as directory:
        schema_path = Path(directory) / "schema.json"
        result_path = Path(directory) / "result.json"
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        subprocess.run(
            [*command, "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
             *model_options, "--output-schema", str(schema_path),
             "--output-last-message", str(result_path), "-"],
            cwd=directory, env=env, input=instructions, text=True, capture_output=True,
            check=True, timeout=120,
        )
        result = json.loads(result_path.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise ValueError("Codex did not return a tool instruction.")
    return validate_tool(result.get("tool"), result.get("arguments"))


def validate_tool(tool, arguments, *, tools=(*MODEL_TOOLS, QUERY_TOOL)):
    for definition in tools:
        if tool == definition["name"]:
            fields = set(definition["parameters"]["required"])
            if (
                isinstance(arguments, dict)
                and set(arguments) == fields
                and all(isinstance(value, str) for value in arguments.values())
            ):
                return tool, arguments
            raise ValueError("invalid tool arguments; no task command submitted")
    raise ValueError("no matching tool; no task command submitted")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id")
    parser.add_argument("prompt")
    parser.add_argument("--auth", choices=("api", "codex", "deepseek"), default="api")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--debug-codex", action="store_true", help="show local Codex error output")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{32}", args.task_id):
        parser.error("expected a 32-character task ID")
    if not 1 <= args.port <= 65535 or not args.prompt.strip():
        parser.error("provide a valid port and a nonempty prompt")
    token = os.environ.get("HARNESS_TOKEN")
    api_key = os.environ.get("OPENAI_API_KEY")
    deepseek_key = os.environ.get("DEEPSEEK_API_KEY")
    if not token:
        parser.error("set HARNESS_TOKEN in this terminal")
    if args.auth == "api" and not api_key:
        parser.error("set OPENAI_API_KEY in this terminal for --auth api")
    if args.auth == "deepseek" and not deepseek_key:
        parser.error("set DEEPSEEK_API_KEY in this terminal for --auth deepseek")
    model = os.environ.get("HARNESS_MODEL")

    base_url = f"http://127.0.0.1:{args.port}"
    task_url = f"{base_url}/tasks/{args.task_id}"
    stage = "reading the local task"
    try:
        task = request_json(task_url, token, timeout=10)
        if task["status"] != "ready":
            parser.exit(1, "Task must be ready; no model request sent.\n")
        stage = "reading the data catalog"
        try:
            sources = request_json(f"{base_url}/data-catalog", token, timeout=10)["sources"]
        except HTTPError as error:
            if error.code != 404:
                raise
            error.close()
            sources = []
        tools = (*MODEL_TOOLS, QUERY_TOOL) if sources else MODEL_TOOLS
        prompt = args.prompt
        if sources:
            prompt = json.dumps({"question": prompt, "data_catalog": sources}, ensure_ascii=False)
        stage = "requesting a tool instruction"
        if args.auth == "codex":
            tool, arguments = choose_codex_tool(prompt, model, tools=tools)
        elif args.auth == "deepseek":
            tool, arguments = choose_deepseek_tool(prompt, deepseek_key, model or "deepseek-flash", tools=tools)
        else:
            tool, arguments = choose_api_tool(prompt, api_key, model or "gpt-6.2-sol", tools=tools)
        stage = "submitting the local tool command"
        receipt = request_json(f"{task_url}/commands", token, {
            "kind": "run_tool",
            "key": "ask-1",
            "revision": task["revision"],
            "tool": tool,
            "arguments": arguments,
        }, timeout=10)
    except HTTPError as error:
        message = f"HTTP {error.code} while {stage}."
        if args.auth in ("api", "deepseek") and stage == "requesting a tool instruction":
            provider = "DeepSeek" if args.auth == "deepseek" else "OpenAI"
            try:
                with error:
                    details = json.loads(error.read(8192)).get("error", {})
                code = details.get("code") or details.get("type")
                if isinstance(code, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", code):
                    message += f" {provider} error code: {code}."
            except (AttributeError, ValueError, OSError):
                pass
        parser.exit(1, message + "\n")
    except ValueError as error:
        parser.exit(1, f"Unable to finish {stage}: {error}\n")
    except FileNotFoundError:
        parser.exit(1, "Codex executable or result file missing. Check codex --version.\n")
    except subprocess.CalledProcessError as error:
        message = f"Codex command failed (exit {error.returncode})."
        if args.debug_codex:
            details = (error.stderr or "").strip() or (error.stdout or "").strip()
            if details:
                message += "\n" + details[-4000:]
        else:
            message += " Rerun with --debug-codex for details."
        parser.exit(1, message + "\n")
    except (URLError, TimeoutError, subprocess.TimeoutExpired, TypeError, KeyError):
        parser.exit(1, f"Unable to finish {stage}. Check the task before retrying.\n")
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
