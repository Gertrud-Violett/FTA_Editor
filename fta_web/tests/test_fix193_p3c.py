"""The unit a failure-rate column header states: read exactly, never guessed.

A header may give a unit only when its unit text is per hour, per year, 10^-6 or per million
(hours, or no base) or 10^-9 or per billion (hours, or no base). It may answer "no unit" for
any of these, but never another unit. A header that names any other number, power, scale word
or time base, or none at all, has no unit.
"""
from __future__ import annotations

import pytest

from fta_web import fmea_import

UNSUPPORTED = (None, True)
NONE = (None, False)


def read_or_none(header, expected):
    """The unit read from ``header`` is the expected one or none, and none when none is expected."""
    got = fmea_import.header_lambda_unit(header)
    assert got in (expected[0], None), (header, got)
    if expected[0] is None:
        assert got is None, (header, got)

NEG6 = ["10^-6", "1E-06", "1e-6", "1.0e-6", "10^(-6)", "10^{-6}", "10\u207b\u2076",
        "\u00d710\u207b\u2076", "1E-6", "10**-6"]
NEG9 = ["10^-9", "1E-09", "1e-9", "1.0E-9", "10^(-9)", "10^{-9}", "10\u207b\u2079",
        "\u00d710\u207b\u2079"]
POS6 = ["10^6", "1e6", "1E+06", "1.0e6", "1000000", "1,000,000", "10\u2076", "10**6",
        "10^{6}", "1e+6"]
POS9 = ["10^9", "1e9", "1E+09", "1.0e9", "1000000000", "1,000,000,000", "10\u2079", "10**9",
        "10^{9}"]

EN_HOURS = ["h", "hr", "hours"]
EN_YEARS = ["y", "year"]
EN_OTHER = ["day", "month", "s", "week", "cycle", "demand", "km", "min"]
JA_OTHER = ["\u65e5", "\u9031", "\u6708", "\u56de", "\u79d2", "\u5206"]


def _cases():
    out = []
    for scale, neg, pos, unit in ((6, NEG6, POS6, "FPMH"), (9, NEG9, POS9, "FIT")):
        for s in neg:
            for base in EN_HOURS:
                out.append((f"\u03bb ({s}/{base})", (unit, False)))
            out.append((f"\u03bb ({s})", (unit, False)))
            out.append((f"\u6545\u969c\u7387 ({s}/\u6642\u9593)", (unit, False)))
            for base in EN_YEARS + EN_OTHER:
                out.append((f"\u03bb ({s}/{base})", UNSUPPORTED))
            out.append((f"\u6545\u969c\u7387 ({s}/\u5e74)", UNSUPPORTED))
            for base in JA_OTHER:
                out.append((f"\u6545\u969c\u7387 ({s}/{base})", UNSUPPORTED))
        for s in pos:
            for base in EN_HOURS:
                out.append((f"Failure rate per {s} {base}", (unit, False)))
            out.append((f"\u6545\u969c\u7387 (/{s}\u6642\u9593)", (unit, False)))
            out.append((f"\u6545\u969c\u7387 ({s}\u6642\u9593\u3042\u305f\u308a)", (unit, False)))
            for base in EN_YEARS[1:] + EN_OTHER[:3]:
                out.append((f"Failure rate per {s} {base}s", UNSUPPORTED))
            out.append((f"\u6545\u969c\u7387 ({s}\u5e74\u3042\u305f\u308a)", UNSUPPORTED))
            out.append((f"\u6545\u969c\u7387 ({s}\u65e5\u3042\u305f\u308a)", UNSUPPORTED))
    return out


GENERATED = _cases()


@pytest.mark.parametrize("header,expected", GENERATED)
def test_every_written_form_of_a_supported_scale_with_each_base(header, expected):
    read_or_none(header, expected)


EXPLICIT = [
    # units that are stated
    ("\u03bb (FIT)", ("FIT", False)),
    ("\u03bb (FITs)", ("FIT", False)),
    ("\u6545\u969c\u7387(FIT)", ("FIT", False)),
    ("\u03bb (FPMH)", ("FPMH", False)),
    ("Failures per million hours", ("FPMH", False)),
    ("Failures per billion hours", ("FIT", False)),
    ("failures per 100\u4e07\u6642\u9593", ("FPMH", False)),
    ("\u6545\u969c\u7387 (100\u4e07\u6642\u9593\u3042\u305f\u308a)", ("FPMH", False)),
    ("\u6545\u969c\u7387 (\u767e\u4e07\u6642\u9593\u3042\u305f\u308a)", ("FPMH", False)),
    ("\u6545\u969c\u7387 (10\u5104\u6642\u9593\u3042\u305f\u308a)", ("FIT", False)),
    ("\u6545\u969c\u7387 (\u5341\u5104\u6642\u9593\u3042\u305f\u308a)", ("FIT", False)),
    ("\u6545\u969c\u7387 (/10\u2079\u6642\u9593)", ("FIT", False)),
    ("\u6545\u969c\u7387 (/10\u2076\u6642\u9593)", ("FPMH", False)),
    ("\u03bb (per 10\u2076 hours)", ("FPMH", False)),
    ("\u03bb (per 10\u2079 hours)", ("FIT", False)),
    ("\u03bb (/h)", ("h", False)),
    ("\u03bb [/h]", ("h", False)),
    ("rate per hour", ("h", False)),
    ("rate (1/hr)", ("h", False)),
    ("\u6545\u969c\u7387 [/\u6642\u9593]", ("h", False)),
    ("\u6545\u969c\u7387 (/\u6642)", ("h", False)),
    ("\u6545\u969c\u7387 [/\u5e74]", ("y", False)),
    ("rate per year", ("y", False)),
    ("\u03bb (1/y)", ("y", False)),
    ("\u03bb (/yr)", ("y", False)),
    # a header that names no unit
    ("Lambda", NONE),
    ("Failure rate", NONE),
    ("\u6545\u969c\u7387", NONE),
    ("\u03bb2", NONE),
    ("Rate 2", NONE),
    ("Rate B", NONE),
    ("\u03bb1 (FIT)", ("FIT", False)),
    # unsupported: other numbers, powers, scale words
    ("\u6545\u969c\u7387 (/10\u2079\u6642\u9593)".replace("\u2079", "\u2078"), UNSUPPORTED),
    ("\u03bb (per 10\u2076 hours)".replace("\u2076", "\u2075"), UNSUPPORTED),
    ("10^-6/day", UNSUPPORTED),
    ("\u03bb 10^-6/\u65e5", UNSUPPORTED),
    ("\u03bb 10^-6/\u6708", UNSUPPORTED),
    ("\u03bb 10^-6/month", UNSUPPORTED),
    ("\u03bb 10^-6/s", UNSUPPORTED),
    ("per million days", UNSUPPORTED),
    ("\u03bb 10^6\u5e74\u3042\u305f\u308a", UNSUPPORTED),
    ("\u03bb per 10 million hours", UNSUPPORTED),
    ("\u03bb 10\u4e07\u6642\u9593", UNSUPPORTED),
    ("\u03bb 1000\u4e07\u6642\u9593", UNSUPPORTED),
    ("\u03bb 100\u5104\u6642\u9593", UNSUPPORTED),
    ("\u03bb 10E-6/h", UNSUPPORTED),
    ("\u03bb 10e-6/h", UNSUPPORTED),
    ("\u03bb E-06/h", UNSUPPORTED),
    ("\u03bb e-06/h", UNSUPPORTED),
    ("\u03bb (10^-5/h)", UNSUPPORTED),
    ("\u03bb (10^-7/h)", UNSUPPORTED),
    ("\u03bb (10^-3/h)", UNSUPPORTED),
    ("\u03bb per thousand hours", UNSUPPORTED),
    ("\u03bb per 1000 hours", UNSUPPORTED),
    ("\u03bb per 100 hours", UNSUPPORTED),
    ("\u03bb per 10 hours", UNSUPPORTED),
    ("\u03bb 10/h", UNSUPPORTED),
    ("\u03bb per 2 hours", UNSUPPORTED),
    ("\u03bb per million years", UNSUPPORTED),
    ("\u03bb per billion years", UNSUPPORTED),
    ("\u03bb (FIT/year)", UNSUPPORTED),
    ("\u03bb (FPMH/y)", UNSUPPORTED),
    ("\u03bb per million cycles", UNSUPPORTED),
    ("\u03bb per million demands", UNSUPPORTED),
    ("\u03bb per million km", UNSUPPORTED),
    ("\u03bb per million miles", UNSUPPORTED),
    ("\u03bb per hour per year", UNSUPPORTED),
    ("\u6545\u969c\u7387 (100\u4e07\u56de\u3042\u305f\u308a)", UNSUPPORTED),
    ("\u6545\u969c\u7387 (/\u79d2)", UNSUPPORTED),
    ("\u6545\u969c\u7387 (/\u65e5)", UNSUPPORTED),
    ("\u6545\u969c\u7387 (/\u9031)", UNSUPPORTED),
    ("\u6545\u969c\u7387 (/\u5206)", UNSUPPORTED),
    ("\u6545\u969c\u7387 (\u767e\u4e07\u5e74\u3042\u305f\u308a)", UNSUPPORTED),
    ("\u03bb (/day)", UNSUPPORTED),
    ("\u03bb (/min)", UNSUPPORTED),
    ("\u03bb (/week)", UNSUPPORTED),
    ("\u03bb (/unit)", UNSUPPORTED),
]


@pytest.mark.parametrize("header,expected", EXPLICIT)
def test_explicit_headers(header, expected):
    read_or_none(header, expected)


@pytest.mark.parametrize("header", [h for h, e in GENERATED + EXPLICIT if e == UNSUPPORTED])
def test_an_unsupported_header_gives_no_unit(header):
    assert fmea_import.header_lambda_unit(header) is None


def test_the_table_has_at_least_120_headers():
    assert len(GENERATED) + len(EXPLICIT) >= 120


# ---- the unit the page selects after another column is picked ---------------------------

from fta_web.tests.test_fix193_p3 import body, client, write_csv  # noqa: E402,F401


def test_the_preview_gives_a_unit_only_for_a_column_whose_header_states_one(client, tmp_path):
    path = write_csv(tmp_path, "cols.csv", [
        ["ID", "Item", "\u03bb (FIT)", "Rate B", "Rate (10^-6/year)", "Per year"],
        ["A", "Pump", "120", "1e-6", "2.5", "0.5"],
        ["B", "Valve", "80", "2e-6", "4", "0.2"]])
    preview = body(client.post("/api/fmea/preview", json={"path": str(path)}))
    units = preview["columnUnit"]
    assert units["\u03bb (FIT)"] == "FIT"
    assert not {"Rate B", "Rate (10^-6/year)", "Item"} & set(units)


# ---- the Word report leaves no placeholder in a Japanese issue ------------------------------

import re  # noqa: E402

from fta_web import report_docx  # noqa: E402


def _issue_templates():
    out = []
    for key, template in report_docx.L10N["ja"].items():
        parts = key.split(".")
        if parts[0] != "val" or len(parts) < 2 or not parts[1].isupper():
            continue
        out.append((parts[1], parts[2] if len(parts) > 2 else None,
                    parts[3] if len(parts) > 3 else None, template))
    return out


@pytest.mark.parametrize("code,kind,cause,template", _issue_templates())
def test_no_issue_code_leaves_a_placeholder_in_the_japanese_report(code, kind, cause, template):
    params = {name: "7" for name in re.findall(r"\{(\w+)\}", template)
              if name != "targetName"}
    params["targetId"] = "N7"
    if kind:
        params["kind"] = kind
    if cause:
        params["cause"] = cause
    issue = {"code": code, "message": "x", "params": params}
    named = report_docx._issue_message("ja", issue, {"N7": "Pump"})
    assert not re.search(r"\{\w+\}", named), named
    if "{targetName}" in template:
        assert "Pump" in named
    unnamed = report_docx._issue_message("ja", issue, {})
    assert not re.search(r"\{\w+\}", unnamed), unnamed
    if "{targetName}" in template:
        assert "N7" in unnamed


def test_there_are_issue_templates_to_check():
    assert len(_issue_templates()) >= 20


# ---- a stored median that the point value lies outside of --------------------------------------

from fta_web import uncertainty  # noqa: E402


def test_the_shown_numbers_differ_where_the_point_is_just_outside_an_edge():
    got = uncertainty.centre_outside_range({"dist": "lognormal", "median": 0.006, "ef": 2.0}, 0.0029999)
    assert got is not None
    assert got["point"] != got["low"] and got["point"] != got["high"]
    assert got["point"] == pytest.approx(0.0029999, rel=1e-6)
    assert got["low"] == pytest.approx(0.003, rel=1e-9)


def test_the_shown_numbers_differ_above_the_range_too():
    got = uncertainty.centre_outside_range({"dist": "lognormal", "median": 0.006, "ef": 2.0}, 0.0120004)
    assert got is not None
    assert got["point"] != got["high"] and got["point"] != got["low"]


def test_three_figures_stay_where_they_already_differ():
    got = uncertainty.centre_outside_range({"dist": "lognormal", "median": 0.006, "ef": 2.0}, 0.02)
    assert got == {"point": 0.02, "median": 0.006, "low": 0.003, "high": 0.012}


def test_a_value_below_the_range_is_found_at_a_very_large_error_factor():
    got = uncertainty.centre_outside_range({"dist": "lognormal", "median": 1e-3, "ef": 1e9}, 1e-13)
    assert got is not None and got["point"] == 1e-13
    assert uncertainty.centre_outside_range({"dist": "lognormal", "median": 1e-3, "ef": 1e9}, 1e-15) is not None


def test_a_value_on_an_edge_is_inside():
    assert uncertainty.centre_outside_range({"dist": "lognormal", "median": 0.006, "ef": 2.0}, 0.003) is None
    assert uncertainty.centre_outside_range({"dist": "lognormal", "median": 0.006, "ef": 2.0}, 0.012) is None
    assert uncertainty.centre_outside_range({"dist": "lognormal", "median": 1e-3, "ef": 1e9}, 1e-12) is None


def test_the_guide_says_only_a_stored_median_is_compared():
    from pathlib import Path

    guide = (Path(__file__).resolve().parents[2] / "docs" / "USER_GUIDE.md").read_text(encoding="utf-8")
    part = guide[guide.index("**Changing the value only.**"):]
    part = part[:part.index("**Mission time.**")]
    assert "Only a stored" in part and "median" in part and "stored mean that no longer fits gives no" in " ".join(part.split())
