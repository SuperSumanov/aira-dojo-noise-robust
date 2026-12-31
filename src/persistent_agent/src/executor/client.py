"""HTTP client for talking to the workspace execution daemon (bypasses HTTP proxies)."""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from typing import Any


class ExecutorError(RuntimeError):
    """Raised when the workspace execution daemon rejects or fails a request."""


class ExecutorClient:
    """Thin client over localhost HTTP with explicit proxy bypass."""

    def __init__(self, base_url: str, auth_token: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.auth_token = auth_token
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _request(
        self,
        method: str,
        route: str,
        payload: dict[str, Any] | None = None,
        timeout_s: float = 30.0,
    ) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"X-Auth-Token": self.auth_token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{self.base_url}{route}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with self._opener.open(req, timeout=timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                err_msg = json.loads(body).get("error", body)
            except json.JSONDecodeError:
                err_msg = body
            raise ExecutorError(f"{route} failed ({exc.code}): {err_msg}") from exc
        except urllib.error.URLError as exc:
            raise ExecutorError(f"{route} connection error: {exc.reason}") from exc
        except TimeoutError as exc:
            raise ExecutorError(f"{route} timed out after {timeout_s:.1f}s") from exc
        except (http.client.HTTPException, OSError) as exc:
            raise ExecutorError(f"{route} transport error: {exc}") from exc

    def health(self, timeout_s: float = 5.0) -> dict[str, Any]:
        return self._request("GET", "/health", timeout_s=timeout_s)

    def exec(self, command: str, timeout_s: float = 120.0) -> dict[str, Any]:
        # Give the HTTP socket extra margin above the subprocess timeout so the daemon
        # always returns a structured timed_out receipt instead of dropping the socket.
        return self._request(
            "POST",
            "/exec",
            {"command": command, "timeout_s": timeout_s},
            timeout_s=timeout_s + 30.0,
        )

    def read_file(
        self,
        path: str,
        start_line: int = 1,
        end_line: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"path": path, "start_line": start_line}
        if end_line is not None:
            payload["end_line"] = end_line
        return self._request("POST", "/read_file", payload)

    def edit_file(self, path: str, old_str: str, new_str: str) -> dict[str, Any]:
        return self._request(
            "POST",
            "/edit_file",
            {"path": path, "old_str": old_str, "new_str": new_str},
        )

    def write_file(self, path: str, content: str) -> dict[str, Any]:
        return self._request("POST", "/write_file", {"path": path, "content": content})

    def read_image(self, path: str) -> dict[str, Any]:
        return self._request("POST", "/read_image", {"path": path}, timeout_s=30.0)

    def list_files(
        self,
        path: str = ".",
        max_depth: int = 3,
        max_entries: int = 200,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/list_files",
            {"path": path, "max_depth": max_depth, "max_entries": max_entries},
        )

    def grep_files(
        self,
        pattern: str,
        path: str = ".",
        max_matches: int = 100,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/grep_files",
            {"pattern": pattern, "path": path, "max_matches": max_matches},
        )

    def kill_all(self) -> dict[str, Any]:
        return self._request("POST", "/kill_all", {}, timeout_s=15.0)
