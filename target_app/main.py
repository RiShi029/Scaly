"""The tiny app Scaly scales. Deliberately trivial: a few endpoints that
burn CPU/memory on demand so you can trigger real scaling decisions.
"""

import math
import os
import time

from fastapi import FastAPI

app = FastAPI(title="scaly-target-app")

HOSTNAME = os.environ.get("HOSTNAME", "local")
request_count = 0


@app.get("/health")
def health():
    return {"status": "UP", "container": HOSTNAME}


@app.get("/hello")
def hello():
    global request_count
    request_count += 1
    return {"message": "hello from scaly target app", "container": HOSTNAME, "request": request_count}


@app.get("/compute")
def compute(iterations: int = 100_000):
    """Burns CPU proportional to `iterations` — use this to trigger SCALE_UP."""
    start = time.time()
    result = 0.0
    for i in range(iterations):
        result += math.sin(i) * math.cos(i)
    return {
        "result": round(result, 4),
        "duration_ms": round((time.time() - start) * 1000, 1),
        "container": HOSTNAME,
    }


@app.post("/heavy-task")
def heavy_task(size: int = 5000):
    data = [math.sin(i) for i in range(size)]
    data.sort()
    return {"size": size, "median": data[size // 2], "container": HOSTNAME}
