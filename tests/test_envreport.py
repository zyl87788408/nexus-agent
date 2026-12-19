"""The first-run environment report.

A customer's very first contact with NEXUS is this report, on a machine we have
never seen. It has exactly one job: tell them the truth about what is missing
and what will run, so they can install and download the right things without
asking anyone.
"""

from __future__ import annotations

import sys
from unittest import mock

import pytest

from nexus.hardware.detect import HardwareReport
from nexus.model.catalog import VERDICT_COMFORTABLE, VERDICT_TOO_BIG, assess
from nexus.packaging import envreport


def test_report_lists_the_whole_catalogue_not_a_subset():
    report = envreport.build()
    assert len(report.models) == 57
    # A model too big for this machine is still shown: the customer needs to
    # know it exists to plan an upgrade.
    assert any(m["verdict"] == VERDICT_TOO_BIG for m in report.models)


def test_missing_engine_is_reported_with_a_download_link_but_does_not_block():
    with mock.patch("nexus.model.ollama.OllamaAdapter.available",
                    return_value=False):
        report = envreport.build()
    engine = next(i for i in report.items if i.key == "engine")
    assert engine.status == "missing"
    assert engine.url.startswith("https://ollama.com")
    assert engine.fatal is False
    # Files, memory and compute still work without an engine, so this alone
    # must not report the machine as unusable.
    assert report.ready is True


def test_old_python_is_a_blocking_failure():
    with mock.patch.object(sys, "version_info", (3, 8, 10, "final", 0)):
        item = envreport._check_python()
    assert item.status == "missing"
    assert item.fatal is True
    assert "3.8.10" in item.detail


def test_low_memory_machine_explains_why_nothing_fits():
    weak = HardwareReport(ram_total_mb=2048, ram_available_mb=900,
                          cpu_count=2, disk_free_mb=3000)
    report = envreport.EnvReport(
        hardware=weak, items=[envreport._check_platform()],
        models=assess(weak, installed=[]), budget_mb=0,
        generated_on="test")
    assert report.fits == []
    page = envreport.render_html(report)
    assert "可用内存偏低" in page
    assert "qwen2.5:0.5b" in page


def test_html_is_self_contained():
    page = envreport.render_html(envreport.build())
    assert "<!doctype html>" in page
    # No external assets: an offline machine must render it with no network.
    assert "http://" not in page.split("<body>")[1]
    assert "<script" not in page


def test_weak_machine_still_gets_the_smallest_models():
    modest = HardwareReport(ram_total_mb=8192, ram_available_mb=5120,
                            cpu_count=4, disk_free_mb=20000)
    fits = [m for m in assess(modest, installed=[])
            if m["verdict"] == VERDICT_COMFORTABLE]
    assert "qwen2.5:0.5b" in {m["name"] for m in fits}


def test_budget_and_verdict_never_contradict_each_other():
    """The page once announced a 3 GB budget while calling a 4.1 GB model
    comfortable. Both numbers come from one definition now; a customer reading
    the report must never see it disagree with itself."""
    from nexus.model.catalog import comfortable_ceiling_mb

    for ram, avail in [(4096, 2400), (8192, 5120), (16384, 11000),
                       (32768, 24000)]:
        hw = HardwareReport(ram_total_mb=ram, ram_available_mb=avail,
                            cpu_count=8, disk_free_mb=50000)
        ceiling = comfortable_ceiling_mb(hw)
        for row in assess(hw, installed=[]):
            if row["verdict"] == VERDICT_COMFORTABLE:
                assert row["size_gb"] * 1024 <= ceiling, (
                    f"{row['name']} marked comfortable above a "
                    f"{ceiling} MB ceiling on {ram} MB")


@pytest.mark.parametrize("ram_mb,expect_at_least", [
    (4096, 1),
    (8192, 3),
    (32768, 8),
])
def test_more_memory_recommends_more_models(ram_mb, expect_at_least):
    hw = HardwareReport(ram_total_mb=ram_mb,
                        ram_available_mb=int(ram_mb * 0.6),
                        cpu_count=8, disk_free_mb=50000)
    fits = [m for m in assess(hw, installed=[])
            if m["verdict"] == VERDICT_COMFORTABLE]
    assert len(fits) >= expect_at_least


def test_every_catalog_model_has_a_reachable_looking_page():
    """The page URL is derivable from the name; a typo in the base would send
    every "查看" link to a 404."""
    from nexus.model.catalog import CATALOG, LIBRARY_URL

    for m in CATALOG:
        assert m.download_url == f"{LIBRARY_URL}{m.name}"
        assert m.download_url.startswith("https://")


def test_pull_command_matches_the_model_name():
    from nexus.model.catalog import CATALOG

    for m in CATALOG:
        assert m.pull_command == f"ollama pull {m.name}"


def test_no_catalog_entry_is_a_known_dead_tag():
    """`internlm2.5:7b` renders a web page but the registry returns 404, so
    `ollama pull` fails. Names are checked against the registry by
    tools/verify_models.py; this guards the specific tag that slipped through.
    """
    from nexus.model.catalog import CATALOG

    names = {m.name for m in CATALOG}
    assert "internlm2.5:7b" not in names
    assert "internlm2:7b" in names


def test_installed_models_are_matched_by_name_not_repr():
    """ModelInfo is a dataclass; str() gives a repr that never equals a plain
    model name, which silently marked every installed model as not installed."""
    from nexus.model.adapter import ModelInfo
    from nexus.packaging.envreport import _check_engine

    class FakeAdapter:
        def __init__(self, **kw):
            pass

        def available(self):
            return True

        def list_models(self):
            return [ModelInfo(name="qwen2.5:1.5b", size_bytes=1,
                             parameter_size="1.5B", quantization="Q4_K_M",
                             family="qwen2", context_length=8192)]

    import nexus.model.ollama as ollama_mod

    original = ollama_mod.OllamaAdapter
    ollama_mod.OllamaAdapter = FakeAdapter
    try:
        _, installed = _check_engine("http://127.0.0.1:11434")
    finally:
        ollama_mod.OllamaAdapter = original
    assert installed == ["qwen2.5:1.5b"], installed


def test_model_store_path_is_reported_per_platform(monkeypatch):
    """The customer asked where the download lands. Windows and macOS must
    each get their own real path, not a Linux one."""
    import platform as _p
    from nexus.packaging import envreport

    monkeypatch.setattr(_p, "system", lambda: "Windows")
    label, path, move = envreport._model_store_root()
    assert label == "Windows"
    assert ".ollama" in path and "USERPROFILE" in path
    assert "OLLAMA_MODELS" in move

    monkeypatch.setattr(_p, "system", lambda: "Darwin")
    label, path, _ = envreport._model_store_root()
    assert label == "macOS"
    assert path == "~/.ollama/models"


def test_report_html_contains_the_store_path(monkeypatch):
    import platform as _p
    from nexus.packaging import envreport

    monkeypatch.setattr(_p, "system", lambda: "Windows")
    html = envreport.render_html(envreport.build())
    assert "模型下载到哪个文件夹" in html
    assert "%USERPROFILE%" in html
    assert "OLLAMA_MODELS" in html
