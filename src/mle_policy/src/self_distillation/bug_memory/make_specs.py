"""Validate reviewed bug definitions against one mining artifact and export a catalog."""

import argparse
import json
from dataclasses import replace
from pathlib import Path

from .constants import BUG_SPECS, export_specs, load_specs, matches
from .mine_batch import ngrams


def load_mining(directory):
    directory = Path(directory)
    manifest = json.loads((directory / "mining.json").read_text(encoding="utf-8"))
    with (directory / "corpus.jsonl").open(encoding="utf-8") as handle:
        runs = [json.loads(line) for line in handle if line.strip()]
    if not runs or {run["batch"] for run in runs} != {manifest["batch"]}:
        raise ValueError("Mining corpus must contain exactly the manifest batch")
    return manifest, runs


def make_specs(mining_dir, definitions, output_dir):
    """Semantic choice belongs in reviewed definitions; support is checked here."""
    manifest, runs = load_mining(mining_dir)
    if not definitions or len({spec.id for spec in definitions}) != len(definitions):
        raise ValueError("Require nonempty definitions with unique ids")
    normalize_numbers = manifest["parameters"]["normalize_numbers"]
    specs = []
    evidence = []
    for spec in definitions:
        events = {(event["journal"], event["parent_id"]): event for run in runs if run["task"] == spec.task
                  for event in run["debug_events"]}
        error_hits = [event for event in events.values()
                      if matches(spec.error_patterns, "\n".join(event["errors"]))]
        phrase_hits = [event for event in events.values() if any(
            spec.discovery_ngram in ngrams(line, 1, len(spec.discovery_ngram.split()), normalize_numbers) for line in event["errors"])]
        if not error_hits or not phrase_hits:
            raise ValueError(f"{spec.id}: error patterns and discovery n-gram must match mining evidence")
        if not any(matches(spec.error_patterns, "\n".join(event["errors"])) for event in phrase_hits):
            raise ValueError(f"{spec.id}: n-gram and error patterns match disjoint failures")
        specs.append(replace(spec, discovery_batch=manifest["batch"]))
        evidence.append({"bug_id": spec.id, "error_support_parents": len(error_hits),
                         "ngram_support_parents": len(phrase_hits), "examples": error_hits[:3]})
    output_dir.mkdir(parents=True, exist_ok=False)
    export_specs(output_dir / "catalog.json", specs)
    validation = {
        "schema_version": 2, "mining_path": str(mining_dir.resolve()),
        "batch_path": manifest["batch_path"], "evidence": evidence,
    }
    (output_dir / "validation.json").write_text(
        json.dumps(validation, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return tuple(specs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mining-dir", type=Path, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--definitions", type=Path, help="Reviewed JSON list of BugSpec fields")
    source.add_argument("--builtin", nargs="+", help="Explicit built-in bug ids")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.definitions:
        definitions = load_specs(args.definitions)
    else:
        known = {spec.id: spec for spec in BUG_SPECS}
        unknown = set(args.builtin) - known.keys()
        if unknown:
            parser.error(f"Unknown bug ids: {sorted(unknown)}")
        definitions = [known[key] for key in args.builtin]
    make_specs(args.mining_dir, definitions, args.output_dir)
    print(args.output_dir / "catalog.json")


if __name__ == "__main__":
    main()
