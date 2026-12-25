import os
from dotenv import load_dotenv

basedir = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))
load_dotenv(os.path.join(basedir, ".env"))


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-change-me")

    # Supabase gives a postgres:// URL; SQLAlchemy 2.x wants postgresql://
    _db_url = os.environ.get("DATABASE_URL", f"sqlite:///{os.path.join(basedir, 'dev.db')}")
    if _db_url.startswith("postgres://"):
        _db_url = _db_url.replace("postgres://", "postgresql://", 1)
    SQLALCHEMY_DATABASE_URI = _db_url
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True, "pool_recycle": 280}

    # Mail
    MAIL_SERVER = os.environ.get("MAIL_SERVER", "smtp.gmail.com")
    MAIL_PORT = int(os.environ.get("MAIL_PORT", 587))
    MAIL_USE_TLS = os.environ.get("MAIL_USE_TLS", "True") == "True"
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD")
    MAIL_DEFAULT_SENDER = os.environ.get("MAIL_DEFAULT_SENDER", MAIL_USERNAME)

    # Society profile
    SOCIETY_NAME = os.environ.get("SOCIETY_NAME", "Sample Co-operative Housing Society Ltd.")
    # Platform-level contact (Website Handler) — used as the fallback inbox
    # for pre-login / no-society-context Contact Us messages, and seeded as
    # the first Website Handler account (see: flask seed-website-handler).
    WEBSITE_HANDLER_EMAIL = os.environ.get("WEBSITE_HANDLER_EMAIL", "i.am.jhashaurya@gmail.com")
    SOCIETY_REG_NO = os.environ.get("SOCIETY_REG_NO", "")
    SOCIETY_ADDRESS = os.environ.get("SOCIETY_ADDRESS", "")
    SOCIETY_LOGO_PATH = os.environ.get("SOCIETY_LOGO_PATH", "app/static/img/logo.png")
    UPI_VPA = os.environ.get("UPI_VPA", "society@upi")

    # AI / RAG
    HUGGINGFACEHUB_API_TOKEN = os.environ.get("HUGGINGFACEHUB_API_TOKEN", "")
    LLM_REPO_ID = os.environ.get("LLM_REPO_ID", "meta-llama/Meta-Llama-3.1-8B-Instruct")
    # Groq (recommended free option — no monthly $ cap, just rate limits).
    # If set, the chatbot uses Groq instead of Hugging Face. Get a free key
    # at https://console.groq.com (no credit card required).
    # Groq (recommended free option — no monthly $ cap, just rate limits).
    # If set, the chatbot uses Groq instead of Hugging Face. Get a free key
    # at https://console.groq.com (no credit card required).
    # NOTE: Groq deprecated llama-3.1-8b-instant and llama-3.3-70b-versatile
    # in June 2026 (shutdown ~August 2026) — openai/gpt-oss-20b is their
    # official recommended replacement. If you see a "model_decommissioned"
    # error, check https://console.groq.com/docs/deprecations for the
    # current recommendation and update GROQ_MODEL in .env.
    GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
    GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
    # Vision-capable model, used only when a member attaches an image to a
    # chat question. qwen/qwen3.6-27b is Groq's current multimodal model as
    # of mid-2026 (replaced the now-deprecated Llama 4 Scout).
    GROQ_VISION_MODEL = os.environ.get("GROQ_VISION_MODEL", "qwen/qwen3.6-27b")
    # NOTE: "all-MiniLM-L6-v2" is English-only. The chatbot's own UI still
    # offers Hindi/Marathi answer *generation* (the LLM will still answer in
    # that language), but retrieval quality on Hindi/Marathi *questions*
    # will be lower than with a multilingual embedding model, since the
    # question is matched against English bye-law text using an English
    # embedding space. If Hindi/Marathi question matching matters more than
    # index-build speed for your society, set EMBEDDING_MODEL in .env to
    # "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2" instead
    # and re-run `flask build-byelaw-index`.
    EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "all-MiniLM-L6-v2")
    FAISS_INDEX_DIR = os.path.join(basedir, os.environ.get("FAISS_INDEX_DIR", "data/faiss_index_local"))
    # Directory scanned for bye-law PDFs (the seed PDF plus anything
    # uploaded later via the chatbot's "Add Society Document" feature).
    BYELAWS_DIR = os.path.join(basedir, os.environ.get("BYELAWS_DIR", "data/byelaws"))

    # Business rules (Maharashtra Co-op Societies Act 1960 / Model Bye-laws 66-71)
    LATE_FEE_PERCENT = float(os.environ.get("LATE_FEE_PERCENT", 2))
    DUE_DAY_OF_MONTH = int(os.environ.get("DUE_DAY_OF_MONTH", 5))
    GRIEVANCE_ESCALATION_DAYS = int(os.environ.get("GRIEVANCE_ESCALATION_DAYS", 7))

    UPLOAD_FOLDER = os.path.join(basedir, "app", "static", "uploads")
    MAX_CONTENT_LENGTH = 8 * 1024 * 1024  # 8 MB uploads


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False


config_by_name = {"development": DevelopmentConfig, "production": ProductionConfig}
