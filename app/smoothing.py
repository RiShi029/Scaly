"""Rolling average over raw Docker stats samples.

A single `docker stats` read is a point-in-time snapshot. For a bursty
workload (requests arriving in gaps, not a steady stream) that snapshot
can land mid-burst or mid-lull — seen live during testing: one 15s cycle
read 0.2% CPU, the next read 100%, both technically correct for the
instant they were taken, neither representative of the trend. Averaging
over the last few raw samples before handing stats to the decision
engine smooths that out without adding much reaction lag.
"""

from collections import deque

from app.models import ContainerStats


class RollingWindow:
    def __init__(self, maxlen: int) -> None:
        self._samples: deque[ContainerStats] = deque(maxlen=maxlen)

    def add(self, raw: ContainerStats) -> ContainerStats:
        """Records a raw sample and returns a copy of it with cpu/memory
        replaced by the mean over the current window. Every other field
        (status, logs, name, ...) is passed through from the latest sample.
        """
        self._samples.append(raw)
        n = len(self._samples)
        avg_cpu = sum(s.cpu_percent for s in self._samples) / n
        avg_mem = sum(s.memory_percent for s in self._samples) / n
        return raw.model_copy(update={"cpu_percent": avg_cpu, "memory_percent": avg_mem})

    def reset(self) -> None:
        """Clears accumulated samples — call after a RESTART, since a
        container's pre-restart metrics are meaningless for smoothing its
        post-restart behavior.
        """
        self._samples.clear()
