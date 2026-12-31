# Report coverage

Audit one method against explicit (task, repeat) pairs in memory. Python 3.10+ with the standard library. The checker performs no file I/O, networking, grading, or model calls.

```python
from coverage_check import Report, check

summary = check(
    [("loss", "x"), ("loss", "y")],
    [Report("loss", "x", True, 0.0, "gold", thresholds=(0.0, 0.2, 0.5))],
    lower_is_better={"loss": True},
    missing="withhold",
)
assert summary["by_task"]["loss"]["mean"] == 0.0
assert summary["missing_keys"] == (("loss", "y"),)
assert summary["mean_pct"] is None
```

## Input

Declare each expected cell as a pair of nonempty, trimmed strings. Supply a direction dictionary covering exactly the declared tasks. Keep the actual repetition IDs, including any gaps. Duplicate or undeclared cells raise `ValueError`. Supply an observed `Report` even for an invalid submission. Omit a report only when its outcome is unknown.

A valid report has a finite numeric score in the floating-point range and one medal class (`gold`, `silver`, `bronze`, or `none`). Invalid reports require `score=None` and `medal="none"`. Optional `thresholds` are ordered from gold to bronze and measured at the reported score precision. Equality qualifies for the best matching tier. Optional `submitted` and `reported_lower` are boolean declarations. A valid but absent submission, a direction mismatch or a conflicting tier appears in `issues` by cell. Calculations retain the reported values for reconciliation. Resolve any issues before using the numbers. Omitted declarations cannot be checked.

## Output

The result separates expected, valid, invalid, missing, and medaled counts overall, by task, and by repeat. Task means and medians use valid scores only, including zero. An empty score set yields `None`.

Choose the missing-report policy explicitly. With `"failure"` every expected slot contributes to its repeat's medal denominator, including missing and invalid outcomes. With `"withhold"` any missing report suppresses both percentages. Neither policy inserts scores. `mean_pct` equally weights the repeat percentages, even when their expected task counts differ. `sem_pct` is their sample standard deviation divided by the square root of the number of repeats, or `None` for a single repeat. This descriptive statistic does not establish independence or matched conditions.

Run the hand-built tests from this directory with `python -B -S -m unittest -v test_coverage_check`.
