# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""The errors that the package raises."""

from typing import Optional

from ops import Relation


class RangerServiceError(Exception):
    """Base class of the errors this package raises."""


class InvalidRequestError(RangerServiceError, ValueError):
    """A consumer request breaks a rule of the interface."""

    def __init__(self, rule: str) -> None:
        self.rule = rule
        super().__init__(rule)


class RelationReadError(RangerServiceError):
    """Relation data or a secret it names cannot be read."""

    def __init__(self, relation: Relation, message: str) -> None:
        self.relation_id = relation.id
        self.relation_name = relation.name
        self.message = message
        super().__init__(f"{relation.name}:{relation.id}: {message}")


class RangerServiceAdminError(RangerServiceError):
    """A call of the admin client failed."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        self.status_code = status_code
        super().__init__(message)


class RangerServiceUnauthorizedError(RangerServiceAdminError):
    """Ranger rejected the admin user's credentials (HTTP 401)."""


class RangerServiceForbiddenError(RangerServiceAdminError):
    """Ranger authenticated the admin user and refused the call (HTTP 403)."""
