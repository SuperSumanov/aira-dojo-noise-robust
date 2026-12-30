# Synthetic session smoke check

This adapter tests a single successful **fixture** handoff and a checkpoint restore. It does not start a service. It uses a real session, real files, a disposable Git repository and a fixed local child process. The agent and reviewer supply predetermined responses, and the receiver accepts only a synthetic marker. No model, benchmark data, production grader or score is involved.

Unlike the in-memory `write_chain` check, this does not test multiple tool protocols, parsing or the order of failed edits. It tests the session after the transport boundary. It is not a sandbox for running untrusted commands.

## Independent unit checks

Start from a verified, read-only copy of this directory. Verify the SHA-256 of both source files before running anything:

| File | SHA-256 |
| --- | --- |
| smoke_session.py | `1839b839248722b94628f455b577eb51f7dbddd71cd403ae61de3e802a1ea679` |
| test_smoke_session.py | `16bdc0380fd9cc2232b3493879f9f1b9bb51893b4f9439f16e3acc6b27978df5` |

With CPython 3.12 and the standard library, run `python -I -B -S test_smoke_session.py` in that directory. Use a trusted caller with one process, one logical core, 128 MiB and a ten-second total limit. Require a clean exit, all five tests passing without skips, both streams collected and unchanged file digests. The tests use invented strings and in-memory objects. They do not load the external project or exercise Git, shell execution, file handoff, or checkpoint recovery.

## Optional integration in an independently authorized host

1. Require an already approved, offline Linux environment with CPython 3.12, Bash and Git. Independently verify the unmodified source at revision `2488956ea6f3d1725d3a2638d8ef216d7787f2a0` and all required dependencies, including the external evaluation imports, **before** loading the project. Check actual module origins against trusted read-only roots. Command fingerprints are not a source verifier. Do not fetch code, supply credentials, mount task data, or call the production entry point for this check.
2. Use an isolated disposable process with a trusted supervisor, no network, controlled tool search, private working directory, home, temporary storage and caches, no startup hooks, inherited Git settings or shell overrides. Apply a private umask. The caller must limit memory, time, CPU and the entire descendant tree, collect both streams, and verify cleanup. Keep logs private. Imports can themselves create caches. Check `_environment` for exact requirements; only the two configuration guards are allowed as initial Git variables. The adapter temporarily supplies its own empty template directory and repository discovery ceiling.
3. The caller must already have the reviewed configuration for the fixed task, with no data source or active backend. Verify its public identifier against `_TASK` (SHA-256 of its UTF-8 bytes), check that at least two episodes are allowed and that the window permits the next request. Supply an absolute, resolved, brand-new, user-only, empty directory (mode 0700) outside any repository. Keep home, temporary files and configuration outside that directory. If these prerequisites cannot be met, stop at unit checks.
4. Load only the verified local adapter by path, then call `run_smoke(cfg, root)` once. Do not supply a prompt, command, candidate or callback. The first run uses a copy capped at one episode. The original configuration is used for the observation-only restore, which can rewrite its private checkpoint. No second answer is returned. Timeouts, unexpected calls, additional output, source drift, or missing process-exit evidence invalidate the check.
5. Require the exact success shape: `ok`, `restored` and `best_empty` are true; `stage` is `done`; `submitted`, `graded` and `reviewed` are each the integer one. Any failure stage or exception stops the check. Retain no transcript, workspace, parameters or artifacts for sharing. The receiver count represents a file-contract check, not a score. Passing without a metric must leave the best slot empty.

This distribution replaces two command templates with fingerprints, binds the dynamic revision at a fixed position, and factors out the assertions exercised above. It does not ship upstream sources, a runtime, deployment scripts or evidence from another build. A unit check cannot certify the integrated adapter. Even a successful integration only shows that feedback reached the next ordinary client boundary, not that a live model received, understood or acted on it.
