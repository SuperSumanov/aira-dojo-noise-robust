"""Run with python -B smoke.py. No runtime integration or private data."""
from native_bridge import (behavior, compact_collision, lineage, project, sample,
                           trigger_info, views)


def smoke():
    native = project(**sample(False))
    linked = project(**sample(True))
    assert native["counts"] == {"linked": 3, "missing": 7, "tail": 0}
    assert linked["counts"] == {"linked": 9, "missing": 0, "tail": 1}
    assert all(r["submission_id"] is None for r in native["calls"] if r["trainable"])
    assert all(not r["trainable"] for r in linked["calls"] if r["call_type"] == "analysis")
    assert [s["episode_id"] for s in linked["submissions"]] == [1, 1, 1, 2, 3]
    assert [r["submit_action_tokens"] for r in linked["submissions"]] == [None, 0, None, None, 0]
    assert all(r["loss_mask"] is None and r["consumed"] is None for r in linked["calls"])
    assert linked["calls"][-1]["reason"] == "no_submission_yet"
    assert linked["submissions"][2]["derived_from"] == "v0"
    assert linked["submissions"][2]["git_parent"] == "v2"
    states = views()
    assert set(states) == {"never", "lost", "summary", "direct", "unknown"}
    assert len({(x["time"], x["time_left"], x["current"], tuple(x["writable"]))
                for x in states.values()}) == 1
    assert states["never"]["first_delivery"] is None
    assert states["summary"]["delivered_at"] == states["lost"]["delivered_at"] == 2
    assert behavior("summary")["input"] == {"category": "zero_division"}
    assert behavior("lost")["input"] == behavior("unknown")["input"] == {}
    recovery = behavior("lost", recheck=True, budget=1)
    assert recovery["input"] == behavior("direct")["input"] and recovery["spent"] == 1
    assert trigger_info("lost", source_proven=False)["reason"] == "unknown_source"
    files, origins = lineage()
    assert files["v3"] == files["v0"] and origins["v3"]["git_parent"] == "v2"
    (a, x), (b, y) = compact_collision()
    assert a[0] != b[0] and a[1:] == b[1:] and x == y
    assert len(x["history"]) == 15 and len(x["recent"]) == 5
    print("native", native["counts"], "supplemented", linked["counts"])
    print("input states", sorted(states), "collision confirmed")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("smoke tests require assertions")
    smoke()
