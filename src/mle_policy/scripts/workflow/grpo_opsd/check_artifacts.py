import argparse
import json
import math
from random import Random
from pathlib import Path


def expand_train(path: Path, min_rows: int) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    train = path / 'train.parquet'
    size = pq.read_metadata(train).num_rows
    if not size:
        raise ValueError('No GRPO rows after filtering')
    if min_rows < 1:
        raise ValueError('Expected a positive minimum training row count')
    print(f'GRPO original_rows={size} min_rows={min_rows} train_rows={max(size, min_rows)}')
    if size >= min_rows:
        return
    table = pq.read_table(train)
    ids = table['sample_id'].to_pylist()
    if len(set(ids)) != size or not all(ids):
        raise ValueError('Expected unique GRPO source IDs')
    rng = Random(0)
    copies, extra = divmod(min_rows, size)
    indices = list(range(size)) * copies + rng.sample(range(size), extra)
    rng.shuffle(indices)
    expanded = table.take(indices)
    expanded = expanded.append_column('source_sample_id', expanded['sample_id'])
    row_ids = [f'{ids[index]}:{position}' for position, index in enumerate(indices)]
    expanded = expanded.set_column(table.schema.get_field_index('sample_id'), 'sample_id', pa.array(row_ids))
    pq.write_table(expanded, path / 'expanded.parquet')
    train.replace(path / 'train.unique.parquet')
    (path / 'expanded.parquet').replace(train)
    report = dict(unique_rows=size, train_rows=min_rows, seed=0, full_copies=copies, extra_rows=extra)
    (path / 'expansion.json').write_text(json.dumps(report, indent=2) + '\n')
    print(report)


def check_parquet(path: Path, *, train_only=False) -> None:
    import pyarrow.parquet as pq

    seen = set()
    counts = []
    max_prompt = max_response = 0
    for split in ("train", "val"):
        table = pq.read_table(path / f"{split}.parquet")
        counts.append(table.num_rows)
        for batch in table.to_batches(max_chunksize=64):
            for row in batch.to_pylist():
                sample_id = row["sample_id"]
                prompt, response = map(len, (row["prompt_ids"], row["response_ids"]))
                if (
                    not sample_id or sample_id in seen or not prompt or not response
                    or prompt + response > 65536
                    or not all(math.isfinite(row[key]) for key in ("reward", "advantage"))
                ):
                    raise ValueError(f"Invalid GRPO sample: {sample_id!r}")
                seen.add(sample_id)
                max_prompt = max(max_prompt, prompt)
                max_response = max(max_response, response)
    if not counts[0] or (not train_only and not counts[1]):
        raise ValueError(f"Empty GRPO split: {counts}")
    print(*counts, max_prompt, max_response)


def check_adapter(path: Path) -> None:
    import torch
    from safetensors import safe_open

    config = json.loads((path / "adapter_config.json").read_text())
    if (config["r"], config["lora_alpha"]) != (128, 256):
        raise ValueError(f"Expected LoRA rank 128 and alpha 256: {path}")
    nonzero = 0
    with safe_open(path / "adapter_model.safetensors", framework="pt") as weights:
        keys = list(weights.keys())
        for key in keys:
            tensor = weights.get_tensor(key)
            if not torch.isfinite(tensor).all():
                raise ValueError(f"Non-finite LoRA tensor: {key}")
            if "lora_B" in key and torch.count_nonzero(tensor):
                nonzero += 1
    if not nonzero:
        raise ValueError(f"No nonzero LoRA B tensors: {path}")
    print(f"{len(keys)} finite tensors; {nonzero} nonzero LoRA B tensors")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=("parquet", "adapter", "expand-train"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--train-only", action="store_true")
    parser.add_argument("--min-rows", type=int, default=128)
    args = parser.parse_args()
    if args.kind == 'expand-train':
        expand_train(args.path, args.min_rows)
    elif args.kind == "parquet":
        check_parquet(args.path, train_only=args.train_only)
    else:
        check_adapter(args.path)
