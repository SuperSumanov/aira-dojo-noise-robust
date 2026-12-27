# Read-only event projections 1.2 and 1.3

These small, independent CPU modules extend the retry-event review examples. They do not run an agent, read logs, connect to a service or authorize training.

A minimal smoke check needs only `native_bridge.py`, `exposure_v12.py`, `smoke.py` in one directory and Python 3.12. Optional tests use only the standard library.

```sh
python -B smoke.py
python -B -m unittest -v test_native_bridge test_exposure_v12
```

## What the smoke check demonstrates

```python
from native_bridge import sample, project, linked_context, behavior
bare = project(**sample(False))
extended = project(**sample(True))
after_resume = linked_context("summary")
public_input = behavior("summary")["input"]
```

- The two inputs have identical calls, submissions and checkpoint counters. The supplement binds a run, stable events, logical order and active attempts. Only three analysis calls in the bare example have enough identity for a unique submission. With the supplement, nine of ten calls link and the unfinished attempt remains open. Execution failures skip analysis. A default submission adds no generated submission action.
- This is a strict, synthetic projection for a single complete run with a checkpoint at an attempt boundary. Native call keys must be unique within the run. Ambiguous or contradictory evidence is rejected. The producer must establish the provenance of any supplement. Do not feed unredacted records to this module.
- A previous delivery can remain directly available, appear only as a summary, or disappear from the final input. Missing evidence stays unknown. Never having received the item requires a complete delivery history. The compact example uses two histories that differ outside the displayed windows. This is a counterexample to assuming present access from earlier exposure.
- Only `behavior(...)["input"]` is a proposed synthetic behavior input. Audit metadata, lineage and training fields are separate. The example rechecks an arithmetic exception using a designated public source, explicit permission, unchanged dependencies and a synthetic charge. This is neither a policy for selecting edits nor a claim that a cache exists elsewhere.
- `exposure_v12.restore` verifies the generated token positions, values, masks and provenance of fragments against an independent synthetic reference. Replay deduplication uses a stable event ID. No training row, optimizer input, whitening scheme or scientific effect can be established without separate consumer evidence.

The examples deliberately omit original messages, metrics, runtime deployment, site integration and real datasets. They are intended as contract checks. They do not implement a model client, trainer or production migration.
