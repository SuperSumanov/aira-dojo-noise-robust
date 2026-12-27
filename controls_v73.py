"""Portable control invariants, v73 review edition. No site or job integration.

All times use caller-supplied readings from ONE local clock pair. A transport
must authenticate the origin and session before delivering any messages.
"""
from dataclasses import dataclass
from math import isfinite
from typing import NamedTuple


class Refused(ValueError):
    """A failed check must never be used as a successful observation."""


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def seconds(x):
    require(type(x) in (float, int) and isfinite(x), "invalid timestamp")
    return x


@dataclass(frozen=True)
class Stamp:
    wall: float
    steady: float

    def __post_init__(self):
        seconds(self.wall)
        seconds(self.steady)

    def since(self, earlier):
        require(self.steady >= earlier.steady, "steady clock went backwards")
        return max(self.wall - earlier.wall, self.steady - earlier.steady)


@dataclass(frozen=True)
class Receipt:
    stage: str
    start: Stamp
    final_check: Stamp
    measured: Stamp
    persisted: Stamp
    confirmed: Stamp
    outer: Stamp
    durable: bool
    current: bool

    def margins(self, *, required=10):
        """Reconstruct the two independent margins. Exactly zero always fails."""
        require(self.stage in ("boot", "fit", "timer"), "stage")
        require(self.current is True and self.durable is True, "missing proof")
        require(seconds(required) >= 0, "negative margin")
        sequence = [self.start, self.final_check, self.measured, self.persisted, self.confirmed]
        for a, b in zip(sequence, sequence[1:]):
            require(a.steady <= b.steady and a.wall <= b.wall, "unordered receipt")
        timer = self.stage == "timer"
        prep = self.final_check.since(self.start)
        total = min(180 if timer else 35,
                    self.outer.steady - self.start.steady,
                    self.outer.wall - self.start.wall)
        if timer:
            require(prep < total - 35, "insufficient reserve for final check")
        held = timer and prep >= 35
        total_left = total - self.confirmed.since(self.start)
        live_left = min(total_left, 35 - self.confirmed.since(self.final_check))
        if not held:
            live_left = min(live_left, 35 - self.confirmed.since(self.start))
        require(live_left > 0 and live_left >= required, "expired or below required margin")
        return held, total_left, live_left


class Challenge(NamedTuple):
    source: str
    destination: str
    epoch: int
    sequence: int
    value: str


class Heartbeat:
    """One pair of peers. Each direction must prove liveness independently.

    Pass a new unpredictable value to challenge(). The receiver echoes the
    complete tuple on its own authenticated return path. No read here relies
    on filesystem activity. This class schedules no background work.
    """

    def __init__(self, local, remote, epoch, start):
        require(local and remote and local != remote and type(epoch) is int, "identity")
        self.local, self.remote, self.epoch = local, remote, epoch
        self.last_start = self.last_peer = self.now = start
        self.pending = None
        self.sent = self.received = 0
        self.closed = False
        self.used = set()

    def _check(self, ok, reason):
        if not ok:
            self.closed = True
            raise Refused(reason)

    def check_time(self, at):
        self._check(not self.closed, "closed")
        self._check(at.steady >= self.now.steady and at.wall >= self.now.wall,
                    "clock regression")
        self._check(at.since(self.last_start) < 150 and at.since(self.last_peer) < 150,
                    "old lease expired")
        self.now = at

    def challenge(self, at, value):
        self.check_time(at)
        self._check(self.pending is None and type(value) is str and value
                    and value not in self.used, "repeated or overlapping challenge")
        msg = Challenge(self.local, self.remote, self.epoch, self.sent, value)
        self.used.add(value)
        self.pending = at, msg
        return msg

    def receive(self, at, msg):
        self.check_time(at)
        self._check(type(msg) is Challenge and type(msg.epoch) is int
                    and type(msg.sequence) is int and type(msg.value) is str and msg.value
                    and msg.value not in self.used and msg == Challenge(
                        self.remote, self.local, self.epoch, self.received, msg.value),
                    "foreign or replayed ping")
        self.used.add(msg.value)
        self.last_peer = at
        self.received += 1
        return msg

    def accept(self, at, echo):
        self.check_time(at)
        self._check(self.pending and type(echo) is Challenge and type(echo.epoch) is int
                    and type(echo.sequence) is int and echo == self.pending[1],
                    "wrong echo")
        origin, _ = self.pending
        self._check(at.since(origin) < 150, "expired reply")
        self.last_start = origin
        self.pending = None
        self.sent += 1

    def live(self, at):
        self.check_time(at)
        return self.sent > 0 and self.received > 0


def check_grant(issued_epoch, active_epoch, *, now, expires, original_due, held):
    """A later timer can never extend a permit from an earlier slot."""
    require(type(issued_epoch) is int and type(active_epoch) is int
            and issued_epoch == active_epoch and held is False, "invalid generation")
    require(seconds(now) < min(seconds(expires), seconds(original_due)), "expired grant")


def write_ceiling(capacity, reservations):
    """Count all independent reservations once and reject overlapping writers."""
    require(type(capacity) is int and capacity > 0, "invalid capacity")
    owners, slots, total = set(), set(), 0
    for owner, files in reservations:
        require(type(owner) is int and owner > 0 and owner not in owners and files, "writer")
        owners.add(owner)
        for name, size in files:
            require(type(name) is str and name and name not in slots, "slot alias")
            require(type(size) is int and size > 0, "size")
            slots.add(name)
            total += size
            require(total <= capacity, "aggregate exceeded")
    return total


def audit_targets(parent, children):
    """Return the parent and strict winner by trial identity, in that order."""
    best, top = parent
    require(type(best) is int and best >= 0 and type(top) is int, "parent")
    seen = {best}
    for trial, score, on_time in children:
        require(type(trial) is int and trial >= 0 and trial not in seen, "trial identity")
        seen.add(trial)
        require(type(on_time) is bool, "timing flag")
        if not on_time or score is None:
            continue
        require(type(score) is int, "score type")
        if score > top:
            best, top = trial, score
    return tuple(dict.fromkeys((parent[0], best)))
