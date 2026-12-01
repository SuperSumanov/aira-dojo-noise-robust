import argparse
import json
import math
from pathlib import Path


def check_parquet(path: Path) -> None:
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
    if not all(counts):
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
    parser.add_argument("kind", choices=("parquet", "adapter"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    {"parquet": check_parquet, "adapter": check_adapter}[args.kind](args.path)
