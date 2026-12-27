"""Trusted HTTP grading service for sessions running on a different node."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO

from .config import SessionConfig
from .evaluation import HostGrader

log = logging.getLogger(__name__)

DEFAULT_MAX_SUBMISSION_BYTES = 512 * 1024 * 1024
READ_CHUNK_BYTES = 64 * 1024


class GraderService:
    """Thin thread-safe wrapper around HostGrader with audit logging."""

    def __init__(
        self,
        grader: HostGrader,
        *,
        max_submission_bytes: int = DEFAULT_MAX_SUBMISSION_BYTES,
        audit_log: Path | None = None,
    ) -> None:
        self.grader = grader
        self.max_submission_bytes = max_submission_bytes
        self.audit_log = Path(audit_log).resolve() if audit_log else None
        self._grade_lock = threading.Lock()
        self._audit_lock = threading.Lock()
        if self.audit_log is not None:
            self.audit_log.parent.mkdir(parents=True, exist_ok=True)

    def metadata(self) -> dict[str, Any]:
        return {
            "ok": True,
            "competition_id": self.grader.competition.id,
            "task_description": self.grader.task_description,
            "lower_is_better": self.grader.lower_is_better,
            "warmup_enabled": bool(getattr(self.grader, "warmup_enabled", False)),
            "metric": getattr(self.grader, "metric", ""),
        }

    def _append_audit(self, record: dict[str, Any]) -> None:
        if self.audit_log is None:
            return
        with self._audit_lock:
            with self.audit_log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
                stream.flush()

    def grade(
        self,
        *,
        competition_id: str,
        exec_ok: bool,
        submission_name: str,
        content_length: int,
        body: BinaryIO,
        episode_id: int | None = None,
        remote_addr: str | None = None,
    ) -> dict[str, Any]:
        if competition_id != self.grader.competition.id:
            raise ValueError(
                f"Grader serves {self.grader.competition.id!r}, not {competition_id!r}"
            )
        if content_length < 0 or content_length > self.max_submission_bytes:
            raise ValueError(
                f"Submission size {content_length} exceeds limit {self.max_submission_bytes}"
            )

        safe_name = Path(submission_name or "submission.csv").name
        if safe_name != submission_name or not safe_name.lower().endswith(".csv"):
            raise ValueError(f"Invalid submission filename: {submission_name!r}")

        started = time.monotonic()
        digest = hashlib.sha256()
        with tempfile.TemporaryDirectory(prefix="persistent_agent_grade_") as tmp:
            tmp_path = Path(tmp)
            submission_path = tmp_path / safe_name
            remaining = content_length
            received = 0
            if remaining:
                with submission_path.open("wb") as output:
                    while remaining:
                        chunk = body.read(min(READ_CHUNK_BYTES, remaining))
                        if not chunk:
                            raise ValueError("Request body ended before Content-Length")
                        output.write(chunk)
                        digest.update(chunk)
                        received += len(chunk)
                        remaining -= len(chunk)

            with self._grade_lock:
                result = self.grader.grade(
                    submission_path=submission_path,
                    results_output_dir=tmp_path / "results",
                    exec_ok=exec_ok,
                )

            duration_s = round(time.monotonic() - started, 3)
            result_payload = asdict(result)
            report = result_payload.get("report")
            if isinstance(report, dict):
                report = dict(report)
                if report:
                    report["submission_path"] = safe_name
                result_payload["report"] = report

            audit_record = {
                "timestamp": time.time(),
                "remote_addr": remote_addr,
                "episode_id": episode_id,
                "competition_id": competition_id,
                "exec_ok": exec_ok,
                "submission_name": safe_name,
                "submission_bytes": received,
                "submission_sha256": digest.hexdigest(),
                "valid_submission": result.valid_submission,
                "warmup_score": result.warmup_score,
                "test_score": result.test_score,
                "duration_s": duration_s,
            }
            self._append_audit(audit_record)
            log.info(
                "Graded episode=%s from=%s: bytes=%d valid=%s warmup=%s test=%s duration=%.2fs",
                episode_id,
                remote_addr,
                received,
                result.valid_submission,
                result.warmup_score,
                result.test_score,
                duration_s,
            )
            return {
                "ok": True,
                "result": result_payload,
                "server_duration_s": duration_s,
            }


def make_handler(service: GraderService, api_key: str):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug(fmt, *args)

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _authorized(self) -> bool:
            supplied = self.headers.get("X-Auth-Token", "")
            return bool(api_key) and hmac.compare_digest(supplied, api_key)

        def _reject_unauthorized(self) -> None:
            self.close_connection = True
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})

        def do_GET(self) -> None:
            if not self._authorized():
                self._reject_unauthorized()
                return
            if self.path == "/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "pid": os.getpid(),
                        "competition_id": service.grader.competition.id,
                    },
                )
                return
            if self.path == "/v1/metadata":
                self._send_json(HTTPStatus.OK, service.metadata())
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown route: {self.path}"})

        def do_POST(self) -> None:
            if not self._authorized():
                self._reject_unauthorized()
                return
            if self.path != "/v1/grade":
                self.close_connection = True
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown route: {self.path}"})
                return

            try:
                content_length = int(self.headers.get("Content-Length", "-1"))
                if content_length < 0:
                    raise ValueError("Content-Length header is required")
                raw_exec_ok = self.headers.get("X-Persistent-Exec-Ok", "").strip().lower()
                if raw_exec_ok not in {"true", "false"}:
                    raise ValueError("X-Persistent-Exec-Ok must be 'true' or 'false'")
                raw_episode = self.headers.get("X-Persistent-Episode-Id")
                episode_id = int(raw_episode) if raw_episode is not None else None
                response = service.grade(
                    competition_id=self.headers.get("X-Persistent-Competition-Id", ""),
                    exec_ok=raw_exec_ok == "true",
                    submission_name=self.headers.get("X-Persistent-Submission-Name", "submission.csv"),
                    content_length=content_length,
                    body=self.rfile,
                    episode_id=episode_id,
                    remote_addr=self.client_address[0] if self.client_address else None,
                )
                self._send_json(HTTPStatus.OK, response)
            except (ValueError, TypeError) as exc:
                self.close_connection = True
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"{type(exc).__name__}: {exc}"})
            except Exception as exc:
                log.exception("Grading request failed")
                self.close_connection = True
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"{type(exc).__name__}: {exc}"},
                )

    return Handler


def build_server(host: str, port: int, service: GraderService, api_key: str) -> ThreadingHTTPServer:
    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    return Server((host, port), make_handler(service, api_key))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the trusted persistent-agent grading service.")
    parser.add_argument("--config", type=Path, help="Optional SessionConfig JSON for task paths.")
    parser.add_argument("--competition-id", type=str)
    parser.add_argument("--mlebench-data-dir", type=str)
    parser.add_argument("--warmup-dir", type=str)
    parser.add_argument("--host", type=str, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--api-key", type=str, help="Defaults to PERSISTENT_AGENT_GRADER_KEY.")
    parser.add_argument(
        "--max-submission-bytes",
        type=int,
        default=DEFAULT_MAX_SUBMISSION_BYTES,
    )
    parser.add_argument("--audit-log", type=Path, help="Optional JSONL audit log path.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = (
        SessionConfig.from_dict(json.loads(args.config.read_text(encoding="utf-8")))
        if args.config is not None
        else SessionConfig()
    )
    for attr in ("competition_id", "mlebench_data_dir", "warmup_dir"):
        value = getattr(args, attr)
        if value is not None:
            setattr(cfg, attr, value)

    api_key = args.api_key or os.environ.get("PERSISTENT_AGENT_GRADER_KEY", "")
    if not api_key:
        raise RuntimeError(
            "A grading service token is required; set PERSISTENT_AGENT_GRADER_KEY or pass --api-key"
        )

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    grader = HostGrader(cfg)
    service = GraderService(
        grader,
        max_submission_bytes=args.max_submission_bytes,
        audit_log=args.audit_log,
    )
    server = build_server(args.host, args.port, service, api_key)
    host, port = server.server_address[:2]
    log.info(
        "Grader service listening on http://%s:%s for competition=%s warmup=%s",
        host,
        port,
        cfg.competition_id,
        cfg.warmup_dir or "(none)",
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
