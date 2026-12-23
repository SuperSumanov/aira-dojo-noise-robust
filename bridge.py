"""Read-only per-call adapter. No reward assignment, resampling, fitting or teacher calls."""
import argparse
import json
from pathlib import Path

import action27
from ledger import check, rd, sha
from workflow import run_stage

ACTIONS = frozenset({"bash", "text_editor", "train_eval", "compact"})


def ids_ok(seq):
    return type(seq) is list and seq and all(type(x) is int and x >= 0 for x in seq)


def mask_view(row, action, *, targets=(), accepted=True):
    """One call is one training view. Never concatenate calls across a Compact."""
    targets = frozenset(targets)
    check(targets <= ACTIONS, "unknown target action")
    p, r = row["prompt_ids"], row["response_ids"]
    check(ids_ok(p) and ids_ok(r) and row["generation_mask"] == [1]*len(r),
          "invalid token or provenance mask")
    check(row["loss_mask"] is None and row["teacher_context"] is None, "not a raw stream row")
    keep = bool(accepted and action in targets and not row["late"] and row["stop"] == "stop")
    mask = [int(keep)] * len(r)
    # Prior assistant messages, host receipts, environment and tool output are all prompt.
    return dict(uid=f"{row['trajectory_id']}:{row['turn_id']}", action=action,
                turn_id=row["turn_id"], segment_id=row["segment_id"], ref=row["ref"],
                direct_feedback_event=row["direct_feedback_event"], compact_event=row["compact_event"],
                prompt_ids=p, response_ids=r, response_mask=mask,
                loss_mask=[0]*len(p) + mask, generation_mask=row["generation_mask"],
                behavior_logprobs=row["behavior_logprobs"], policy=row["policy"],
                reward=None, advantage=None, training_ready=False)


def grpo_inputs(view):
    """Unpadded student tensors represented as lists; credit and group ID are external."""
    return dict(uid=view["uid"], input_ids=view["prompt_ids"] + view["response_ids"],
                loss_mask=list(view["loss_mask"]), response_mask=list(view["response_mask"]),
                behavior_logprobs=view["behavior_logprobs"], group_id=None, reward=None,
                advantage=None, training_ready=False)


def opsd_inputs(view, *, teacher_prompt_ids, teacher_response_ids):
    """The teacher may have more context but must score exactly the student continuation."""
    check(ids_ok(teacher_prompt_ids) and ids_ok(teacher_response_ids)
          and teacher_response_ids == view["response_ids"], "OPSD response alignment mismatch")
    mask = list(view["response_mask"])
    return dict(uid=view["uid"], student_ids=view["prompt_ids"] + view["response_ids"],
                teacher_ids=teacher_prompt_ids + teacher_response_ids,
                student_loss_mask=list(view["loss_mask"]),
                teacher_score_mask=[0]*len(teacher_prompt_ids) + mask,
                response_mask=mask, training_ready=False)


def checked_views(root, *, targets=(), actor=None, trainer=None):
    """Verify the complete tape and export before yielding the first action."""
    root = Path(root).resolve()
    report = run_stage(root, "verify", actor=actor, trainer=trainer)
    meta = rd(root / "export/index.safe.json")
    accepted = {item["source"] for item in meta["compact29"]["accepted"]}
    chain = "0"*64
    for i in range(report["rows"]):
        row = rd(root / "export" / f"{i//256:05d}" / f"{i:08d}.private.json")
        chain = sha([chain, sha(row)])
        ref = row["ref"]
        body = rd(root / "tape" / f"{ref//256:05d}" / f"{ref:08d}.body.json")
        check(row["event_sha"] == sha(body), "detached action")
        name, _, reason, _ = action27.dispatch(body, row["operator"],
                                              synthetic=report["synthetic_actor"])
        ok = reason == "ok" and (name != "compact" or ref in accepted)
        view = mask_view(row, name, targets=targets, accepted=ok)
        yield dict(view, synthetic_actor=report["synthetic_actor"])
    check(chain == report["chain"], "export changed while reading")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--target", choices=sorted(ACTIONS), action="append", default=[])
    args = parser.parse_args()
    for view in checked_views(args.root, targets=args.target):
        print(json.dumps(dict(turn=view["turn_id"], segment=view["segment_id"], action=view["action"],
                              context=len(view["prompt_ids"]), generated=len(view["response_ids"]),
                              masked_in=sum(view["loss_mask"]), training_ready=False)))
