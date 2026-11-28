"""Loadable bug definitions selected from journal n-grams.

Runtime patterns identify observed failures. Knowledge patterns identify textual
mentions, including negations and comments; code checks are separate diagnostics.
"""

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class BugSpec:
    id: str
    task: str
    title: str
    discovery_batch: str
    discovery_ngram: str
    error_patterns: tuple[str, ...]
    identifier_patterns: tuple[str, ...]
    description_patterns: tuple[str, ...]
    code_check: str | None = None

    def __post_init__(self):
        if not self.id or not self.task or not self.error_patterns:
            raise ValueError("A bug requires id, task and observed error patterns")
        for pattern in (*self.error_patterns, *self.identifier_patterns, *self.description_patterns):
            re.compile(pattern)
        if self.code_check not in (None, "chaii_fast_tokenizer", "random_erasing_order", "cuda_memory_attribute"):
            raise ValueError(f"Unknown code_check: {self.code_check}")


BUG_SPECS = (
    BugSpec(
        id="chaii_fast_tokenizer", task="chaii-hindi-and-tamil-question-answering",
        title="Python tokenizer 不支持 offset mapping", discovery_batch="1112",
        discovery_ngram="return_offset_mapping is not available when using python tokenizers",
        error_patterns=(r"NotImplementedError:.*return_offsets?_mapping.*not available.*Python tokenizers",),
        identifier_patterns=(r"\buse_fast\b|\b\w*TokenizerFast\b",),
        description_patterns=(r"(?i)\bfast[ -]+(?:tokenizers?|tokenization)\b",),
        code_check="chaii_fast_tokenizer",
    ),
    BugSpec(
        id="tgs_channel_mismatch", task="tgs-salt-identification-challenge",
        title="卷积输入通道数与权重不匹配", discovery_batch="1113",
        discovery_ngram="channels but got NUM channels instead",
        error_patterns=(r"RuntimeError:.*expected input.*to have \d+ channels,? but got \d+ channels instead",),
        identifier_patterns=(r"\bin_channels\b|\bout_channels\b",),
        description_patterns=(r"(?i)\bchannel\w* (?:mismatch|dimension|count)",
                              r"(?i)\b(?:match|mismatch|correct)\w* (?:the )?(?:input )?channels?\b"),
    ),
    BugSpec(
        id="tgs_bce_shape", task="tgs-salt-identification-challenge",
        title="BCE 预测与 target 的形状不一致", discovery_batch="1113",
        discovery_ngram="must be the same as input size",
        error_patterns=(r"ValueError: Target size .*must be the same as input size",),
        identifier_patterns=(r"\b(?:un)?squeeze\s*\(",),
        description_patterns=(r"(?i)\b(?:shape|dimension)\w* mismatch\b",
                              r"(?i)\b(?:predictions?|pred|logits|output|targets?|masks?)\b[^\n.]{0,100}\b(?:same|match)\w*\b[^\n.]{0,60}\bshape\b"),
    ),
    BugSpec(
        id="dog_random_erasing_pil", task="dog-breed-identification",
        title="RandomErasing 在 ToTensor 前收到 PIL Image", discovery_batch="1115",
        discovery_ngram="attributeerror image object has no attribute shape",
        error_patterns=(r"AttributeError: ['\"]Image['\"] object has no attribute ['\"]shape['\"]",),
        identifier_patterns=(r"\bRandomErasing\b",),
        description_patterns=(r"(?i)\b(?:erasing|erase)\b[^\n.]{0,100}\b(?:tensor|pil)\b",),
        code_check="random_erasing_order",
    ),
    BugSpec(
        id="tfqa_cuda_total_mem", task="tensorflow2-question-answering",
        title="CUDA 属性误写 total_mem，正确为 total_memory", discovery_batch="1111",
        discovery_ngram="attributeerror torch._c._cudadeviceproperties object has no attribute total_mem",
        error_patterns=(r"AttributeError:.*(?:CudaDeviceProperties|cuda.*properties).*has no attribute ['\"]total_mem['\"]",),
        identifier_patterns=(r"\btotal_mem(?:ory)?\b",),
        description_patterns=(r"(?i)\b(?:gpu|cuda)\b[^\n.]{0,80}\bmemory (?:attribute|property)\b",),
        code_check="cuda_memory_attribute",
    ),
)


def load_specs(path=None):
    """Use built-in constants or an exported JSON list with the same fields."""
    if path is None:
        return BUG_SPECS
    records = json.loads(Path(path).read_text(encoding="utf-8"))
    specs = tuple(BugSpec(**{**record, **{key: tuple(record[key]) for key in
                    ("error_patterns", "identifier_patterns", "description_patterns")}}) for record in records)
    if len({spec.id for spec in specs}) != len(specs):
        raise ValueError("Bug ids must be unique")
    return specs


def export_specs(path, specs=BUG_SPECS):
    Path(path).write_text(json.dumps([asdict(spec) for spec in specs], indent=2, ensure_ascii=False) + "\n",
                          encoding="utf-8")


def matches(patterns, text):
    return any(re.search(pattern, text) for pattern in patterns)
