import importlib
import random
import shutil
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from dojo.tasks.mlebench.warmup.datasets import check_ids, check_images, read_table


def _select_patient_groups(train: pd.DataFrame, classes: list[str], count: int, seed: int) -> pd.DataFrame:
    """Select whole PatientID groups up to count, ensuring both classes appear for every AUROC target."""
    groups = [
        (group.index.tolist(), group[classes])
        for _, group in train.groupby("PatientID", sort=True)
    ]
    random.Random(seed).shuffle(groups)

    selected_indices: list[int] = []
    remaining = list(groups)

    def pick_group(predicate):
        budget = count - len(selected_indices)
        for pos, (indices, labels) in enumerate(remaining):
            if len(indices) <= budget and predicate(labels):
                remaining.pop(pos)
                selected_indices.extend(indices)
                return

    # Cover rare classes first so every scored class has both positives and negatives for roc_auc_score.
    rarest_first = sorted(classes, key=lambda col: int(train[col].sum()))
    for col in rarest_first:
        covered = set(train.loc[selected_indices, col]) if selected_indices else set()
        if 1 not in covered:
            pick_group(lambda labels, c=col: (labels[c] == 1).any())
        covered = set(train.loc[selected_indices, col]) if selected_indices else set()
        if 0 not in covered:
            pick_group(lambda labels, c=col: (labels[c] == 0).any())

    # Fill the rest of the budget from the shuffled PatientID list.
    for indices, _ in remaining:
        if len(selected_indices) + len(indices) <= count:
            selected_indices.extend(indices)
        if len(selected_indices) == count:
            break

    selected = train.loc[selected_indices].copy()
    if selected.empty or len(selected) >= len(train):
        raise ValueError("No usable PatientID group split; specify a task-specific count")
    for col in classes:
        if set(selected[col]) != {0, 1}:
            raise ValueError(f"Warmup split must contain both 0 and 1 for AUROC class: {col}")
    return selected


def convert_ranzcr(source, public, private, count, seed):
    classes = importlib.import_module(
        "mlebench.competitions.ranzcr-clip-catheter-line-classification.classes"
    ).CLASSES

    train = read_table(source / "train.csv")
    annotations = read_table(source / "train_annotations.csv")
    sample = read_table(source / "sample_submission.csv")

    train_ids = check_ids(train["StudyInstanceUID"])
    test_ids = check_ids(sample["StudyInstanceUID"])
    if set(train_ids) & set(test_ids):
        raise ValueError("RANZCR train and test StudyInstanceUIDs overlap")
    if list(sample.columns) != ["StudyInstanceUID"] + classes:
        raise ValueError("RANZCR sample_submission.csv columns differ from upstream CLASSES")
    if train["PatientID"].astype(str).str.strip().eq("").any():
        raise ValueError("RANZCR train.csv contains empty PatientID")
    if not set(annotations["StudyInstanceUID"]) <= set(train_ids):
        raise ValueError("RANZCR train_annotations.csv contains UIDs outside train.csv")
    for col in classes:
        train[col] = train[col].astype(int)
        if not set(train[col]) <= {0, 1}:
            raise ValueError(f"Expected binary labels for RANZCR class {col}")

    check_images(source / "train", train_ids, ".jpg")
    check_images(source / "test", test_ids, ".jpg")

    selected = _select_patient_groups(train, classes, count, seed)
    remaining = train.drop(index=selected.index)
    selected_ids = set(selected["StudyInstanceUID"])
    if set(selected["PatientID"]) & set(remaining["PatientID"]):
        raise ValueError("RANZCR remaining train and warmup share PatientIDs")

    # Copy images in parallel, moving selected train studies into public/test.
    public.mkdir()
    (public / "train").mkdir()
    (public / "test").mkdir()
    shutil.copyfile(source / "description.md", public / "description.md")

    copy_jobs = (
        [(source / "train" / f"{uid}.jpg", public / "train" / f"{uid}.jpg") for uid in remaining["StudyInstanceUID"]]
        + [(source / "train" / f"{uid}.jpg", public / "test" / f"{uid}.jpg") for uid in selected["StudyInstanceUID"]]
        + [(source / "test" / f"{uid}.jpg", public / "test" / f"{uid}.jpg") for uid in test_ids]
    )
    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(lambda pair: shutil.copyfile(pair[0], pair[1]), copy_jobs))

    # Write updated train metadata, stripped annotations, private answers, and combined sample.
    remaining.to_csv(public / "train.csv", index=False)
    removed_ann_mask = annotations["StudyInstanceUID"].isin(selected_ids)
    annotations[~removed_ann_mask].to_csv(public / "train_annotations.csv", index=False)
    selected.to_csv(private / "warmup_answers.csv", index=False)

    extra = selected[["StudyInstanceUID"] + classes].copy()
    extra[classes] = 0
    pd.concat([sample, extra]).to_csv(public / "sample_submission.csv", index=False)

    return {
        "train_count": len(train),
        "warmup_ids": selected["StudyInstanceUID"].tolist(),
        "remaining_train_ids": remaining["StudyInstanceUID"].tolist(),
        "sampling": "whole PatientID groups, covering all 9 scored classes",
        "warmup_stats": {
            "patients": int(selected["PatientID"].nunique()),
            "removed_annotations": int(removed_ann_mask.sum()),
            "positive_counts": {col: int(selected[col].sum()) for col in classes},
        },
    }
