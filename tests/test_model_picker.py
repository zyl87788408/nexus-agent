"""The hardware-check screen: what it lists and how it filters.

The dialog itself needs a display; these tests cover the logic it delegates to,
which is where the rules live.
"""

from __future__ import annotations

from nexus.hardware.detect import HardwareReport
from nexus.ui.model_choices import build_options
from nexus.ui.model_picker import (
    FILTER_ALL,
    FILTER_CODER,
    FILTER_FITS,
    FILTER_INSTALLED,
    FILTER_REASONER,
    detail_text,
    row_for,
    visible_rows,
)


class _Tr:
    def __init__(self, words):
        self.words = words

    def __call__(self, key, **kwargs):
        return self.words.get(key, key).format(**kwargs)


TR = _Tr({
    "model_needs_download": "download",
    "model_no_tool_calls": "no tools",
    "picker_status_installed": "installed",
    "picker_status_no_tools": "cannot run tasks",
    "fit_comfortable": "fits",
    "fit_tight": "slow",
    "fit_too_big": "too big",
    "picker_detail_too_big": "needs about {need} GB of memory",
    "picker_detail_tight": "runs slowly",
    "picker_detail_no_tools": "cannot use tools",
})

SMALL = HardwareReport(ram_total_mb=3915, ram_available_mb=2400,
                       cpu_count=2, disk_free_mb=3000,
                       cpu_name="Xeon", machine="x86_64")


def _rows():
    return build_options(SMALL, ["qwen2.5:1.5b"], TR)


def test_all_filter_shows_every_catalogue_model():
    rows = _rows()
    assert len(visible_rows(rows, FILTER_ALL)) == len(rows)
    assert len(rows) >= 50


def test_fits_filter_keeps_only_comfortable_models():
    kept = visible_rows(_rows(), FILTER_FITS)
    assert kept
    assert all(r["verdict"] == "comfortable" for r in kept)


def test_installed_filter_shows_what_is_already_there():
    kept = visible_rows(_rows(), FILTER_INSTALLED)
    assert [r["name"] for r in kept] == ["qwen2.5:1.5b"]


def test_coder_and_reasoner_filters_match_their_roles():
    coders = visible_rows(_rows(), FILTER_CODER)
    reasoners = visible_rows(_rows(), FILTER_REASONER)
    assert coders and all("coder" in r["roles"] for r in coders)
    assert reasoners and all("reasoner" in r["roles"] for r in reasoners)
    assert not {r["name"] for r in coders} & {r["name"] for r in reasoners}


def test_an_unknown_filter_shows_the_full_list():
    assert len(visible_rows(_rows(), "nonsense")) == len(_rows())


def test_an_oversized_model_is_listed_with_a_reason():
    """The customer may be about to add RAM; hiding the model helps nobody."""
    rows = {r["name"]: r for r in _rows()}
    assert "qwen2.5:32b" in rows
    assert "36 GB" in detail_text(rows["qwen2.5:32b"], TR)


def test_a_vision_model_says_it_cannot_run_tasks():
    rows = {r["name"]: r for r in _rows()}
    text = detail_text(rows["llava:7b"], TR)
    assert "cannot use tools" in text


def test_row_columns_are_plain_facts():
    rows = {r["name"]: r for r in _rows()}
    model, size, speed, roles, status = row_for(rows["qwen2.5:1.5b"], TR)
    assert model == "qwen2.5:1.5b"
    assert size == "1.0 GB"
    assert speed.endswith("t/s")
    assert "chat" in roles
    assert status == "installed"
