"""Mine frequent exceptions from one explicitly selected batch."""

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from .journals import TASKS, read_batch


TOKEN = re.compile(r"[a-z_][a-z_0-9]*(?:\.[a-z_][a-z_0-9]*)*|\d+", re.I)
GENERIC_WORDS = set("a an the of to for from in on at as is are was be has have no not when with and or but got NUM object did you mean".split())


def tokens(text, normalize_numbers=False):
    return ["NUM" if normalize_numbers and word.isdigit() else word.lower() for word in TOKEN.findall(text)]


def ngrams(text, min_n=3, max_n=10, normalize_numbers=False):
    words = tokens(text, normalize_numbers)
    return {" ".join(words[i:i + size]) for size in range(min_n, max_n + 1)
            for i in range(len(words) - size + 1)}


def informative(phrase):
    words = phrase.split()
    return words.count("NUM") <= len(words) / 2 and sum(word not in GENERIC_WORDS for word in words) >= 2


def actionable(text):
    """Keep code/API failures separate from resource limits and execution timeouts."""
    return not re.search(r"TimeoutError:|SystemExit:|BlockingIOError:|out of memory|can't start new thread", text, re.I)


def mine_task(events, min_n=3, max_n=10, top=50, normalize_numbers=False):
    """One vote per failing parent node; repeats in debug attempts cannot add votes.

    Longer phrases with identical support suppress their shorter substrings in
    the compact ranking. The unsuppressed ranking is also retained for review.
    """
    if min_n < 1 or max_n < min_n or top < 1:
        raise ValueError("Require 1 <= min_n <= max_n and top >= 1")
    documents = {}
    for event in events:
        documents.setdefault((event["journal"], event["parent_id"]), event)
    counts = Counter()
    support = defaultdict(list)
    signatures = Counter()
    all_exceptions = Counter()
    for key, event in documents.items():
        phrases = set()
        document_signatures = set()
        actionable_signatures = set()
        for line in event["errors"]:
            signature = " ".join(tokens(line, normalize_numbers))
            document_signatures.add(signature)
            if actionable(line):
                actionable_signatures.add(signature)
                phrases.update(ngrams(line, min_n, max_n, normalize_numbers))
        all_exceptions.update(document_signatures)
        signatures.update(actionable_signatures)
        counts.update(phrases)
        for phrase in phrases:
            support[phrase].append(key)
    ranked = sorted((phrase for phrase in counts if informative(phrase)),
                    key=lambda p: (-counts[p], -len(p.split()), p))
    compact = []
    for phrase in ranked:
        if any(set(support[phrase]) == set(support[longer]) and
               f" {phrase} " in f" {longer} " for longer in compact):
            continue
        compact.append(phrase)
        if len(compact) == top:
            break
    return {
        "debug_events": len(events), "unique_debugged_parents": len(documents),
        "parents_with_exception": sum(bool(event["errors"]) for event in documents.values()),
        "all_exception_signatures": [{"text": k, "parents": v} for k, v in
                                     sorted(all_exceptions.items(), key=lambda item: (-item[1], item[0]))[:top]],
        "actionable_exception_signatures": [{"text": k, "parents": v} for k, v in
                                            sorted(signatures.items(), key=lambda item: (-item[1], item[0]))[:top]],
        "ngrams": [{"text": p, "n": len(p.split()), "parents": counts[p],
                    "examples": [{"journal": path, "parent_id": node_id} for path, node_id in support[p][:3]]}
                   for p in compact],
        "raw_ngrams": [{"text": p, "parents": counts[p]} for p in ranked[:top]],
    }


def mine_batch(batch, output_dir, tasks=TASKS, mode="thinking", min_n=3, max_n=10, top=50,
               normalize_numbers=False):
    if min_n < 1 or max_n < min_n or top < 1:
        raise ValueError("Require 1 <= min_n <= max_n and top >= 1")
    runs = read_batch(batch, tasks, mode)
    events = defaultdict(list)
    for run in runs:
        events[run["task"]].extend(run["debug_events"])
    result = {
        "schema_version": 2, "batch": batch.name, "batch_path": str(batch.resolve()),
        "response_mode": mode, "parameters": {"min_n": min_n, "max_n": max_n, "top": top,
                                              "normalize_numbers": normalize_numbers},
        "journal_count": len(runs), "draft_count": sum(len(run["drafts"]) for run in runs),
        "tasks": {task: mine_task(rows, min_n, max_n, top, normalize_numbers) for task, rows in sorted(events.items())},
    }
    output_dir.mkdir(parents=True, exist_ok=False)
    with (output_dir / "corpus.jsonl").open("w", encoding="utf-8") as handle:
        for run in runs:
            handle.write(json.dumps(run, ensure_ascii=False) + "\n")
    (output_dir / "mining.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    lines = [f"# Mining: {batch}", "", f"Journals: {len(runs)}; drafts: {result['draft_count']}",
             f"Normalize numbers: {normalize_numbers}", ""]
    for task, ranking in result["tasks"].items():
        lines += [f"## {task}", "", "### N-grams", ""]
        lines += [f"- {item['parents']}: `{item['text']}`" for item in ranking["ngrams"]]
        lines += ["", "### Exception signatures", ""]
        lines += [f"- {item['parents']}: `{item['text']}`" for item in ranking["actionable_exception_signatures"]]
        lines += [""]
    (output_dir / "mining.md").write_text("\n".join(lines), encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--tasks", nargs="+", default=list(TASKS))
    parser.add_argument("--response-mode", choices=("thinking", "answer"), default="thinking")
    parser.add_argument("--min-n", type=int, default=3)
    parser.add_argument("--max-n", type=int, default=10)
    parser.add_argument("--top", type=int, default=50)
    parser.add_argument("--normalize-numbers", action="store_true",
                        help="Replace numeric tokens with NUM in n-grams and exception signatures")
    args = parser.parse_args()
    mine_batch(args.batch, args.output_dir, args.tasks, args.response_mode, args.min_n, args.max_n, args.top,
               normalize_numbers=args.normalize_numbers)
    print(args.output_dir / "mining.md")


if __name__ == "__main__":
    main()
