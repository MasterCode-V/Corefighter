"""Application settings loaded from environment variables / .env file."""
from __future__ import annotations

from functools import lru_cache
from typing import Annotated, List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # ---- Application ----
    APP_NAME: str = "CORE FIGHTER"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    API_V1_PREFIX: str = "/api/v1"
    BACKEND_CORS_ORIGINS: Annotated[List[str], NoDecode] = Field(default_factory=list)

    # ---- Security ----
    SECRET_KEY: str = "change-me"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    REFRESH_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 30
    ENCRYPTION_KEY: str = ""

    # ---- Database ----
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str = "corefighter"
    POSTGRES_PASSWORD: str = "corefighter"
    POSTGRES_DB: str = "corefighter"

    # ---- Redis ----
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: str = ""

    # ---- Object storage ----
    S3_ENDPOINT_URL: str = "http://localhost:9000"
    S3_REGION: str = "us-east-1"
    S3_ACCESS_KEY: str = "minioadmin"
    S3_SECRET_KEY: str = "minioadmin"
    S3_BUCKET: str = "corefighter-media"
    S3_PUBLIC_URL: str = "http://localhost:9000/corefighter-media"
    S3_USE_SSL: bool = False

    # ---- OpenAI ----
    OPENAI_API_KEY: str = ""
    OPENAI_VISION_MODEL: str = "gpt-4o"
    OPENAI_TEXT_MODEL: str = "gpt-4o"
    OPENAI_EMBEDDING_MODEL: str = "text-embedding-3-small"
    OPENAI_EMBEDDING_DIM: int = 1536
    # Generation tuning (buyersbox EXPERIENCE style)
    OPENAI_TEMPERATURE: float = 0.55
    OPENAI_MAX_TOKENS: int = 1200
    OPENAI_FREQUENCY_PENALTY: float = 0.25
    OPENAI_PRESENCE_PENALTY: float = 0.15
    OPENAI_TOP_P: float = 0.9

    # ---- NEWS generator (Phase 3) ----
    # Model used with the Responses API web_search tool for property research.
    OPENAI_RESEARCH_MODEL: str = "gpt-4.1"
    # "web_search" (GA). Set "web_search_preview" for accounts/models without it.
    OPENAI_WEB_SEARCH_TOOL: str = "web_search"
    # Fixed NEWS eye-catch (buyersbox media 7980 = 3store.jpg). 0 = no featured image.
    NEWS_FEATURED_MEDIA_ID: int = 7980
    NEWS_CATEGORY_ID: int = 10
    NEWS_MAX_PER_RUN: int = 10
    # Building stock: found buildings wait here until an article is written.
    # Below NEWS_STOCK_MIN waiting buildings a search runs in the background,
    # at most once per NEWS_STOCK_REFILL_HOURS, and stops after about
    # NEWS_STOCK_REFILL_TARGET new buildings. 0 turns the automatic search off.
    NEWS_STOCK_MIN: int = 10
    NEWS_STOCK_REFILL_TARGET: int = 12
    NEWS_STOCK_REFILL_HOURS: int = 12
    # Attach the best picture to a new draft (staff can change or remove it).
    NEWS_AUTO_IMAGE: bool = True
    # General photos (cranes, building sites) for drafts with no other picture.
    # Free keys: https://pixabay.com/api/docs/ and https://www.pexels.com/api/
    PIXABAY_API_KEY: str = ""
    PEXELS_API_KEY: str = ""
    # Openverse works anonymously but only allows ~10 searches/day that way.
    # Register an API client (https://api.openverse.org/v1/#tag/auth) and set
    # the id/secret for a usable limit; when empty, Commons is the main source.
    OPENVERSE_API_URL: str = "https://api.openverse.org/v1/images/"
    OPENVERSE_CLIENT_ID: str = ""
    OPENVERSE_CLIENT_SECRET: str = ""
    # Our own sites: their pages never count as an independent source, and a
    # building already written up there is not proposed again.
    NEWS_OWN_DOMAINS: str = "buyersbox.co.jp"
    # Client name sent to outside sites by the NEWS research. Neutral on purpose:
    # put a contact in it only if you want those sites to see who is asking.
    NEWS_USER_AGENT: str = "Mozilla/5.0 (compatible; news-research/1.0)"
    # Address -> coordinates for "photos taken near the site" (OpenStreetMap,
    # at most 1 request per second). Empty turns the location search off.
    NOMINATIM_URL: str = "https://nominatim.openstreetmap.org/search"
    # Look for embeddable YouTube videos of the building (one extra AI search per draft).
    NEWS_VIDEO_SEARCH: bool = True
    # NEWS site for the "already covered?" check when no WordPress connection
    # is registered in the admin (normally the registered site is used).
    WORDPRESS_BASE_URL: str = ""

    # ---- NEWS staff blog (Phase 3: articles written from staff photos) ----
    NEWS_STAFF_BLOG_MAX_PHOTOS: int = 6
    # What every staff blog ends with. The AI says the same thing in the
    # persona's voice; if its sentence loses the number of stores or the hour,
    # this text is used as it is. Staff can change the sentence on each draft
    # (a holiday, different opening hours).
    NEWS_STAFF_BLOG_CLOSING: str = "本日も3店舗9時にオープンしております。"
    # Defaults of the two switches on each draft:
    # put the dial / LINE block under the closing sentence, and use the first
    # photo as the post's eye-catch (off = the fixed NEWS_FEATURED_MEDIA_ID).
    NEWS_STAFF_BLOG_DIAL_FOOTER: bool = False
    NEWS_STAFF_BLOG_FEATURED_PHOTO: bool = True

    # ---- Jobs ----
    JOB_MAX_ATTEMPTS: int = 3
    JOB_RETRY_DELAY_SECONDS: int = 30

    # ---- Similarity ----
    SIMILARITY_THRESHOLD: float = 0.50

    # ---- Seed admin ----
    FIRST_ADMIN_EMAIL: str = "admin@corefighter.local"
    FIRST_ADMIN_PASSWORD: str = "admin12345"

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def _split_cors(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @property
    def sync_database_url(self) -> str:
        """Used by Alembic migrations."""
        return (
            f"postgresql+psycopg2://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @property
    def redis_settings(self) -> dict:
        return {
            "host": self.REDIS_HOST,
            "port": self.REDIS_PORT,
            "database": self.REDIS_DB,
            "password": self.REDIS_PASSWORD or None,
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
