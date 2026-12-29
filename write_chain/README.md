# In-memory write and handoff check

Use this regression to distinguish a declared edit, a dispatched edit, a successful write and the input available to a later request. It exercises selected control paths against a single mutable text object per case. It requires independently authorized access to a specific local Git commit. This directory contains no upstream sources or service client.

## Verify the receiver

Use an isolated directory containing only this README and the following two files. Check the original bytes before loading either file.

| File | SHA-256 |
| --- | --- |
| `pin.py` | `7eee3e70b5f51c619fbe56e10ef7af1aeb856a372ab9c1bb1e3197e86cf5a236` |
| `check_chain.py` | `3f34542cb630fe92c2079e6c35824cb017cbe11136e3902b6fea38872925ce36` |

The trusted caller must supply resource limits. Use CPython 3.12.7 with the standard library only, one logical CPU, one application process and 128 MiB of memory. Allow ten seconds in total, including the local source checks, startup, stream handling and exit. Stop normal waiting after six seconds and reserve the remaining time for closing and confirming exit. If these prerequisites cannot be met, stop before loading the receiver.

## Prepare the local input

The authorized local repository must already hold commit `2488956ea6f3d1725d3a2638d8ef216d7787f2a0`. Use the literal prefix `src/persistent_agent/src/` and the four paths below in table order.

| Relative file | Bytes | Git blob | SHA-256 |
| --- | ---: | --- | --- |
| `llm_client.py` | 15417 | `39029403028829dcdfeca9183f5596c52cf840e4` | `3eff14369f548135efb78d499f90388c2fee6fcaa93fd6a37cb53c89179710df` |
| `session.py` | 35232 | `bc9e6609f9d3c2b5e9141d127eeea211ffa6b296` | `acf500d8c2362a712388c33e9e76d88ef8891424846755c452563f6764a703fe` |
| `executor/daemon.py` | 19277 | `27e4c3e9308bf929bcbed83405d6a3f30d9171d3` | `aef248c9c2697a8b52845d5acac83040a593c559357bf8ea0d000b690b498574` |
| `executor/client.py` | 4014 | `f6e77eacfc68a325dbb8747521991d23d14f2a0e` | `a4da06e845f0afd3802c6570e718002a14bb5eb0ee3c11343f9658f9bd544d94` |

1. Work offline. Disable optional Git locks, replacement objects, lazy fetching and remote protocols for the trusted caller. Use Git's read-only `rev-parse --verify` operation on each commit and path pair and require the corresponding blob ID. Stop on a missing or different object.
2. Use `cat-file blob` on the verified IDs one at a time. Capture binary stdout in memory, require a successful exit and verify each length and SHA-256. Finish all Git calls before starting the application. No checkout, filters, source downloads or text-mode pipelines are needed.
3. Concatenate the four byte buffers without separators. The result must contain exactly 73,940 bytes. Do not decode, append newlines or persist the input. On Windows, use binary streams to prevent encoding or line-ending conversion.

## Run and interpret

Use `python -I -B -S check_chain.py` as the application entry point. Supply the verified bytes through its binary standard input and close that stream. If a trusted parent sets limits through an interpreter bootstrap, pass the bootstrap with `-c` and keep standard input exclusively for the four objects. Drain stdout and stderr concurrently, confirm process exit, and recheck the receiver files.

Accept only exit code zero, empty stderr, one complete report with phase `done` and an exact match between the planned and confirmed counters in `check_chain.py`. Any missing report, timeout, unexpected input, failure phase or mismatch leaves the check incomplete. Keep only aggregate status and counters.

The checks in `pin.py` bind the full objects, 13 line spans, nine syntax trees and their call sets. The receiver executes selected definitions in memory. It requires a trusted environment and must never be used to execute arbitrary input. Empty tool batches and successful evaluations are outside scope and stop the check immediately. Only two known pre-write errors have a simulated translation. The execution boundary returns a fixed failure and the next request stops before a response. Neither a live transport nor a model, task, training process or grader is involved. This checks control flow and request construction. It cannot establish server acceptance, human or model comprehension, actual edits in a deployed workspace, or performance gains.
