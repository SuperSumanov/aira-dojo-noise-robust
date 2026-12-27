"""Singularity container lifecycle manager for the workspace execution daemon."""

from __future__ import annotations

import atexit
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from .client import ExecutorClient, ExecutorError

log = logging.getLogger(__name__)

_DAEMON_SCRIPT = Path(__file__).resolve().with_name("daemon.py")
_SINGULARITY_ENV_TO_CLEAR = {
    "SINGULARITY_BIND",
    "SINGULARITY_BINDPATH",
    "SINGULARITY_HOME",
    "SINGULARITY_OVERLAY",
    "SINGULARITY_WORKDIR",
}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _process_start_ticks(pid: int) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return int(stat.rsplit(")", 1)[1].split()[19])
    except (FileNotFoundError, IndexError, ValueError, OSError):
        return None


def _publish_container_identity(pid: int | None) -> None:
    """Record container PID in DOJO_WORKER_IDENTITY_PATH if launched by srun_pool / local_gpu_pool."""
    identity_path = os.environ.get("DOJO_WORKER_IDENTITY_PATH", "")
    if not identity_path:
        return
    path = Path(identity_path)
    try:
        identity = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return

    if pid is None:
        identity.update(
            {
                "container_pid": None,
                "container_pgid": None,
                "container_process_start_ticks": None,
            }
        )
    else:
        try:
            pgid = os.getpgid(pid)
        except ProcessLookupError:
            pgid = None
        identity.update(
            {
                "container_pid": pid,
                "container_pgid": pgid,
                "container_process_start_ticks": _process_start_ticks(pid),
            }
        )
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(identity, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _terminate_process_group(proc: subprocess.Popen[bytes], grace_s: float = 5.0) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5.0)


class _ManagedDaemonBase:
    """Shared lifecycle (start, health wait, context manager, cleanup) for managed daemons."""

    def __init__(self, working_dir: Path, startup_timeout_s: float = 60.0) -> None:
        self.working_dir = Path(working_dir).resolve()
        self.working_dir.mkdir(parents=True, exist_ok=True)
        self.startup_timeout_s = startup_timeout_s
        self.port = _find_free_port()
        self.token = secrets.token_hex(24)
        self.proc: subprocess.Popen[bytes] | None = None
        self.client = ExecutorClient(f"http://127.0.0.1:{self.port}", self.token)
        self._closed = False
        atexit.register(self.close)

    def _build_command_and_env(self) -> tuple[list[str], dict[str, str]]:
        raise NotImplementedError

    def start(self) -> ExecutorClient:
        cmd, env = self._build_command_and_env()
        log.info("Starting workspace daemon on 127.0.0.1:%d (workdir=%s)", self.port, self.working_dir)
        self.proc = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        _publish_container_identity(self.proc.pid)

        deadline = time.monotonic() + self.startup_timeout_s
        last_error = ""
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                output = self.proc.stdout.read().decode("utf-8", errors="replace") if self.proc.stdout else ""
                raise RuntimeError(
                    f"Workspace daemon exited early (rc={self.proc.returncode}):\n{output[-4000:]}"
                )
            try:
                info = self.client.health(timeout_s=2.0)
                if info.get("ok"):
                    return self.client
            except ExecutorError as exc:
                last_error = str(exc)
            time.sleep(0.2)

        self.close()
        raise TimeoutError(
            f"Workspace daemon did not become ready within {self.startup_timeout_s}s: {last_error}"
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.proc is None:
            return
        try:
            self.client.kill_all()
        except ExecutorError:
            pass
        _terminate_process_group(self.proc)
        if self.proc.stdout is not None:
            self.proc.stdout.close()
        self.proc = None
        _publish_container_identity(None)

    def __enter__(self) -> ExecutorClient:
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class SingularityExecutor(_ManagedDaemonBase):
    """Runs exec_daemon.py inside a Singularity GPU container with read-only data bind."""

    def __init__(
        self,
        *,
        working_dir: Path,
        public_data_dir: Path,
        superimage_dir: Path,
        superimage_version: str = "2026-07-macos-v1",
        read_only_overlays: Sequence[Path] = (),
        read_only_binds: Mapping[str, str] | None = None,
        extra_env: Mapping[str, str] | None = None,
        startup_timeout_s: float = 90.0,
    ) -> None:
        super().__init__(working_dir=working_dir, startup_timeout_s=startup_timeout_s)
        self.public_data_dir = Path(public_data_dir).resolve()
        if not self.public_data_dir.is_dir():
            raise FileNotFoundError(f"Public data directory not found: {self.public_data_dir}")

        self.image_path = (
            Path(superimage_dir).expanduser() / f"superimage.root.{superimage_version}.sif"
        ).resolve()
        if not self.image_path.is_file():
            raise FileNotFoundError(f"Singularity image not found: {self.image_path}")

        self.runtime_executable = shutil.which("singularity") or shutil.which("apptainer")
        if not self.runtime_executable:
            raise FileNotFoundError("Neither 'singularity' nor 'apptainer' was found in PATH")

        self.read_only_overlays = [Path(p).expanduser().resolve() for p in read_only_overlays]
        self.read_only_binds = dict(read_only_binds or {})
        self.extra_env = dict(extra_env or {})

    def _build_command_and_env(self) -> tuple[list[str], dict[str, str]]:
        # Ensure container-internal home/cache dirs exist under the writable workspace.
        (self.working_dir / ".home").mkdir(parents=True, exist_ok=True)
        (self.working_dir / ".local").mkdir(parents=True, exist_ok=True)

        container_env = {
            "HOME": "/workspace/.home",
            "PYTHONUSERBASE": "/workspace/.local",
            "PYTHONUNBUFFERED": "1",
            "WANDB_DISABLED": "1",
            "TQDM_DISABLE": "1",
            "HF_HUB_DISABLE_PROGRESS_BARS": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "TF_CPP_MIN_LOG_LEVEL": "3",
            "PERSISTENT_AGENT_TOKEN": self.token,
        }
        for gpu_var in ("CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER"):
            if gpu_var in os.environ:
                if gpu_var in self.extra_env and str(self.extra_env[gpu_var]) != os.environ[gpu_var]:
                    raise ValueError(
                        f"extra_env cannot override launcher-assigned {gpu_var}: "
                        f"configured {self.extra_env[gpu_var]!r}, assigned {os.environ[gpu_var]!r}"
                    )
                container_env[gpu_var] = os.environ[gpu_var]
        for proxy_var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            if os.environ.get(proxy_var):
                container_env[proxy_var] = os.environ[proxy_var]
        container_env.setdefault("no_proxy", "127.0.0.1,localhost")
        container_env.setdefault("NO_PROXY", "127.0.0.1,localhost")
        container_env.update(self.extra_env)
        for gpu_var in ("CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER"):
            if gpu_var in os.environ:
                container_env[gpu_var] = os.environ[gpu_var]

        cmd = [
            self.runtime_executable,
            "exec",
            "--containall",
            "--cleanenv",
            "--no-home",
            "--nv",
        ]
        for overlay in self.read_only_overlays:
            cmd.extend(["--overlay", f"{overlay}:ro"])

        cmd.extend(["--bind", f"{self.working_dir}:/workspace:rw"])
        cmd.extend(["--bind", f"{self.public_data_dir}:/workspace/data:ro"])
        cmd.extend(["--bind", f"{_DAEMON_SCRIPT}:/opt/persistent_agent/daemon.py:ro"])
        for src, dst in self.read_only_binds.items():
            src_path = Path(src).expanduser().resolve()
            if src_path.exists():
                cmd.extend(["--bind", f"{src_path}:{dst}:ro"])

        cmd.extend(["--pwd", "/workspace", str(self.image_path)])
        cmd.append("env")
        for key, value in container_env.items():
            cmd.append(f"{key}={value}")
        cmd.extend(
            [
                "python",
                "/opt/persistent_agent/daemon.py",
                "--workspace",
                "/workspace",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
            ]
        )

        host_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("SINGULARITYENV_") and k not in _SINGULARITY_ENV_TO_CLEAR
        }
        return cmd, host_env


class LocalDaemonExecutor(_ManagedDaemonBase):
    """Runs exec_daemon.py directly in a local subprocess."""

    def __init__(
        self,
        *,
        working_dir: Path,
        startup_timeout_s: float = 60.0,
        python_executable: str | Path | None = None,
        public_data_dir: Path | None = None,
        extra_env: Mapping[str, str] | None = None,
        isolate_home: bool = False,
    ) -> None:
        super().__init__(working_dir=working_dir, startup_timeout_s=startup_timeout_s)
        self.python_executable = Path(python_executable or sys.executable).expanduser().resolve()
        if not self.python_executable.is_file() or not os.access(self.python_executable, os.X_OK):
            raise FileNotFoundError(f"Local Python interpreter is not executable: {self.python_executable}")

        self.public_data_dir = Path(public_data_dir).expanduser().resolve() if public_data_dir else None
        if self.public_data_dir is not None and not self.public_data_dir.is_dir():
            raise FileNotFoundError(f"Public data directory not found: {self.public_data_dir}")

        self.extra_env = {str(k): str(v) for k, v in (extra_env or {}).items()}
        self.isolate_home = isolate_home

    def _ensure_public_data_link(self) -> None:
        if self.public_data_dir is None:
            return
        data_path = self.working_dir / "data"
        if data_path.is_symlink():
            if data_path.resolve() != self.public_data_dir:
                data_path.unlink()
                data_path.symlink_to(self.public_data_dir, target_is_directory=True)
        elif data_path.exists():
            if data_path.resolve() != self.public_data_dir:
                raise FileExistsError(
                    f"Workspace data path already exists and is not the requested public data link: {data_path}"
                )
        else:
            data_path.symlink_to(self.public_data_dir, target_is_directory=True)

    def _build_command_and_env(self) -> tuple[list[str], dict[str, str]]:
        env = dict(os.environ)
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        self._ensure_public_data_link()

        if self.isolate_home:
            home_dir = self.working_dir / ".home"
            cache_dir = home_dir / ".cache"
            (home_dir / ".local").mkdir(parents=True, exist_ok=True)
            cache_dir.mkdir(parents=True, exist_ok=True)
            env.update(
                {
                    "HOME": str(home_dir),
                    "PYTHONUSERBASE": str(self.working_dir / ".local"),
                    "XDG_CACHE_HOME": str(cache_dir),
                    "XDG_CONFIG_HOME": str(home_dir / ".config"),
                    "HF_HOME": str(cache_dir / "huggingface"),
                    "TORCH_HOME": str(cache_dir / "torch"),
                    "MPLCONFIGDIR": str(cache_dir / "matplotlib"),
                }
            )

        python_bin_dir = str(self.python_executable.parent)
        env["PATH"] = os.pathsep.join([python_bin_dir, env.get("PATH", "")])
        env["PERSISTENT_AGENT_TOKEN"] = self.token
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("WANDB_DISABLED", "1")
        env.setdefault("TQDM_DISABLE", "1")
        env.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        env.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        env.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")

        for gpu_var in ("CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER"):
            host_value = os.environ.get(gpu_var)
            configured_value = self.extra_env.get(gpu_var)
            if host_value is not None and configured_value is not None and configured_value != host_value:
                raise ValueError(
                    f"local_env cannot override launcher-assigned {gpu_var}: "
                    f"configured {configured_value!r}, assigned {host_value!r}"
                )
        env.update(self.extra_env)
        for gpu_var in ("CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER"):
            if gpu_var in os.environ:
                env[gpu_var] = os.environ[gpu_var]

        cmd = [
            str(self.python_executable),
            str(_DAEMON_SCRIPT),
            "--workspace",
            str(self.working_dir),
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
        ]
        return cmd, env


class LocalCondaExecutor(LocalDaemonExecutor):
    """Runs the workspace daemon with a node-local conda interpreter and no container."""

    def __init__(
        self,
        *,
        working_dir: Path,
        public_data_dir: Path,
        python_executable: str | Path,
        extra_env: Mapping[str, str] | None = None,
        startup_timeout_s: float = 60.0,
    ) -> None:
        super().__init__(
            working_dir=working_dir,
            startup_timeout_s=startup_timeout_s,
            python_executable=python_executable,
            public_data_dir=public_data_dir,
            extra_env=extra_env,
            isolate_home=True,
        )
