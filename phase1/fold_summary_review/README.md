# Reviewing a fixed five-fold loss table

This module checks arithmetic on a **complete, already approved** table of
multiclass log losses. Smaller is better. It does not train, score individual
predictions, inspect files or select a model for deployment.

## Input

Call `review(rows, digits=None)` from `fold_review`. Supply a tuple of exactly
25 tuples `(fold, arm, n, loss)`, one per key in any order:

- `fold`: integer 0 through 4. The corresponding counts are 179, 178, 178,
  178 and 178. Each arm uses the same cases in a fold.
- `arm`: one of the abstract names A, B, C, D, E. B is the prespecified
  challenger. Do not rename the observed winner to B.
- `loss`: a nonnegative finite Python float for a native binary64 mean.
  With `digits=k` (1 through 17), use fixed-point ASCII strings with exactly
  k fractional digits and a known error of at most one last-place unit.
  Unsupported types, keys, counts, ranges or incomplete coverage return
  an `error` code, not a negative scientific result.

The caller must verify run completion, shared folds, identity, log base,
clipping and precision before use. The checker cannot detect a mislabeled
but internally consistent table.

## Two different questions

The first of six `panels` pools all 891 observations. The other five omit
folds 0 through 4 in order, renormalizing by the remaining 712 or 713 cases.
Each band is a tuple of exact fractions (nominal, lower, upper).

1. **Fixed comparison** (`main`). For each X other than B, compute the
   count-weighted mean of X minus B. Every full contrast must be at least
   ln(1.01); every deletion contrast must be strictly positive.
   `pass` requires every comparison to be certified. One definite failure
   implies `fail`; otherwise an unresolved comparison implies `uncertain`.
2. **Oracle space** (`choice`). Recompute the best fixed arm in each panel.
   Subtract the weighted mean of the foldwise minimum losses. Apply the
   same full and deletion thresholds. `no_room` rules out that target for a
   policy restricted to choosing one unchanged arm per fold.
   `oracle_only` says only that hindsight has enough room. `uncertain`
   leaves the question open. Using validation labels to choose a different
   arm for each fold is not an executable prediction policy.

`fold_stats` and `delta_stats` describe the five unweighted fold values,
including sample variance. They do not determine either verdict.

## Numerical limits

Assume binary64 row losses from natural logs with true probabilities clipped
to [2^-52, 1 - 2^-52], round-to-nearest arithmetic and accurate summation
(within two ulps). The checker allows 2^-40 per fold mean, an additional
2^-40 for reconstructing paired differences and, when applicable, the
declared display error. It brackets ln(1.01) with alternating series terms
through orders six and seven plus a numerical allowance of 2^-40.
A displayed tie need not be exact. An interval crossing a decision boundary
cannot certify that comparison.

These aggregates cannot reconstruct individual paired losses, the effect
of deleting one observation, independent evaluation, run cost or whether
an agent generated a better program.

## Arithmetic tests

With CPython 3.12 and the standard library, run from this directory:

```sh
python -I -B -S test_fold_review.py
```

The tests use only constant and unit-column fixtures, including rejection
cases. No dataset, external service or project installation is required.
