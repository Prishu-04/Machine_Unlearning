"""Exceptions for the database and repository layers.

Messages may contain opaque identifiers but never fact values, questions, or
payloads, so they are safe to print.
"""

from __future__ import annotations


class DatabaseError(Exception):
    """The database could not be opened or is not usable."""


class SchemaError(DatabaseError):
    """The schema or its migration history is inconsistent."""


class RepositoryError(Exception):
    """A repository operation was rejected."""


class DuplicateIdError(RepositoryError):
    """A record with this identifier already exists."""


class DuplicateValueError(RepositoryError):
    """A fact with the same (synthetic) value already exists."""


class NotFoundError(RepositoryError):
    """The record does not exist, or does not belong to the requesting user."""


class OwnershipError(RepositoryError):
    """A referenced record is missing or belongs to a different user."""


class InvalidStateError(RepositoryError):
    """A referenced record is not in a state that allows the operation."""


class InvalidInputError(RepositoryError):
    """The input is well-formed but not accepted by this operation."""
