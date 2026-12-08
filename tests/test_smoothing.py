from app.models import ContainerStats
from app.smoothing import RollingWindow


def _stats(cpu: float, mem: float = 10.0) -> ContainerStats:
    return ContainerStats(
        container_id="abc",
        container_name="target-app-1",
        status="running",
        cpu_percent=cpu,
        memory_percent=mem,
        memory_used_bytes=100,
        memory_limit_bytes=1000,
        timestamp=0.0,
    )


def test_single_sample_returns_itself():
    window = RollingWindow(maxlen=3)
    smoothed = window.add(_stats(cpu=50.0))
    assert smoothed.cpu_percent == 50.0


def test_averages_over_window():
    window = RollingWindow(maxlen=3)
    window.add(_stats(cpu=0.0))
    window.add(_stats(cpu=100.0))
    smoothed = window.add(_stats(cpu=50.0))
    assert smoothed.cpu_percent == 50.0  # (0 + 100 + 50) / 3


def test_filters_a_single_spike():
    """The exact scenario found live: a burst of near-0% readings with
    one 100% spike shouldn't swing the decision input to 100%."""
    window = RollingWindow(maxlen=3)
    window.add(_stats(cpu=0.2))
    window.add(_stats(cpu=0.2))
    smoothed = window.add(_stats(cpu=100.0))
    assert smoothed.cpu_percent < 35.0  # well below the 70% scale-up threshold


def test_window_caps_at_maxlen():
    window = RollingWindow(maxlen=2)
    window.add(_stats(cpu=0.0))
    window.add(_stats(cpu=0.0))
    smoothed = window.add(_stats(cpu=100.0))
    assert smoothed.cpu_percent == 50.0  # only last 2 samples: (0 + 100) / 2


def test_reset_clears_the_window():
    window = RollingWindow(maxlen=3)
    window.add(_stats(cpu=100.0))
    window.add(_stats(cpu=100.0))
    window.reset()
    smoothed = window.add(_stats(cpu=10.0))
    assert smoothed.cpu_percent == 10.0


def test_non_cpu_fields_pass_through_from_latest_sample():
    window = RollingWindow(maxlen=3)
    window.add(_stats(cpu=10.0))
    smoothed = window.add(_stats(cpu=20.0, mem=5.0))
    assert smoothed.container_name == "target-app-1"
    assert smoothed.status == "running"
