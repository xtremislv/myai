"""Centralized settings loaded from environment / .env."""
from __future__ import annotations

import base64
import binascii
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- app ---
    app_name: str = "ai-platform"
    environment: str = "dev"
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    # --- auth ---
    jwt_secret: str = Field(default="change-me-in-prod")
    jwt_algorithm: str = "HS256"
    jwt_ttl_seconds: int = 3600
    # A browser session renews its token while the app is open, but never past this long after
    # the password was entered: then the person signs in again.
    session_max_age_seconds: int = 30 * 24 * 3600

    # --- LLM ---
    # "vllm": the local model server below (OpenAI-compatible). "anthropic": Claude through the Anthropic
    # API (app/llm/anthropic_backend.py); then LLM_MODEL is a Claude model id and no GPU is needed.
    llm_provider: str = "vllm"
    anthropic_api_key: str = ""
    # Claude only: the model manager (app/llm/model_manager.py) picks a tier per call: light (background,
    # sorting), standard (answers), complex (multi-step, analysis), deep (asked for deep thinking).
    # LLM_SMART_ROUTING=false: LLM_MODEL for everything.
    llm_smart_routing: bool = True
    llm_light_model: str = "claude-haiku-5-5"
    llm_standard_model: str = ""  # empty: LLM_MODEL
    llm_complex_model: str = "claude-opus-5-5"
    llm_deep_model: str = "claude-fable-5-2"
    # Share of calls per tier each month, as ceilings for standard/complex/deep ("light=50,standard=35,...").
    llm_tier_targets: str = "light=50,standard=35,complex=10,deep=5"
    # Monthly spend limit: alerts at "projected over", 80% and 100%; economy mode when projected over.
    llm_monthly_budget: float = 50000
    llm_budget_currency: str = "INR"
    llm_usd_rate: float = 88.0  # INR per USD for the budget (update when the rate moves)
    llm_budget_hard_stop: bool = False  # true: refuse model calls once the budget is used up
    # Prepaid API credit (app/llm/credit.py): the balance is set with scripts/llm_credit.py after each top-up.
    public_app_url: str = ""  # https://tw-ai.in: links the server sends (WhatsApp result pages)
    llm_credit_alerts: str = "10,5"   # USD left at which admins get a bell notice and an email
    llm_credit_alert_emails: str = ""  # extra addresses (comma-separated) for those emails
    # Claude only: "off" (default: faster, cheaper) or "adaptive" (the model thinks when it helps).
    # Claude Opus 5.5 always thinks. LLM_EFFORT: low|medium|high|xhigh|max, empty = the model's default.
    llm_thinking: str = "off"
    llm_effort: str = ""
    # Claude only: background calls (summaries, mail sheets, scouts) running at once, per process.
    llm_background_concurrency: int = 4
    # vLLM (LLM_PROVIDER=vllm):
    llm_base_url: str = "http://vllm:8001/v1"
    llm_api_key: str = "not-needed-for-local"
    # Default: a 26B / A4B MoE model (~4B active params per token).
    # Switch to NVIDIA Nemotron by overriding LLM_MODEL in .env (see .env.example).
    llm_model: str = "google/gemma-4-26B-A4B-it"
    llm_temperature: float = 0.2
    llm_max_tokens: int = 4096
    # Token counts per call (task, prompt, completion, cached; never content) appended as JSON lines, for
    # cost estimates by task (scripts/llm_cost.py). Empty = off.
    llm_usage_log: str = ""
    # The model server's context window (vLLM --max-model-len). Prompts are fitted into it,
    # oldest conversation turns first, so a long chat never fails for being too long.
    llm_context_tokens: int = 65536
    # Agents are told the current date and time in this zone ("tomorrow" must mean something).
    timezone: str = "Asia/Kolkata"
    # Where the agents' browser says it is (owner, 2026-11-18: "make the browser look Indian"). Sites that ask for
    # the location get these coordinates (default: Noida); without them District guessed Hong Kong. Change with
    # BROWSER_LOCATION="lat,lon" (e.g. Delhi 28.6139,77.2090; Mumbai 19.0760,72.8777).
    browser_location: str = "28.5355,77.3910"
    # Getting unstuck (orchestrator.nodes.stuck_signals): off stops the step-up to a stronger model and the brief.
    rescue_enabled: bool = True
    browser_languages: str = "en-IN,en;q=0.9,hi;q=0.8"

    # --- Web access for agents (app/browsing) ---
    # Bing market for search and news, e.g. en-IN, en-US.
    search_market: str = "en-IN"
    # Private temporary folder for long jobs (summaries of data bigger than the context).
    work_dir: str = "/var/lib/ai-platform/work"
    # Published Android app: twai.apk + release.json, written by scripts/publish_android.sh.
    android_release_dir: str = "/var/lib/ai-platform/android"
    # Most characters of one page or tool result handed to the model.
    web_max_chars: int = 20000
    # Route the agents' web traffic (pages, search APIs, Chromium) through this proxy, e.g.
    # http://user:pass@host:3128 or socks5h://host:1080. Empty = direct. The model server, mail and
    # internal services never use it. The network guard still applies (see netguard).
    outbound_proxy: str = ""
    # The company's own YouTube channels (id=name, comma-separated), which agents know as "ours"
    # (app/browsing/youtube.py). The API key is YOUTUBE_API_KEY below.
    youtube_own_channels: str = "UCdp6GUwjKscp5ST4M4WgIpw=TechWiser,UCakfrdHa0lItW8e5qpZd5lA=GadgetWiser"
    # Brand stores for gadget research (app/browsing/stores.py), "name=https://store,..."; a "web:" prefix
    # searches that store through a site-limited web search. Empty = the built-in list.
    gadget_stores: str = ""
    # Speech to text for the chat box (scripts/stt_server.py, Whisper on this machine). Empty = voice off.
    stt_url: str = "http://127.0.0.1:8011"
    # Headless browser sessions: one per person, closed after this many idle seconds.
    browser_max_sessions: int = 6
    browser_idle_seconds: int = 600
    # Agents' browser engine (app/browsing/browser.py): "obscura" = the Obscura CDP server is tried first and
    # Chromium takes over a session when a page fails there (or the person asks); "chromium" = Chromium only.
    browser_engine: str = "chromium"
    # Obscura's CDP server (scripts/install_obscura.sh, started by start_native.sh as user `obscura`, loopback only).
    obscura_cdp_url: str = "ws://127.0.0.1:9222"
    obscura_cdp_token: str = ""

    # --- Postgres ---
    postgres_dsn: str = "postgresql://ai:ai@postgres:5432/ai_platform"

    # --- Redis ---
    redis_url: str = "redis://redis:6379/0"

    # --- MinIO / object storage ---
    minio_endpoint: str = "minio:9000"
    minio_access_key: str = "minioadmin"
    minio_secret_key: str = "minioadmin"
    minio_bucket: str = "ai-platform"
    minio_secure: bool = False
    attachment_max_bytes: int = 10 * 1024 * 1024

    # --- Vault (envelope encryption) ---
    # 32 raw bytes, base64-encoded. Generate: python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"
    vault_master_key: str = Field(default="")

    # --- service credentials (owner, 2026-12-18) ---
    # Kept in .env only, never in the vault: the Credentials page doesn't show them, so no one can change or
    # delete them there by mistake. Changing one means editing .env and restarting the services.
    youtube_api_key: str = ""
    # Instagram through Meta's API (app/browsing/instagram.py): the company's professional account and its token.
    instagram_token: str = ""
    instagram_user_id: str = ""
    instagram_api_version: str = "v27.0"
    gadget_rating_api_key: str = ""     # the team's Gadget Rating service, read-only (app/browsing/gadgetrating.py)
    gadget_rating_url: str = "https://gadget-rating.netlify.app"
    whatsapp_token: str = ""            # Meta system-user token (never expires)
    whatsapp_phone_id: str = ""
    whatsapp_app_secret: str = ""       # checks the webhook's signature
    whatsapp_verify_token: str = ""     # entered in Meta's webhook settings
    whatsapp_display_number: str = ""
    whatsapp_template: str = ""
    whatsapp_template_lang: str = "en"
    whatsapp_api_version: str = ""
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_oauth_redirect_uri: str = ""
    microsoft_oauth_client_id: str = ""
    microsoft_oauth_tenant: str = "common"

    # --- Observability ---
    otel_exporter_otlp_endpoint: str = "http://otel-collector:4317"
    otel_service_name: str = "ai-platform-gateway"
    # Send traces to the collector. Off on native hosts: Alloy has no trace backend and rejects
    # them, so the exporter would log a failure every minute.
    otel_traces_export: bool = True
    metrics_enabled: bool = True
    # A separate port that is never published, so metrics can't be reached from the internet.
    metrics_port: int = 9100
    # Where /metrics listens. Localhost: Prometheus scrapes it on this server, and the internet must
    # not (it showed the month's spend on port 9100 to anyone: security audit 2026-11-18). Docker
    # sets 0.0.0.0, inside its own network, where the port is never published.
    metrics_host: str = "127.0.0.1"

    # --- Ops alerts: Prometheus posts to /v1/ops/alerts/api/v2/alerts with this bearer token ---
    alert_webhook_token: str = ""

    # --- GPU fairness: private chat replies in progress ---
    private_max_per_user: int = 2
    private_max_total: int = 16


@lru_cache
def get_settings() -> Settings:
    return Settings()


# Values shipped in code or in .env.example: public, so never valid as secrets.
_PUBLIC_JWT_SECRETS = {"change-me-in-prod", "please-change-this-to-a-long-random-string"}
_MIN_JWT_SECRET_LENGTH = 32
_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})


def secret_problems(settings: Settings) -> list[str]:
    """Why these settings are unsafe to boot with. Messages never include values."""
    problems = []

    if settings.jwt_secret in _PUBLIC_JWT_SECRETS or len(settings.jwt_secret) < _MIN_JWT_SECRET_LENGTH:
        problems.append(
            f"JWT_SECRET must be a private random string of at least {_MIN_JWT_SECRET_LENGTH} "
            "characters: with a known secret, anyone can forge an admin token"
        )

    if settings.jwt_algorithm not in _JWT_ALGORITHMS:
        problems.append(f"JWT_ALGORITHM must be one of {', '.join(sorted(_JWT_ALGORITHMS))} (tokens are signed "
                        "with the shared JWT_SECRET; 'none' or a public-key algorithm would let tokens be forged)")

    try:
        key_length = len(base64.b64decode(settings.vault_master_key, validate=True))
    except (binascii.Error, ValueError):
        key_length = 0
    if key_length != 32:
        problems.append("VAULT_MASTER_KEY must be 32 random bytes, base64-encoded")

    # Dev runs against the throwaway defaults in docker-compose.yml.
    if settings.environment != "dev":
        if settings.minio_secret_key == "minioadmin":
            problems.append("MINIO_SECRET_KEY is still the default")
        if ":ai@" in settings.postgres_dsn:
            problems.append("POSTGRES_DSN is still using the default password")

    return problems


def validate_secrets(settings: Settings) -> None:
    problems = secret_problems(settings)
    if problems:
        raise RuntimeError("Refusing to start:\n  - " + "\n  - ".join(problems))
