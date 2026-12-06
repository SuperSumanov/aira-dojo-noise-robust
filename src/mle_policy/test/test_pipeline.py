import datetime
import json

import pytest

from src.mle_policy.src.data import groupdata
from src.mle_policy.src.data.aggregate_groups import RunFilters, aggregate
from src.mle_policy.src.data.assign_splits import assign_dataset_splits, assign_splits
from src.mle_policy.src.data.build_batch_groups import build_batch
from src.mle_policy.src.data.operator_prompts import system_message
from src.mle_policy.src.data.to_grpo import to_grpo
from src.mle_policy.src.data.to_sft import to_sft


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def user_turn(row):
    """The user message of an SFT row: turn 0 is the operator's system message."""
    assert [message["role"] for message in row["messages"]] == ["system", "user", "assistant"]
    return row["messages"][1]["content"]


def test_groups_never_cross_batches(tmp_path, node_builder, run_writer):
    # Same prompt in two different batches: the grouping must keep them apart.
    for batch in ("batch-one", "batch-two"):
        run_writer(
            tmp_path / batch,
            "run-a",
            [node_builder(1, calls=[("draft", "same prompt", "solution")], buggy=False, score=0.6)],
        )
    build_batch(tmp_path / "batch-one", tmp_path / "out" / "one", verbose=False)
    build_batch(tmp_path / "batch-two", tmp_path / "out" / "two", verbose=False)
    one = read_jsonl(tmp_path / "out" / "one" / groupdata.GROUPS_FILE)
    two = read_jsonl(tmp_path / "out" / "two" / groupdata.GROUPS_FILE)
    assert len(one) == len(two) == 1
    assert one[0]["group_id"] != two[0]["group_id"]


def test_parent_episode_link_folds_debug_and_omits_initial_node(tmp_path, node_builder, run_writer):
    batch = tmp_path / "batch"
    run_writer(batch, "run", [
        node_builder(0, calls=[], buggy=False),
        node_builder(1, calls=[("draft", "draft", "broken")], buggy=True, parents=(0,)),
        node_builder(2, calls=[("debug", "debug", "fixed")], buggy=False, score=0.6, parents=(1,)),
        node_builder(3, calls=[("improve", "improve", "better")], buggy=False, score=0.7, parents=(2,)),
    ])
    out = tmp_path / "out"
    build_batch(batch, out, verbose=False)
    members = {member["node_step"]: member for group in groupdata.read_groups(out) for member in group["members"]}
    assert members[1]["parent_episode_id"] is None
    assert members[3]["parent_episode_id"] == members[1]["episode_id"]


def test_episode_is_the_smallest_group_member(tmp_path, node_builder, run_writer):
    run_writer(
        tmp_path / "batch",
        "run-a",
        [
            node_builder(1, calls=[("draft", "root input", "broken")], buggy=True),
            node_builder(2, calls=[("debug", "different debug input", "fixed")], buggy=False, score=0.8, parents=(1,)),
        ],
    )
    build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)

    groups = read_jsonl(tmp_path / "out" / groupdata.GROUPS_FILE)
    samples = read_jsonl(tmp_path / "out" / groupdata.SAMPLES_FILE)
    assert len(groups) == 1
    assert groups[0]["size"] == 1
    assert len(groups[0]["members"][0]["sample_ids"]) == 2
    assert {sample["group_id"] for sample in samples} == {groups[0]["group_id"]}
    assert groups[0]["members"][0]["sample_id"] == samples[0]["sample_id"]


def test_groups_never_cross_environments(tmp_path, node_builder, run_writer):
    # Two seeds of the same prompt, but one ran with different hardware/limits.
    run_writer(
        tmp_path / "batch",
        "run-a",
        [node_builder(1, calls=[("draft", "same prompt", "solution")], buggy=False, score=0.6)],
        hardware="A100",
    )
    run_writer(
        tmp_path / "batch",
        "run-b",
        [node_builder(1, calls=[("draft", "same prompt", "solution")], buggy=False, score=0.7)],
        hardware="RTX 3090",
    )
    manifest = build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)
    assert manifest["environment_mixed"] is True
    groups = read_jsonl(tmp_path / "out" / groupdata.GROUPS_FILE)
    assert len(groups) == 2
    assert all(group["size"] == 1 for group in groups)


def test_same_environment_across_seeds_is_grouped(tmp_path, node_builder, run_writer):
    # The useful case: two seeds of one experiment set answering the same prompt,
    # where the first draft of the second seed only ran after a debug step.
    run_writer(
        tmp_path / "batch",
        "run-a",
        [node_builder(1, calls=[("draft", "same prompt", "clean")], buggy=False, score=0.9)],
    )
    run_writer(
        tmp_path / "batch",
        "run-b",
        [
            node_builder(1, calls=[("draft", "same prompt", "broken")], buggy=True),
            node_builder(2, calls=[("debug", "fixing it", "clean")], buggy=False, score=0.6, parents=(1,)),
        ],
    )
    build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)
    groups = read_jsonl(tmp_path / "out" / groupdata.GROUPS_FILE)
    (draft_group,) = [group for group in groups if group["size"] == 2]
    rewards = {member["run_dir"]: member["episode_reward"] for member in draft_group["members"]}
    assert rewards["run-a"] == pytest.approx((0.9 - 0.5) / 0.3)
    assert rewards["run-b"] == pytest.approx((0.6 - 0.5) / 0.3)
    assert all(member["episode_resolved"] for member in draft_group["members"])


def test_aggregate_then_split_then_views(tmp_path, node_builder, run_writer):
    # batch-one: one prompt answered twice with different outcomes.
    run_writer(
        tmp_path / "batches" / "batch-one",
        "run-a",
        [node_builder(1, calls=[("draft", "shared", "good")], buggy=False, score=0.9)],
    )
    run_writer(
        tmp_path / "batches" / "batch-one",
        "run-b",
        [node_builder(1, calls=[("draft", "shared", "bad")], buggy=False, score=0.5)],
    )
    # batch-two: a different experiment set.
    run_writer(
        tmp_path / "batches" / "batch-two",
        "run-c",
        [node_builder(1, calls=[("draft", "other", "ok")], buggy=False, score=0.6)],
        task="titanic",
    )
    one = build_batch(tmp_path / "batches" / "batch-one", tmp_path / "out" / "one", verbose=False)
    two = build_batch(tmp_path / "batches" / "batch-two", tmp_path / "out" / "two", verbose=False)
    assert one["grpo_ready_groups"] == 1
    assert two["grpo_ready_groups"] == 0

    merged = tmp_path / "merged"
    aggregate([tmp_path / "out" / "one", tmp_path / "out" / "two"], merged, verbose=False)
    assert merged_manifest(merged)["groups"] == 2

    split_summary = assign_dataset_splits(merged, split_by="task", val_fraction=0.5, seed=0, verbose=False)
    splits = groupdata.read_splits(merged)
    assert set(split_summary["group_counts"]) == {"train", "val"}
    assert set(splits.values()) == {"train", "val"}

    sft = to_sft(merged, merged, verbose=False)
    assert sft["rows"] == 2
    sft_rows = {row["task"]: row for row in read_jsonl(merged / "sft.jsonl")}
    assert sft_rows["spaceship-titanic"]["messages"][-1]["content"] == "good"
    assert sft_rows["spaceship-titanic"]["reward"] == pytest.approx((0.9 - 0.5) / 0.3)

    grpo = to_grpo(merged, merged, verbose=False)
    assert grpo["groups"] == 1
    assert grpo["rows"] == 2  # one row per operation, and each run has one draft
    rows = {row["completion"]: row for row in read_jsonl(merged / "grpo.jsonl")}
    assert set(rows) == {"good", "bad"}
    # the reward is the episode reward, the advantage is group relative
    assert rows["good"]["reward"] == pytest.approx((0.9 - 0.5) / 0.3)
    assert rows["bad"]["reward"] == pytest.approx(0.0)
    assert rows["good"]["advantage"] > 0 > rows["bad"]["advantage"]


def test_aggregate_filter_matches_base_url_and_client_pair(tmp_path, node_builder, run_writer):
    node = [node_builder(1, calls=[("draft", "shared", "ok")], buggy=False, score=0.6)]
    run_writer(
        tmp_path / "batches" / "b-deepseek",
        "run-a",
        node,
        base_url="https://api.deepseek.com",
        model="deepseek-v4-flash",
    )
    run_writer(
        tmp_path / "batches" / "b-kimi",
        "run-b",
        node,
        base_url="https://openrouter.ai/api/v1",
        model="moonshotai/kimi-k2.5",
    )
    deepseek = build_batch(tmp_path / "batches" / "b-deepseek", tmp_path / "out" / "deepseek", verbose=False)
    build_batch(tmp_path / "batches" / "b-kimi", tmp_path / "out" / "kimi", verbose=False)
    assert deepseek["runs"][0]["client_endpoints"] == [["https://api.deepseek.com", "deepseek-v4-flash"]]

    inputs = [tmp_path / "out" / "deepseek", tmp_path / "out" / "kimi"]

    # No filter: both batches are merged.
    both = tmp_path / "both"
    aggregate(inputs, both, verbose=False)
    assert merged_manifest(both)["groups"] == 2

    # Filter by client, by base_url, and by the pair at once.
    only_client = tmp_path / "only-client"
    aggregate(inputs, only_client, filters=RunFilters(client=("kimi",)), verbose=False)
    assert merged_manifest(only_client)["groups"] == 1
    assert merged_manifest(only_client)["clients"] == ["moonshotai/kimi-k2.5"]

    only_vendor = tmp_path / "only-vendor"
    aggregate(inputs, only_vendor, filters=RunFilters(base_url=("openrouter",)), verbose=False)
    assert merged_manifest(only_vendor)["clients"] == ["moonshotai/kimi-k2.5"]

    # base_url and client must match the same pair: deepseek endpoint + kimi is empty.
    with pytest.raises(ValueError, match="No runs matched the filter"):
        aggregate(
            inputs, tmp_path / "empty", filters=RunFilters(client=("kimi",), base_url=("deepseek",)), verbose=False
        )

    # '+' combines several models across vendors into one whitelist.
    combined = tmp_path / "combined"
    filters = RunFilters(client=("deepseek-v4-flash", "kimi"), base_url=("deepseek", "openrouter"))
    aggregate(inputs, combined, filters=filters, verbose=False)
    assert merged_manifest(combined)["clients"] == ["deepseek-v4-flash", "moonshotai/kimi-k2.5"]


def test_aggregate_filter_by_time_limit_timeout_date_and_task(tmp_path, node_builder, run_writer):
    node = [node_builder(1, calls=[("draft", "shared", "ok")], buggy=False, score=0.6)]
    run_writer(
        tmp_path / "batches" / "b-early",
        "run-a",
        node,
        task="spaceship-titanic",
        hardware="A100",
        time_limit_secs=3600,
        execution_timeout=600,
        launch_time="2026-07-28 13:00:00",
    )
    run_writer(
        tmp_path / "batches" / "b-late",
        "run-b",
        node,
        task="titanic",
        hardware="H100",
        time_limit_secs=10800,
        execution_timeout=3600,
        launch_time="2026-09-01 09:00:00",
    )
    out = tmp_path / "out"
    early = build_batch(tmp_path / "batches" / "b-early", out / "early", verbose=False)
    build_batch(tmp_path / "batches" / "b-late", out / "late", verbose=False)
    inputs = [out / "early", out / "late"]
    assert [run["time_limit_secs"] for run in early["runs"]] == [3600]

    def keep(filters):
        merged = tmp_path / f"merged-{abs(hash(str(filters.as_manifest())))}"
        aggregate(inputs, merged, filters=filters, verbose=False)
        return merged_manifest(merged)

    assert keep(RunFilters(time_limit=(3000, 7200)))["tasks"] == ["spaceship-titanic"]
    assert keep(RunFilters(execution_timeout=(1200, 7200)))["tasks"] == ["titanic"]
    assert keep(RunFilters(hardware="H100"))["tasks"] == ["titanic"]
    assert keep(RunFilters(tasks=("titanic",)))["tasks"] == ["titanic"]
    assert keep(RunFilters(date=(datetime.date(2026, 8, 1), datetime.date(2026, 9, 30))))["tasks"] == ["titanic"]
    assert keep(RunFilters(date=(datetime.date(2026, 7, 1), datetime.date(2026, 7, 31))))["tasks"] == [
        "spaceship-titanic"
    ]


def test_aggregate_filter_prunes_group_members_of_dropped_runs(tmp_path, node_builder, run_writer):
    # Two runs in one batch answer the same prompt, so they share a group. A
    # date filter keeps one run; the group must survive with a smaller size.
    node = [node_builder(1, calls=[("draft", "shared", "ok")], buggy=False, score=0.6)]
    run_writer(tmp_path / "batches" / "b", "run-a", node, launch_time="2026-07-01 10:00:00")
    run_writer(tmp_path / "batches" / "b", "run-b", node, launch_time="2026-09-01 10:00:00")
    batch = build_batch(tmp_path / "batches" / "b", tmp_path / "out", verbose=False)
    assert batch["groups"] == 1

    merged = tmp_path / "merged"
    filters = RunFilters(date=(datetime.date(2026, 7, 1), datetime.date(2026, 7, 31)))
    aggregate([tmp_path / "out"], merged, filters=filters, verbose=False)

    manifest = merged_manifest(merged)
    assert (manifest["runs_kept"], manifest["runs_dropped"], manifest["groups"]) == (1, 1, 1)
    (group,) = groupdata.read_groups(merged)
    assert group["size"] == 1
    assert group["members"][0]["run_dir"] == "run-a"
    assert {sample["run_dir"] for sample in groupdata.iter_samples(merged)} == {"run-a"}


def test_grpo_flattens_the_whole_episode_into_one_row_per_operation(tmp_path, node_builder, run_writer):
    # Two seeds answer the same draft prompt and are both debugged into a
    # runnable solution.  Every call of both episodes becomes its own training
    # row -- exactly the rows SFT would write for the winning episode -- and all
    # the rows of one episode carry that episode's advantage.
    for run, root_completion, debug_completion, score in (
        ("run-a", "root-a", "debug-a", 0.6),
        ("run-b", "root-b", "debug-b", 0.55),
    ):
        run_writer(
            tmp_path / "batch",
            run,
            [
                node_builder(1, calls=[("draft", "shared root", root_completion)], buggy=True),
                node_builder(
                    2,
                    calls=[("debug", f"debug prompt {run}", debug_completion)],
                    buggy=False,
                    score=score,
                    parents=(1,),
                ),
            ],
        )
    build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)
    assign_dataset_splits(tmp_path / "out", val_fraction=0.0, verbose=False)

    summary = to_grpo(tmp_path / "out", tmp_path / "out", verbose=False)
    assert (summary["groups"], summary["rows"]) == (1, 4)  # 2 episodes x (draft + debug)
    rows = read_jsonl(tmp_path / "out" / "grpo.jsonl")
    by_completion = {row["completion"]: row for row in rows}
    assert set(by_completion) == {"root-a", "debug-a", "root-b", "debug-b"}

    # the episode reward is shared by the whole debug chain
    assert by_completion["root-a"]["reward"] == pytest.approx((0.6 - 0.5) / 0.3)
    assert by_completion["debug-a"]["reward"] == by_completion["root-a"]["reward"]
    assert by_completion["root-b"]["reward"] == pytest.approx((0.55 - 0.5) / 0.3)
    assert by_completion["debug-b"]["reward"] == by_completion["root-b"]["reward"]

    # ... and so is the advantage, which is group relative
    assert by_completion["root-a"]["advantage"] == by_completion["debug-a"]["advantage"]
    assert by_completion["root-b"]["advantage"] == by_completion["debug-b"]["advantage"]
    assert by_completion["root-a"]["advantage"] > 0 > by_completion["root-b"]["advantage"]

    # the root operation of every episode asks the group's earliest root prompt;
    # the debug operation keeps the prompt it really saw
    for row in rows:
        assert [turn["role"] for turn in row["prompt"]] == ["system", "user"]
    assert by_completion["root-a"]["prompt"][1]["content"] == "shared root"
    assert by_completion["root-b"]["prompt"][1]["content"] == "shared root"
    assert by_completion["debug-a"]["prompt"][1]["content"] == "debug prompt run-a"
    assert by_completion["debug-b"]["prompt"][1]["content"] == "debug prompt run-b"


def test_grpo_rewards_every_member_and_puts_the_unresolved_one_last(tmp_path, node_builder, run_writer):
    # run-a ends in a runnable solution, run-b's debug chain never gets there,
    # run-c is a third seed that also runs.  All three are members of the group
    # and all of their operations are training rows; the episode that never ran
    # gets a reward below the worst runnable one of its own group.
    run_writer(
        tmp_path / "batch",
        "run-a",
        [
            node_builder(1, calls=[("draft", "shared", "proposal-a")], buggy=True),
            node_builder(2, calls=[("debug", "fix a", "fixed-a")], buggy=False, score=0.9, parents=(1,)),
        ],
    )
    run_writer(
        tmp_path / "batch",
        "run-b",
        [
            node_builder(1, calls=[("draft", "shared", "proposal-b")], buggy=True),
            node_builder(2, calls=[("debug", "fix b", "still broken")], buggy=True, parents=(1,)),
        ],
    )
    run_writer(
        tmp_path / "batch",
        "run-c",
        [node_builder(1, calls=[("draft", "shared", "proposal-c")], buggy=False, score=0.6)],
    )
    build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)
    assign_dataset_splits(tmp_path / "out", val_fraction=0.0, verbose=False)

    summary = to_grpo(tmp_path / "out", tmp_path / "out", verbose=False)
    assert (summary["groups"], summary["rows"]) == (1, 5)
    rows = {row["completion"]: row for row in read_jsonl(tmp_path / "out" / "grpo.jsonl")}
    assert set(rows) == {"proposal-a", "fixed-a", "proposal-b", "still broken", "proposal-c"}

    assert rows["proposal-a"]["reward"] == pytest.approx((0.9 - 0.5) / 0.3)
    assert rows["proposal-c"]["reward"] == pytest.approx((0.6 - 0.5) / 0.3)
    # the unresolved episode has no score, so it sits one gold span below the
    # worst runnable member of its own group
    assert rows["proposal-b"]["reward"] == pytest.approx(rows["proposal-c"]["reward"] - 1.0)
    assert rows["proposal-b"]["episode_resolved"] is False

    # with those three rewards the sample std is 1, so the advantages are 1 / 0 / -1
    assert rows["proposal-a"]["advantage"] == pytest.approx(1.0)
    assert rows["proposal-c"]["advantage"] == pytest.approx(0.0)
    assert rows["proposal-b"]["advantage"] == pytest.approx(-1.0)
    # the debug operation of the same episode shares its advantage
    assert rows["fixed-a"]["advantage"] == pytest.approx(1.0)
    assert rows["still broken"]["advantage"] == pytest.approx(-1.0)


def test_grpo_skips_groups_without_contrast(tmp_path, node_builder, run_writer):
    # One group with a single member, one where nothing ever ran: neither can
    # express a group-relative advantage, so no row is written.
    run_writer(
        tmp_path / "batch",
        "run-alone",
        [node_builder(1, calls=[("draft", "lonely", "ok")], buggy=False, score=0.6)],
    )
    run_writer(
        tmp_path / "batch",
        "run-failed-a",
        [node_builder(1, calls=[("draft", "all broken", "bad")], buggy=True)],
    )
    run_writer(
        tmp_path / "batch",
        "run-failed-b",
        [node_builder(1, calls=[("draft", "all broken", "worse")], buggy=True)],
    )
    build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)
    assign_dataset_splits(tmp_path / "out", val_fraction=0.0, verbose=False)

    summary = to_grpo(tmp_path / "out", tmp_path / "out", verbose=False)
    assert summary["groups"] == 0
    assert read_jsonl(tmp_path / "out" / "grpo.jsonl") == []


def test_views_use_unresolved_episode_as_earliest_prompt(tmp_path, node_builder, run_writer):
    # The earliest episode is unresolved, but its prompt is still the group's
    # initial input and must be used for the two later resolved episodes.  SFT
    # and GRPO normalise it the same way, so the two views ask the same question.
    run_writer(
        tmp_path / "batch",
        "run-earliest",
        [
            node_builder(
                0,
                calls=[
                    (
                        "draft",
                        "shared root\n# PREVIOUSLY EXPLORED IMPROVEMENT IDEAS\nold\n# DATA OVERVIEW\nsame",
                        "bad",
                    )
                ],
                buggy=True,
            )
        ],
    )
    for run, completion, score in (("run-a", "good-a", 0.9), ("run-b", "good-b", 0.8)):
        run_writer(
            tmp_path / "batch",
            run,
            [
                node_builder(
                    1, calls=[("draft", "shared root\n# DATA OVERVIEW\nsame", completion)], buggy=False, score=score
                )
            ],
        )
    build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)
    assign_dataset_splits(tmp_path / "out", val_fraction=0.0, verbose=False)

    to_sft(tmp_path / "out", tmp_path / "out", verbose=False)
    (sft_row,) = read_jsonl(tmp_path / "out" / "sft.jsonl")
    assert user_turn(sft_row) == "shared root\n# DATA OVERVIEW\nsame"

    to_grpo(tmp_path / "out", tmp_path / "out", verbose=False)
    rows = {row["completion"]: row for row in read_jsonl(tmp_path / "out" / "grpo.jsonl")}
    # every root operation asks the group's earliest root prompt, normalised the
    # same way SFT normalises its root prompt
    assert {row["prompt"][1]["content"] for row in rows.values()} == {"shared root\n# DATA OVERVIEW\nsame"}

    to_grpo(tmp_path / "out", tmp_path / "out", strip_memory=False, verbose=False)
    kept = [row for row in read_jsonl(tmp_path / "out" / "grpo.jsonl") if row["completion"] == "bad"]
    assert kept[0]["prompt"][1]["content"].startswith("shared root\n# PREVIOUSLY")


def merged_manifest(path):
    return groupdata.read_manifest(path)


def test_broken_drafts_still_form_a_preference_pair(tmp_path, node_builder, run_writer):
    # Two seeds at the same draft prompt.  Both drafts are broken; only the
    # first one's debug process ended in a runnable solution.  That is exactly
    # the comparison the episode reward is meant to expose.
    run_writer(
        tmp_path / "batch",
        "run-a",
        [
            node_builder(1, calls=[("draft", "shared", "broken-but-recoverable")], buggy=True),
            node_builder(2, calls=[("debug", "fix", "clean")], buggy=False, score=0.9, parents=(1,)),
        ],
    )
    run_writer(
        tmp_path / "batch",
        "run-b",
        [node_builder(1, calls=[("draft", "shared", "broken-unrecoverable")], buggy=True)],
    )
    build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)
    assign_dataset_splits(tmp_path / "out", val_fraction=0.0, verbose=False)

    # SFT keeps the complete best episode, including its broken root and the
    # debug action that eventually ran.
    sft = to_sft(tmp_path / "out", tmp_path / "out", verbose=False)
    assert sft["rows"] == 2
    rows = read_jsonl(tmp_path / "out" / "sft.jsonl")
    assert [row["messages"][-1]["content"] for row in rows] == ["broken-but-recoverable", "clean"]


def test_to_sft_drops_the_search_memory_of_proposals_only(tmp_path, node_builder, run_writer):
    # draft/improve prompts list what the search already tried; that memory is
    # not part of the training target.  The debug prompt is the fix's context
    # (code + error) and must survive untouched.
    memory = "# PREVIOUSLY EXPLORED IMPROVEMENT IDEAS\n- tried a linear model\n\n"
    run_writer(
        tmp_path / "batch",
        "run-a",
        [
            node_builder(
                1,
                calls=[("improve", f"task\n{memory}# DATA OVERVIEW\ndraft me one", "broken")],
                buggy=True,
            ),
            node_builder(
                2,
                calls=[("debug", f"task\n{memory}# DATA OVERVIEW\ndraft me one\nTraceback: boom", "fixed")],
                buggy=False,
                score=0.9,
                parents=(1,),
            ),
        ],
    )
    build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)
    assign_dataset_splits(tmp_path / "out", val_fraction=0.0, verbose=False)
    to_sft(tmp_path / "out", tmp_path / "out", verbose=False)

    rows = {row["operator"]: row for row in read_jsonl(tmp_path / "out" / "sft.jsonl")}
    assert set(rows) == {"improve", "debug"}
    improve_prompt = user_turn(rows["improve"])
    assert "PREVIOUSLY EXPLORED" not in improve_prompt
    # only the memory section went away
    assert improve_prompt == "task\n# DATA OVERVIEW\ndraft me one"
    debug_prompt = user_turn(rows["debug"])
    assert debug_prompt.startswith(f"task\n{memory}# DATA OVERVIEW")


def test_to_sft_restores_the_operator_system_message(tmp_path, node_builder, run_writer):
    # The OpenAI-protocol clients recorded everything in one system turn, so the
    # operator's system message has to come back from its dojo config.
    run_writer(
        tmp_path / "batch",
        "run-a",
        [node_builder(1, calls=[("draft", "task description", "solution")], buggy=False, score=0.9)],
    )
    build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)
    assign_dataset_splits(tmp_path / "out", val_fraction=0.0, verbose=False)
    to_sft(tmp_path / "out", tmp_path / "out", verbose=False)

    (row,) = read_jsonl(tmp_path / "out" / "sft.jsonl")
    assert [message["role"] for message in row["messages"]] == ["system", "user", "assistant"]
    assert row["messages"][0]["content"] == system_message("draft")
    assert user_turn(row) == "task description"


def test_to_sft_keeps_a_recorded_system_message(tmp_path, node_builder, run_writer):
    # Runs that did record the conversation keep their own system message.
    node = node_builder(1, calls=[("draft", "ignored", "solution")], buggy=False, score=0.9)
    node["operators_metrics"][0]["prompt_messages"] = [
        {"role": "system", "content": "recorded system"},
        {"role": "user", "content": "task description"},
    ]
    run_writer(tmp_path / "batch", "run-a", [node])
    build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)
    assign_dataset_splits(tmp_path / "out", val_fraction=0.0, verbose=False)
    to_sft(tmp_path / "out", tmp_path / "out", verbose=False)

    (row,) = read_jsonl(tmp_path / "out" / "sft.jsonl")
    assert [message["content"] for message in row["messages"]] == [
        "recorded system",
        "task description",
        "solution",
    ]


def test_views_carry_the_canonical_prompt(tmp_path, node_builder, run_writer):
    def package_prompt(packages):
        return (
            "**COMPUTE**: drivers installed, and the following packages installed: "
            f"{packages}. If you need to, feel free to add more."
        )

    run_writer(
        tmp_path / "batch",
        "run-a",
        [node_builder(1, calls=[("draft", package_prompt("`torch`, `numpy`"), "good")], buggy=False, score=0.9)],
    )
    run_writer(
        tmp_path / "batch",
        "run-b",
        [node_builder(1, calls=[("draft", package_prompt("`numpy`, `torch`"), "bad")], buggy=False, score=0.5)],
    )
    manifest = build_batch(tmp_path / "batch", tmp_path / "out", verbose=False)
    assert manifest["multi_member_groups"] == 1

    assign_dataset_splits(tmp_path / "out", val_fraction=0.0, verbose=False)
    to_sft(tmp_path / "out", tmp_path / "out", verbose=False)
    (row,) = read_jsonl(tmp_path / "out" / "sft.jsonl")
    assert user_turn(row) == package_prompt("`numpy`, `torch`")


def test_assign_splits_moves_whole_tasks_and_always_has_val():
    groups = [
        {"group_id": f"g{index}", "task": f"task-{index % 5}", "members": [{"run_dir": f"run-{index}"}]}
        for index in range(20)
    ]
    splits = assign_splits(groups, split_by="task", val_fraction=0.2, seed=0)
    val_tasks = {group["task"] for group in groups if splits[group["group_id"]] == "val"}
    train_tasks = {group["task"] for group in groups if splits[group["group_id"]] == "train"}
    assert val_tasks
    assert not (val_tasks & train_tasks)


def test_assign_splits_of_a_single_task_still_produces_val():
    groups = [
        {"group_id": f"g{index}", "task": "only-task", "members": [{"run_dir": f"run-{index}"}]} for index in range(4)
    ]
    assert set(assign_splits(groups, split_by="group", val_fraction=0.1, seed=0).values()) == {"train", "val"}
