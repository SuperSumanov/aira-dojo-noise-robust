"""A real, deterministic CPU fit on generated points. No external data or exec()."""
import ast
import itertools
import json
import math
import random
import time

from ledger import check, regular, sha
from phase_schema import duplicate_free, bad_constant, finite
from toolbox import FILE_LIMIT

PARENT = "def features(x):\n    return (1.0,)\n"
TERMS = ("1.0", "x", "x*x")


def feature_powers(code):
    """Accept only the AST of a pure polynomial feature declaration."""
    actual = ast.dump(ast.parse(code))
    for size in range(1, len(TERMS) + 1):
        for powers in itertools.permutations(range(len(TERMS)), size):
            terms = ", ".join(TERMS[i] for i in powers)
            template = "def features(x):\n    return (" + terms + ",)\n"
            if actual == ast.dump(ast.parse(template)):
                return powers
    raise ValueError("unsupported feature declaration")


def hyperparameters(raw):
    cfg = json.loads(raw, object_pairs_hook=duplicate_free, parse_constant=bad_constant,
                     parse_float=finite)
    check(type(cfg) is dict and set(cfg) == {"epochs", "lr"}
          and type(cfg["epochs"]) is int and 1 <= cfg["epochs"] <= 500
          and type(cfg["lr"]) in (int, float) and 0 < cfg["lr"] <= 0.25,
          "invalid regression settings")
    return cfg


class PolynomialFit:
    """Host-controlled train_eval adapter. Return a v61-style receipt, not raw outputs."""
    identity = "polynomial-batch-gradient-v1"

    def train_eval(self, tree, ticket, seconds):
        stop = time.monotonic() + seconds
        raw = regular(tree / "solution.py", FILE_LIMIT)
        check(sha(raw) == ticket["program"], "wrong frozen source")
        cfg = hyperparameters(regular(tree / "config.json", FILE_LIMIT))
        powers = feature_powers(raw.decode())
        rng = random.Random(ticket["seed"])

        def example(x):
            return [x**k for k in powers], 0.7 - 1.2*x + 1.8*x*x

        train = [example(rng.uniform(-1, 1)) for _ in range(96)]
        visible = [example((i-20)/20) for i in range(41)]
        weights = [0.0] * len(powers)

        def predict(row):
            return sum(w*z for w, z in zip(weights, row))

        for _ in range(cfg["epochs"]):
            check(time.monotonic() < stop, "CPU trainer deadline")
            grad = [0.0] * len(weights)
            for row, target in train:
                error = predict(row) - target
                for k, z in enumerate(row):
                    grad[k] += error*z
            for k, g in enumerate(grad):
                weights[k] -= 2*cfg["lr"]*g/len(train)

        preds = [predict(row) for row, _ in visible]
        mse = sum((p-y)**2 for p, (_, y) in zip(preds, visible))/len(preds)
        check(math.isfinite(mse), "non-finite metric")
        return dict(status="ok", drained=True, trained=True, train_completed=True,
                    ordinal=ticket["ordinal"], program=ticket["program"], seed=ticket["seed"],
                    snapshot=ticket["workspace"], units=round(2000/(1+mse)),
                    observed_optimizer_steps=cfg["epochs"], artifact=sha([powers, weights]),
                    prediction=sha(preds), feedback=f"steps={cfg['epochs']}; visible_mse={mse:.8f}")
