class PCCPError(Exception):
    """Base PCCP exception."""


class ValidationFailure(PCCPError):
    """Sanitised schema or privacy rejection."""


class IdentityConflict(PCCPError):
    """An immutable identity was reused with different content."""


class AuthenticationFailure(PCCPError):
    """Authentication failed."""
