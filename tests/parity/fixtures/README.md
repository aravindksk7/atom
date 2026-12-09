# Parity fixtures

Real report pairs and the result files a legacy comparison tool wrote for them are
private business data and are never committed. Keep them in a git-ignored folder outside
the tracked tree and point the tests at it:

```
ATOM_LEGACY_SAMPLES_DIR=<folder> pytest tests/parity tests/unit/test_legacy_result_parser.py
```

Without the variable the tests look in `legacy_samples/` (git-ignored except `.gitkeep`) and
skip what is missing; set `ATOM_REQUIRE_REAL_SAMPLES=1` to fail instead. Expected set:

| Report | Pair | Legacy result |
|---|---|---|
| HEDGETRADEFUT_E | `EXPECTED_/CANDIDATE_HEDGETRADEFUT_E_20261130.csv` (45 rows; banner line before header) | `PASSED_...` (45 `match`) |
| TRADE_I2 | expected: header only; candidate: 1 row | `FAILED_...` (1 `Single Side Candidate`) |
| TRADE_IA | expected: header only; candidate: 4 rows | `FAILED_...` (4 `Single Side Candidate`) |

The CSV files contain business data (identifiers, amounts). Do not publish this
repository or these fixtures outside the organisation without review.

The folder must keep the `EXPECTED_`, `CANDIDATE_`, `PASSED_`/`FAILED_` prefixes. The naming
gate (`scripts/check_neutral_naming.py`) skips git-ignored files, so unsanitised local samples
do not fail it.
