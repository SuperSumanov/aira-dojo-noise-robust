# Frozen CSV intake for keyed_log_loss

Use this adapter when a trusted receiver gets an ordinary probability CSV, while the existing reader requires an exact header order and canonical float text. Reading already supports unordered rows. No labels are needed here.

Pass the original bounded bytes, their **previously registered** SHA-256, and independently established ID and class tuples. Supply the trusted `keyed_log_loss.scoring` module. The caller is responsible for file safety, size limits and immutable association with the right attempt.

```python
receipt = canonicalize(raw, expected_sha256=registered_digest,
                       expected_ids=row_keys, classes=class_names, scoring=scoring)
rows = scoring.read_scores(receipt.payload, expected_sha256=receipt.canonical_sha256,
                           expected_ids=row_keys, classes=class_names)
```

The first field is `id`. UTF-8 with an optional BOM is accepted. Class columns and rows may be permuted. String IDs are matched literally, including leading zeros. Probability fields follow Python float parsing. The original writer enforces the numeric contract on the resulting binary64 values. No missing cells are filled and no probabilities are renormalized. This preserves parsed values, not earlier precision. The returned bytes may have a different digest from the input. Store both digests with the correct immutable artifacts; do not log the receipt object or its payload. Neither digest can prove correct feature pairing or out-of-sample provenance.

## Verify with synthetic input

Use the sibling `keyed_log_loss/scoring.py` from commit `d28a7477e6ee4f4288d2497f3f4eee05202dbb7c` or an identical approved copy. Check original bytes before running:

| File | SHA-256 |
|---|---|
| csv_receipt.py | `fdc7be61642e819b10264f51527051b48685258fe8405ecc7fcf302f39ebe871` |
| test_csv_receipt.py | `7472f2fb802c4821481e20ba735cf144055d5015e7c25eb517227849caf3e1e1` |
| scoring.py (external) | `bb7e7651b29e8e428c5c57f3f7f163b8fc242691b65d9d10d10d680ba9a40ac5` |

From this directory run `python -I -B -S test_csv_receipt.py ../keyed_log_loss/scoring.py` with CPython 3.12 and the standard library. Expect five tests to pass. The supplied argument is a trusted module, not a data file. The tests check its digest before loading it. They neither call a scoring endpoint nor evaluate actual predictions.
