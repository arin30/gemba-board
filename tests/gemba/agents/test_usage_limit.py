from contextlib import closing

import pytest

from gemba.agents import usage_limit
from gemba.work.ledger import Ledger, LedgerInvalid


def saved(ledger):
    """The usage ceiling and its warning that the board has in force."""
    with closing(ledger._connect()) as db:
        return usage_limit.usage_ceiling(db), usage_limit.usage_warning(db)


def test_a_new_board_uses_the_default_ceiling_and_warning(tmp_path):
    ledger = Ledger(tmp_path / "board.sqlite")

    assert saved(ledger) == (90, 80)


def test_a_saved_ceiling_and_warning_are_in_force_after_a_restart(tmp_path):
    ledger = Ledger(tmp_path / "board.sqlite")

    usage_limit.set_usage_ceiling(ledger, "Widget", "owner", "ceiling-1", 70, 60)

    assert saved(Ledger(tmp_path / "board.sqlite")) == (70, 60)


def test_a_ceiling_without_a_warning_keeps_the_current_warning(tmp_path):
    ledger = Ledger(tmp_path / "board.sqlite")

    usage_limit.set_usage_ceiling(ledger, "Widget", "owner", "ceiling-1", 85)
    assert saved(ledger) == (85, 80)

    usage_limit.set_usage_ceiling(ledger, "Widget", "owner", "ceiling-2", 75, 50)
    usage_limit.set_usage_ceiling(ledger, "Widget", "owner", "ceiling-3", 95)
    assert saved(ledger) == (95, 50)


def test_a_ceiling_outside_1_to_100_percent_is_refused(tmp_path):
    ledger = Ledger(tmp_path / "board.sqlite")

    for percent in (0, 101):
        with pytest.raises(LedgerInvalid, match="The usage ceiling is 1 to 100 percent"):
            usage_limit.set_usage_ceiling(ledger, "Widget", "owner", f"ceiling-{percent}", percent)

    assert saved(ledger) == (90, 80)


def test_a_warning_that_is_not_below_the_ceiling_is_refused(tmp_path):
    ledger = Ledger(tmp_path / "board.sqlite")

    with pytest.raises(LedgerInvalid, match="The warning, 70%, must be below the ceiling"):
        usage_limit.set_usage_ceiling(ledger, "Widget", "owner", "equal", 70, 70)
    # The default warning of 80% also holds a ceiling that is saved without a warning.
    with pytest.raises(LedgerInvalid, match="The warning, 80%, must be below the ceiling"):
        usage_limit.set_usage_ceiling(ledger, "Widget", "owner", "low", 80)

    assert saved(ledger) == (90, 80)
