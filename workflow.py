"""One writer, an explicit pause, and replay-only validation after closure."""
import copy
import json
from pathlib import Path
import sys
import time

from bindings import Backend, frozen
from durable import NS, Exhausted, validate_fit
from fixture import RuleActor
from ledger import atomic, check, encoded, owner, rd, regular, sha
from phase_schema import duplicate_free, bad_constant, finite
from qualification import Rehearsal, PauseForRecovery, PrefixEnd
from search import Session
import stream
from training import PolynomialFit, hyperparameters

HERE = Path(__file__).resolve().parent
SEAL = "qualification.prefix.json"


class LocalClock:
    """Use both clocks. Local demo continuation assumes the same host and boot."""
    def read(self):
        wall, mono = time.time_ns(), time.monotonic_ns()
        return dict(wall=wall/NS, mono=mono/NS, wall_ns=wall, mono_ns=mono,
                    boot="local-same-boot-required")


def load_config(path):
    return json.loads(regular(path, 4096), object_pairs_hook=duplicate_free,
                      parse_constant=bad_constant, parse_float=finite)


def contract(backend):
    cfg = backend.config
    check(type(cfg) is dict and set(cfg) == {"seed", "fit_seed", "training"}
          and all(type(cfg[k]) is int and 0 <= cfg[k] < 2**31 for k in ("seed", "fit_seed")),
          "invalid config or seed")
    hyperparameters(encoded(cfg["training"]))
    check(type(backend.actor.synthetic) is bool and backend.actor.identity
          and backend.trainer.identity, "missing adapter identity")
    sources = {p.name: sha(p.read_bytes()) for p in HERE.glob("*.py")}
    return dict(purpose="qualification", arm="workspace", synthetic=backend.actor.synthetic,
                backend=backend.identity, actor=backend.actor.identity,
                trainer=backend.trainer.identity, parent=sha(backend.parent.encode()),
                local_demo=True, sources=sha(sources), python=list(sys.version_info[:3]),
                config=cfg, seed=cfg["seed"], fit_seed=cfg["fit_seed"])


def audit(tape, backend, operations, tip):
    """Validate a closed prefix *before* allowing a new effect, including both trees."""
    check(type(operations) is int and 0 < operations <= 10000, "invalid local prefix size")
    view = copy.copy(tape)
    view.cursor, view.tip = operations, tip
    expected = {view.file(i, k) for i in range(operations) for k in ("intent", "commit", "body")}
    check(set(view.path.rglob("*.json")) == expected, "unknown effect or incomplete tape; no retry")
    current = git = None
    fits = []
    for req, _, end, body in view.events():
        role = req["role"]
        if role in ("init", "tool"):
            current, git = body["workspace"], body["git"]
        if role in ("parent", "train"):
            validate_fit(body)
            ordinal = len(fits)
            ticket = rd(tape.root / "fits" / str(ordinal) / "ticket.json")
            check(req["key"] == sha(ticket) and ticket["ordinal"] == body["ordinal"] == ordinal
                  and ticket["program"] == body["program"] and ticket["seed"] == body["seed"]
                  and ticket["workspace"] == body["snapshot"] == current and ticket["git"] == git
                  and body["trained"] is True and body["observed_optimizer_steps"] > 0,
                  "fit ticket or receipt mismatch")
            tree = frozen(tape.root, current)
            check(sha(regular(tree / "solution.py", 2 << 20)) == body["program"],
                  "program not in frozen tree")
            if not ordinal:
                check(regular(tape.root / "fits/0/solution.py", 2 << 20) == backend.parent.encode(),
                      "initial parent mismatch")
            ok = not end["late"] and body["status"] == "ok"
            fits.append(dict(ordinal=ordinal, event=req["index"], snapshot=current,
                             status="timeout" if end["late"] else body["status"],
                             steps=body["observed_optimizer_steps"],
                             score=body["units"]/2000 if ok else None))
        if role in ("generate", "compact") and isinstance(backend.actor, RuleActor):
            check(body["prompt_ids"] == list(encoded(body["wire"]["messages"]))
                  and body["response_ids"] == list(body["text"].encode())
                  and body.get("logprobs") is None, "synthetic token provenance")
    backend.project.check_current(current, git)
    return fits


def run_stage(root, stage, *, config=None, actor=None, trainer=None):
    """start -> resume -> verify. No implicit resume or missing-effect repair."""
    check(stage in ("start", "resume", "verify"), "unknown stage")
    root = Path(root).resolve()
    check(not root.is_relative_to(HERE), "keep demo output outside the source directory")
    start = stage == "start"
    verify = stage == "verify"
    if start:
        if config is None:
            config = load_config(HERE / "config.example.json")
        root.mkdir(parents=True, exist_ok=False)
    else:
        check((root / "origin.json").is_file() and (root / "pause.json").is_file(),
              "no completed Compact checkpoint")
        if config is None:
            config = rd(root / "origin.json")["contract"]["config"]

    with owner(root):
        backend = Backend(root, config, actor if actor is not None else RuleActor(),
                          trainer if trainer is not None else PolynomialFit())
        paused = None if start else rd(root / "pause.json")
        check((root / SEAL).is_file() == verify, "wrong stage for this directory")
        check(not (root / "final.json").exists(), "not a demo prefix")
        tape = Rehearsal(root, contract(backend), LocalClock(), paused)
        if not start:
            check(time.monotonic_ns() >= tape.origin["start"]["mono_ns"], "clock reset")
            if verify:
                seal = rd(root / SEAL)
                audit(tape, backend, seal["operations"], seal["tip"])
            else:
                fits = audit(tape, backend, paused["cursor"], paused["tip"])
                check(len(fits) == 2, "resume only at the first-feedback checkpoint")

        session = Session(tape, backend)
        try:
            session.workspace()
        except PauseForRecovery:
            check(start, "unexpected second pause")
            fits = audit(tape, backend, tape.cursor, tape.tip)
            check(len(fits) == 2, "expected parent and one submission before recovery")
            return dict(stage="paused", operations=tape.cursor, tip=tape.tip, fits=fits,
                        synthetic_actor=backend.actor.synthetic)
        except PrefixEnd:
            check(not start and tape.restored and tape.compacted, "missing recovery")
        except Exhausted as exc:
            raise RuntimeError("rehearsal clock exhausted") from exc
        else:
            raise RuntimeError("unexpected early return")

        fits = audit(tape, backend, tape.cursor, tape.tip)
        check(len(fits) == 3 and len({f["snapshot"] for f in fits}) == 3, "incomplete fits")
        seal = dict(operations=tape.cursor, tip=tape.tip)
        out = root / "export"
        if verify:
            check(seal == rd(root / SEAL), "replay did not reach the same end")
            index = stream.verify(tape, out)
        else:
            atomic(root / SEAL, seal)
            index = stream.export(tape, out, qualification=True)
        check(index["training_ready"] is False, "invalid training readiness flag")
        proof = index["compact29"]["accepted"][0]
        return dict(stage="verified" if verify else "exported", synthetic_actor=backend.actor.synthetic,
                    fits=fits, selected=session.best["ordinal"], **seal, rows=index["rows"],
                    compact=dict(before=proof["before"], after=proof["after"],
                                 successor=proof["successor"], checkpoint=paused["cursor"]),
                    chain=index["chain"], training_ready=False)
