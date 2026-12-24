"""Application configuration.

Settings are read from environment variables ONLY (no .env file loading):
all secrets live in server environment variables (design SH-2). The committed
`infra/.env.example` (T1.3) documents the required names for local/Compose use.

Any missing required variable raises a clear pydantic ValidationError at boot,
which is the intended "missing env -> clear boot error" behavior (T0.2).
"""

from functools import lru_cache
from pathlib import Path
import tomllib

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


PYPROJECT_PATH = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _read_app_version() -> str:
    # Keep the deployed version tied to the package metadata used for releases.
    with PYPROJECT_PATH.open("rb") as pyproject:
        return tomllib.load(pyproject)["project"]["version"]


class Settings(BaseSettings):
    """Environment-only application settings (design: app/config.py, D3, SH-2)."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    # WhatsApp webhook (specs WH-1, WH-2)
    app_secret: str  # HMAC secret used to verify X-Hub-Signature-256
    verify_token: str  # hub.verify_token for the GET verify handshake

    # Data layer (used from T1.x onwards; required now so boot is fail-fast)
    database_url: str  # SQLAlchemy URL for PostgreSQL + pgvector
    # Connection pool (design: 2026-11-21 pool-exhaustion incident). The defaults
    # replace SQLAlchemy's 5 + 10 with a 30 s checkout wait, which fourteen queued
    # assistant turns were enough to exhaust: every DB-touching panel endpoint
    # answered 500 and the operator could not widen it without editing code. The
    # ceiling stays far inside the database's max_connections = 100.
    db_pool_size: int = 10
    db_max_overflow: int = 20
    # A request that cannot get a connection should fail while the operator is
    # watching, not after the driver's half-minute.
    db_pool_timeout: float = 10.0
    # Recycling lets a long-lived connection eventually inherit a database-level
    # default that changed underneath it, such as the 180 s idle-transaction guard.
    db_pool_recycle: int = 1800

    # External providers (design D3)
    # Chat is multi-provider (D3 change): DeepSeek (default) or OpenRouter,
    # both OpenAI chat-completions-compatible — only base_url + model + key
    # change. Both keys are optional at the Settings level; the ACTIVE
    # provider's key is required and enforced in llm.openai_client()
    # (fail-fast at use time). CHAT_MODEL is provider-appropriate by default.
    chat_provider: str = "deepseek"  # "deepseek" | "openrouter"
    deepseek_api_key: str | None = None
    openrouter_api_key: str | None = None
    settings_encryption_key: str | None = None
    chat_model: str = "deepseek-chat"
    assistant_chat_provider: str = "openrouter"
    assistant_chat_model: str = "google/gemini-2.5-flash"
    brave_search_api_key: str | None = None
    assistant_attachment_max_bytes: int = 5 * 1024 * 1024
    assistant_artifact_max_bytes: int = 5 * 1024 * 1024
    assistant_attachment_max_count: int = 10
    assistant_attachment_max_context_chars: int = 20_000
    assistant_attachment_max_image_bytes: int = 5 * 1024 * 1024
    assistant_attachment_expiry_days: int = 30
    assistant_attachment_allowed_types: list[str] = ["pdf", "csv", "txt", "md", "docx", "xlsx", "image", "audio"]
    # Dictation limits. The duration ceiling is what keeps a long attachment from occupying a
    # transcription worker; the wait ceiling is what keeps a slow CPU from holding a request open.
    assistant_voice_max_seconds: int = 120
    assistant_voice_timeout_seconds: int = 120
    project_file_max_bytes: int = 20 * 1024 * 1024
    project_file_allowed_types: list[str] = ["pdf", "csv", "txt", "md", "docx", "xlsx", "image"]
    assistant_context_injection_budget: int = 4_000
    # Upper bound on tool steps in one assistant turn, including a read chain and the write it exists
    # for. It is a setting, not a constant, because the right number depends on the tool catalog.
    assistant_tool_step_limit: int = 8
    assistant_session_window_tokens: int = 8_000
    assistant_compaction_threshold_tokens: int = 4_000
    assistant_compaction_retention_tokens: int = 2_000

    # Web Push (optional; absent credentials disable delivery without affecting boot).
    vapid_public_key: str | None = None
    vapid_private_key: str | None = None
    vapid_subject: str | None = None

    # Local embeddings (fastembed, ONNX Runtime — no API key, no token
    # billing). Multilingual model, 384 dims (db/migrations/008_local_embeddings.sql).
    embed_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embed_dims: int = 384
    # Preload the ONNX model at boot so no operator turn pays the load (and, on a
    # cold cache, the download). The suite forces it off: every lifespan start
    # would otherwise load the real model and poison the `get_embedder` fake.
    embed_prewarm: bool = True

    meta_access_token: str  # Meta Cloud API permanent token
    meta_phone_number_id: str  # WhatsApp Business Phone Number ID
    # Read-only template status sync (S7). Optional so environments without the
    # credentials still boot; the sync endpoint answers 503 until both are set.
    meta_waba_id: str | None = None
    meta_templates_access_token: str | None = None

    app_version: str = Field(default_factory=_read_app_version)
    git_sha: str = "unknown"

    # Media downloads (design Webhook Pipeline: media -> media/ volume)
    media_dir: str = "media"

    # Initiative 1 T2 / S16: atomically synchronized snapshot of the last valid
    # operational-category notification recipients, read by the external
    # monitor. Empty disables writing (never creates a file).
    ops_recipients_snapshot_path: str = ""

    # chat-rafagas S1: seconds of silence the webhook pipeline waits for before it
    # answers, so "Hola" + the real question sent a few hundred ms apart arrive as
    # ONE turn and receive ONE reply. 0 disables the wait (tests, replay). This is
    # the fallback when the panel setting `chat.burst_idle_seconds` is unset.
    burst_idle_seconds: float = 5.0

    # Panel (design D7; AP-1): secret used to SIGN the Starlette session
    # cookie. Required at boot — an unsigned session cookie would be
    # forgeable. SH-2: env-only, never in the repo.
    panel_session_secret: str

    # Panel (AP-1): bcrypt work factor for panel password hashes. 12 is the
    # production value and MUST stay the default; the test harness lowers it
    # (tests/conftest.py) because bcrypt's cost dominates the auth/user/seed
    # suites. Safe to lower there: the factor is a work factor, not a format,
    # and verify_password reads the cost back out of each stored hash.
    #
    # The bounds are bcrypt's own: gensalt accepts 4..31 and raises ValueError
    # outside it. Without them an out-of-range env value boots fine and then
    # fails every hash_password call at runtime (user creation, password reset,
    # db/seed.sh); with them it fails at boot, where a bad value belongs.
    panel_bcrypt_rounds: int = Field(default=12, ge=4, le=31)

    # MCP resource server (lumat-mcp S6-S9). The OAuth surface has exactly three inputs, and
    # every document and challenge that names a URL is built from them — never from a literal
    # and never from the request's own base_url, because nginx terminates TLS in front of the
    # app (`https_only=False` above) and the derived scheme would be `http`.
    #
    # All three are optional at boot on purpose: the values are wrong for production until an
    # operator sets them, but a missing value must not stop the panel, the webhook or the
    # assistant from booting. The loopback default is valid per RFC 8414 (`authlib` treats
    # `http://localhost` as a secure transport) and unusable from the internet, which is the
    # failure mode we want: the documents look obviously wrong instead of plausibly wrong.
    # A1 — a real ChatGPT connection against the public URL — is what catches a wrong value.
    mcp_public_base_url: str = "http://localhost:8000"  # public URL of the MCP resource
    # Lumat as authorization server (S7). Empty or unset means "the same host as the resource",
    # which is the v1 deployment where the AS lives inside Lumat itself.
    mcp_authorization_server_url: str | None = None
    # The single pre-registered OAuth client (S9). Public client, no secret: ChatGPT stores no
    # per-client secret, so this is identification, not authentication. Consumed by T3/T4.
    mcp_client_id: str | None = None
    # The client's registered redirect URI, compared by exact string equality (S9: one static
    # client, no dynamic registration). Unset means no client is registered: the authorization
    # endpoint refuses locally instead of guessing a callback.
    mcp_client_redirect_uri: str | None = None
    # Only a display name — it appears on the consent screen, never in the protocol.
    mcp_client_name: str = "ChatGPT"

    # Dynamic client registration (lumat-mcp S23). Off by default: registering clients is a
    # capability, not a default, and the pre-registered client above is all v1 needed until the
    # connector proved it cannot be told a `client_id`.
    #
    # When enabled, `POST /oauth/register` accepts a public client whose redirect URIs point at
    # one of `MCP_DCR_REDIRECT_HOSTS` — a comma-separated list (`chatgpt.com,panel.lumat.cl`),
    # not JSON, because this value is written by an operator in a compose file. Empty means no
    # host is acceptable, so enabling registration without an allowlist registers nothing.
    mcp_dcr_enabled: bool = False
    mcp_dcr_redirect_hosts: str = ""

    # Memoria (design "fines de detalle fino"; S3 close observations).
    # Product values pending sanity before merge (open design question), so
    # they ship as env-configurable constants with the design defaults.
    obs_recur_window_days: int = 30   # recurrencia window (OBS_RECUR_WINDOW)
    obs_recur_count: int = 2          # closes per topic_key to raise recurrencia
    obs_no_reply_hours: int = 24      # inbound w/o bot reply -> sin_respuesta


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance (cleared in tests via cache_clear)."""
    return Settings()
