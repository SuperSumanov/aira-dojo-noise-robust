import json
import random
import shutil
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from dojo.tasks.mlebench.warmup.datasets import check_ids


def convert_ai4code(source, public, private, count, seed):
    orders = pd.read_csv(source / "train_orders.csv", dtype=str, keep_default_na=False)
    ancestors = pd.read_csv(source / "train_ancestors.csv", dtype=str, keep_default_na=False)
    sample = pd.read_csv(source / "sample_submission.csv", dtype=str, keep_default_na=False)
    train_ids = set(check_ids(orders["id"]))
    if train_ids != set(check_ids(ancestors["id"])) or ancestors["ancestor_id"].str.strip().eq("").any():
        raise ValueError("Expected one nonempty ancestor_id per training notebook")
    test_ids = set(check_ids(sample["id"]))
    if train_ids & test_ids:
        raise ValueError("AI4Code train and test notebooks overlap")
    for split, identifiers in [("train", train_ids), ("test", test_ids)]:
        if {path.stem for path in (source / split).glob("*.json")} != identifiers:
            raise ValueError(f"AI4Code {split} notebook IDs differ from metadata")

    groups = defaultdict(list)
    for row in ancestors.itertuples(index=False):
        groups[row.ancestor_id].append(row.id)
    shuffled = sorted(groups)
    random.Random(seed).shuffle(shuffled)
    selected = set()
    for ancestor in shuffled:
        if len(selected) + len(groups[ancestor]) <= count:
            selected.update(groups[ancestor])
        if len(selected) == count:
            break
    answers = orders[orders["id"].isin(selected)]
    warmup_ids = check_ids(answers["id"])

    public.mkdir()
    for split in ("train", "test"):
        (public / split).mkdir()
    shutil.copyfile(source / "description.md", public / "description.md")

    def copy_notebook(row):
        identifier, order = row
        split = "train" if identifier in train_ids else "test"
        raw = (source / split / f"{identifier}.json").read_bytes()
        notebook = json.loads(raw)
        cells = notebook["cell_type"]
        labels = order.split()
        if not cells or len(labels) != len(cells) or set(labels) != cells.keys():
            raise ValueError(f"Invalid cell permutation for notebook {identifier}")
        if cells.keys() != notebook["source"].keys() or not set(cells.values()) <= {"code", "markdown"}:
            raise ValueError(f"Invalid cell metadata for notebook {identifier}")
        if identifier in selected:
            split = "test"
        (public / split / f"{identifier}.json").write_bytes(raw)
        if identifier in selected:
            return identifier, " ".join(cells), len(raw), list(cells.values()).count("code"), len(cells)

    rows = pd.concat([orders, sample])[["id", "cell_order"]].itertuples(index=False, name=None)
    with ThreadPoolExecutor(max_workers=16) as pool:
        stats = [result for result in pool.map(copy_notebook, rows) if result is not None]
    extra = pd.DataFrame(stats, columns=["id", "cell_order", "bytes", "code", "cells"])
    pd.concat([sample, extra[sample.columns]]).to_csv(public / "sample_submission.csv", index=False)
    answers.to_csv(private / "warmup_answers.csv", index=False)
    orders.drop(answers.index).to_csv(public / "train_orders.csv", index=False)
    ancestors[~ancestors["id"].isin(selected)].to_csv(public / "train_ancestors.csv", index=False)
    cells = extra["cells"]
    return {
        "train_count": len(train_ids),
        "warmup_ids": warmup_ids,
        "remaining_train_ids": sorted(train_ids - selected),
        "sampling": "whole ancestor_id groups",
        "warmup_stats": {
            "cells_min": int(cells.min()),
            "cells_max": int(cells.max()),
            "code": int(extra["code"].sum()),
            "markdown": int((cells - extra["code"]).sum()),
            "bytes": int(extra["bytes"].sum()),
            "kendall_denominator": int((cells * (cells - 1)).sum()),
        },
    }
