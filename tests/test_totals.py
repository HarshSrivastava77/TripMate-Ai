"""Tests for the total checker."""

import pytest

from totals import CORRECTION_NOTE, fix_totals, indian_format

HEADER = "| Item | Low | High |\n|---|---|---|\n"


def test_wrong_totals_from_a_real_plan_are_corrected():
    rows = (
        "| Flights | ₹40,000 | ₹60,000 |\n| Transfers | ₹2,400 | ₹2,400 |\n"
        "| Hotel (4 nights) | ₹40,000 | ₹45,000 |\n| Food | ₹8,800 | ₹9,800 |\n"
        "| Activities | ₹7,660 | ₹8,660 |\n| Insurance | ₹1,200 | ₹1,500 |\n"
        "| Misc | ₹1,350 | ₹1,350 |\n"
    )

    result = fix_totals(HEADER + rows + "| **Total** | **₹61,310** | **₹78,010** |\n")

    assert "| **Total** | **₹1,01,410** | **₹1,28,710** |" in result
    assert CORRECTION_NOTE in result


def test_low_and_high_in_one_cell():
    plan = (
        "| Item | Details | Cost |\n|---|---|---|\n"
        "| Flights | 5 h | **Low:** US$480 ≈ ₹40\u202f000<br>**High:** US$720 ≈ ₹60\u202f000 |\n"
        "| Hotel | 4 nights | Low: ₹30,000<br>High: ₹45,000 |\n"
        "| TOTAL (per traveler) | | Low: ₹61,310<br>High: ₹105,000 |"
    )

    assert "Low: ₹70,000<br>High: ₹1,05,000" in fix_totals(plan)


def test_correct_totals_are_left_alone():
    plan = HEADER + "| A | ₹100 | ₹200 |\n| B | ₹50 | – |\n| Total | ₹150 | ₹200 |"

    assert fix_totals(plan) == plan


def test_plain_numbers_need_a_rupee_header():
    rows = "| A | 100 |\n| B | 50 |\n| Total | 170 |"

    assert "| Total | 150 |" in fix_totals(f"| Item | Cost (₹) |\n|---|---|\n{rows}")
    assert "| Total | 170 |" in fix_totals(f"| Item | Score |\n|---|---|\n{rows}")


def test_unclear_tables_are_not_changed():
    for rows in (
        # A group total of per-person prices
        "| A | ₹100 |\n| B | ₹50 |\n| Total (2 people) | ₹300 |",
        # Ranges, abbreviations and subtotals
        "| A | ₹100-200 |\n| B | ₹50 |\n| Total | ₹260 |",
        "| A | ₹2,000/night |\n| B | ₹50 |\n| Total | ₹8,050 |",
        "| A | ₹2,000 per night |\n| B | ₹50 |\n| Total | ₹8,050 |",
        "| A | ₹100 – ₹200 |\n| B | ₹50 |\n| Total | ₹260 |",
        "| A | ₹2k |\n| B | ₹50 |\n| Total | ₹60 |",
        "| A | ₹1.5 lakh |\n| B | ₹50 |\n| Total | ₹60 |",
        "| A | ₹100 |\n| Subtotal | ₹100 |\n| Total | ₹110 |",
    ):
        plan = f"| Item | Cost |\n|---|---|\n{rows}"
        assert fix_totals(plan) == plan


def test_text_outside_tables_is_kept():
    text = "## Day 1\n\nTotal fun for ₹500.\n\n- one\n"
    assert fix_totals(text) == text


@pytest.mark.parametrize(
    ("number", "expected"),
    [(5, "5"), (999, "999"), (1000, "1,000"), (99999, "99,999"),
     (170000, "1,70,000"), (12345678, "1,23,45,678")],
)
def test_indian_format(number, expected):
    assert indian_format(number) == expected


def test_amounts_use_one_style():
    text = "₹ 2 19 000, ₹\u202f304\u202f000, ₹1,70,000, ₹10 000 and ₹500 for 2 people"

    assert fix_totals(text) == (
        "₹ 2,19,000, ₹ 3,04,000, ₹1,70,000, ₹10,000 and ₹500 for 2 people"
    )
