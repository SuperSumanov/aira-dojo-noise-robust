# A lower bound for a fixed probability mixture

Can a preselected mixture beat a threshold using only fold summaries and a known support? This pure function bounds **mean natural log loss of A minus mean natural log loss of the mixture**. A positive result favors the mixture. Each observation has equal weight.

```python
from decimal import Decimal
from fractions import Fraction
from mixture import certify

result = certify(
    weight=Fraction(1, 2),
    support=[(Decimal("0.5"), Decimal("0.5"), 0, 0, 1), (2, 2, 0, 0, 0)],
    folds=[(2, 2, Decimal("-0.8"), Decimal("0.8"), 0, 0)],
    slopes=[(0, 0)],
    capacity_weight=0,
    threshold=0,
)
assert result.status == "guaranteed"
```

The example forces one observation at each ratio. Their mixture ratios multiply to 9/8. With a wider interval from −1.4 to 1.4, both observations could have ratio 0.5 or both could have ratio 2. These produce opposite signs, so the result is `unknown`.

## Input contract

Choose a fixed weight `0 < u < 1` for the mixture `(1-u) A + u B`. For each variable observation let `x = ln(B_y / A_y)` at its true outcome and let `v` be a known auxiliary quantity. Every other observation must contribute exactly zero improvement. Supply lists or tuples of rows. Use integers, fractions or finite decimals. Supply counts and group flags as plain integers. Floats and booleans are rejected.

| Argument | Meaning |
|---|---|
| `support` | Rows `(ratio_low, ratio_high, v_low, v_high, group)` cover all possible variable observations. Ratio bounds are positive and refer to B divided by A **before** taking logs. Group is 0 or 1. Include all possible tie cases. A single group is allowed. |
| `folds` | Rows `(n, t, D_low, D_high, W_low, W_high)` give the total count, number of variable terms, and intervals for the **sums** of x and v over those t terms. Require n positive and t between zero and n inclusive. |
| `slopes` | Nonnegative pairs `(p, r)` for lower planes in x and v. Include `(0, 0)` for the simplest constant planes. |
| `capacity_weight` | A nonnegative coefficient λ on v in the integer count bound. Use zero if no auxiliary quantity is needed, with v and W fixed at zero. |
| `threshold` | Required reduction in mean natural log loss per observation. Defaults to zero. |

All intervals are closed. Widen them **before** calling to cover rounding, including error in any reported means converted to sums. The caller must establish feasible summaries, correct pairing, exhaustive support, and the same observations and denominators for both distributions. The formula requires positive true-outcome probabilities and scoring without changes from clipping. Use pre-agreed group assignments where support cells overlap.

- `ValueError` signals invalid fields or detected contradictions. The count checks do not solve general feasibility.
- `guaranteed` means the exact rational `lower` strictly exceeds the supplied threshold, conditional on the contract.
- `unknown` means the certificate is insufficient, including equality. It cannot establish defeat.

## How the bound works

For each variable term the gain is `h(x) = ln(1-u + u exp(x))`. In each group take the smallest `h_low - p*x_high - r*v_high` across its support cells as intercept b. This gives a lower plane because h increases and both slopes are nonnegative.

Let C be the largest upper bound on `x + λv` in a group. If C₁ < C₀, at most `floor((t*C₀ - D_low - λ*W_low)/(C₀ - C₁))` terms can belong to group 1, capped at t. Otherwise use t. Multiply this upper count by `min(0, b₁-b₀)` and add `p*D_low + r*W_low + t*b₀`. Decreasing a group intercept is the only case in which the upper count is needed. For slopes strictly between zero and one in x, also check the ordinary tangent to h with that slope. Take the maximum lower bound **per fold**, sum and divide by total n.

Integer logarithms use 80-digit Decimal rounding with adjacent values taken outward. Rational logarithms subtract these intervals. Remaining arithmetic uses fractions, including the integer floor. The bound applies only to the supplied observations. No new predictions are scored.

## Reproduce

With Python 3.12 and only the standard library, run `python -I -B -S test_mixture.py` from this directory. The tests use handmade intervals and small exhaustive products.
