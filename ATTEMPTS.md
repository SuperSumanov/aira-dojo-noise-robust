# Retry events 1.1 and bounded work groups

These independent CPU review modules extend the v61 example and v73 portable checks. They do not change the agent workflow. Run with Python 3.12 and the standard library.

```sh
python -B -m unittest -v test_attempts_v1 test_barrier_v73 test_controls_v73
python -B -c "from attempts_v1 import normalize, sample; print(len(normalize(sample())))"
```

## Retry events

The 16-event synthetic fixture includes two failures before a pass, a second completed episode, a failed tail, a default submission, a rollback, compaction, resumption and a delayed observation. A failed submission consumes an attempt. Only a pass advances the episode. Success, ability to score and selection are separate facts. No real scores or training data are accepted.

- Each event has a stable run ID, event ID and logical order. Identical event repeats count once. Conflicting repeats fail validation.
- Calls link using an explicit submission identity or a unique episode and attempt within a run. With a known preceding submission, both sides of the interval must match. An early draft could link a call to a future retry. The interval test covers this error. Missing attempt identity or missing predecessor evidence stays unresolved.
- The previous submission, preceding snapshot, Git parent, actual source version, last pass and current incumbent are separate fields. No source is inferred from the episode number.
- Visible feedback requires a source and an explicit effective position. Only strictly later actions may use it. Wall time is never a proxy for visibility.
- A mask claim must be bound to the event and identify its token domain. Length equality is required for the same completion domain. These are metadata consistency checks, with no tokenizer, verified token array, model training or claim of scientific benefit. Use only synthetic categorical input. The module is not a redaction tool.

## Work groups

`barrier_v73.fan(limit, tasks)` takes a mapping of one to six independent functions. A pair of a function and a descriptor passes a worker-owned duplicate. The caller owns the original. The caller supplies one absolute limit with `check(reason)` and `seconds()`, both raising at expiry. The latter returns positive seconds remaining. See the test for a monotonic example. If multiple clocks apply, use the tightest bound throughout.

The barrier accepts results only after all branches return in time. Failure ends the group. Waiting for every worker on an error path can delay rejection past a deadline. Returning an error does not cancel a kernel operation or establish cleanup. A delayed branch can still have effects. Prefer read-only operations, reject any unconfirmed change and never retry an uncertain write. Serialized storage delays can consume the full budget even with concurrent workers.

The review includes only the generic function and tests. It contains no site launcher, hardware validation, credentials, evidence or authorization to run a job.
