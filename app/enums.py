"""Central enumerations shared across models, schemas and workers."""
from __future__ import annotations

from enum import Enum


class UserRole(str, Enum):
    """Application roles and their permission tiers."""

    ADMIN = "ADMIN"                # Full access, approves & publishes
    STORE_MANAGER = "STORE_MANAGER"  # Manages a single store, submits for approval
    STORE_STAFF = "STORE_STAFF"    # Registers purchases, generates & edits drafts


class ImageType(str, Enum):
    ARTICLE = "ARTICLE"    # Main / eye-catch image
    DETAIL = "DETAIL"      # Supplementary detail images


class PurchaseStatus(str, Enum):
    UNSTARTED = "UNSTARTED"
    IMAGE_ANALYSIS_QUEUED = "IMAGE_ANALYSIS_QUEUED"
    IMAGE_ANALYSIS_RUNNING = "IMAGE_ANALYSIS_RUNNING"
    ANALYZED = "ANALYZED"
    GENERATION_QUEUED = "GENERATION_QUEUED"
    GENERATION_RUNNING = "GENERATION_RUNNING"
    ARTICLE_READY = "ARTICLE_READY"
    FAILED = "FAILED"


class ArticleStatus(str, Enum):
    """Article state.

    Operationally there are only two: DRAFT (下書き) and PUBLISHED (公開).
    The other members are legacy approval-workflow states; nothing writes them
    any more, but they stay declared so existing rows and the PostgreSQL
    ``article_status`` enum type remain valid.
    """

    DRAFT = "DRAFT"
    PUBLISHED = "PUBLISHED"

    # --- legacy, read-only ---
    NEEDS_CORRECTION = "NEEDS_CORRECTION"
    SIMILARITY_WARNING = "SIMILARITY_WARNING"
    WAITING_LIST = "WAITING_LIST"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    RETURNED = "RETURNED"
    ON_HOLD = "ON_HOLD"
    REJECTED = "REJECTED"
    APPROVED = "APPROVED"
    WORDPRESS_DRAFT = "WORDPRESS_DRAFT"
    WORDPRESS_ERROR = "WORDPRESS_ERROR"


class JobType(str, Enum):
    IMAGE_ANALYSIS = "IMAGE_ANALYSIS"
    ARTICLE_GENERATION = "ARTICLE_GENERATION"
    SIMILARITY_CHECK = "SIMILARITY_CHECK"
    REGENERATION = "REGENERATION"
    WORDPRESS_DRAFT = "WORDPRESS_DRAFT"
    WORDPRESS_UPDATE = "WORDPRESS_UPDATE"
    WORDPRESS_PUBLISH = "WORDPRESS_PUBLISH"
    WORDPRESS_SYNC = "WORDPRESS_SYNC"
    WORDPRESS_IMPORT = "WORDPRESS_IMPORT"
    # Phase 3 NEWS generator
    NEWS_RESEARCH = "NEWS_RESEARCH"      # find N new construction properties
    NEWS_ARTICLE = "NEWS_ARTICLE"        # research + write one property draft
    NEWS_WORDPRESS = "NEWS_WORDPRESS"    # save a NEWS draft / publish to WordPress
    NEWS_STOCK = "NEWS_STOCK"            # search for buildings and add them to the stock
    NEWS_STAFF_BLOG = "NEWS_STAFF_BLOG"  # look at staff photos and write a staff-blog draft


class NewsKind(str, Enum):
    """Kinds of NEWS-category drafts (Phase 3)."""

    CONSTRUCTION = "CONSTRUCTION"  # 建設中の建造物を紹介する記事
    STAFF_BLOG = "STAFF_BLOG"      # 写真をもとにしたスタッフブログ (Task 2)


class NewsRunStatus(str, Enum):
    QUEUED = "QUEUED"
    RESEARCHING = "RESEARCHING"  # searching for candidate properties
    WRITING = "WRITING"          # one job per property is drafting
    COMPLETED = "COMPLETED"      # every requested draft was produced
    PARTIAL = "PARTIAL"          # finished with fewer drafts than requested
    FAILED = "FAILED"


class NewsArticleStatus(str, Enum):
    GENERATING = "GENERATING"
    DRAFT = "DRAFT"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"


class NewsImageStatus(str, Enum):
    UNDECIDED = "UNDECIDED"  # 画像未確定
    SELECTED = "SELECTED"    # a licensed candidate or a staff upload is chosen


class PropertyHistoryStatus(str, Enum):
    STOCK = "STOCK"          # found and verified, waiting to be written up
    LATER = "LATER"          # work has not started yet — back in the stock after retry_after
    REJECTED = "REJECTED"    # cannot be used (finished, outside 道央, no source...) — note says why
    RESERVED = "RESERVED"    # picked by a run, draft still being written
    USED = "USED"            # adopted into a draft — excluded from future runs
    RELEASED = "RELEASED"    # an admin released it — may be found and picked again


class JobStatus(str, Enum):
    """Unified job status flow (workflow 16)."""

    PENDING = "PENDING"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    RETRYING = "RETRYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"


class RegenerationScope(str, Enum):
    FULL = "FULL"
    TITLE = "TITLE"
    INTRODUCTION = "INTRODUCTION"
    SECTION = "SECTION"
    DIFFERENT_TONE = "DIFFERENT_TONE"
    MORE_DIFFERENT = "MORE_DIFFERENT"  # Greater difference from past articles


class ValidationOutcome(str, Enum):
    PASSED = "PASSED"
    WARNING = "WARNING"
    FAILED = "FAILED"


class ContentRuleType(str, Enum):
    PROHIBITED_WORD = "PROHIBITED_WORD"
    PROHIBITED_CONTEXT = "PROHIBITED_CONTEXT"
    BRAND_RULE = "BRAND_RULE"
    STRUCTURE = "STRUCTURE"
    # Admin-managed rules applied to every persona (facts / must / must-not only).
    COMMON_PROMPT = "COMMON_PROMPT"


class LogLevel(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
