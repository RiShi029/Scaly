"""Thin wrapper around the Docker Engine API (via docker-py).

This is the only module that talks to Docker directly. Everything else
(decision engine, FastAPI routes, eval harness) goes through here so the
rest of the codebase stays testable without a real Docker daemon.
"""

import logging
import time

import docker
from docker.models.containers import Container

from app.config import settings
from app.models import ContainerStats

log = logging.getLogger("scaly.docker")

# Labels that make Traefik auto-discover a container and load-balance it
# into the SAME backend pool as every other replica sharing this service
# name — this is what makes scaling actually serve traffic (see README).
TRAEFIK_LABELS = {
    "traefik.enable": "true",
    "traefik.docker.network": settings.network_name,
    "traefik.http.routers.target-app.rule": "PathPrefix(`/`)",
    "traefik.http.services.target-app.loadbalancer.server.port": "8000",
    "traefik.http.services.target-app.loadbalancer.healthcheck.path": "/health",
    "traefik.http.services.target-app.loadbalancer.healthcheck.interval": "5s",
    "scaly.managed": "true",
}


class DockerService:
    def __init__(self) -> None:
        self.client = docker.DockerClient(base_url=settings.docker_host)

    # ── Discovery ────────────────────────────────────────────────

    def list_managed_containers(self) -> list[Container]:
        try:
            containers = self.client.containers.list(filters={"status": "running"})
            return [c for c in containers if settings.container_prefix in c.name]
        except Exception:
            log.exception("Failed to list containers")
            return []

    def get_current_replica_count(self) -> int:
        return max(len(self.list_managed_containers()), 0)

    def get_base_container(self) -> Container | None:
        """Looks up the base container by name regardless of its state.

        `list_managed_containers()` filters to running containers only
        (correct for counting serving replicas), which means a crashed
        base container would never be found through it — making the
        RESTART rule unreachable. This looks it up directly instead.
        """
        try:
            return self.client.containers.get(settings.base_container_name)
        except Exception:
            log.warning("Base container '%s' not found", settings.base_container_name)
            return None

    def remove_dead_replicas(self) -> int:
        """Removes crashed/exited replicas so they don't linger forever.

        `list_managed_containers()` only looks at running containers, so a
        replica that crashed on its own (not the base container, which gets
        restarted, not removed) would never be cleaned up or counted against
        the replica limit again. Called once per monitor cycle.
        """
        try:
            dead = self.client.containers.list(all=True, filters={"status": ["exited", "dead"]})
        except Exception:
            log.exception("Failed to list dead containers")
            return 0

        removed = 0
        for container in dead:
            if settings.container_prefix not in container.name:
                continue
            if container.name == settings.base_container_name:
                continue
            try:
                container.remove(force=True)
                removed += 1
                log.info("Removed dead replica %s", container.name)
            except Exception:
                log.exception("Failed to remove dead replica %s", container.name)
        return removed

    # ── Metrics ──────────────────────────────────────────────────

    def get_container_stats(self, container: Container) -> ContainerStats | None:
        try:
            container.reload()
            logs = container.logs(tail=50).decode(errors="replace")

            if container.status != "running":
                # Docker's stats API only reports live data for running
                # containers — skip it so a crashed container still comes
                # back as a normal ContainerStats (0% usage, real status)
                # instead of get_container_stats() failing outright.
                return ContainerStats(
                    container_id=container.short_id,
                    container_name=container.name,
                    status=container.status,
                    cpu_percent=0.0,
                    memory_percent=0.0,
                    memory_used_bytes=0,
                    memory_limit_bytes=1,
                    recent_logs=logs,
                    timestamp=time.time(),
                )

            raw = container.stats(stream=False)
            cpu_percent = self._calc_cpu_percent(raw)
            mem_used, mem_limit, mem_percent = self._calc_memory(raw)

            return ContainerStats(
                container_id=container.short_id,
                container_name=container.name,
                status=container.status,
                cpu_percent=cpu_percent,
                memory_percent=mem_percent,
                memory_used_bytes=mem_used,
                memory_limit_bytes=mem_limit,
                recent_logs=logs,
                timestamp=time.time(),
            )
        except Exception:
            log.exception("Failed to get stats for %s", container.name)
            return None

    @staticmethod
    def _calc_cpu_percent(raw: dict) -> float:
        try:
            cpu = raw["cpu_stats"]
            precpu = raw["precpu_stats"]
            cpu_delta = cpu["cpu_usage"]["total_usage"] - precpu["cpu_usage"]["total_usage"]
            sys_delta = cpu.get("system_cpu_usage", 0) - precpu.get("system_cpu_usage", 0)
            num_cpus = cpu.get("online_cpus") or len(
                cpu["cpu_usage"].get("percpu_usage") or [1]
            )
            if sys_delta > 0 and cpu_delta > 0:
                return (cpu_delta / sys_delta) * num_cpus * 100.0
            return 0.0
        except (KeyError, ZeroDivisionError, TypeError):
            return 0.0

    @staticmethod
    def _calc_memory(raw: dict) -> tuple[int, int, float]:
        try:
            mem = raw["memory_stats"]
            used = mem.get("usage", 0)
            limit = mem.get("limit", 1) or 1
            return used, limit, (used / limit) * 100.0
        except (KeyError, ZeroDivisionError, TypeError):
            return 0, 1, 0.0

    # ── Actions ──────────────────────────────────────────────────

    def scale_up(self) -> Container | None:
        current = self.get_current_replica_count()
        if current >= settings.max_containers:
            log.warning("Already at max containers (%d)", settings.max_containers)
            return None

        name = f"{settings.container_prefix}-{int(time.time() * 1000)}"
        try:
            container = self.client.containers.run(
                settings.image_name,
                name=name,
                network=settings.network_name,
                labels=TRAEFIK_LABELS,
                detach=True,
                # No restart policy — a crashed replica is Scaly's own
                # RESTART decision to make, not Docker's to pre-empt.
            )
            log.info("Scaled UP — started %s", name)
            return container
        except Exception:
            log.exception("Scale up failed")
            return None

    def scale_down(self) -> str | None:
        containers = self.list_managed_containers()
        if len(containers) <= settings.min_containers:
            log.warning("Already at min containers (%d)", settings.min_containers)
            return None

        # Never remove the base container; remove the newest replica instead.
        candidates = [c for c in containers if c.name != settings.base_container_name]
        if not candidates:
            log.warning("No removable replica — only the base container is running")
            return None

        candidates.sort(key=lambda c: c.attrs["Created"], reverse=True)
        target = candidates[0]

        try:
            target.stop(timeout=15)  # SIGTERM, grace period for in-flight requests
            target.remove()
            log.info("Scaled DOWN — removed %s", target.name)
            return target.name
        except Exception:
            log.exception("Scale down failed")
            return None

    def restart_container(self, container_name: str) -> bool:
        try:
            container = self.client.containers.get(container_name)
            container.restart(timeout=10)
            log.info("Restarted %s", container_name)
            return True
        except Exception:
            log.exception("Restart failed for %s", container_name)
            return False


docker_service = DockerService()
