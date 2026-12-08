# 🧠 Scaly — AI-Powered Docker Auto-Scaler

![tests](https://github.com/RiShi029/Scaly/actions/workflows/tests.yml/badge.svg)

> Watches a container's CPU/memory, decides whether to scale up, scale down, or
> restart it — using an LLM with a deterministic rule-engine fallback — and
> actually routes traffic to whatever it creates.

---

## 🚀 Overview

Scaly is a from-scratch auto-scaler for Docker containers. Every monitoring
cycle it reads a container's live CPU/memory, asks a Groq-hosted LLM what to
do (grounded in a local RAG memory of similar past situations), validates
that answer against a strict schema, and falls back to a transparent rule
engine if the model is unavailable or its output doesn't validate.

Most "AI auto-scaler" demos stop at changing container *count* — the new
replicas never actually receive traffic. Scaly's `Scaly` service labels every
container it creates so **Traefik** auto-discovers and load-balances across
it immediately, with no config reload step. That's the one gap this project
was deliberately built to close.

---

## 🎯 Features

- 🤖 **AI-driven scaling** — a Groq LLM reasons over live metrics and recent logs to decide SCALE_UP / SCALE_DOWN / RESTART / NONE
- 🧠 **RAG memory** — every snapshot and decision is embedded and stored locally (Chroma + fastembed); similar past situations are retrieved and fed back into the next prompt
- 🛟 **Graceful fallback** — a deterministic rule engine produces the exact same schema the LLM does, and takes over instantly if the model is down or its output fails validation
- 📡 **Real load-balancing** — Traefik auto-discovers every replica by Docker label; no manual service registration, no config reload
- ⏱ **Real-time monitoring loop** — reads real container stats via the Docker Engine API every N seconds, smoothed over a rolling window to filter single-sample noise
- 📊 **Outcome evaluation** — backtests the AI against the rule engine on every decision (agreement rate) and labels past decisions SUCCESS / NEUTRAL / BACKFIRED once there's been time to see what happened
- 🧪 **Fully tested** — 44 unit tests, zero external dependencies to run them (Docker and Groq are both mocked)
- 🩹 **Self-healing** — the base container is restarted automatically, with Kubernetes-style back-off on crash loops; crashed replicas are cleaned up

---

## 🏗 Architecture

```
            ┌────────────┐
 clients ──▶│  Traefik   │──▶ target-app-1, target-app-<ts>, ... (auto-discovered)
            └────────────┘
                   ▲
                   │ Scaly labels every container it creates
                   │ with the same Traefik service name
            ┌────────────┐
            │   Scaly    │  every N seconds: read stats → decide (AI or rules) → act
            └────────────┘
                   │
            Docker Engine API (docker-py)
```

**Services:**

| Service | Port | Role |
|---|---|---|
| **Scaly** | 9000 | Control plane — monitor loop, decision API, `/status`, `/llm-stats`, `/eval-stats` |
| **Traefik** | 80 (traffic), 8085 (dashboard) | Reverse proxy — auto-discovers replicas by label, load-balances across them |
| **target-app-1** (+ replicas) | reachable only via Traefik | The demo workload being scaled |

---

## 🧠 AI Decision Workflow

1. Every `monitor_interval_seconds` (default 15s), Scaly reads the base container's live CPU/memory via the Docker Engine API.
2. The raw reading is smoothed over a rolling window — a single instantaneous sample is noisy for bursty workloads.
3. Scaly retrieves the most semantically similar past snapshots and decisions for this container from its local RAG memory.
4. A prompt is built from the current metrics, recent logs, the retrieved history (with explicit instructions on how to use it), and the exact JSON schema to return.
5. The prompt goes to Groq; the response is validated against the same `ScalingDecision` schema the rule engine produces.
6. An invalid or unparsable response gets exactly one retry, with the validation error fed back to the model.
7. If the AI still fails — or no API key is configured at all — the deterministic rule engine decides instead. The rest of the system never knows which one ran.
8. If the relevant throttle has elapsed — the scale-action cooldown for scale up/down, or its own Kubernetes-style back-off for restarts — the decision is executed; either way it's persisted to memory and shadow-compared against the rule engine for the agreement-rate metric.
9. A few cycles later, that same decision is labeled SUCCESS / NEUTRAL / BACKFIRED based on what the metrics actually did next.

---

## 📊 Scaling Rules (Fallback)

| Condition | Action |
|---|---|
| CPU > 70% | `SCALE_UP` |
| Memory > 80% | `SCALE_UP` |
| CPU < 25% **and** memory < 40% | `SCALE_DOWN` |
| Container status is `exited` / `dead` | `RESTART` |
| Otherwise | `NONE` |

---

## 🛠 Tech Stack

- **Python 3.11 + FastAPI** — control-plane API and the async monitor loop
- **docker-py** — real Docker Engine API control: list, stats, create, stop, remove, label
- **Groq (`openai/gpt-oss-120b`)** — the LLM decision layer, called via raw `httpx` with explicit connect/read timeouts
- **Pydantic v2** — one strict `ScalingDecision` schema shared by the rule engine and the LLM
- **Chroma + fastembed** — local, embedded RAG memory; no external vector DB and no extra API key for embeddings
- **Traefik** — label-based auto-discovery and load-balancing across replicas
- **Docker Compose** — wires Traefik, Scaly, and the demo workload together
- **pytest** — 44 tests, fully mockable (no Docker daemon or live API key required to run them)

---

## 🚦 Prerequisites

- Docker Desktop (or Docker Engine) + Docker Compose
- Python 3.11 — only needed to run the test suite outside a container (the memory tests crash on Windows under 3.12)
- A free [Groq API key](https://console.groq.com) — optional; without one, every decision comes from the rule engine

---

## 🔧 Setup

### 1. Clone the repo

```bash
git clone https://github.com/RiShi029/Scaly.git
cd Scaly
```

### 2. Environment variables

Copy `.env.example` to `.env` — **do not commit this file**:

```env
SCALY_GROQ_API_KEY=your_groq_api_key_here
SCALY_GROQ_MODEL=openai/gpt-oss-120b
```

Leave `SCALY_GROQ_API_KEY` blank to run on the rule engine alone — no setup required.

### 3. Start the stack

```bash
docker compose up -d --build
docker compose ps
```

- Traffic goes through Traefik: `http://localhost/hello`, `http://localhost/compute?iterations=500000`
- Generate load against `/compute` with a high `iterations` value until CPU crosses 70% — within one monitor cycle Scaly spins up a new replica, and within Traefik's 5s health check it starts receiving traffic. Hit `/hello` repeatedly and watch the `container` field rotate between replicas to confirm it's actually load-balanced.

---

## 🧪 Testing

```bash
pip install -r requirements.txt
pytest -q
```

All 44 tests run without Docker or a real API key — the Docker Engine API and Groq's HTTP API are both mocked.

---

## 📈 Monitoring

- Status + decision history: `http://localhost:9000/status`
- LLM reliability (schema validation / retry / fallback rate): `http://localhost:9000/llm-stats`
- AI-vs-rule-engine agreement rate + outcome labels: `http://localhost:9000/eval-stats`
- Traefik dashboard: `http://localhost:8085/dashboard/`

---

## 🐛 Troubleshooting

- **Traefik shows no backends** — found live during development: `traefik:v3.1` can't talk to newer Docker Engine API versions. This repo pins `traefik:v3.8`; if you change the tag, check your Docker Engine's API version against Traefik's release notes first.
- **Groq returns `404 model_not_found`** — the provider deprecated a model. Call `GET https://api.groq.com/openai/v1/models` with your key to see what's currently available, then update `SCALY_GROQ_MODEL`.
- **`docker compose up` can't reach the daemon** — Docker Desktop isn't running. Start it and wait for the engine before retrying.

---

## 📊 Key Results

Numbers actually observed while building and testing this, not aspirational:

- 10 sequential requests through Traefik round-robin cleanly across replicas — real load-balancing, not just a changed container count
- A new replica receives real traffic within one monitor cycle (≤15s) + Traefik's 5s health check
- RAG memory and its embeddings run entirely on-device (fastembed) — no network call, no extra API key
- Outcome labels (SUCCESS / NEUTRAL / BACKFIRED) are attached automatically ~2 monitor cycles after each decision
- 44 unit tests, 0 external services required to run them

---

## ⚠️ Known Limitations

Called out here on purpose rather than left for someone else to find:

- **Only the base container's metrics drive decisions.** After a scale-up, traffic splits across replicas via Traefik, so the base container's own CPU reading can drop even if total load across the fleet hasn't. The 60s cooldown softens this but doesn't eliminate it. Averaging metrics across every replica would fix it, at the cost of an extra Docker API call per replica per cycle — a deliberate scope trade-off, not an oversight.
- **Control endpoints have no auth.** Traefik's dashboard and Scaly's own `/scale-up` / `/scale-down` / `/trigger` endpoints are open to anyone who can reach them. Fine for a local demo; bind them to `localhost` (or put them behind auth) before exposing this beyond your own machine.
- **Recent container logs go straight into the LLM prompt**, unsanitized. For a demo workload this is harmless, but anything an attacker could get logged would reach the model verbatim — worth sanitizing before pointing this at a real, internet-facing app.

---

## 📄 License

MIT — see [LICENSE](LICENSE).

## 🤝 Contributing

This is a personal portfolio project, but issues and suggestions are welcome:

1. Open an issue describing the bug or idea
2. Fork the repo and create a feature branch
3. Submit a PR with a clear description of what changed and why

## 📧 Contact

Portfolio link: [rishishivhare.com/contact](https://rishishivhare.com/contact)

---

⭐ If this was useful or interesting, a star is appreciated.
