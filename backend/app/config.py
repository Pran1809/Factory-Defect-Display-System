"""Application settings, loaded from environment variables or backend/.env."""
import secrets
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    # Database: MySQL (local development) or PostgreSQL (for example Supabase). Examples:
    #   mysql+pymysql://user:pass@localhost:3306/defect_display?charset=utf8mb4
    #   postgresql://user:pass@host:5432/postgres   (uses the pure-Python pg8000 driver)
    database_url: str = "mysql+pymysql://defect:defectpass@localhost:3306/defect_display?charset=utf8mb4"
    # PostgreSQL only.
    #   verify  : encrypted, server certificate and host name checked. Supabase: set DATABASE_SSL_ROOT_CERT to the
    #             CA certificate file from the Supabase dashboard.
    #   auto    : localhost -> no SSL; CA file set -> verify; Supabase without CA file -> refused; other hosts -> require
    #   require : encrypted, certificate NOT checked (not recommended)      disable: no SSL (local only)
    database_ssl: str = "auto"
    database_ssl_root_cert: str | None = None

    # Security
    secret_key: str | None = None  # signs session tokens; auto-generated into data/ if empty
    session_hours: int = 12
    cookie_secure: bool = False  # set true when served over HTTPS
    cors_origins: str = ""  # comma separated list, only needed if the frontend runs on another origin

    # First administrator (created once, only when no administrator exists)
    initial_admin_username: str = "admin"
    initial_admin_password: str | None = None

    # Anthropic Claude translation (server side only)
    # Master switch: false turns AI translation off completely (no request is ever sent to Anthropic, even if a
    # key is set). Manual Hindi/Tamil text, saving and approval keep working either way.
    ai_translation_enabled: bool = True
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-sonnet-5-5"
    anthropic_base_url: str | None = None
    anthropic_timeout_seconds: float = 60
    anthropic_max_retries: int = 2
    anthropic_max_tokens: int = 4000

    # Uploads (photos and videos are files on disk; MySQL stores only paths and metadata)
    upload_dir: str = "uploads"
    max_upload_mb: int = 10            # largest photo (JPG, PNG, WEBP)
    max_video_mb: int = 150            # largest video (MP4, WEBM)
    max_images_per_part: int = 20      # photos per defective part (and for the complaint's general media)
    max_videos_per_part: int = 5       # videos per defective part (and for the complaint's general media)

    # Where photos and videos are kept: "local" (UPLOAD_DIR on this computer), "supabase" (private Supabase Storage
    # bucket) or "auto" (Supabase when SUPABASE_URL and SUPABASE_SECRET_KEY are set, otherwise local).
    # The Supabase values are read ONLY by the backend; they never reach the browser or any API response.
    media_storage: str = "auto"
    supabase_url: str | None = None
    supabase_secret_key: str | None = None
    supabase_bucket: str = "defect-media"
    supabase_signed_url_seconds: int = 3600   # life of a link to view a photo / video
    supabase_direct_uploads: bool = True      # browser sends files straight to the bucket (needed on Vercel: 4.5 MB request limit)
    supabase_timeout_seconds: float = 120

    # Smart TV: while a worker plays a video, its complaint stays on screen until it stops, but never longer than this.
    tv_video_max_hold_seconds: int = 180

    # Runtime
    auto_migrate: bool = True
    frontend_dist: str = "../frontend/dist"
    log_level: str = "INFO"

    def path(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else (BACKEND_DIR / p).resolve()

    @property
    def upload_path(self) -> Path:
        return self.path(self.upload_dir)

    @property
    def frontend_path(self) -> Path:
        return self.path(self.frontend_dist)

    @property
    def storage_mode(self) -> str:
        """'supabase' or 'local' (resolves 'auto')."""
        mode = (self.media_storage or "auto").strip().lower()
        if mode == "auto":
            return "supabase" if self.supabase_url and self.supabase_secret_key else "local"
        if mode not in ("local", "supabase"):
            raise RuntimeError(f"MEDIA_STORAGE must be auto, local or supabase (not {self.media_storage!r}).")
        return mode

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def resolved_secret_key(self) -> str:
        """Use SECRET_KEY if set, otherwise a random key persisted in backend/data/secret_key."""
        if self.secret_key and len(self.secret_key) >= 32:
            return self.secret_key
        key_file = BACKEND_DIR / "data" / "secret_key"
        key_file.parent.mkdir(parents=True, exist_ok=True)
        if key_file.exists():
            return key_file.read_text().strip()
        key = secrets.token_urlsafe(48)
        try:
            key_file.write_text(key)
        except OSError as e:  # read-only hosting such as Vercel: a key that changes per instance would log people out
            raise RuntimeError("SECRET_KEY is not set and backend/data is read-only here. "
                               "Set SECRET_KEY (at least 32 random characters) in the host's environment variables.") from e
        return key


@lru_cache
def get_settings() -> Settings:
    return Settings()
