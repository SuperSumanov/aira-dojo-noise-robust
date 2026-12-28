"""OpenAI function-calling tool schemas and observation truncation utilities."""

from __future__ import annotations

import re
from typing import Any

_ANSI_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def clean_and_truncate(text: str, max_chars: int = 8000) -> str:
    """Strip ANSI codes, collapse carriage-return progress lines, and apply 40/60 head+tail truncation."""
    if not text:
        return ""
    cleaned = _ANSI_RE.sub("", text)
    # Collapse \r progress bar updates within each line.
    lines = [line.rsplit("\r", 1)[-1] for line in cleaned.splitlines()]
    cleaned = "\n".join(lines)
    if len(cleaned) <= max_chars:
        return cleaned

    head_len = int(max_chars * 0.4)
    tail_len = max_chars - head_len
    elided = len(cleaned) - head_len - tail_len
    return (
        f"{cleaned[:head_len]}\n"
        f"[... truncated {elided} chars; redirect long output to a file and inspect with head/tail/grep ...]\n"
        f"{cleaned[-tail_len:]}"
    )


def format_exec_observation(result: dict[str, Any], max_chars: int = 8000) -> str:
    parts = [
        f"exit_code: {result['exit_code']} | duration: {result['duration_s']}s | timed_out: {result['timed_out']}"
    ]
    stdout = result.get("stdout", "")
    stderr = result.get("stderr", "")
    if stdout:
        parts.append("--- stdout ---\n" + stdout)
    if stderr:
        parts.append("--- stderr ---\n" + stderr)
    if result.get("truncated_bytes"):
        parts.append(f"[daemon discarded {result['truncated_bytes']} excess output bytes]")
    return clean_and_truncate("\n".join(parts), max_chars=max_chars)


def build_agent_tools(
    *,
    enable_vision: bool = True,
    default_bash_timeout_s: float = 120.0,
    max_debug_bash_timeout_s: float = 300.0,
    default_entry_command: str = "python solution.py",
    default_entry_file: str = "solution.py",
    default_submission_path: str = "submission.csv",
) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "bash",
                "description": (
                    "Run a non-interactive bash command in the session workspace (for data inspection, git, "
                    "quick unit/smoke tests, and short debug runs). Do NOT run full training here; "
                    f"timeout_s defaults to {int(default_bash_timeout_s)}s and is capped at "
                    f"{int(max_debug_bash_timeout_s)}s."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": {
                            "type": "string",
                            "description": "The bash command to execute in the session workspace.",
                        },
                        "timeout_s": {
                            "type": "integer",
                            "description": f"Timeout in seconds (max {int(max_debug_bash_timeout_s)}).",
                        },
                    },
                    "required": ["command"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a text file in the session workspace with line numbers (default up to 250 lines).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Relative path inside the session workspace."},
                        "start_line": {"type": "integer", "description": "1-indexed start line (default 1)."},
                        "end_line": {"type": "integer", "description": "1-indexed inclusive end line."},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "edit_file",
                "description": "Replace one exact, unique substring in an existing file under the session workspace.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Relative path inside the session workspace."},
                        "old_str": {
                            "type": "string",
                            "description": "Exact substring to replace (must occur exactly once in the file).",
                        },
                        "new_str": {"type": "string", "description": "Replacement text."},
                    },
                    "required": ["path", "old_str", "new_str"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "write_file",
                "description": "Create or overwrite a text file under the session workspace (e.g., scripts or notes.md).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Relative path inside the session workspace."},
                        "content": {"type": "string", "description": "Full file content."},
                    },
                    "required": ["path", "content"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "compact",
                "description": (
                    "Compact the conversation history into a new context segment using your handoff summary. "
                    "Your workspace files, git history, and host-recorded episode table are preserved automatically. "
                    "Use this when old details hinder current judgment or when pivoting to a fresh direction."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "summary": {
                            "type": "string",
                            "description": "Concise, non-empty handoff summary of reusable facts and next steps.",
                        },
                    },
                    "required": ["summary"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "submit_and_evaluate",
                "description": (
                    "Finish the current editing window and hand off to the host to run full training, "
                    "validate and grade the submission on the warmup set, and run an independent code audit. "
                    "Your entry command must compute proper out-of-fold CV, print the CV metric clearly, "
                    f"and write {default_submission_path}."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "entry_command": {
                            "type": "string",
                            "description": f"Shell command to run full training (default: '{default_entry_command}').",
                        },
                        "entry_file": {
                            "type": "string",
                            "description": f"Main script path for review (default: '{default_entry_file}').",
                        },
                        "submission_path": {
                            "type": "string",
                            "description": f"Output submission CSV path (default: '{default_submission_path}').",
                        },
                        "summary": {
                            "type": "string",
                            "description": "Brief 1-3 sentence summary of what changed in this iteration.",
                        },
                    },
                    "required": [],
                },
            },
        },
    ]

    if enable_vision:
        tools.insert(
            4,
            {
                "type": "function",
                "function": {
                    "name": "read_image",
                    "description": "Inspect a PNG/JPEG/WEBP image saved in the session workspace (e.g. EDA plots or error charts).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Relative image path inside the session workspace."},
                        },
                        "required": ["path"],
                    },
                },
            },
        )
    return tools


ANALYSIS_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file inside the session workspace with line numbers (read-only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files inside the session workspace (read-only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "max_depth": {"type": "integer"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep_files",
            "description": "Search text/regex across code files in the session workspace (read-only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_review",
            "description": "Submit the final structured audit verdict for this training run.",
            "parameters": {
                "type": "object",
                "properties": {
                    "is_bug": {
                        "type": "boolean",
                        "description": (
                            "True if execution failed, submission is invalid, there is leakage/cheating/hack, "
                            "or train/CV/test pipelines are misaligned; otherwise False."
                        ),
                    },
                    "summary": {
                        "type": "string",
                        "description": (
                            "If is_bug is True, cite exact file/line or log evidence and give concrete fixes. "
                            "If is_bug is False, write a concise 2-3 sentence summary of empirical findings."
                        ),
                    },
                    "metric": {
                        "type": ["number", "null"],
                        "description": "The script's own out-of-fold CV metric (NEVER the warmup score). Null if unavailable.",
                    },
                },
                "required": ["is_bug", "summary", "metric"],
            },
        },
    },
]
