"""Expected failures of the internal Grünbeck Cloud API."""


class ApiError(Exception):
    """Base for expected API failures."""


class AuthenticationError(ApiError):
    """Missing authentication or confirmed rejection of credentials."""


class ClientStateError(ApiError):
    """A required device or session is unavailable."""


class TransportError(ApiError):
    """An HTTP or WebSocket transport failed."""


class ConnectionFailure(TransportError):
    """The cloud connection could not be established or was lost."""


class RequestTimeoutError(TransportError):
    """A cloud request exceeded its deadline."""


class ResponseError(ApiError):
    """Malformed or unexpected cloud response."""


class ResponseStatusError(ResponseError):
    """Unexpected HTTP status code."""

    def __init__(self, message: str = "", *, status: int | None = None) -> None:
        """Keep the status separately from the safe error message."""
        super().__init__(message)
        self.status = status


class ParameterWriteError(ApiError):
    """Invalid or rejected parameter update."""
