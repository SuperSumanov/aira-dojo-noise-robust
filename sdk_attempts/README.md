# Synchronous SDK attempt observer

Count logical calls separately from attempts at a public, non-streaming SDK boundary.
This stand-alone helper uses the Python standard library. It does not import a client,
start a service, apply a retry policy or change any client configuration.

```python
from sdk_attempts import observe

rows = []
attempt = observe(create, rows.append, seq=1, role="edit")
reply = attempt(**request)
```

Supply the normal synchronous callable as `create`. Make a fresh wrapper for each
logical call; reuse it only for that call's serial retries. Use a positive sequence
number unique within the caller's stream and one role: `edit`, `compact` or `review`.
Do not share a wrapper across threads or re-enter it. The caller owns stream identity.

- Each event contains `seq`, one-based attempt `k`, `role`, elapsed `ms` (monotonic,
  rounded down, excluding reporting and outside backoff), `kind`, `http` and three
  independent usage counts: `prompt`, `completion`, `total`. Missing or malformed
  values are None, not zero. Usage accepts plain dictionaries or attribute objects.
- Failure kinds are best-effort: built-in timeout/connection errors or exception
  family names APITimeoutError, APIConnectionError and APIStatusError map to
  timeout, connect and status. Only status can carry a numeric HTTP code. Other
  exceptions map to other. No request, response body, error text or headers are sent.
- The wrapper returns the same result or re-raises the original exception. Ordinary
  reporting exceptions increment `attempt.report_errors` without changing the outcome.
  Treat such a stream as incomplete. Check `attempt.calls` against receipts; neither
  process interruption nor control exceptions guarantee a final record.

Count distinct sequence numbers for logical calls and unique (sequence, k) pairs for
observed attempts. A timeout followed by success is two attempts, one logical call.
SDK-internal retries remain invisible. An SDK return is not proof of valid content,
server execution count, billing or hardware concurrency.

Run `python -I -B -S test_sdk_attempts.py` from this directory (Python 3.12).
The tests use hand-built objects only; no live service or SDK is exercised.
