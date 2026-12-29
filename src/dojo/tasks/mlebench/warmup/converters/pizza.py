import json
import shutil

import pandas as pd

from dojo.tasks.mlebench.warmup.datasets import check_ids, read_table, sample_groups


def convert_pizza(source, public, private, count, seed):
    train = json.loads((source / "train.json").read_text())
    test = json.loads((source / "test.json").read_text())
    sample = read_table(source / "sampleSubmission.csv")

    if not train or not test:
        raise ValueError("Random Acts of Pizza train.json and test.json must be nonempty")
    if (source / "train/train.json").is_file() and json.loads((source / "train/train.json").read_text()) != train:
        raise ValueError("train/train.json differs from train.json")
    if (source / "test/test.json").is_file() and json.loads((source / "test/test.json").read_text()) != test:
        raise ValueError("test/test.json differs from test.json")

    train_fields = list(train[0].keys())
    test_fields = list(test[0].keys())
    if not all(set(row.keys()) == set(train_fields) for row in train):
        raise ValueError("Inconsistent keys across train.json records")
    if not all(set(row.keys()) == set(test_fields) for row in test):
        raise ValueError("Inconsistent keys across test.json records")
    if not set(test_fields) < set(train_fields) or "requester_received_pizza" in test_fields:
        raise ValueError("Expected test.json fields to be a strict label-free subset of train.json fields")

    train_ids = check_ids(row["request_id"] for row in train)
    test_ids = check_ids(row["request_id"] for row in test)
    sample_ids = check_ids(sample["request_id"])
    if set(test_ids) != set(sample_ids):
        raise ValueError("test.json request_id set differs from sampleSubmission.csv")
    if set(train_ids) & set(test_ids):
        raise ValueError("Random Acts of Pizza train and test request_ids overlap")
    if list(sample.columns) != ["request_id", "requester_received_pizza"]:
        raise ValueError("Unexpected columns in sampleSubmission.csv")

    # Sample individual requests balanced by binary target requester_received_pizza.
    frame = pd.DataFrame(
        [
            {
                "request_id": str(row["request_id"]),
                "requester_received_pizza": int(bool(row["requester_received_pizza"])),
            }
            for row in train
        ]
    )
    selected = sample_groups(frame, "request_id", "requester_received_pizza", count, seed)
    if set(selected["requester_received_pizza"]) != {0, 1}:
        raise ValueError("Warmup split must contain both 0 and 1 for binary AUROC")

    selected_id_set = set(selected["request_id"])
    train_by_id = {str(row["request_id"]): row for row in train}
    remaining_train = [row for row in train if str(row["request_id"]) not in selected_id_set]
    warmup_test_records = [
        {key: train_by_id[identifier][key] for key in test_fields}
        for identifier in selected["request_id"]
    ]
    combined_test = test + warmup_test_records

    # Write updated public JSON files (and keep nested train/test copies or zips synchronized).
    public.mkdir()
    shutil.copyfile(source / "description.md", public / "description.md")
    (public / "train.json").write_text(json.dumps(remaining_train, indent=4))
    (public / "test.json").write_text(json.dumps(combined_test, indent=4))
    if (source / "train/train.json").is_file():
        (public / "train").mkdir()
        shutil.copyfile(public / "train.json", public / "train/train.json")
    if (source / "test/test.json").is_file():
        (public / "test").mkdir()
        shutil.copyfile(public / "test.json", public / "test/test.json")
    if (source / "train.zip").is_file():
        shutil.make_archive(str(public / "train"), "zip", str(public), "train.json")
    if (source / "test.zip").is_file():
        shutil.make_archive(str(public / "test"), "zip", str(public), "test.json")

    # Write private warmup answers and combined sampleSubmission.csv.
    answers = selected[["request_id", "requester_received_pizza"]].copy()
    answers.to_csv(private / "warmup_answers.csv", index=False)
    extra = answers.copy()
    extra["requester_received_pizza"] = 0
    pd.concat([sample, extra]).to_csv(public / "sampleSubmission.csv", index=False)

    return {
        "train_count": len(train),
        "warmup_ids": selected["request_id"].tolist(),
        "remaining_train_ids": [str(row["request_id"]) for row in remaining_train],
        "sampling": "individual requests, balanced by requester_received_pizza",
        "strata": {str(k): int(v) for k, v in selected["requester_received_pizza"].value_counts().items()},
    }
