# Keyed multiclass log loss

A small, standard-library receiver for frozen probability tables. Requires Python 3.10 or later with binary64 floats. Run the hand-written checks from the directory containing these three files with `python -B -m unittest -v test_scoring`.

## Contract

- `render(ids, classes, probabilities)` takes tuples. IDs are distinct integers or distinct printable strings, with a single ID type throughout. Classes are a tuple of at least two distinct printable strings in the exact column order. Neither set of strings may be empty or padded. The first column name `id` is reserved. Probability rows consist of floats in [0, 1]. Row sums must be within 1e-6 of one. The writer produces UTF-8 CSV bytes with 17 significant digits.
- `read_scores(payload, *, expected_sha256, expected_ids, classes)` verifies the exact bytes and checks the declared column order and full ID coverage. A numeric ID uses its canonical decimal spelling. Quoted CSV fields are supported. The probability text must round-trip to the writer's formatting. The result is a tuple of rows in the receiver's ID order. No filling, rescaling or column inference is performed.
- `score(payload, *, expected_sha256, expected_ids, classes, truth)` takes the same arguments plus a tuple of (ID, class name) pairs, in any order. The full declared axis remains in force if some classes have no true instances. The result includes the number of rows, equal-weight mean natural log loss, top-one hits, and the number of true-class and total probabilities outside the clipping interval. For the loss only, true-class probabilities are clipped to [epsilon, 1 − epsilon] using binary64 machine epsilon. Hits use the unclipped values and the first declared class on a tie.

## Trust boundary

A trusted caller fixes membership and class order independently and registers the SHA-256 of each frozen delivery before releasing labels to the receiver. Never provide labels to the writer. A table with values paired to the wrong inputs may be internally consistent. Byte identity alone cannot detect that error. The scorer has no file, training, selection or deployment interface. The caller remains responsible for split integrity and custody. The tests use only hand-constructed constants.
