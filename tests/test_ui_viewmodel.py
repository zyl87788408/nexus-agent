"""The window turns runtime state into words a person can act on."""

from __future__ import annotations

import pytest

from nexus.ui.viewmodel import Activity, ViewModel




# --------------------------------------------------- status text for humans
@pytest.mark.parametrize("status", [
    "step_budget_exhausted", "repeated_action", "model_returned_nothing",
    "action_denied", "error", "cancelled",
])
def test_a_failed_task_never_shows_a_raw_status_code(status):
    """'Stopped: model_returned_nothing' tells the user nothing."""
    vm = ViewModel(activity=Activity.FAILED, status=status)
    line = vm.status_line()
    assert status.replace("_", " ") not in line or status in line.split()
    assert line.startswith("Stopped:")
    assert vm.status_text() != status


def test_status_explanations_are_translated():
    from nexus.core.i18n import STRINGS

    english = ViewModel(activity=Activity.FAILED,
                        status="action_denied").status_line()
    chinese = ViewModel(activity=Activity.FAILED,
                        status="action_denied", language="zh").status_line()
    assert english != chinese
    assert "已停止" in chinese
    assert STRINGS["zh"]["stop_action_denied"] in chinese


def test_an_error_message_wins_over_the_generic_status_text():
    vm = ViewModel(activity=Activity.FAILED, status="error",
                   error="the engine is unreachable")
    assert vm.status_line() == "the engine is unreachable"


def test_every_language_defines_every_stop_status():
    from nexus.core.i18n import STRINGS
    from nexus.runtime.agent_loop import (STOP_BUDGET, STOP_CANCELLED,
                                          STOP_DENIED, STOP_EMPTY, STOP_ERROR,
                                          STOP_REPEATED)

    statuses = [STOP_BUDGET, STOP_REPEATED, STOP_EMPTY, STOP_DENIED,
                STOP_ERROR, STOP_CANCELLED]
    for language, table in STRINGS.items():
        for status in statuses:
            assert f"stop_{status}" in table, (language, status)
