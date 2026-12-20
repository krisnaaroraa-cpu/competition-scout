from datetime import datetime, timezone, timedelta
from scout.extract import payable_cash, headline_cash, find_dates_with_source, eligibility_flags
from scout.model import Event


def test_cash_ignores_total_value_and_credits():
    page = ("1st Place 11,787 total value (incl. non-cash). $93 cash: the Vishnu Murthy Foundation Prize. "
            "$2,000 in Momen credits for each team member, 2-year CodeCrafters VIP membership.")
    assert payable_cash(page) == 93


def test_cash_portion_zero_is_zero():
    page = "2nd Place $10,044 total value (incl. non-cash). This is not a cash prize. Cash portion is $0."
    assert payable_cash(page) == 0


def test_plain_cash_prizes():
    page = "1st place $1,000 cash. 2nd place $600 cash. Twelve paid places."
    assert payable_cash(page) == 1000


def test_headline_takes_biggest_number():
    assert headline_cash("$ 30,901 in cash | 1550 participants") == 30901


def test_source_timezone_is_kept():
    raw, dt, tag, hours = find_dates_with_source("Submission deadline: December 27, 2026, 12:00 PM ET")[0]
    assert tag == "ET" and hours == -5
    assert dt.astimezone(timezone.utc).hour == 17


def test_student_flag():
    assert "student_status_required" in eligibility_flags("Open to current students worldwide.")


def test_verdicts():
    soon = datetime.now(timezone.utc) + timedelta(days=3)
    e = Event("x", "u", "s", closes_at=soon, headline_value=30901, payable_cash=93)
    assert e.verdict()[0] == "no"
    e = Event("x", "u", "s", closes_at=soon, headline_value=1000, payable_cash=1000)
    assert e.verdict()[0] == "enter"
    e = Event("x", "u", "s", closes_at=soon, payable_cash=None, flags=["student_status_required"])
    assert e.verdict()[0] == "maybe"
    old = datetime.now(timezone.utc) - timedelta(days=1)
    assert Event("x", "u", "s", closes_at=old, payable_cash=5000).verdict()[0] == "no"
