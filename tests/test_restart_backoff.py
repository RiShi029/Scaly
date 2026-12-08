from app.restart_backoff import restart_backoff_seconds


def test_first_restart_is_immediate():
    assert restart_backoff_seconds(0) == 0.0


def test_backoff_doubles_each_repeat():
    assert restart_backoff_seconds(1) == 15.0
    assert restart_backoff_seconds(2) == 30.0
    assert restart_backoff_seconds(3) == 60.0
    assert restart_backoff_seconds(4) == 120.0
    assert restart_backoff_seconds(5) == 240.0


def test_backoff_caps_at_five_minutes():
    assert restart_backoff_seconds(6) == 300.0
    assert restart_backoff_seconds(20) == 300.0
