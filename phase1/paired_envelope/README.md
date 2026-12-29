# Paired envelope bounds

Given two nonnegative mean losses per fold, how low could the loss be if an
oracle picked the better endpoint **separately for each item**? This module
uses only aggregate constraints. It neither scores observations nor chooses
a deployable rule. If paired losses are already available, averaging their
itemwise minima directly is more informative.

## Interface

Import `review` from `paired_envelope` and call
`review(rows, plan=plan, roles=roles)`. Use plain tuples for all collections
and records. Fix the axes and certified bounds independently of the result.

- `plan`: 1 to 16 records `(key, n, t, a, b)`. Each distinct fold key is a
  nonnegative integer. Counts are integers with n positive and 0 <= t <= n.
  Keys and counts must be below 2^31. At most t item differences may be
  nonzero; use n if no smaller cap is guaranteed. Each left-minus-right
  difference lies in [-a, b]. Supply a and b as nonnegative, outward-safe
  rationals, not estimated quantiles.
- `roles`: ordered names (left, right, optional challenger). Names must be
  distinct case-sensitive ASCII identifiers starting with a letter, up to
  32 characters.
- `rows`: one `(key, role, n, mean)` per planned combination in any order,
  with counts matching the plan. No per-item input or custom weights.
- `mean`: either `("exact", value)` for a mathematically exact rational, or
  `("observed", value, error)` with a strictly positive rational absolute
  error bound. Centers must be nonnegative. Observed centers may also be
  finite binary64 floats: the module uses their exact binary values and adds
  one ULP to the stated radius. Include upstream calculation and reporting
  error in your bound. Do not declare rounded observations exact.

Rationals are plain integers or standard-library `Fraction` objects whose
supplied numerator and denominator each fit in 128 bits in magnitude.
Booleans, numeric strings and subclasses are not accepted.

## What the result means

For a fold let x and y be the two totals and D = x - y. Feasibility requires
-ta <= D <= tb. With j positive differences, the sum of positive parts is
at most min(jb, D + (t-j)a). Maximizing over integer j is equivalent to
packing the shifted sum D + ta into t slots of size a+b: fill k whole slots
and place the remainder r in one more if needed. This attains the bound
B = kb + max(0, r-a), or zero when t or a+b is zero. Nonnegative losses
also cap the gain at x. The oracle total ranges from max(0, x-B) to min(x,y).

Mean intervals are intersected with the nonnegative domain. The smallest
jointly feasible totals minimize the oracle loss because B is nondecreasing
with slope at most one. Largest possible gain may use a different corner.
All retained arithmetic is rational; no iteration over n or t is needed.

- `n`: total count. `oracle`: lower and upper bounds on the oracle mean.
  `gain_upper`: maximum possible mean gain from the left endpoint. Fold
  totals are summed before division by n; do not subtract independently
  optimized endpoints to reconstruct a contrast.
- `partial`: at least one nonnegative endpoint rectangle includes an
  infeasible difference. `centers_feasible`: all pairs of centers are
  feasible. Bounds use the feasible portion even if a center is infeasible.
  Empty feasibility or malformed input raises `ValueError`.
- `margin_lower`: oracle lower mean minus challenger upper mean.
  Only a strictly positive margin returns `excluded`: the challenger could
  not have loss at least the better of the endpoints on every item.
  Contact and overlap give `not_certified`, not evidence that a particular
  rule exists. Without a challenger the margin is `None` and the status
  is `bounds_only`.

For log loss with common monotone clipping, a final probability vector
bounded coordinatewise by the two endpoints' maximum satisfies this
itemwise constraint. Check it on the actual readout, not before a later
normalization. The bounds are sharp for the scalar constraints alone,
not necessarily under additional probability or dependence constraints.
They are deterministic, not confidence intervals. Callers must certify
pairing, complete common coverage, equal item weights, numerical bounds,
and permission to share even pooled results. Do not use small groups or
repeated queries to reveal individual information.

## Checks

Use CPython 3.12 in a clean directory containing only these three files.

```sh
python -I -B -S test_paired_envelope.py
```

The standard-library tests use hand-built arithmetic examples and a fixed
grid of 285 rational cases compared with an independent integer scan.
No external inputs are required.
