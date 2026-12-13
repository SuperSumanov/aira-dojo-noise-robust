import pytest

from src.mle_policy.src.data.old_opsd.build_dataset import candidates

@pytest.mark.parametrize("maximize", [True, False])
def test_candidates_include_resolved_suffixes_and_strictly_better_children(maximize):

    baseline, improved = (0.2, 0.8) if maximize else (0.8, 0.2)
    specifications = [
        (1, "draft", [], True, None),
        (2, "debug", [1], True, None),
        (3, "debug", [2], False, baseline),
        (4, "improve", [3], False, improved),
        (5, "improve", [3], False, baseline),
        (6, "draft", [], True, None),
    ]
    nodes = [{
        "step": step, "id": str(step), "operators_used": [operator], "operators_metrics": [{}],
        "parents": parents, "is_buggy": buggy, "metric": metric, "metric_maximize": maximize,
    } for step, operator, parents, buggy, metric in specifications]
    selected = candidates(nodes)
    assert [(stage, target.steps, donor.steps) for stage, target, donor in selected] == [
        ("debug", (1, 2, 3), (1, 2, 3)),
        ("debug", (2, 3), (2, 3)),
        ("improve", (1, 2, 3), (4,)),
        ("improve", (2, 3), (4,)),
        ("improve", (3,), (4,)),
    ]
    nodes.append({
        "step": 7, "id": "7", "operators_used": ["debug"], "operators_metrics": [{}],
        "parents": [1], "is_buggy": True,
    })
    with pytest.raises(ValueError, match="Branching debug chain"):
        candidates(nodes)

