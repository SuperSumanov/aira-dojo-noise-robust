# Paired fold review

This standard-library module checks a prespecified comparison of smaller-is-better
mean losses. It consumes complete paired aggregates, not individual records.
A positive difference favors the challenger.

## Interface

Import `review` from `paired_fold_review`. Call
`review(rows, folds=folds, challenger=name, gates=gates)`. All collections,
including nested records, must be plain tuples. Freeze this plan independently
before inspecting the measurements:

- `folds`: 2 to 16 distinct `(fold_key, count)` pairs. Keys are nonnegative
  integers, counts positive integers, both below 2^31.
- `challenger` and all opponent names must be distinct, case-sensitive ASCII
  identifiers of 1 to 32 characters starting with a letter.
- `gates`: 1 to 16 triples `(opponent, full_gate, deletion_gate)`.
  Each gate is `(operator, threshold)`. Choose `">"` or `">="` separately
  for the full comparison and for omitting any one fold.
- `rows`: one `(fold_key, name, count, mean_loss)` for every planned pair
  of fold and role, in any order. Repeat the declared count. Loss centers
  must be nonnegative. Malformed input raises `ValueError`, not a failed gate.

Losses and thresholds use the same tagged quantities:

- `("exact", x)` is an explicit assertion of mathematical exactness.
  Use only a plain integer or a standard `fractions.Fraction`. Converting a
  rounded observation to a fraction does not make it exact.
- `("observed", x, e)` requires a strictly positive rational absolute error
  bound covering the source calculation, aggregation and reporting errors.
  Here x can also be a finite binary64 float; its exact binary value is the
  center, and one extra ULP is added to the radius in that case. The caller
  must still bound upstream errors. Supply an interval for an approximate
  threshold too.
- Rational inputs have at most 128 bits each for numerator and denominator.
  Booleans, strings for numbers, and numeric subclasses are not accepted.

## Interpretation

Within each panel, sum count times (opponent minus challenger) and divide by
the retained count. Weight the sum of the two absolute errors in the same way.
Arithmetic after conversion is rational, with no independence assumption.
Conservative intervals are not confidence intervals.

The result has a `verdict` and a tuple of `panels`: first the full panel,
then one deletion per declared fold in plan order. Each reports `omit`
(`None` for full), retained `n`, and `comparisons` keyed by opponent.
Each comparison includes `delta` and `threshold` as (center, lower, upper),
the operator `op` and a `verdict`. Disjoint intervals decide the comparison.
Only exact equality distinguishes the two operators. Touching or overlapping
intervals with nonzero uncertainty yield `uncertain`. A single definite
`fail` overrides uncertainty; `pass` requires every comparison to pass.

The caller must verify pairing, comparable units, provenance, completion,
and the numerical bounds. This cannot detect consistently swapped labels,
recover row influence, establish independence or evaluate a new policy.
Omission removes an aggregate from the calculation; nothing is refitted.

## Arithmetic checks

Use CPython 3.12 in a clean directory containing only these three files:

```sh
python -I -B -S test_paired_fold_review.py
```

The tests contain a complete small hand-worked example, including unequal
counts, separate boundary rules, error propagation and invalid inputs.
