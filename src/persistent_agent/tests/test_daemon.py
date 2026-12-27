"""Unit tests for the workspace HTTP execution daemon and client."""

from __future__ import annotations

import base64
import io
import os
import time
from pathlib import Path

import pytest
from PIL import Image

from persistent_agent.src.executor import ExecutorClient, LocalDaemonExecutor
from persistent_agent.src.executor.client import ExecutorError


@pytest.fixture
def daemon_client(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "data").mkdir()
    (work / "data" / "train.csv").write_text("id,y\n1,0\n", encoding="utf-8")
    with LocalDaemonExecutor(working_dir=work) as client:
        yield client, work


def test_health_and_auth_rejected(daemon_client):
    client, work = daemon_client
    info = client.health()
    assert info["ok"] is True
    assert Path(info["workspace"]) == work.resolve()

    bad_client = ExecutorClient(client.base_url, auth_token="wrong-token")
    with pytest.raises(ExecutorError, match="401"):
        bad_client.health()


def test_exec_normal_and_timeout_kills_process_group(daemon_client):
    client, work = daemon_client
    res = client.exec("echo hello && echo err >&2")
    assert res["exit_code"] == 0
    assert res["timed_out"] is False
    assert "hello" in res["stdout"]
    assert "err" in res["stderr"]

    # Spawn a grandchild process and verify timeout kills the entire process group.
    marker = work / "grandchild.pid"
    res = client.exec(
        f"python3 -c 'import os, time; open(\"{marker}\", \"w\").write(str(os.getpid())); time.sleep(60)' & wait",
        timeout_s=1.0,
    )
    assert res["timed_out"] is True
    assert marker.is_file()
    child_pid = int(marker.read_text().strip())
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)


def test_file_tools_and_safety_boundaries(daemon_client):
    client, work = daemon_client

    client.write_file("src/model.py", "def f(x):\n    return x + 1\n\ndef g(x):\n    return x + 1\n")
    read = client.read_file("src/model.py", start_line=1, end_line=3)
    assert read["total_lines"] == 5
    assert "1: def f(x):" in read["content"]
    assert "4:" not in read["content"]

    # Non-unique match should fail.
    with pytest.raises(ExecutorError, match="matched 2 times"):
        client.edit_file("src/model.py", "return x + 1", "return x + 2")

    # Unique match succeeds.
    client.edit_file("src/model.py", "def f(x):\n    return x + 1", "def f(x):\n    return x * 2")
    assert "return x * 2" in (work / "src/model.py").read_text(encoding="utf-8")

    # Path traversal and writing into data/ must fail.
    with pytest.raises(ExecutorError, match="escapes workspace"):
        client.write_file("../escape.txt", "nope")
    with pytest.raises(ExecutorError, match="escapes workspace"):
        client.read_file("../escape.txt")
    with pytest.raises(ExecutorError, match="read-only"):
        client.write_file("data/train.csv", "hacked")


def test_read_image_and_resize(daemon_client):
    client, work = daemon_client
    img_path = work / "plot.png"
    Image.new("RGB", (2000, 1000), color=(40, 120, 200)).save(img_path, format="PNG")

    res = client.read_image("plot.png")
    assert res["mime_type"] == "image/png"
    assert res["width"] == 1280
    assert res["height"] == 640
    decoded = base64.b64decode(res["base64"])
    with Image.open(io.BytesIO(decoded)) as out_img:
        assert out_img.size == (1280, 640)


def test_readonly_list_and_grep_for_analysis_agent(daemon_client):
    client, _ = daemon_client
    client.write_file("solution.py", "import numpy as np\nCV_SCORE = 0.72\n")
    client.write_file("utils/metrics.py", "def jaccard(a, b):\n    return 0.5\n")

    listed = client.list_files()
    paths = {e["path"] for e in listed["entries"]}
    assert "solution.py" in paths
    assert "utils/metrics.py" in paths

    hits = client.grep_files(r"CV_SCORE|jaccard")
    hit_paths = {m["path"] for m in hits["matches"]}
    assert hit_paths == {"solution.py", "utils/metrics.py"}
