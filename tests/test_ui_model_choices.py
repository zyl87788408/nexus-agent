"""The model dropdown: installed models first, then models worth downloading."""

from __future__ import annotations

from nexus.hardware.detect import HardwareReport
from nexus.ui.model_choices import build_options, label_for


_WORDS = {"model_needs_download": "needs download"}


def tr(key, **kwargs):
    return _WORDS.get(key, key).format(**kwargs)


SMALL = HardwareReport(ram_total_mb=3915, ram_available_mb=2400,
                       cpu_count=2, disk_free_mb=3000)


def test_installed_models_come_first_and_are_marked():
    rows = build_options(SMALL, ["qwen2.5:0.5b"], tr)
    assert rows[0]["name"] == "qwen2.5:0.5b"
    assert rows[0]["installed"] is True
    assert rows[0]["needs_download"] is False
    assert rows[0]["label"].startswith("qwen2.5:0.5b")


def test_installed_model_is_not_offered_twice():
    rows = build_options(SMALL, ["qwen2.5:1.5b"], tr)
    names = [r["name"] for r in rows]
    assert names.count("qwen2.5:1.5b") == 1


def test_downloadable_models_are_offered_with_a_size_hint():
    rows = build_options(SMALL, [], tr)
    offered = [r for r in rows if r["needs_download"]]
    assert offered
    assert all("GB" in r["label"] for r in offered)
    # Models that cannot call tools say so instead of offering a download,
    # because downloading one still leaves NEXUS unable to act.
    chatty = [r for r in offered if r["tools"]]
    assert chatty and all("needs download" in r["label"] for r in chatty)


def test_models_that_cannot_fit_are_shown_but_marked():
    """The customer chooses, not the program: an oversized model stays in the
    list with a warning, so someone planning a RAM upgrade can still see it."""
    rows = {r["name"]: r for r in build_options(SMALL, [], tr)}
    assert rows["qwen2.5:32b"]["verdict"] == "too_big"
    assert "qwen2.5:7b" in rows and rows["qwen2.5:7b"]["verdict"] == "too_big"
    assert "(x)" in rows["qwen2.5:32b"]["label"]


def test_a_big_machine_is_offered_the_big_models():
    big = HardwareReport(ram_total_mb=64000, ram_available_mb=48000,
                         cpu_count=16, disk_free_mb=200000)
    rows = build_options(big, [], tr)
    assert "qwen2.5:32b" in {r["name"] for r in rows}


def test_labels_are_unique_so_the_combobox_can_map_back():
    rows = build_options(SMALL, ["qwen2.5:0.5b"], tr)
    labels = [r["label"] for r in rows]
    assert len(labels) == len(set(labels))
    assert label_for(rows, "qwen2.5:0.5b") == rows[0]["label"]
    assert label_for(rows, "not-a-model") is None


def test_every_model_states_its_size_speed_and_role():
    """A customer choosing for an unfamiliar machine needs three facts:
    how big the download is, how fast it will go, and what it is for."""
    rows = [r for r in build_options(SMALL, [], tr) if r["needs_download"]]
    for row in rows:
        assert row["size_gb"] and row["size_gb"] > 0
        assert row["speed_tps"] and row["speed_tps"] > 0
        assert row["roles"]
        assert "GB" in row["label"] and "t/s" in row["label"]


def test_a_big_machine_estimates_more_speed_than_a_small_one():
    big = HardwareReport(ram_total_mb=64000, ram_available_mb=48000,
                         cpu_count=16, disk_free_mb=200000)
    small = {r["name"]: r for r in build_options(SMALL, [], tr)}
    large = {r["name"]: r for r in build_options(big, [], tr)}
    assert large["qwen2.5:7b"]["speed_tps"] > small["qwen2.5:7b"]["speed_tps"]
