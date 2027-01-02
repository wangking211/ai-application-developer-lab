"""Environment-backed configuration with explicit validation."""
from dataclasses import dataclass
import os
from .errors import ConfigurationError


@dataclass(frozen=True)
class Settings:
    app_env: str = "development"
    log_level: str = "INFO"
    max_question_length: int = 500

    @classmethod
    def from_env(cls) -> "Settings":
        app_env = os.getenv("APP_ENV", "development").strip().lower()
        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper()
        raw_limit = os.getenv("MAX_QUESTION_LENGTH", "500")
        if app_env not in {"development", "test", "production"}:
            raise ConfigurationError("APP_ENV must be development, test, or production")
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ConfigurationError("LOG_LEVEL is not supported")
        try:
            max_length = int(raw_limit)
        except ValueError as exc:
            raise ConfigurationError("MAX_QUESTION_LENGTH must be an integer") from exc
        if max_length <= 0:
            raise ConfigurationError("MAX_QUESTION_LENGTH must be positive")
        return cls(app_env, log_level, max_length)
