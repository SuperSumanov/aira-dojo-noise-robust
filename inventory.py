"""Cross-check a bounded synthetic window against a separately frozen producer inventory."""
from dataclasses import dataclass, asdict
from hashlib import sha256
import json

from handoff import need, ident


def digest(value):
    return sha256(json.dumps(value, allow_nan=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Production:
    run: str
    call: str
    order: int
    episode: int
    attempt: int
    submission: int | None
    kind: str
    generated: tuple
    retained: tuple
    mask: tuple
    template: str
    tokenizer: str
    mask_source: str
    disposition: str
    snapshot: str | None
    delivered: bool | None

    def validate(self):
        need(all(ident(n) for n in (self.run, self.call, self.template, self.tokenizer,
                                     self.mask_source)), 40)
        need(all(type(n) is int and n > 0 for n in (self.order, self.episode, self.attempt)), 40)
        need(self.submission is None or type(self.submission) is int and self.submission > 0, 40)
        need(self.snapshot is None or ident(self.snapshot), 40)
        need(self.delivered is None or type(self.delivered) is bool, 40)
        need(self.kind in {"agent_turn", "compact", "analysis", "host_default"}, 40)
        need(self.disposition in {"keep", "policy_filter", "analysis", "open_tail",
                                  "no_generated_action"}, 41)
        for group in (self.generated, self.retained, self.mask):
            need(type(group) is tuple and all(type(n) is int and n >= 0 for n in group), 42)
        need(len(self.generated) == len(self.mask) and set(self.mask) <= {0, 1}, 42)
        need(tuple(sorted(set(self.retained))) == self.retained and
             all(i < len(self.generated) for i in self.retained), 42)
        if self.kind == "host_default":
            need(not self.generated and self.disposition == "no_generated_action", 41)
        elif self.kind == "analysis":
            need(self.disposition == "analysis" and not any(self.mask), 41)
        elif self.submission is None:
            need(self.disposition == "open_tail", 41)
        else:
            need(self.disposition in ("keep", "policy_filter"), 41)
        if self.disposition == "keep":
            need(bool(self.retained), 41)

    @property
    def effective(self):
        return tuple(i for i in self.retained if self.mask[i]) if self.disposition == "keep" else ()


def freeze(produced):
    """The trusted producer must fix this digest before export. It is not an issuer."""
    need(type(produced) is tuple and produced, 40)
    keys = set()
    last = 0
    for p in produced:
        need(type(p) is Production, 40)
        p.validate()
        need(p.run == produced[0].run and p.call not in keys and p.order > last, 43)
        last = p.order
        keys.add(p.call)
    return digest([asdict(p) for p in produced])


def distinct(rows):
    seen = {}
    for r in rows:
        need(type(r) is dict and ident(r.get("event")) and ident(r.get("run")), 44)
        key = (r["run"], r["event"])
        stamp = digest(r)
        if key in seen:
            need(seen[key] == stamp, 44)
        else:
            seen[key] = stamp
            yield r


def projection(p):
    """Metadata only. All producer decisions, including exclusions, require a row."""
    return dict(run=p.run, call=p.call, episode=p.episode, attempt=p.attempt,
                submission=p.submission, kind=p.kind, order=p.order, disposition=p.disposition,
                template=p.template, tokenizer=p.tokenizer, mask_source=p.mask_source,
                length=len(p.generated), retained=list(p.retained), mask=list(p.mask),
                snapshot=p.snapshot, delivered=p.delivered)


def audit(produced, pinned, reference, parts, *, receipts=None, checkpoint=None):
    need(freeze(produced) == pinned, 45)
    refs = list(distinct(reference))
    need(len(refs) == len(produced), 46)
    expected = []
    for p, ref in zip(produced, refs):
        body = {k: v for k, v in ref.items() if k != "event"}
        need(digest(body) == digest(projection(p)), 47)
        if p.disposition == "keep":
            expected.extend((p, j) for j in p.retained)
    cursor = 0
    for r in distinct(parts):
        need(set(r) == {"event", "run", "call", "template", "tokenizer", "mask_source",
                        "positions", "ids", "mask"}, 48)
        positions, ids, mask = r["positions"], r["ids"], r["mask"]
        need(all(type(xs) is list and xs and all(type(n) is int for n in xs)
                 for xs in (positions, ids, mask)) and len(positions) == len(ids) == len(mask), 48)
        for j, token, bit in zip(positions, ids, mask):
            need(cursor < len(expected), 49)
            p, pos = expected[cursor]
            need((p.run, p.call, pos, p.generated[pos], p.mask[pos], p.template, p.tokenizer,
                  p.mask_source) == (r["run"], r["call"], j, token, bit, r["template"],
                                     r["tokenizer"], r["mask_source"]), 49)
            cursor += 1
    need(cursor == len(expected), 50)
    # Verification is separate from the optional consumer's durable boundary.
    status = None
    counts = {"pool_count": None, "batch_count": None}
    if receipts is not None:
        rows = list(distinct(receipts))
        wanted = [p for p in produced if p.effective]
        need(len(rows) <= len(wanted), 51)
        for row, p in zip(rows, wanted):
            need(set(row) == {"event", "run", "call", "positions", "inventory",
                              "pool", "batch", "applied"} and
                 (row["run"], row["call"], row["inventory"]) == (p.run, p.call, pinned)
                 and digest(row["positions"]) == digest(list(p.effective))
                 and row["applied"] is True and ident(row["pool"]) and ident(row["batch"]), 52)
        if checkpoint is not None:
            need(type(checkpoint) is dict and set(checkpoint) == {"inventory", "receipt_set", "closed"}
                 and checkpoint["inventory"] == pinned and checkpoint["receipt_set"] == digest(rows)
                 and type(checkpoint["closed"]) is bool, 53)
            if checkpoint["closed"]:
                need(len(rows) == len(wanted), 51)
            if checkpoint["closed"] and rows:
                status = True
                counts = {"pool_count": len({r["pool"] for r in rows}),
                          "batch_count": len({r["batch"] for r in rows})}
    return dict(production=len(produced), kept=sum(p.disposition == "keep" for p in produced),
                generated=sum(len(p.generated) for p in produced),
                retained=cursor, eligible=sum(len(p.effective) for p in produced),
                unknown_delivery=sum(p.delivered is None and p.kind != "host_default" for p in produced),
                no_model_action=sum(p.kind == "host_default" for p in produced),
                consumed=status, **counts)
