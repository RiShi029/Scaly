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

    # LLM (wired in Phase 2 — safe to leave blank for now)
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"

    model_config = SettingsConfigDict(env_file=".env", env_prefix="SCALY_")


settings = Settings()
