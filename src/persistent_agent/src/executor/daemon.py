"""Lightweight HTTP execution daemon running inside the Singularity workspace container.

Uses only the Python standard library (with optional Pillow for image resizing) so it can
run inside any container image without extra dependencies.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import mimetypes
import os
import re
import selectors
import signal
import subprocess
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

MAX_EXEC_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_READ_FILE_BYTES = 4 * 1024 * 1024
MAX_IMAGE_BYTES = 1024 * 1024
MAX_IMAGE_SIDE = 1280
DEFAULT_READ_LINES = 250
SKIP_DIRS = {".git", "__pycache__", ".ipynb_checkpoints", ".home", ".local"}


class DaemonState:
    """Shared workspace path, auth token, and active subprocess group registry."""

    def __init__(self, workspace: Path, auth_token: str) -> None:
        self.workspace = workspace.resolve()
        self.auth_token = auth_token
        data_link = self.workspace / "data"
        self.read_only_data_dir = data_link.resolve() if data_link.exists() or data_link.is_symlink() else None
        self._lock = threading.Lock()
        self._active_pgids: set[int] = set()

    def register_pgid(self, pgid: int) -> None:
        with self._lock:
            self._active_pgids.add(pgid)

    def unregister_pgid(self, pgid: int) -> None:
        with self._lock:
            self._active_pgids.discard(pgid)

    def kill_all(self) -> int:
        with self._lock:
            pgids = list(self._active_pgids)
        killed = 0
        for pgid in pgids:
            try:
                os.killpg(pgid, signal.SIGKILL)
                killed += 1
            except ProcessLookupError:
                pass
        return killed


def _resolve_workspace_path(
    state: DaemonState,
    raw_path: str,
    *,
    allow_root: bool = False,
) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("path must be a non-empty string")
    candidate = Path(raw_path)
    if candidate.is_absolute() and (candidate == Path("/workspace") or Path("/workspace") in candidate.parents):
        candidate = state.workspace / candidate.relative_to("/workspace")
    lexical = state.workspace / candidate if not candidate.is_absolute() else candidate
    resolved = lexical.resolve()
    in_workspace = resolved == state.workspace or resolved.is_relative_to(state.workspace)
    in_read_only_data = (
        state.read_only_data_dir is not None
        and (resolved == state.read_only_data_dir or resolved.is_relative_to(state.read_only_data_dir))
    )
    if not (in_workspace or in_read_only_data):
        raise ValueError(f"Path escapes workspace: {raw_path}")
    if not allow_root and resolved in {state.workspace, state.read_only_data_dir}:
        raise ValueError(f"Path must point to a file inside workspace: {raw_path}")
    return resolved


def _is_under_readonly_data(state: DaemonState, path: Path) -> bool:
    data_dir = state.read_only_data_dir
    return data_dir is not None and (path == data_dir or path.is_relative_to(data_dir))


def _display_path(state: DaemonState, path: Path) -> str:
    if path == state.read_only_data_dir:
        return "data"
    if state.read_only_data_dir is not None and path.is_relative_to(state.read_only_data_dir):
        return str(Path("data") / path.relative_to(state.read_only_data_dir))
    if path == state.workspace:
        return "."
    return str(path.relative_to(state.workspace))


# ---------------------------------------------------------------------------
# Tool handlers
# ---------------------------------------------------------------------------


def handle_exec(state: DaemonState, payload: dict[str, Any]) -> dict[str, Any]:
    command = payload.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ValueError("command must be a non-empty string")
    timeout_s = float(payload.get("timeout_s", 120.0))
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    max_output_bytes = int(payload.get("max_output_bytes", MAX_EXEC_OUTPUT_BYTES))

    start = time.monotonic()
    proc = subprocess.Popen(
        ["/bin/bash", "--noprofile", "--norc", "-c", command],
        cwd=state.workspace,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        close_fds=True,
    )
    state.register_pgid(proc.pid)

    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    truncated_bytes = 0
    timed_out = False

    try:
        assert proc.stdout is not None and proc.stderr is not None
        with selectors.DefaultSelector() as selector:
            for stream_name, pipe in (("stdout", proc.stdout), ("stderr", proc.stderr)):
                os.set_blocking(pipe.fileno(), False)
                selector.register(pipe, selectors.EVENT_READ, stream_name)

            while selector.get_map():
                elapsed = time.monotonic() - start
                if elapsed >= timeout_s and not timed_out:
                    timed_out = True
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                if timed_out and elapsed >= timeout_s + 2.0:
                    # Descendant held a pipe open past SIGKILL grace window; stop waiting.
                    break

                for key, _ in selector.select(timeout=0.05):
                    try:
                        chunk = os.read(key.fd, 65536)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    buf = buffers[key.data]
                    room = max(0, max_output_bytes - len(buf))
                    if room > 0:
                        buf.extend(chunk[:room])
                    if len(chunk) > room:
                        truncated_bytes += len(chunk) - room

        if proc.poll() is None:
            remaining = max(0.05, timeout_s - (time.monotonic() - start))
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=5.0)
    finally:
        # Ensure any lingering background children in this process group are reaped.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
        state.unregister_pgid(proc.pid)

    return {
        "exit_code": proc.returncode,
        "stdout": buffers["stdout"].decode("utf-8", errors="replace"),
        "stderr": buffers["stderr"].decode("utf-8", errors="replace"),
        "duration_s": round(time.monotonic() - start, 3),
        "timed_out": timed_out,
        "truncated_bytes": truncated_bytes,
    }


def handle_read_file(state: DaemonState, payload: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_workspace_path(state, payload["path"])
    if not path.is_file():
        raise FileNotFoundError(f"File not found: {payload['path']}")
    size = path.stat().st_size
    if size > MAX_READ_FILE_BYTES:
        raise ValueError(
            f"File is too large to read directly ({size} bytes > {MAX_READ_FILE_BYTES}). "
            "Use bash with head/tail/grep instead."
        )
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)

    start_line = max(1, int(payload.get("start_line", 1)))
    end_line_raw = payload.get("end_line")
    if end_line_raw is None:
        end_line = min(total_lines, start_line + DEFAULT_READ_LINES - 1)
    else:
        end_line = min(total_lines, int(end_line_raw))

    if total_lines == 0:
        numbered = ""
        start_line, end_line = 0, 0
    elif start_line > total_lines:
        numbered = ""
    else:
        numbered = "\n".join(
            f"{idx}: {lines[idx - 1]}" for idx in range(start_line, end_line + 1)
        )

    return {
        "path": _display_path(state, path),
        "total_lines": total_lines,
        "start_line": start_line,
        "end_line": end_line,
        "content": numbered,
    }


def handle_edit_file(state: DaemonState, payload: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_workspace_path(state, payload["path"])
    if _is_under_readonly_data(state, path):
        raise PermissionError("Cannot modify read-only /workspace/data")
    if not path.is_file():
        raise FileNotFoundError(f"File not found: {payload['path']}")
    old_str = payload.get("old_str")
    new_str = payload.get("new_str")
    if not isinstance(old_str, str) or not old_str:
        raise ValueError("old_str must be a non-empty string")
    if not isinstance(new_str, str):
        raise ValueError("new_str must be a string")

    text = path.read_text(encoding="utf-8")
    count = text.count(old_str)
    if count == 0:
        raise ValueError("old_str not found in file")
    if count > 1:
        raise ValueError(f"old_str matched {count} times; provide more surrounding context so it is unique")

    updated = text.replace(old_str, new_str, 1)
    path.write_text(updated, encoding="utf-8")
    return {
        "path": _display_path(state, path),
        "bytes": len(updated.encode("utf-8")),
        "lines": len(updated.splitlines()),
    }


def handle_write_file(state: DaemonState, payload: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_workspace_path(state, payload["path"])
    if _is_under_readonly_data(state, path):
        raise PermissionError("Cannot write into read-only /workspace/data")
    content = payload.get("content")
    if not isinstance(content, str):
        raise ValueError("content must be a string")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return {
        "path": _display_path(state, path),
        "bytes": len(content.encode("utf-8")),
        "lines": len(content.splitlines()),
    }


def handle_read_image(state: DaemonState, payload: dict[str, Any]) -> dict[str, Any]:
    path = _resolve_workspace_path(state, payload["path"])
    if not path.is_file():
        raise FileNotFoundError(f"Image not found: {payload['path']}")
    mime_type, _ = mimetypes.guess_type(str(path))
    if mime_type not in {"image/png", "image/jpeg", "image/webp"}:
        raise ValueError(f"Unsupported image type for {payload['path']}: {mime_type}")

    raw = path.read_bytes()
    width = height = None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            width, height = img.size
            if max(width, height) > MAX_IMAGE_SIDE or len(raw) > MAX_IMAGE_BYTES:
                img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
                width, height = img.size
                out = io.BytesIO()
                if mime_type == "image/jpeg":
                    img.convert("RGB").save(out, format="JPEG", quality=85)
                else:
                    img.save(out, format="PNG", optimize=True)
                    mime_type = "image/png"
                raw = out.getvalue()
    except ImportError:
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError(f"Image too large ({len(raw)} bytes) and Pillow is not installed")

    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError(f"Image still exceeds {MAX_IMAGE_BYTES} bytes after resizing ({len(raw)} bytes)")

    return {
        "path": _display_path(state, path),
        "mime_type": mime_type,
        "width": width,
        "height": height,
        "bytes": len(raw),
        "base64": base64.b64encode(raw).decode("ascii"),
    }


def handle_list_files(state: DaemonState, payload: dict[str, Any]) -> dict[str, Any]:
    raw_path = payload.get("path", ".")
    root = _resolve_workspace_path(state, raw_path, allow_root=True)
    if not root.is_dir():
        raise NotADirectoryError(f"Not a directory: {raw_path}")
    max_depth = max(1, int(payload.get("max_depth", 3)))
    max_entries = max(1, int(payload.get("max_entries", 200)))

    entries: list[dict[str, Any]] = []
    truncated = False
    base_depth = len(root.parts)

    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        depth = len(current.parts) - base_depth
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        if depth >= max_depth:
            dirnames[:] = []

        for name in sorted(filenames):
            if len(entries) >= max_entries:
                truncated = True
                break
            file_path = current / name
            rel = _display_path(state, file_path)
            try:
                size = file_path.stat().st_size
            except OSError:
                size = None
            entries.append({"path": rel, "size": size})
        if truncated:
            break

    return {"root": _display_path(state, root), "entries": entries, "truncated": truncated}


def handle_grep_files(state: DaemonState, payload: dict[str, Any]) -> dict[str, Any]:
    pattern = payload.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("pattern must be a non-empty string")
    raw_path = payload.get("path", ".")
    root = _resolve_workspace_path(state, raw_path, allow_root=True)
    if _is_under_readonly_data(state, root):
        raise PermissionError(f"Refusing to grep inside read-only data directory: {raw_path}")
    max_matches = max(1, int(payload.get("max_matches", 100)))
    regex = re.compile(pattern)
    deadline = time.monotonic() + 20.0

    matches: list[dict[str, Any]] = []
    truncated = False

    def search_file(file_path: Path) -> None:
        nonlocal truncated
        if time.monotonic() >= deadline:
            truncated = True
            return
        try:
            if file_path.stat().st_size > 2 * 1024 * 1024:
                return
            data = file_path.read_bytes()
            if b"\x00" in data[:4096]:
                return
            text = data.decode("utf-8", errors="replace")
        except OSError:
            return
        rel = _display_path(state, file_path)
        for line_no, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                matches.append({"path": rel, "line": line_no, "text": line[:300]})
                if len(matches) >= max_matches:
                    truncated = True
                    return

    if root.is_file():
        search_file(root)
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            if time.monotonic() >= deadline:
                truncated = True
                break
            current = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and d != "data")
            for name in sorted(filenames):
                search_file(current / name)
                if truncated:
                    break
            if truncated:
                break

    return {"pattern": pattern, "matches": matches, "truncated": truncated}


ROUTES = {
    "/exec": handle_exec,
    "/read_file": handle_read_file,
    "/edit_file": handle_edit_file,
    "/write_file": handle_write_file,
    "/read_image": handle_read_image,
    "/list_files": handle_list_files,
    "/grep_files": handle_grep_files,
}


def make_handler(state: DaemonState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            # Keep container stdout clean for startup readiness diagnostics.
            return

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _authorized(self) -> bool:
            return self.headers.get("X-Auth-Token", "") == state.auth_token

        def do_GET(self) -> None:
            if not self._authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            if self.path == "/health":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "pid": os.getpid(), "workspace": str(state.workspace)},
                )
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown route: {self.path}"})

        def do_POST(self) -> None:
            if not self._authorized():
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except json.JSONDecodeError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"invalid json: {exc}"})
                return

            if self.path == "/kill_all":
                self._send_json(HTTPStatus.OK, {"killed": state.kill_all()})
                return

            fn = ROUTES.get(self.path)
            if fn is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown route: {self.path}"})
                return

            try:
                result = fn(state, payload)
                self._send_json(HTTPStatus.OK, result)
            except (ValueError, KeyError, FileNotFoundError, NotADirectoryError, PermissionError, re.error) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"{type(exc).__name__}: {exc}"})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Persistent Agent workspace HTTP daemon")
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()

    token = os.environ.get("PERSISTENT_AGENT_TOKEN", "")
    if not token:
        raise RuntimeError("PERSISTENT_AGENT_TOKEN environment variable is required")

    state = DaemonState(workspace=args.workspace, auth_token=token)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))

    def shutdown_handler(signum: int, frame: Any) -> None:
        state.kill_all()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown_handler)
    signal.signal(signal.SIGINT, shutdown_handler)

    print(json.dumps({"ready": True, "host": args.host, "port": args.port, "pid": os.getpid()}), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
