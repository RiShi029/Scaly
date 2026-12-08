"""Crash-restart back-off, kept separate from the scale-action cooldown.

`settings.cooldown_seconds` exists to stop scale-up/scale-down thrash. It
used to gate RESTART too, which was an accidental side effect rather than a
real crash-loop protection: a crash right after a scale-up could leave the
base container down for up to 60s for a reason unrelated to the crash, while
a genuine crash loop got restarted every cycle with no back-off at all.

This gives restarts their own schedule instead — immediate the first time,
then 15s/30s/60s/... doubling up to a 5-minute cap, mirroring Kubernetes'
CrashLoopBackOff — kept in its own module (no Docker import) so it stays
unit-testable the same way `smoothing.py` is.
"""

from app.config import settings


def restart_backoff_seconds(restart_count: int) -> float:
    """Seconds to wait before the next RESTART is allowed.

    `restart_count` is how many restarts have happened since the container
    last stayed healthy. 0 means restart immediately.
    """
    if restart_count <= 0:
        return 0.0
    return min(
        settings.restart_backoff_base_seconds * (2 ** (restart_count - 1)),
        settings.restart_backoff_cap_seconds,
    )
