"""What can go wrong."""
from typing import Optional, Sequence


class Refused(Exception):
    """Raise this in a tool to say no. It means that nothing was changed. The words are for the model."""

    status: Optional[int] = None  # The app's HTTP status, if it said no over HTTP


class ServiceError(Exception):
    """The service didn't do what was asked. `status` is the HTTP status, if there was an answer."""

    def __init__(self, message: str, status: Optional[int] = None, fields: Sequence[str] = ()):
        super().__init__(message)
        self.status = status
        self.fields = list(fields)  # For a 422: which fields were wrong


class AppKeyError(ServiceError):
    """401: the app key is wrong or missing."""


class NotFoundError(ServiceError):
    """404: this company has no such run, or there is no such agent."""


class ConflictError(ServiceError):
    """409: the run isn't waiting for this decision, or the request_id was used for another request."""


class InvalidError(ServiceError):
    """422: something in the request is wrong."""


class TooManyError(ServiceError):
    """429: too many runs in a minute."""


class NoAnswerError(ServiceError):
    """No answer came, so nobody knows whether the service got the request."""
