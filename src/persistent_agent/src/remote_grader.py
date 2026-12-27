"""HTTP client for a grading service hosted on another node."""

from __future__ import annotations

import http.client
import json
import logging
import re
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlsplit

from .config import SessionConfig
from .evaluation import GradeResult

log = logging.getLogger(__name__)


class RemoteGraderError(RuntimeError):
    """Raised when the remote grading service is unavailable or rejects a request."""


class RemoteGrader:
    """Drop-in grader implementation that uploads submissions to an external HTTP service."""

    def __init__(
        self,
        cfg: SessionConfig,
        *,
        public_data_dir: Path | None = None,
    ) -> None:
        if not cfg.grader_url:
            raise ValueError(
                "grader_url is required for the remote grader; set --grader-url or "
                "PERSISTENT_AGENT_GRADER_URL"
            )
        if not cfg.grader_api_key:
            raise ValueError(
                "grader_api_key is required for the remote grader; set --grader-api-key or "
                "PERSISTENT_AGENT_GRADER_KEY"
            )

        self.cfg = cfg
        self.url = cfg.grader_url.rstrip("/")
        parsed = urlsplit(self.url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError(f"Unsupported grader URL: {cfg.grader_url!r}")
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")

        self.public_data_dir = Path(public_data_dir).resolve() if public_data_dir else None
        if self.public_data_dir is not None and not self.public_data_dir.is_dir():
            raise FileNotFoundError(f"Public data directory not found: {self.public_data_dir}")

        metadata = self._request_json("GET", "/v1/metadata", timeout_s=min(30.0, cfg.grader_timeout_s))
        remote_competition = str(metadata.get("competition_id", ""))
        if remote_competition != cfg.competition_id:
            raise RemoteGraderError(
                f"Remote grader serves {remote_competition!r}, but this session requested "
                f"{cfg.competition_id!r}"
            )

        self.competition_id = remote_competition
        self.task_description = str(metadata.get("task_description") or "")
        self.lower_is_better = bool(metadata.get("lower_is_better", False))
        self.warmup_enabled = bool(metadata.get("warmup_enabled", False))
        self.metric = str(metadata.get("metric") or "")

    def _route(self, route: str) -> str:
        return f"{self._base_path}{route}"

    def _connection(self, timeout_s: float) -> http.client.HTTPConnection:
        if self._scheme == "https":
            return http.client.HTTPSConnection(self._host, self._port, timeout=timeout_s)
        return http.client.HTTPConnection(self._host, self._port, timeout=timeout_s)

    def _decode_response(self, response: http.client.HTTPResponse, route: str) -> dict[str, Any]:
        raw = response.read()
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RemoteGraderError(
                f"{route} returned invalid JSON (HTTP {response.status}): "
                f"{raw[:500]!r}"
            ) from exc
        if response.status >= 400:
            message = payload.get("error", payload) if isinstance(payload, dict) else payload
            raise RemoteGraderError(f"{route} failed (HTTP {response.status}): {message}")
        if not isinstance(payload, dict):
            raise RemoteGraderError(f"{route} returned an unexpected payload: {type(payload).__name__}")
        return payload

    def _request_json(
        self,
        method: str,
        route: str,
        *,
        timeout_s: float,
    ) -> dict[str, Any]:
        headers = {
            "X-Auth-Token": self.cfg.grader_api_key,
            "Accept": "application/json",
        }
        conn = self._connection(timeout_s)
        try:
            conn.request(method, self._route(route), headers=headers)
            response = conn.getresponse()
            payload = self._decode_response(response, route)
        except (OSError, http.client.HTTPException) as exc:
            raise RemoteGraderError(f"{route} connection error: {exc}") from exc
        finally:
            conn.close()
        if not payload.get("ok", True):
            raise RemoteGraderError(f"{route} reported failure: {payload}")
        return payload

    def health(self, timeout_s: float = 5.0) -> dict[str, Any]:
        return self._request_json("GET", "/health", timeout_s=timeout_s)

    def _upload_submission(
        self,
        *,
        body: bytes | BinaryIO,
        content_length: int,
        headers: dict[str, str],
        timeout_s: float,
    ) -> dict[str, Any]:
        route = "/v1/grade"
        request_headers = {
            **headers,
            "X-Auth-Token": self.cfg.grader_api_key,
            "Content-Type": "application/octet-stream",
            "Content-Length": str(content_length),
            "Accept": "application/json",
        }
        conn = self._connection(timeout_s)
        try:
            conn.request("POST", self._route(route), body=body, headers=request_headers)
            response = conn.getresponse()
            payload = self._decode_response(response, route)
        except (OSError, http.client.HTTPException) as exc:
            raise RemoteGraderError(f"{route} connection error: {exc}") from exc
        finally:
            conn.close()
        if not payload.get("ok", True):
            raise RemoteGraderError(f"{route} reported failure: {payload}")
        return payload

    def grade(
        self,
        *,
        submission_path: Path,
        results_output_dir: Path,
        exec_ok: bool,
    ) -> GradeResult:
        results_output_dir.mkdir(parents=True, exist_ok=True)
        submission_path = Path(submission_path)
        has_submission = bool(exec_ok and submission_path.is_file())
        headers = {
            "X-Persistent-Competition-Id": self.competition_id,
            "X-Persistent-Exec-Ok": "true" if exec_ok else "false",
            "X-Persistent-Submission-Name": submission_path.name if has_submission else "submission.csv",
        }
        episode_match = re.fullmatch(r"ep_(\d+)", results_output_dir.name)
        if episode_match:
            headers["X-Persistent-Episode-Id"] = str(int(episode_match.group(1)))

        if has_submission:
            size = submission_path.stat().st_size
            if size > self.cfg.grader_max_submission_bytes:
                raise RemoteGraderError(
                    f"Submission is too large for the grader service ({size} bytes > "
                    f"{self.cfg.grader_max_submission_bytes})"
                )
            with submission_path.open("rb") as stream:
                payload = self._upload_submission(
                    body=stream,
                    content_length=size,
                    headers=headers,
                    timeout_s=self.cfg.grader_timeout_s,
                )
        else:
            payload = self._upload_submission(
                body=b"",
                content_length=0,
                headers=headers,
                timeout_s=self.cfg.grader_timeout_s,
            )

        result_payload = payload.get("result")
        if not isinstance(result_payload, dict):
            raise RemoteGraderError("/v1/grade response is missing a result object")
        result = GradeResult.from_dict(result_payload)

        if result.report:
            (results_output_dir / "grading_report.json").write_text(
                json.dumps(result.report, indent=2, ensure_ascii=False, allow_nan=False),
                encoding="utf-8",
            )
        if self.warmup_enabled and result.warmup_feedback:
            (results_output_dir / "warmup_report.json").write_text(
                json.dumps(result.warmup_feedback, indent=2, ensure_ascii=False, allow_nan=False),
                encoding="utf-8",
            )

        log.info(
            "Remote grading complete: valid=%s test=%s warmup=%s server_duration=%.2fs",
            result.valid_submission,
            result.test_score,
            result.warmup_score,
            float(payload.get("server_duration_s") or 0.0),
        )
        return result
