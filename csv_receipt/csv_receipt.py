"""Canonical CSV ingress for a trusted keyed_log_loss caller. No labels or file I/O."""
import csv
from hashlib import sha256
from io import StringIO
from typing import NamedTuple


class Receipt(NamedTuple):
    raw_sha256: str
    canonical_sha256: str
    payload: bytes


def canonicalize(raw, *, expected_sha256, expected_ids, classes, scoring):
    """Align an already bounded byte string; trust neither its axes nor its digest."""
    if (type(raw) is not bytes or type(expected_sha256) is not str
            or sha256(raw).hexdigest() != expected_sha256):
        raise ValueError("raw_digest")
    if type(expected_ids) is not tuple or type(classes) is not tuple:
        raise ValueError("axes")
    try:
        stream = StringIO(raw.decode("utf-8-sig"), newline="")
        reader = csv.reader(stream, strict=True)
        header = next(reader, [])
        if (len(header) != len(classes) + 1 or header[0] != "id"
                or len(set(header)) != len(header) or set(header[1:]) != set(classes)):
            raise ValueError("header")
        positions = {label: i for i, label in enumerate(header)}
        columns = tuple(positions[label] for label in classes)
        ids = tuple(str(k) for k in expected_ids)
        pending = set(ids)
        rows = {}
        for fields in reader:
            if len(fields) != len(header) or fields[0] not in pending:
                raise ValueError("identity")
            key = fields[0]
            pending.remove(key)
            rows[key] = tuple(float(fields[i]) for i in columns)
        if pending:
            raise ValueError("incomplete")
        # The existing writer owns axis types, ranges, row sums and float formatting.
        output = scoring.render(expected_ids, classes, tuple(rows[i] for i in ids))
    except (ValueError, csv.Error, OverflowError, TypeError):
        raise ValueError("invalid_csv") from None
    return Receipt(expected_sha256, sha256(output).hexdigest(), output)
