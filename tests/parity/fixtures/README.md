# Parity fixtures

`legacy_samples/` holds real report pairs and the result files a legacy comparison
tool wrote for them. Names of the tool and its platform must be removed from the HTML
before a file is added here.

The folder is empty in this checkout: the real samples were not available when the
feature was built. Tests that need them are skipped until they are added. Expected set:

| Report | Pair | Legacy result |
|---|---|---|
| HEDGETRADEFUT_E | `EXPECTED_/CANDIDATE_HEDGETRADEFUT_E_20261130.csv` (45 rows; banner line before header) | `PASSED_...` (45 `match`) |
| TRADE_I2 | expected: header only; candidate: 1 row | `FAILED_...` (1 `Single Side Candidate`) |
| TRADE_IA | expected: header only; candidate: 4 rows | `FAILED_...` (4 `Single Side Candidate`) |

The CSV files contain business data (identifiers, amounts). Do not publish this
repository or these fixtures outside the organisation without review.

To add a real sample: drop the four or five files for a report into `legacy_samples/`
(keep the `EXPECTED_`, `CANDIDATE_`, `PASSED_`/`FAILED_` prefixes), sanitise the HTML as
described in `docs/comparison-profiles/01-fixtures-and-legacy-parsers.md`, and run
`pytest tests/parity tests/unit/test_legacy_result_parser.py`.
