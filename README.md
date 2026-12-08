# Scaly

An AI-assisted auto-scaler for Docker: it watches a container's CPU/memory,
decides whether to scale up, scale down, or restart it, and — unlike a lot
of toy auto-scaler demos — actually routes traffic to the replicas it
creates, via Traefik.

Phase 1 was a working rule-based scaler with real Docker control and real
load-balancing. Phase 2 added a Groq LLM decision layer with a strict
output schema, retry-on-invalid-JSON, and a transparent fallback to the
Phase 1 rule engine whenever the model is unavailable or its output
doesn't validate. Phase 3 added a RAG memory layer (Chroma + local embeddings) so the
LLM's prompt is grounded in similar past snapshots and decisions for
that same container, not just the current reading. Phase 4 (this one)
adds an evaluation harness: it backtests the AI against the rule
engine on every decision, and labels past decisions success/neutral/
backfired once there's been time to see what actually happened.

## Why this exists

Most "AI auto-scaler" demos either (a) never actually load-balance across
the containers they spin up, so scaling is cosmetic, or (b) call an LLM
once and trust whatever comes back with no validation or fallback. Scaly
is built to avoid both: Traefik auto-discovers every replica by label, and
every scaling decision — rule-based or (later) AI — goes through the same
strict `ScalingDecision` schema.

## Architecture

```
            ┌────────────┐
 clients ──▶│  Traefik   │──▶ target-app-1, target-app-<ts>, ... (auto-discovered)
            └────────────┘
                   ▲
                   │ labels containers it creates with
                   │ the same Traefik service name
            ┌────────────┐
            │   Scaly    │  every N seconds: read stats → decide → act
            └────────────┘
                   │
            Docker Engine API (docker-py)
```

- **`target_app/`** — the trivial app being scaled (FastAPI, a few CPU-burning endpoints).
- **`app/docker_service.py`** — the only module that talks to Docker; everything else is testable without a daemon.
- **`app/decision_engine.py`** — `decide()` dispatches to the LLM (if configured) and falls back to `rule_based_decision()` on any failure.
- **`app/llm_service.py`** — the Groq call: strict schema prompt, Pydantic validation, one retry with the validation error fed back to the model, then it's the caller's problem (i.e. the rule engine's).
- **`app/smoothing.py`** — a 3-sample rolling average over CPU/memory before a decision is made. Found live: a single `docker stats` snapshot is noisy for bursty workloads (one cycle read 0.2% CPU, the next read 100%); averaging the last few readings filters that without meaningfully delaying a real, sustained spike.
- **`app/memory_service.py`** — RAG memory. Every snapshot and every decision is embedded (`fastembed`, `BAAI/bge-small-en-v1.5`, baked into the image at build time) and stored in a local Chroma collection, scoped and pruned per container. Before each LLM call, `decision_engine.decide()` pulls the `k` most similar past snapshots/decisions for that container and the prompt is given explicit instructions on how to use them: treat a steady climb across similar past readings as a reason to act proactively, avoid undoing a scale-up that just happened, and raise severity if recent scale-ups haven't brought metrics down.
- **`app/evaluation_service.py`** — two backtest signals, both exposed at `/eval-stats`: a shadow comparison (the rule engine runs on every AI-decided cycle's stats too, just for the agreement rate — never acted on) and outcome labeling (each saved decision starts `PENDING` and is judged `eval_lookahead_cycles` cycles later as `SUCCESS`/`NEUTRAL`/`BACKFIRED` against the metrics reading that followed it).
- **`app/scaler.py`** — one monitor → decide → act cycle, with a cooldown so decisions don't thrash. Persists a snapshot and decision to memory every cycle, regardless of which engine decided, and labels any now-old-enough pending decisions against the current reading.
- **`app/main.py`** — FastAPI app; runs the cycle on a background loop and exposes `/status`, `/trigger`, `/scale-up`, `/scale-down`, `/llm-stats`, `/eval-stats`.

## Running it

Without a Groq API key, every decision comes from the rule engine — that
always works and needs no setup. To turn on the LLM layer, copy
`.env.example` to `.env` and set `SCALY_GROQ_API_KEY` (free tier at
[console.groq.com](https://console.groq.com)).

```bash
docker compose up -d --build
```

- Traffic goes through Traefik: `http://localhost/hello`, `http://localhost/compute?iterations=500000`
- Traefik dashboard: `http://localhost:8085/dashboard/`
- Scaly's own API: `http://localhost:9000/status`
- LLM reliability (schema-validation success/retry/fallback rate): `http://localhost:9000/llm-stats`
- AI-vs-rule-engine agreement rate and labeled decision outcomes: `http://localhost:9000/eval-stats`

Generate load against `/compute` with a high `iterations` value (or hit it
in a loop) until CPU crosses 70% — within one monitor cycle Scaly spins up
a new replica, and within Traefik's 5s health-check interval it starts
receiving traffic. Hit `/hello` repeatedly and watch the `container` field
in the response rotate between replicas to confirm it's actually
load-balanced, not just running.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

## Roadmap

- [x] Rule-based engine, real Docker control, Traefik load-balancing
- [x] LLM decision engine (Groq) with strict schema + retry + fallback to the rule engine
- [x] RAG memory (Chroma + local embeddings) over past snapshots/decisions
- [x] Outcome evaluation: label each decision success/neutral/backfired after the fact, backtest AI vs. rule-based agreement
