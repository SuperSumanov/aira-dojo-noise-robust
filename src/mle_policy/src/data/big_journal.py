from .journal import *

JOURNAL_METRIC_INFO_KEYS = {
    "metric_info/competition_id", "metric_info/score", "metric_info/gold_threshold",
    "metric_info/silver_threshold", "metric_info/bronze_threshold", "metric_info/median_threshold",
    "metric_info/any_medal", "metric_info/gold_medal", "metric_info/silver_medal", "metric_info/bronze_medal",
    "metric_info/above_median", "metric_info/submission_exists", "metric_info/valid_submission",
    "metric_info/is_lower_better", "metric_info/created_at", "metric_info/submission_path",
    "metric_info/validity_feedback"
}

DEFAULT_JOURNAL_GLOB = "**/JOURNAL.jsonl"

def read_nodes(journal_path: Path) -> list[dict[str, Any]]:
    """Read one journal, validating the parts the pipeline depends on."""
    nodes: list[dict[str, Any]] = []
    with journal_path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                node = json.loads(line).get("data")
            except json.JSONDecodeError as error:
                raise ValueError(f"Invalid JSON in {journal_path}:{line_number}") from error
            calls = node.get("operators_metrics") or []
            operators = node.get("operators_used") or []
            if len(calls) != len(operators):
                raise ValueError(
                    f"{journal_path}:{line_number}: {len(calls)} operator calls but "
                    f"{len(operators)} operator names"
                )
            nodes.append(node)
    return nodes

def _official_score(node: dict[str, Any], has_result: bool) -> float | None:
    """Official score of the node's submission, or ``None``.

    Only trustworthy for nodes that actually ran: when a node fails, the grader
    re-scores whatever ``submission.csv`` the previous node left behind, so the
    field repeats the earlier value.  See the docs.

    The grader has returned a literal ``NaN`` score for a submission that did run
    (seen on ``google-quest-challenge``), so non-finite scores are treated the
    same as a missing one -- otherwise one NaN poisons the whole episode, its
    group, and every advantage derived from it.
    """
    if not has_result:
        return None
    score = node.get("metric_info/score", None)
    if score is None:
        return None
    score = float(score)
    return score if math.isfinite(score) else None


def _self_metric(node: dict[str, Any], has_result: bool) -> float | None:
    """Read the CV label when a measured or inherited outcome is available."""
    if not has_result:
        return None
    metric = node.get("metric", None)
    if metric is None:
        return None
    metric = float(metric)
    return metric if math.isfinite(metric) else None


def _recover_metric_info(node: dict[str, Any]) -> dict[str, Any]:
    """Return the metric_info dict, or an empty dict if the node did not run."""
    if node.get("metric_info/score", None) is not None or has_training_outcome(node):
        return {k.split("/", 1)[1]: v for k, v in node.items() if k in JOURNAL_METRIC_INFO_KEYS}
    else:
        return {"validity_feedback": node.get("validity_feedback", "Submission is not valid")}


def iter_samples(
    journal_path: Path,
    run_meta: dict[str, Any],
    batch_key: str,
    batch_dir: Path | None = None,
    normalize_packages: bool = True,
    *,
    nodes: list[dict[str, Any]] | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield one sample per recorded LLM call in *journal_path*.

    ``group_id`` is derived from the root step of the sample's episode, not
    from the call itself.  The call-level rows are kept because downstream
    views still need the prompt and completion for each action.
    """
    run_dir = find_run_dir(journal_path)
    run_dir_label = str(run_dir.relative_to(batch_dir)) if batch_dir is not None else str(run_dir)
    if nodes is None:
        nodes = read_nodes(journal_path)
    episodes = resolve_episodes(nodes)
    by_step = {node["step"]: node for node in nodes}
    recorded_roots = {episodes[node["step"]]["root_step"] for node in nodes if node.get("operators_metrics")}
    run_id = run_meta["run_id"]
    env_signature = run_meta["env_signature"]

    for node in nodes:
        calls = node.get("operators_metrics") or []
        if not calls:
            continue
        step = node.get("step")
        has_result = node.get("is_buggy", True) is False
        metric_info = _recover_metric_info(node)
        node_score = _official_score(node, has_result)
        validation_metric = _self_metric(node, has_training_outcome(node))

        episode = episodes.get(step, {"root_step": step, "terminal_step": None, "steps_to_terminal": 1})
        terminal_step = episode["terminal_step"]
        terminal = by_step.get(terminal_step) if terminal_step is not None else None
        episode_score = (
            _official_score(terminal, terminal.get("is_buggy", True) is False) if terminal is not None else None
        )
        episode_metric = (
            _self_metric(terminal, has_training_outcome(terminal)) if terminal is not None else None
        )
        episode_reward = reward_from_score(episode_score, _recover_metric_info(terminal) if terminal else {})
        episode_metric_reward = reward_from_score(episode_metric, _recover_metric_info(terminal) if terminal else {})

        root = by_step.get(episode["root_step"])
        parents = root.get("parents") or []
        parent = episodes[parents[0]]["root_step"] if parents else None
        root_calls = (root or {}).get("operators_metrics") or []
        root_messages = root_calls[0].get("prompt_messages") if root_calls else None
        if not isinstance(root_messages, list) or not root_messages:
            # A malformed/incomplete root is unusual, but using the first
            # recorded call keeps the episode available instead of silently
            # dropping it.
            root_messages = None

        for index, call in enumerate(calls):
            messages = call.get("prompt_messages")
            completion = call.get("completion_text")
            if not isinstance(messages, list) or not messages:
                raise ValueError(f"{journal_path}: {run_id} step {step} call {index} has no prompt_messages")
            if not isinstance(completion, str):
                raise ValueError(f"{journal_path}: {run_id} step {step} call {index} has no completion_text")
            for message in messages:
                if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                    raise ValueError(f"{journal_path}: {run_id} step {step} call {index} has a malformed message")

            key = prompt_key(messages, normalize_packages)
            root_key = prompt_key(root_messages, normalize_packages) if root_messages else key
            usage = call.get("usage") or {}
            operator = (node.get("operators_used") or [None] * len(calls))[index]
            yield {
                "sample_id": stable_id(run_id, str(node.get("id")), str(index)),
                "group_id": stable_id(batch_key, env_signature, root_key),
                "prompt_key": key,
                "episode_root_prompt_key": root_key,
                "prompt": [{"role": m["role"], "content": m["content"]} for m in messages],
                "completion": completion,
                "batch": batch_key,
                "env_signature": env_signature,
                "task": run_meta["task"],
                "run_id": run_id,
                "run_dir": run_dir_label,
                "seed": run_meta["seed"],
                "clients": run_meta["clients"],
                "providers": run_meta["providers"],
                "node_id": str(node.get("id")),
                "node_step": step,
                "node_operator": node_operator(node),
                "operator": operator,
                "operator_index": index,
                "is_code_operator": operator in CODE_OPERATORS,
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "node_has_result": has_result,
                "node_is_buggy": node.get("is_buggy", True),
                "exit_code": node.get("exit_code"),
                "node_score": node_score,
                "node_metric": validation_metric,
                "node_reward": reward_from_score(node_score, metric_info),
                "episode_id": stable_id(run_id, f"episode-{episode['root_step']}"),
                "parent_episode_id": (
                    stable_id(run_id, f"episode-{parent}")
                    if parent is not None and (parent in recorded_roots or by_step[parent].get("parents"))
                    else None
                ),
                "episode_root_step": episode["root_step"],
                "episode_terminal_step": terminal_step,
                "steps_to_terminal": episode["steps_to_terminal"],
                "episode_score": episode_score,
                "episode_metric": episode_metric,
                "episode_reward": episode_reward,
                "episode_metric_reward": episode_metric_reward,
                "is_lower_better": bool(metric_info.get("is_lower_better")),
                "above_median": metric_info.get("above_median"),
                "any_medal": metric_info.get("any_medal"),
                "source_path": str(journal_path),
            }

def iter_episodes(
    journal_path: Path,
    run_meta: dict[str, Any],
    batch_key: str,
    batch_dir: Path | None = None,
    normalize_packages: bool = True,
    *,
    nodes: list[dict[str, Any]] | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield one record per episode, with all of its call-level samples.

    The episode is the smallest unit passed to grouping.  ``samples`` keeps
    the original call-level records so views can still train on individual
    actions, while ``root_sample_id`` identifies the action that is comparable
    across episodes in the same group.
    """
    episodes: dict[str, dict[str, Any]] = {}
    for sample in iter_samples(
        journal_path,
        run_meta,
        batch_key=batch_key,
        batch_dir=batch_dir,
        normalize_packages=normalize_packages,
        nodes=nodes,
    ):
        episode_id = sample["episode_id"]
        episode = episodes.setdefault(
            episode_id,
            {
                "episode_id": episode_id,
                "parent_episode_id": sample["parent_episode_id"],
                "group_id": sample["group_id"],
                "task": sample["task"],
                "batch": sample["batch"],
                "run_id": sample["run_id"],
                "run_dir": sample["run_dir"],
                "episode_root_step": sample["episode_root_step"],
                "episode_terminal_step": sample["episode_terminal_step"],
                "episode_score": sample["episode_score"],
                "episode_metric": sample["episode_metric"],
                "episode_reward": sample["episode_reward"],
                "episode_metric_reward": sample["episode_metric_reward"],
                "episode_resolved": sample["episode_terminal_step"] is not None,
                "samples": [],
            },
        )
        if episode["group_id"] != sample["group_id"]:
            raise ValueError(f"Episode {episode_id} has inconsistent group ids")
        episode["samples"].append(sample)

    for episode in episodes.values():
        samples = episode["samples"]
        root_samples = [sample for sample in samples if sample["node_step"] == episode["episode_root_step"]]
        root_sample = root_samples[0] if root_samples else samples[0]
        episode["root_sample_id"] = root_sample["sample_id"]
        episode["root_operator"] = root_sample["operator"]
        episode["root_node_has_result"] = root_sample["node_has_result"]
        episode["root_node_reward"] = root_sample["node_reward"]
        yield episode
