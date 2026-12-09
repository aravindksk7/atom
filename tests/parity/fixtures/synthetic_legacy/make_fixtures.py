"""Generate the synthetic legacy-result fixtures in this folder.

Everything here is made up. The files copy the *layout* of result files written by a
legacy comparison tool (result HTML with an effective-configuration table, a result CSV
with a ``Matching Result`` column, and the expected/candidate CSV pair) so that the
importer and the parity harness can be exercised without the real samples. They are
never evidence of the legacy tool's behaviour: parity cases built on them are labelled
``synthetic``, not ``observed``.

Run from the repository root: ``python tests/parity/fixtures/synthetic_legacy/make_fixtures.py``
"""
from __future__ import annotations

import csv
import html
import io
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = "/legacy/ReconFiles"
DATE = "20261130"


def _html(ext_ref: str, status: str, script: str, cycle: str, folder: str, stem: str, fields) -> str:
    expected = f"{ROOT}/EXPECTED_CSV_RECON/REPORTS/{folder}/{stem}_{DATE}.csv"
    candidate = f"{ROOT}/CANDIDATE_CSV_RECON/REPORTS/{folder}/{stem}_{DATE}.csv"
    rows = "".join(
        f"<tr><td>{role}</td><td>{html.escape(name)}</td><td>{matcher}</td><td>{param}</td></tr>\n"
        for role, name, matcher, param in fields
    )
    return (
        "<html><head><title>Result</title></head><body>\n"
        f"<H1>Result for teststep Compare: {ext_ref} with Result: {status}---0-Minutes</H1>\n"
        "<h2>Input</h2>\n<table>\n"
        f"<tr><th>Test Script External Reference:</th><td>{script}</td></tr>\n"
        f"<tr><th>Test Cycle:</th><td>{cycle}</td></tr>\n"
        f"<tr><th>Expected (Benchmark) File:</th><td>{expected}</td></tr>\n"
        f"<tr><th>Candidate File:</th><td>{candidate}</td></tr>\n"
        "</table>\n"
        "<h2>Effective used Configuration</h2>\n"
        f"<b>External Reference: {ext_ref}</b>\n"
        "<p>The default matcher Same rounds numbers to 3 digits.</p>\n"
        "<table>\n<tr><th>Type</th><th>Field Name</th><th>Matcher</th><th>Parameter</th></tr>\n"
        f"{rows}</table>\n</body></html>\n"
    )


def _csv(header, rows, banner: str | None = None) -> str:
    buf = io.StringIO()
    if banner is not None:
        buf.write(banner + "\r\n")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buf.getvalue()


# --- HEDGETRADEFUT_E: passing pair, banner line before the header ---------------------------

HEDGE_FIELDS = [
    ("KEY", "Product Description", "None", "None"),
    ("KEY", "Commodity", "None", "None"),
    ("KEY", "Book", "None", "None"),
    ("INFO", "Trade Id", "None", "None"),
    ("MATCHING", "PV01", "Equals", "null"),
]
HEDGE_HEADER = ["Book", "Commodity", "Product Description", "Trade Id", "PV01", "Delta"]


def _hedge_rows(trade_id_base: int):
    rows = []
    for i in range(45):
        rows.append([f"BOOK_{i % 5}", f"COM_{i % 9}", f"PRODUCT {i}", str(trade_id_base + i), f"{i * 1.25:.2f}", f"{i / 7:.6f}"])
    return rows


# --- TRADE_I2 / TRADE_IA: one configuration shared by two file stems ------------------------

TRADE_KEYS = ["Trade Status", "Trade Source ID"]
TRADE_INFO = [
    "USI/UTI Prefix", "USI/UTI Value", "Trade ID", "Prior USI Prefix", "Prior USI Value",
    "Prior UTI Prefix", "Prior UTI Value", "Rejection/Termination Time", "Netting ID",
]
TRADE_SAME = ["Account", "Termination Date"] + [f"Measure {i:02d}" for i in range(1, 27)]   # 28
TRADE_EQUALS = ["Notional Amount"] + [f"Attribute {i:02d}" for i in range(1, 22)]            # 22
TRADE_SUBSTRING = ["Clearing Date"]                                                          # 1

TRADE_FIELDS = (
    [("KEY", n, "None", "None") for n in TRADE_KEYS]
    + [("INFO", n, "None", "None") for n in TRADE_INFO]
    + [("MATCHING", n, "Same (3)", "null") for n in TRADE_SAME]
    + [("MATCHING", n, "Equals", "null") for n in TRADE_EQUALS]
    + [("MATCHING", n, "Substring", "0,10") for n in TRADE_SUBSTRING]
)
TRADE_HEADER = [f[1] for f in TRADE_FIELDS]


def _trade_row(i: int) -> list[str]:
    values = {"Trade Status": "VERIFIED", "Trade Source ID": f"SRC{i:05d}",
              "Clearing Date": "30/11/2026 01:10:38 PM", "Notional Amount": f"{1000000 + i}.00"}
    return [values.get(name, f"v{i}_{j}") for j, name in enumerate(TRADE_HEADER)]


def _result_csv(header, rows, labels) -> str:
    return _csv(header + ["Matching Result"], [r + [label] for r, label in zip(rows, labels)])


def main() -> None:
    files: dict[str, str] = {}
    # Trade Id is an INFO column: it differs on every row and the legacy result still passes.
    expected, candidate = _hedge_rows(100000), _hedge_rows(200000)
    files[f"EXPECTED_HEDGETRADEFUT_E_{DATE}.csv"] = _csv(HEDGE_HEADER, expected, banner=",,,,, > Data")
    files[f"CANDIDATE_HEDGETRADEFUT_E_{DATE}.csv"] = _csv(HEDGE_HEADER, candidate, banner=",,,,, > Data")
    result_rows = [e[:3] + [f"{e[3]}->{c[3]}"] + e[4:] for e, c in zip(expected, candidate)]
    files[f"PASSED_HEDGETRADEFUT_E_{DATE}.csv"] = _result_csv(HEDGE_HEADER, result_rows, ["match"] * len(result_rows))
    files[f"PASSED_HEDGETRADEFUT_E_{DATE}.html"] = _html(
        "HEDGETRADEFUT_INTERNAL", "PASSED", "TSC_Internal_Report_Comparison_HEDGETRADEFUT", "43",
        "INTERNAL/EOD", "HEDGETRADEFUT_E", HEDGE_FIELDS)

    for stem, folder, count in (("TRADE_I2", "INTERNAL/INTRATWO", 1), ("TRADE_IA", "INTERNAL/ADHOC", 4)):
        rows = [_trade_row(i) for i in range(count)]
        files[f"EXPECTED_{stem}_{DATE}.csv"] = _csv(TRADE_HEADER, [])
        files[f"CANDIDATE_{stem}_{DATE}.csv"] = _csv(TRADE_HEADER, rows)
        files[f"FAILED_{stem}_{DATE}.csv"] = _result_csv(TRADE_HEADER, rows, ["Single Side Candidate"] * count)
        files[f"FAILED_{stem}_{DATE}.html"] = _html(
            "TRADE_INTERNAL", "FAILED", "TSC_Internal_Report_Comparison_TRADE", "43", folder, stem, TRADE_FIELDS)

    for name, text in files.items():
        (HERE / name).write_bytes(text.encode("utf-8"))
    print(f"wrote {len(files)} files to {HERE}")


if __name__ == "__main__":
    main()
