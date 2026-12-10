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

    # Database (MySQL). Example: mysql+pymysql://user:pass@localhost:3306/defect_display?charset=utf8mb4
    database_url: str = "mysql+pymysql://defect:defectpass@localhost:3306/defect_display?charset=utf8mb4"

    # Security
    secret_key: str | None = None  # signs session tokens; auto-generated into data/ if empty
    session_hours: int = 12
    cookie_secure: bool = False  # set true when served over HTTPS
    cors_origins: str = ""  # comma separated list, only needed if the frontend runs on another origin

    # First administrator (created once, only when no administrator exists)
    initial_admin_username: str = "admin"
    initial_admin_password: str | None = None

    # Anthropic Claude translation (server side only)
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
    max_photos_per_category: int = 12  # older setting, no longer used

    # Smart TV: when a video is longer than the slide, the slide waits for it to finish, but never longer than this.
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
        key_file.write_text(key)
        return key


@lru_cache
def get_settings() -> Settings:
    return Settings()
