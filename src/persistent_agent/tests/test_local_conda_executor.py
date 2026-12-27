"""Tests for the node-local conda execution backend."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from persistent_agent.src.executor import LocalCondaExecutor
from persistent_agent.src.executor.client import ExecutorError


def test_local_conda_executor_uses_interpreter_and_maps_public_data(tmp_path: Path):
    public = tmp_path / "public"
    public.mkdir()
    (public / "train.csv").write_text("id,y\n1,0\n", encoding="utf-8")
    work = tmp_path / "work"

    with LocalCondaExecutor(
        working_dir=work,
        public_data_dir=public,
        python_executable=sys.executable,
        extra_env={"HF_HUB_OFFLINE": "0"},
    ) as client:
        assert (work / "data").is_symlink()
        assert (work / "data").resolve() == public.resolve()

        res = client.exec(
            "python -c 'import sys; print(sys.executable); print(\"OFFLINE=\" + __import__(\"os\").environ[\"HF_HUB_OFFLINE\"])'"
        )
        assert res["exit_code"] == 0
        lines = res["stdout"].strip().splitlines()
        assert Path(lines[0]).resolve() == Path(sys.executable).resolve()
        assert lines[1] == "OFFLINE=0"

        home = client.exec("printf '%s' \"$HOME\"")
        assert Path(home["stdout"]).resolve() == (work / ".home").resolve()

        read = client.read_file("data/train.csv")
        assert read["path"] == "data/train.csv"
        assert "1,0" in read["content"]

        with pytest.raises(ExecutorError, match="read-only"):
            client.write_file("data/train.csv", "changed")
        with pytest.raises(ExecutorError, match="read-only"):
            client.write_file("/workspace/data/new.csv", "changed")


def test_local_conda_executor_preserves_launcher_gpu_mask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    public = tmp_path / "public"
    public.mkdir()
    work = tmp_path / "work"
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "2")
    monkeypatch.setenv("CUDA_DEVICE_ORDER", "PCI_BUS_ID")

    with LocalCondaExecutor(
        working_dir=work,
        public_data_dir=public,
        python_executable=sys.executable,
    ) as client:
        res = client.exec("printf '%s|%s' \"$CUDA_VISIBLE_DEVICES\" \"$CUDA_DEVICE_ORDER\"")
        assert res["stdout"] == "2|PCI_BUS_ID"

    conflicting = LocalCondaExecutor(
        working_dir=tmp_path / "work_conflict",
        public_data_dir=public,
        python_executable=sys.executable,
        extra_env={"CUDA_VISIBLE_DEVICES": "0"},
    )
    with pytest.raises(ValueError, match="cannot override launcher-assigned CUDA_VISIBLE_DEVICES"):
        conflicting.start()
