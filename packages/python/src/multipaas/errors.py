"""What can go wrong."""
from typing import Optional, Sequence


class Refused(Exception):
    """Raise this in a tool to say no. It means that nothing was changed. The words are for the model."""


class MultiPaaSError(Exception):
    """A request to the service didn't work."""

    def __init__(self, message: str, status: Optional[int] = None, request_id: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.request_id = request_id  # Of `start`. Send the same one to try again without starting a second run


class WrongKey(MultiPaaSError):
    """401: the app key is wrong or missing."""


class NotFound(MultiPaaSError):
    """404: this company has no such run, or there is no such agent."""


class Conflict(MultiPaaSError):
    """409: the run isn't waiting for this decision, or the request_id was used for another request."""


class InvalidRequest(MultiPaaSError):
    """422: a field is wrong. `fields` says which."""

    def __init__(self, message: str, status: Optional[int] = None, request_id: Optional[str] = None, fields: Sequence[str] = ()):
        super().__init__(message, status, request_id)
        self.fields = list(fields)


class TooManyRequests(MultiPaaSError):
    """429: too many runs in a minute."""


class NoConnection(MultiPaaSError):
    """No answer came. A change that you asked for may or may not have happened."""


class ServiceError(MultiPaaSError):
    """Any other answer that can't be used."""
