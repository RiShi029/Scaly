from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Docker
    docker_host: str = "unix:///var/run/docker.sock"
    container_prefix: str = "target-app"
    base_container_name: str = "target-app-1"
    network_name: str = "scaly-net"
    image_name: str = "scaly-target-app:latest"
    min_containers: int = 1
    max_containers: int = 5

    # Scaling thresholds (rule-based engine / fallback)
    cpu_threshold: float = 70.0
    memory_threshold: float = 80.0
    cpu_low_threshold: float = 25.0
    memory_low_threshold: float = 40.0

    # Monitoring loop
    monitor_interval_seconds: int = 15
    cooldown_seconds: int = 60

    # Rolling average over the last N raw samples before a decision is made —
    # a single instantaneous Docker stats read is noisy for bursty workloads
    # (confirmed live: one 15s cycle read 0.2% CPU, the next read 100%).
    smoothing_window: int = 3

    # LLM
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"

    # RAG memory (Phase 3): local vector store of past snapshots/decisions,
    # used to give the LLM historical context. No external API — embeddings
    # run on-device via fastembed (ONNX), so this works with no extra key.
    chroma_persist_dir: str = ".chroma"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    memory_top_k: int = 3
    memory_retention: int = 300  # max rows kept per collection, per container

    # Outcome evaluation (Phase 4): how many monitoring cycles to wait before
    # judging a past decision against the metrics reading that followed it.
    eval_lookahead_cycles: int = 2

    # Crash-restart back-off (see app/restart_backoff.py) — deliberately
    # separate from cooldown_seconds, which governs scale-up/scale-down only.
    restart_backoff_base_seconds: int = 15
    restart_backoff_cap_seconds: int = 300
    restart_backoff_reset_seconds: int = 300

    model_config = SettingsConfigDict(env_file=".env", env_prefix="SCALY_")


settings = Settings()
