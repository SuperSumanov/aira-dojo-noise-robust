# Offline check of internal selection for two ordered submissions

This independent CPU regression runs four small cases against selected host logic from an authorized local copy of Persistent Agent. The host implementation belongs to its upstream authors. You need the existing object at commit `02d7d5725ed4332c31ad9bd579faefe441351163`, file `src/persistent_agent/src/session.py`, Git blob `936ddbceecd3f18053b6116cea59127ab602e361`. The tool checks the blob, file bytes, four source ranges and permitted operations in memory. No upstream files are distributed, imported as modules, fetched or checked out.

## Run once in a clean local folder

Use 64-bit Windows, Python 3.13.4, the standard library, and local Git on PATH. The repository must be an existing authorized local checkout on a fixed drive. Supply a new output directory outside both the code folder and the repository, under an existing writable local parent. Keep all paths local, including linked directories. The command accepts spaces in quoted paths. Set a 90-second outer limit. The controller runs on one logical CPU in a Windows job capped at 512 MiB. Keep the small output receipts private.

```powershell
python -I -B -S run.py --once --repo "D:\local repositories\upstream" --out "D:\checks\fresh result"
```

Replace both example paths. Missing or changed source, dependency drift, an existing output directory or a failed stage must stop the check. Do not retry in the same directory. No model service, real grader, real inputs, network calls or training are required. Only the fixed synthetic fixture is supported. The reader is an internal subprocess with no log import interface.

## What to verify

Each case begins empty with both events present in order. A prior passing entry has CV 0.25 and warmup 0.125. The challenge has warmup 0.25. Lower values are preferred. Check these four challenge conditions in order.

|Challenge|Expected pass|Expected internal key|
|---|---|---|
|CV 0.125|yes|2|
|CV explicitly absent (null)|yes|1|
|CV equal to prior|yes|1|
|CV 0.125, review flags an error|no|1|

The host fragments are lines 755, 792–807, 809–844 and 860–869. The two allocated keys, snapshots, direction, review and grader responses are synthetic inputs. The review procedure, key generation, persistence, future model access and delivery of an executable are outside the check. A different observed decision is a finding, even if the run closes normally.

The reader gets a whole two-event projection each time. It never receives a case label, original text or the variable being checked. Basic fields omit CV and direction. The enriched projection adds both. The reconstruction tests two-event history offline. The starting state and completeness come from the fixture. IDs 1 and 2 alone cannot establish either fact for an arbitrary session. Missing fields and null are distinct. Do not use this as a reader for production logs.

## Evidence

Check for a successful exit, four cases, eight handovers and no failure record. Compare the printed summary digest with the SHA-256 of `summary.json` and the digest in `closed.json`. Verify the reader and self-check receipts against their respective hashes in the summary. Check the six file digests and code version with `python -I -B -S run.py --identity`. The self-check changes a single reconstructed ID in an in-memory copy after locking its digest and requires rejection. Input reordering must also fail. This is a consistency check against a retained digest, not external signing.

The pre-existing edit-window, resume and footer checks target another upstream version. They are not invoked or replaced here. A matching result establishes only this narrow control-flow and record-projection comparison. No empirical rate or final delivery is inferred.
