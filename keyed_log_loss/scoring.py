"""Keyed multiclass log loss for frozen binary64 probability tables."""
import csv
from dataclasses import dataclass
import hashlib
import io
import math
import sys


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _text(value):
    return (type(value) is str and value and value.strip() == value
            and value.isprintable())


def _axes(ids, classes):
    _require(type(ids) is tuple and ids, "row_keys")
    kind = type(ids[0])
    _require((kind is int and all(type(k) is int for k in ids))
             or (kind is str and all(_text(k) for k in ids)), "row_keys")
    _require(len(set(ids)) == len(ids), "duplicate_key")
    _require(type(classes) is tuple and len(classes) >= 2
             and all(_text(k) and k != "id" for k in classes)
             and len(set(classes)) == len(classes), "class_axis")
    _require(sys.float_info.radix == 2 and sys.float_info.mant_dig == 53, "binary64")


def _row(row, width):
    _require(type(row) is tuple and len(row) == width, "row_width")
    _require(all(type(p) is float and math.isfinite(p) and 0 <= p <= 1 for p in row)
             and abs(math.fsum(row) - 1.0) <= 1e-6, "probabilities")


def render(ids, classes, probabilities):
    """Return canonical UTF-8 CSV bytes. The caller owns the two axis declarations."""
    _axes(ids, classes)
    _require(type(probabilities) is tuple and len(probabilities) == len(ids), "rows")
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(("id", *classes))
    for key, row in zip(ids, probabilities, strict=True):
        _row(row, len(classes))
        writer.writerow((str(key), *(format(p, ".17g") for p in row)))
    return stream.getvalue().encode("utf-8")


def read_scores(payload, *, expected_sha256, expected_ids, classes):
    """Validate a frozen delivery, then return rows in the receiver's declared order."""
    _require(type(payload) is bytes and type(expected_sha256) is str
             and hashlib.sha256(payload).hexdigest() == expected_sha256, "digest")
    _axes(expected_ids, classes)
    wanted = {str(k) for k in expected_ids}
    rows = {}
    try:
        reader = csv.reader(io.StringIO(payload.decode("utf-8"), newline=""), strict=True)
        _require(next(reader, None) == ["id", *classes], "header")
        for parts in reader:
            _require(len(parts) == len(classes) + 1 and parts[0] in wanted
                     and parts[0] not in rows, "membership")
            row = tuple(map(float, parts[1:]))
            _row(row, len(classes))
            _require(all(format(p, ".17g") == text
                         for p, text in zip(row, parts[1:], strict=True)), "representation")
            rows[parts[0]] = row
        _require(len(rows) == len(wanted), "coverage")
    except (ValueError, csv.Error):
        raise ValueError("invalid_csv") from None
    return tuple(rows[str(k)] for k in expected_ids)


@dataclass(frozen=True)
class Score:
    n: int
    loss: float
    hits: int
    clipped_true: int
    clipped_all: int


def score(payload, *, expected_sha256, expected_ids, classes, truth):
    """Equal-weight natural log loss. Supply reference labels only to the receiver."""
    rows = read_scores(payload, expected_sha256=expected_sha256,
                       expected_ids=expected_ids, classes=classes)
    _require(type(truth) is tuple and len(truth) == len(expected_ids), "labels")
    index = {name: i for i, name in enumerate(classes)}
    labels = {}
    for pair in truth:
        _require(type(pair) is tuple and len(pair) == 2, "label_pair")
        key, name = pair
        _require(type(key) is type(expected_ids[0]) and type(name) is str
                 and name in index and key not in labels, "label_key")
        labels[key] = index[name]
    _require(set(labels) == set(expected_ids), "label_coverage")

    eps = sys.float_info.epsilon
    losses = []
    hits = clipped_true = clipped_all = 0
    for key, row in zip(expected_ids, rows, strict=True):
        target = labels[key]
        p = row[target]
        losses.append(-math.log(min(1.0 - eps, max(eps, p))))
        hits += max(range(len(row)), key=row.__getitem__) == target
        clipped_true += int(p < eps or p > 1.0 - eps)
        clipped_all += sum(v < eps or v > 1.0 - eps for v in row)
    return Score(len(rows), math.fsum(losses) / len(rows), hits, clipped_true, clipped_all)
