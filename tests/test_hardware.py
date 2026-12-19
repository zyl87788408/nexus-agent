"""Hardware detection and the derived defaults."""

from __future__ import annotations

from nexus.hardware.detect import (
    HardwareReport,
    detect,
    model_budget_mb,
    recommended_settings,
    warnings_for,
)


def test_detect_returns_plausible_values():
    report = detect()
    assert report.cpu_count >= 1
    assert report.platform
    # RAM may be undetectable in exotic containers; when present it must be sane.
    if report.ram_total_mb:
        assert report.ram_total_mb > 128


def test_tier_classification():
    assert HardwareReport(ram_total_mb=2048).tier == "low"
    assert HardwareReport(ram_total_mb=8192).tier == "medium"
    assert HardwareReport(ram_total_mb=32768, gpu_name="RTX",
                          gpu_memory_mb=8192).tier == "high"


def test_gpu_presence_requires_memory():
    assert not HardwareReport(gpu_name="GTX", gpu_memory_mb=0).has_gpu
    assert HardwareReport(gpu_name="GTX", gpu_memory_mb=4096).has_gpu


def test_budget_leaves_a_reserve():
    report = HardwareReport(ram_total_mb=3915, ram_available_mb=1713)
    budget = model_budget_mb(report, reserve_mb=1024)
    assert 0 < budget < 1713


def test_budget_is_zero_when_nothing_is_free():
    report = HardwareReport(ram_total_mb=2048, ram_available_mb=512)
    assert model_budget_mb(report, reserve_mb=1024) == 0


def test_gpu_adds_to_the_budget():
    cpu_only = HardwareReport(ram_total_mb=16000, ram_available_mb=8000)
    with_gpu = HardwareReport(ram_total_mb=16000, ram_available_mb=8000,
                              gpu_name="RTX 3060", gpu_memory_mb=12000)
    assert model_budget_mb(with_gpu) > model_budget_mb(cpu_only)


def test_low_tier_gets_restrained_defaults():
    settings = recommended_settings(HardwareReport(ram_total_mb=3915,
                                                  ram_available_mb=1700))
    assert settings["agent.max_steps"] <= 12
    assert settings["model.context_limit"] <= 4096


def test_high_tier_gets_roomier_defaults():
    settings = recommended_settings(HardwareReport(
        ram_total_mb=32768, ram_available_mb=24000,
        gpu_name="RTX", gpu_memory_mb=16000))
    assert settings["agent.max_steps"] > 24


def test_warnings_fire_on_a_weak_machine():
    messages = warnings_for(HardwareReport(ram_total_mb=2048,
                                           ram_available_mb=900,
                                           cpu_count=2, disk_free_mb=1000))
    joined = " ".join(messages)
    assert "RAM" in joined and "CPU cores" in joined and "disk" in joined


def test_no_warnings_on_a_capable_machine():
    messages = warnings_for(HardwareReport(ram_total_mb=32000,
                                           ram_available_mb=20000,
                                           cpu_count=16, disk_free_mb=100000))
    assert messages == []


def test_unknown_hardware_does_not_crash():
    report = HardwareReport()
    assert report.tier == "low"
    assert model_budget_mb(report) == 0
    assert recommended_settings(report)["model.timeout"] >= 180


# ------------------------------------------------------------ model catalogue
def _machine(ram_total_mb=3915, ram_available_mb=2400):
    return HardwareReport(ram_total_mb=ram_total_mb,
                          ram_available_mb=ram_available_mb,
                          cpu_count=2, disk_free_mb=3000)


def test_catalogue_judges_by_free_memory_not_installed_total():
    """A 4 GB box with 2.4 GB free cannot comfortably host a 3 GB model."""
    from nexus.model.catalog import assess

    rows = {r["name"]: r for r in assess(_machine())}
    assert rows["qwen2.5:0.5b"]["verdict"] == "comfortable"
    assert rows["qwen2.5:1.5b"]["verdict"] == "comfortable"
    assert rows["qwen2.5:3b"]["verdict"] == "tight"
    assert rows["qwen2.5:7b"]["verdict"] == "too_big"


def test_catalogue_offers_a_wide_choice():
    from nexus.model.catalog import CATALOG

    assert len(CATALOG) >= 12
    assert len({m.name for m in CATALOG}) == len(CATALOG)
    assert {m.parameters for m in CATALOG} >= {"0.5B", "1.5B", "3B", "7B", "14B"}


def test_recommendation_prefers_a_chinese_capable_model():
    from nexus.model.catalog import best_fit

    fit = best_fit(_machine(), installed=[], prefer="zh")
    assert fit and "zh" in fit["languages"]
    small = best_fit(HardwareReport(ram_total_mb=8000, ram_available_mb=4000,
                                    cpu_count=8, disk_free_mb=50000),
                     installed=[], prefer="zh")
    assert small["size_gb"] >= fit["size_gb"]


def test_recommendation_falls_back_to_an_installed_model():
    """No model fits comfortably, but one is installed: use it, do not demand a download."""
    from nexus.model.catalog import best_fit

    tiny = HardwareReport(ram_total_mb=1000, ram_available_mb=200,
                          cpu_count=1, disk_free_mb=400)
    fit = best_fit(tiny, installed=["qwen2.5:0.5b"])
    assert fit and fit["name"] == "qwen2.5:0.5b"


def test_gpu_makes_a_large_model_comfortable():
    from nexus.model.catalog import assess

    report = HardwareReport(ram_total_mb=8000, ram_available_mb=1000,
                            cpu_count=8, disk_free_mb=50000,
                            gpu_name="RTX 4090", gpu_memory_mb=24576)
    rows = {r["name"]: r for r in assess(report)}
    assert rows["qwen2.5:7b"]["installed"] is False
    assert rows["qwen2.5:7b"]["verdict"] == "comfortable"


def test_the_slow_cpu_warning_says_it_is_not_a_hang():
    """A 2-core box takes minutes per turn; saying "not a hang" prevents the
    user killing a task that is working."""
    report = HardwareReport(ram_total_mb=3915, ram_available_mb=2400,
                            cpu_count=2, disk_free_mb=3000)
    zh = " ".join(warnings_for(report, language="zh"))
    assert "不是卡死" in zh
    en = " ".join(warnings_for(report, language="en"))
    assert "not a hang" in en
