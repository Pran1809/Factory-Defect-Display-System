"""Application settings, loaded from environment variables or backend/.env."""
import os
import secrets
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
MIN_SECRET_KEY_LENGTH = 32


class ConfigurationError(RuntimeError):
    """A required server setting is missing or invalid. The message never contains a secret value."""


def on_vercel() -> bool:
    """True inside a Vercel function (Vercel sets VERCEL=1 there; it is not set on this PC)."""
    return bool(os.environ.get("VERCEL"))


def normalize_supabase_url(value: str) -> str:
    """The bare Supabase project address, for example https://example.supabase.co.

    The Supabase client adds /storage/v1/... itself, so a copied REST address (ending in /rest/v1) would produce
    /rest/v1/storage/v1/... and every photo and video would fail with 404. That one known ending and trailing
    slashes are removed; anything else unexpected is refused. The value is never repeated in the message, in case
    something secret was pasted into the wrong setting."""
    text = value.strip()
    try:
        u = urlsplit(text)
        u.port  # noqa: B018 - reading it checks that it is a number
        valid = u.scheme in ("http", "https") and bool(u.hostname) and not any(c.isspace() for c in text)
    except ValueError:
        valid = False
    if not valid:
        problem = "is not a valid web address"
    elif "@" in u.netloc:
        problem = "must not contain a user name or password"
    elif "?" in text or "#" in text:
        problem = "must not contain '?' or '#'"
    elif u.path.rstrip("/") not in ("", "/rest/v1"):
        problem = "contains an unexpected path"
    else:
        return f"{u.scheme}://{u.netloc}"
    raise ConfigurationError(f"SUPABASE_URL {problem}. Use only the project address, for example "
                             "https://YOUR-PROJECT-REF.supabase.co, with nothing after it.")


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
    # Vercel only (the PC always keeps its normal pool). With Fluid compute one function instance answers many
    # requests, so it keeps a FEW connections open between them instead of a new encrypted connection per request.
    # Per instance at most DB_POOL_SIZE + DB_MAX_OVERFLOW connections; a connection idle longer than
    # DB_PING_AFTER_SECONDS is checked before use, one older than DB_POOL_RECYCLE_SECONDS is replaced.
    # DB_REUSE_CONNECTIONS=false returns to one connection per request.
    db_reuse_connections: bool = True
    db_pool_size: int = Field(1, ge=1, le=5)
    db_max_overflow: int = Field(2, ge=0, le=5)
    db_pool_timeout_seconds: int = Field(10, ge=1, le=60)
    db_pool_recycle_seconds: int = Field(240, ge=30, le=3600)
    db_ping_after_seconds: int = Field(30, ge=0, le=3600)

    # Security
    secret_key: str | None = None  # signs session tokens; auto-generated into data/ if empty (REQUIRED on Vercel)
    session_hours: int = 12
    cookie_secure: bool = False  # set true when served over HTTPS (always true on Vercel)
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
    # How often the TV asks for new complaints (seconds). On the PC a live connection also announces changes at once;
    # on Vercel (no live connection) this is the only way, so a new complaint appears within this time.
    tv_poll_seconds: int = Field(60, ge=15, le=600)
    # The TV page reloads itself after this many hours, to recover from browsers that slow down or close after
    # running for a long time (e.g. Silk on Fire TV). Only between two complaints, never while a video plays and
    # only when the server answers. 0 = never.
    tv_reload_hours: float = Field(6, ge=0, le=72)

    # ---------------------------------------------------------------- Rejection Hub: TAFE Channel sync
    # Read-only reader of the TAFE Channel supplier portal. The user name and password are read ONLY here
    # (backend/.env on the PC, Environment Variables on Vercel); they are never logged or sent to the browser.
    tafe_url: str = "https://wb01.tafechannel.com"
    tafe_user: str | None = None
    tafe_pass: str | None = None
    # An administrator can change the TAFE login on the TAFE sync page. It is then stored encrypted in the database and
    # used instead of TAFE_USER / TAFE_PASS. This is the encryption key (32+ random characters; REQUIRED on Vercel for
    # that, auto-generated into data/ on the PC). If it is lost or changed, the TAFE login must be entered again.
    tafe_cred_key: str | None = None
    tafe_company: str = "TAFE"
    tafe_vendor: str = "DS1615"             # our supplier code on TAFE Channel
    tafe_plants: str = "1000,1030"          # plant codes to read, comma separated
    tafe_sync_days: int = 3                 # each scheduled sync looks back this many days
    # (TAFE_COMPLAINT_DAYS was removed: notifications of any date can become draft complaints. An old .env line
    #  with it is simply ignored.)
    tafe_window_days: int = 31              # one TAFE search covers at most this many days (longer ranges are split)
    tafe_timeout_seconds: float = 75
    tafe_tries: int = 2
    tafe_details_refresh_days: int = 7      # open notifications get their details read again after this many days
    tafe_sync_times: str = "17:00"          # India time of the Auto Sync (Vercel: vercel.json crons call it then)
    tafe_sync_weekday: str = "sun"          # Auto Sync runs once a week on this day (mon..sun); "" = every day
    tafe_weekly_days: int = Field(8, ge=1, le=31)   # a weekly Auto Sync reads this many days, ending on its own day
                                            # (8 = Sunday to Sunday, so nothing posted after last week's run is missed)
    tafe_issues_per_complaint: int = Field(3, ge=1, le=10)  # defects (issues) per grouped TAFE complaint; more -> a
                                            # second complaint for the same part number
    tafe_expiry_days: int = Field(21, ge=0, le=365)  # a published TAFE complaint leaves the TV after this many days
                                            # (it is archived, not deleted); 0 = never
    tafe_draft_days: int = Field(7, ge=0, le=365)  # a TAFE complaint never published (draft, or taken off the TV
                                            # and not published again) is ARCHIVED (never deleted; restorable, media
                                            # kept) this many days after its last change (new TAFE report or a
                                            # person's edit); checked at every sync. 0 = never
    tafe_group_with_ai: bool = True         # AI decides which TAFE reports of one part number are the same issue
                                            # (without AI: similar wording only)
    tafe_scheduler: bool = False            # PC only: run the sync at TAFE_SYNC_TIMES while the server runs.
                                            # Off unless TAFE_SCHEDULER=true is set explicitly (opt-in, 16/12/2026).
    tafe_debug_dir: str = ""                # PC only, off by default: a folder (e.g. data/tafe_debug) where odd TAFE
                                            # replies are kept as page LAYOUT only (no text, values, links or tokens)
    auto_translate: bool = True             # write Hindi and Tamil automatically whenever the English is saved
    auto_approve_translations: bool = True  # ...and approve them when they pass every check (else a person approves)
    ai_estimate_description: bool = True    # TAFE gave no defect text: AI writes a probable one from the history
    tafe_auto_ai: bool = True               # during sync: tidy the English, pick a category, draft Hindi and Tamil
    cron_secret: str | None = None          # Vercel Cron sends it as "Authorization: Bearer <CRON_SECRET>"

    # Runtime
    # Longest time one request may run on the host. Must match "maxDuration" in vercel.json. On Vercel the Anthropic
    # timeout and retries are reduced automatically so a translation always finishes (or fails cleanly) inside it.
    function_max_seconds: int = 300
    auto_migrate: bool = True
    frontend_dist: str = "../frontend/dist"
    log_level: str = "INFO"

    @model_validator(mode="after")
    def _vercel_rules(self):
        # Vercel always serves over HTTPS: the sign-in cookie must never be sent over plain HTTP there.
        if on_vercel():
            self.cookie_secure = True
        return self

    def ai_limits(self) -> tuple[float, int]:
        """(timeout seconds per attempt, retries) for the Anthropic client.

        Locally: ANTHROPIC_TIMEOUT_SECONDS / ANTHROPIC_MAX_RETRIES unchanged. On Vercel: at most 1 retry, and the
        worst case (every attempt waiting the full timeout plus the client's back-off pauses) stays inside
        FUNCTION_MAX_SECONDS minus a safety margin for the database work around the call."""
        timeout, retries = float(self.anthropic_timeout_seconds), max(0, int(self.anthropic_max_retries))
        if not on_vercel():
            return timeout, retries
        budget = max(10.0, self.function_max_seconds - 10.0)   # margin: load/save the complaint, cold start
        backoff = 4.0                                           # longest pause the client takes before a retry
        retries = min(retries, 1)
        per_try = (budget - backoff * retries) / (retries + 1)
        if retries and per_try < 15:                            # too short to be useful: one longer attempt instead
            retries, per_try = 0, budget
        return min(timeout, per_try), retries

    def sync_budget_seconds(self) -> float | None:
        """How long one sync call may work before it saves its place and stops (Vercel); None = no limit (PC)."""
        if not on_vercel():
            return None
        return max(20.0, self.function_max_seconds - 60.0)

    @property
    def tafe_configured(self) -> bool:
        return bool((self.tafe_user or "").strip() and (self.tafe_pass or "").strip())

    @property
    def tafe_plant_list(self) -> list[str]:
        return [p.strip() for p in self.tafe_plants.split(",") if p.strip()]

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

    def supabase_project_url(self) -> str:
        """SUPABASE_URL as the Supabase client needs it. Raises ConfigurationError when it is not usable."""
        return normalize_supabase_url(self.supabase_url or "")

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def resolved_tafe_cred_key(self) -> str:
        """The key that encrypts the saved TAFE login: TAFE_CRED_KEY, otherwise (on this PC only) a random key kept in
        backend/data/tafe_cred_key. Separate from SECRET_KEY, so changing that one does not lose the TAFE login."""
        key = (self.tafe_cred_key or "").strip()
        if len(key) >= MIN_SECRET_KEY_LENGTH:
            return key
        if key or on_vercel():   # a short key is a mistake everywhere: never replaced silently
            problem = "is not set" if not key else f"is too short ({len(key)} characters)"
            raise ConfigurationError(
                f"TAFE_CRED_KEY {problem}. Add TAFE_CRED_KEY to the server settings (Vercel: Settings -> Environment "
                f"Variables; at least {MIN_SECRET_KEY_LENGTH} random characters), then redeploy or restart.")
        key_file = BACKEND_DIR / "data" / "tafe_cred_key"
        try:
            key_file.parent.mkdir(parents=True, exist_ok=True)
            if not key_file.exists():
                key_file.write_text(secrets.token_urlsafe(48))
            return key_file.read_text().strip()
        except OSError as e:
            raise ConfigurationError(f"TAFE_CRED_KEY is not set and {key_file.parent} cannot be written here. Set "
                                     "TAFE_CRED_KEY in the host's environment variables.") from e

    def resolved_secret_key(self) -> str:
        """Use SECRET_KEY if set, otherwise (on this PC only) a random key persisted in backend/data/secret_key."""
        key = (self.secret_key or "").strip()
        if len(key) >= MIN_SECRET_KEY_LENGTH:
            return key
        if on_vercel():
            # Checked before anything touches the disk: Vercel's disk is read-only and a key that differed per
            # instance would sign people out at random.
            problem = "is not set" if not key else f"is too short ({len(key)} characters)"
            raise ConfigurationError(
                f"SECRET_KEY {problem}. In the Vercel project add SECRET_KEY under Settings -> Environment Variables "
                f"(at least {MIN_SECRET_KEY_LENGTH} random characters), then redeploy.")
        key_file = BACKEND_DIR / "data" / "secret_key"
        try:
            key_file.parent.mkdir(parents=True, exist_ok=True)
            if key_file.exists():
                return key_file.read_text().strip()
            new_key = secrets.token_urlsafe(48)
            key_file.write_text(new_key)
            return new_key
        except OSError as e:  # any other read-only host: a key that changes per instance would log people out
            raise ConfigurationError(
                f"SECRET_KEY is not set and {key_file.parent} cannot be written here. Set SECRET_KEY "
                f"(at least {MIN_SECRET_KEY_LENGTH} random characters) in the host's environment variables.") from e


@lru_cache
def get_settings() -> Settings:
    return Settings()
