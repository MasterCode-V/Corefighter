"""SQLAlchemy models. Importing this package registers all tables on Base."""
from app.models.base import Base
from app.models.user import User, user_personas
from app.models.store import Store, WordPressSite
from app.models.persona import Persona
from app.models.content_rule import ContentRule
from app.models.purchase import Purchase, PurchaseImage, PurchaseProduct
from app.models.purchase_method import PurchaseMethod
from app.models.article import Article, ArticleVersion
from app.models.embedding import PublishedCorpus, CorpusEmbedding
from app.models.similarity import SimilarityResult
from app.models.job import Job
from app.models.log import ActivityLog
from app.models.news import ConstructionProperty, NewsArticle, NewsPhotoPermission, NewsRun

__all__ = [
    "Base",
    "User",
    "user_personas",
    "Store",
    "WordPressSite",
    "Persona",
    "ContentRule",
    "Purchase",
    "PurchaseImage",
    "PurchaseProduct",
    "PurchaseMethod",
    "Article",
    "ArticleVersion",
    "PublishedCorpus",
    "CorpusEmbedding",
    "SimilarityResult",
    "Job",
    "ActivityLog",
    "NewsRun",
    "NewsArticle",
    "ConstructionProperty",
    "NewsPhotoPermission",
]
