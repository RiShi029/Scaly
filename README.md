# Scaly

An AI-assisted auto-scaler for Docker: it watches a container's CPU/memory,
decides whether to scale up, scale down, or restart it, and — unlike a lot
of toy auto-scaler demos — actually routes traffic to the replicas it
creates, via Traefik.

This is Phase 1: a working rule-based scaler with real Docker control and
real load-balancing. Phase 2 (in progress) swaps the decision in for an
LLM call (Groq) with a strict output schema, retry-on-invalid-JSON, and a
fallback to this same rule engine. Phase 3 adds a small RAG memory so past
scaling decisions inform new ones, and Phase 4 adds an evaluation harness
that checks whether each decision actually helped.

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
- **`app/decision_engine.py`** — the rule-based baseline (and fallback for Phase 2's LLM engine).
- **`app/scaler.py`** — one monitor → decide → act cycle, with a cooldown so decisions don't thrash.
- **`app/main.py`** — FastAPI app; runs the cycle on a background loop and exposes `/status`, `/trigger`, `/scale-up`, `/scale-down`.

## Running it

```bash
docker compose up -d --build
```

- Traffic goes through Traefik: `http://localhost/hello`, `http://localhost/compute?iterations=500000`
- Traefik dashboard: `http://localhost:8085/dashboard/`
- Scaly's own API: `http://localhost:9000/status`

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
- [ ] LLM decision engine (Groq) with strict schema + retry + fallback to the rule engine
- [ ] RAG memory (Chroma + local embeddings) over past snapshots/decisions
- [ ] Outcome evaluation: label each decision success/neutral/backfired after the fact, backtest AI vs. rule-based agreement
