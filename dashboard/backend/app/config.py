"""Dashboard configuration loaded from environment variables."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class BridgeCrewSettings(BaseSettings):
    """Environment variables for the monitoring dashboard."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    MONGODB_URI: str = ""
    MONGODB_DATABASE: str = "bridgecrew_dev"

    # Shared secret used to authenticate bot → webapp API calls
    BRIDGECREW_API_KEY: str = ""

    # Dedicated key for POST /api/notice (external systems posting to Discord).
    # Unlocks nothing else. Endpoint is disabled (503) when unset.
    NOTICE_API_KEY: str = ""

    # Dedicated key for POST /api/ticket-intake (external systems filing tickets).
    # Unlocks nothing else. Endpoint is disabled (503) when unset.
    TICKET_API_KEY: str = ""

    # Discord bot token for posting scheduled prompts (bot ID is resolved automatically)
    DISCORD_TOKEN: str = ""
    DISCORD_GUILD_ID: str = ""
    DISCORD_CHANNEL_ID: str = ""

    # Comma-separated list of origins allowed by CORS.
    # In production (single Railway service) the frontend is same-origin so this
    # only matters for local dev. Set to your Railway URL if you ever split services.
    ALLOWED_ORIGINS: str = "http://localhost:5173"

    # Google OAuth + dashboard JWT
    GOOGLE_CLIENT_ID: str = ""
    ALLOWED_EMAILS: str = ""
    JWT_SECRET: str = ""
    JWT_EXPIRE_HOURS: int = 24

    # WhatsApp Business Cloud API (endpoint disabled when unset)
    WHATSAPP_ACCESS_TOKEN: str = ""
    WHATSAPP_APP_SECRET: str = ""
    WHATSAPP_VERIFY_TOKEN: str = ""
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WHATSAPP_API_VERSION: str = "v21.0"

    @property
    def allowed_origins_list(self) -> list[str]:
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]

    @property
    def allowed_emails_list(self) -> list[str]:
        return [e.strip() for e in self.ALLOWED_EMAILS.split(",") if e.strip()]


settings = BridgeCrewSettings()  # type: ignore[call-arg]
