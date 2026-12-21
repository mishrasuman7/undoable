from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://undoable:undoable@localhost:5432/undoable"
    stripe_secret_key: str = ""
    github_token: str = ""
    github_repo: str = ""  # owner/name
    gemini_api_key: str = ""
    gemini_fallback_models: str = ""  # comma-separated, used when the main model is busy
    gemini_model: str = ""  # e.g. a model name from: python -m scripts.list_models


settings = Settings()
