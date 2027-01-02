"""Domain errors for the CH04 sample application."""


class AppError(Exception):
    """Base class for expected application errors."""


class ValidationError(AppError):
    """Raised when an incoming consultation request is invalid."""


class ConfigurationError(AppError):
    """Raised when application configuration is invalid."""
