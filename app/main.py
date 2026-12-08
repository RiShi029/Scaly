import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import settings
from app.docker_service import docker_service
from app.scaler import monitor_and_scale, state

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s — %(message)s")
log = logging.getLogger("scaly.main")

_background_task: asyncio.Task | None = None


async def _monitor_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(monitor_and_scale)
        except Exception:
            log.exception("Monitoring cycle failed")
        await asyncio.sleep(settings.monitor_interval_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _background_task
    _background_task = asyncio.create_task(_monitor_loop())
    log.info("Scaly started — monitoring every %ss", settings.monitor_interval_seconds)
    yield
    if _background_task:
        _background_task.cancel()


app = FastAPI(title="Scaly", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "UP", "service": "scaly"}


@app.get("/status")
def status():
    return {
        "current_replicas": docker_service.get_current_replica_count(),
        "last_raw_stats": state.last_raw_stats.model_dump() if state.last_raw_stats else None,
        "last_stats": state.last_stats.model_dump() if state.last_stats else None,
        "last_decision": state.last_decision.model_dump() if state.last_decision else None,
        "history": state.history,
    }


@app.post("/trigger")
def trigger():
    monitor_and_scale()
    return {"result": "ok"}


@app.post("/scale-up")
def manual_scale_up():
    container = docker_service.scale_up()
    return {"success": container is not None, "replicas": docker_service.get_current_replica_count()}


@app.post("/scale-down")
def manual_scale_down():
    removed = docker_service.scale_down()
    return {"success": removed is not None, "replicas": docker_service.get_current_replica_count()}


@app.get("/llm-stats")
def llm_stats():
    """Reliability of the Groq decision layer: how often it was valid on
    the first try, needed a retry, or failed outright (falling back to
    the rule engine). Empty/zero if no Groq API key is configured.
    """
    from app.llm_service import LLM_STATS

    return LLM_STATS.as_dict()


@app.get("/eval-stats")
def eval_stats():
    """Phase 4: how often the LLM agreed with what the rule engine would
    have decided on the same stats, plus how past decisions (from either
    engine) turned out once there was enough time to judge them.
    """
    from app.evaluation_service import EVAL_STATS

    return EVAL_STATS.as_dict()
