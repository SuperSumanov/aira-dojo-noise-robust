"""One non-streaming synchronous call, observed at the caller's retry boundary."""
from time import monotonic_ns


def _field(obj, name):
    try:
        return obj.get(name) if type(obj) is dict else getattr(obj, name, None)
    except Exception:
        return None


def _count(obj, name):
    n = _field(obj, name)
    return n if type(n) is int and n >= 0 else None


def _failure(exc):
    names = {cls.__name__ for cls in type(exc).__mro__}
    if "APITimeoutError" in names or isinstance(exc, TimeoutError):
        return "timeout", None
    if "APIConnectionError" in names or isinstance(exc, ConnectionError):
        return "connect", None
    if "APIStatusError" in names:
        code = _field(exc, "status_code")
        return "status", code if type(code) is int and 100 <= code <= 599 else None
    return "other", None


def observe(call, emit, *, seq, role):
    """Wrap one logical call. Reuse only for its caller-controlled serial retries."""
    if not callable(call) or not callable(emit):
        raise TypeError("expected two synchronous callables")
    if type(seq) is not int or seq < 1 or type(role) is not str or role not in (
        "edit", "compact", "review"
    ):
        raise ValueError("invalid sequence or role")

    def report(ms, result=None, error=None):
        try:
            kind, http = ("ok", None) if error is None else _failure(error)
            usage = _field(result, "usage") if error is None else None
            emit(dict(seq=seq, k=attempt.calls, role=role, ms=ms, kind=kind, http=http,
                      prompt=_count(usage, "prompt_tokens"),
                      completion=_count(usage, "completion_tokens"),
                      total=_count(usage, "total_tokens")))
        except Exception:
            # Do not turn a telemetry fault into a second billable request.
            attempt.report_errors += 1

    def attempt(*args, **kwargs):
        attempt.calls += 1
        start = monotonic_ns()
        try:
            result = call(*args, **kwargs)
        except Exception as exc:
            report((monotonic_ns() - start) // 1_000_000, error=exc)
            raise
        report((monotonic_ns() - start) // 1_000_000, result=result)
        return result

    attempt.calls = attempt.report_errors = 0
    return attempt
