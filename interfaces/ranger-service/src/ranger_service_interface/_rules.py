# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""Ranger's rules for the services, settings and users that a request declares.

Ranger creates the users that some service settings name. These rules keep a consumer from having
Ranger create a relation user before its relation exists.
"""

import re
from typing import Optional

OWNER_KEY = "ranger-charm.owner"
PROVISIONED_KEY = "ranger-charm.provisioned"
SERVICE_ADMIN_USERS_KEY = "service.admin.users"
DOWNLOAD_USERS_KEYS = (
    "policy.download.auth.users",
    "tag.download.auth.users",
    "userstore.download.auth.users",
)
# The settings that `ranger-k8s` manages itself, refused in every request.
RESERVED_CONFIG_KEYS = frozenset(
    (OWNER_KEY, PROVISIONED_KEY, SERVICE_ADMIN_USERS_KEY, *DOWNLOAD_USERS_KEYS)
)

_USERNAME_KEY = "username"
# The `policy` endpoint marks its services with a `username` that starts with this prefix.
_POLICY_STAMP_PREFIX = "relation_id_"
# Service settings that hold comma-separated users whom Ranger creates and grants the service's
# built-in policies. Ranger reads them by these exact names, the last one for every service type
# when `service.check.user` is absent.
_USER_LIST_KEYS = ("default.policy.users", "service.check.user", "ambari.service.check.user")
# Settings such as `default-policy.1.policyItem.1.users` hold the users of an extra built-in policy
# that the settings declare. Ranger creates each of these users whenever it creates the service's
# built-in policies: when it creates the service, and when a security zone gains the service.
_DEFAULT_POLICY_PREFIX = "default-policy."
_USERS_SUFFIX = ".users"
# The characters that Java's `String.trim()` removes from both ends of a string.
_JAVA_TRIM_CHARS = "".join(chr(code) for code in range(0x21))

_SERVICE_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,255}")
_RELATION_USER_RE = re.compile(r"ranger-service-([0-9]+)(-admin)?")


def download_username(relation_id: int) -> str:
    """Return the name of the download user of a relation."""
    return f"ranger-service-{relation_id}"


def admin_username(relation_id: int) -> str:
    """Return the name of the admin user of a relation."""
    return f"ranger-service-{relation_id}-admin"


def relation_user_id(username: str) -> Optional[int]:
    """Return the relation ID a relation user is named after, or None for any other name."""
    match = _RELATION_USER_RE.fullmatch(username)
    return int(match.group(1)) if match else None


def valid_service_name(name: str) -> bool:
    """Return whether the name follows Ranger's rule for the name of a new service."""
    return _SERVICE_NAME_RE.fullmatch(name) is not None


def new_name_allowed(name: str) -> bool:
    """Return whether Ranger may create a new service with this name."""
    return "_" not in name


def names_relation_user(value: str) -> bool:
    """Return whether a user name in a request can become a relation user in Ranger.

    Ranger trims some user names with Java's `String.trim()` and cuts others like `username`.
    The value is trimmed the same way, then cut and lower-cased, so either reading is caught.
    """
    return relation_user_id(_ranger_user_name(value.strip(_JAVA_TRIM_CHARS)).lower()) is not None


def check_setting(key: str, value: str) -> None:
    """Check one service setting a consumer declares.

    Ranger matches the `username` key with Java's `equalsIgnoreCase`, so it also reads `USERNAME`
    and `userName` as `username`. Only `username` itself is accepted.

    Raises:
        ValueError: if Ranger manages the setting, if the `username` key is spelled any other way,
            or if `username` or an entry of a setting that holds users names a user it must not.
    """
    if key in RESERVED_CONFIG_KEYS:
        raise ValueError(f"{key} is managed by Ranger")
    if key != _USERNAME_KEY and key.casefold() == _USERNAME_KEY:
        raise ValueError(f"{key} must be written as {_USERNAME_KEY}")
    if key == _USERNAME_KEY:
        if names_relation_user(value) or value.startswith(_POLICY_STAMP_PREFIX):
            raise ValueError(
                f"{_USERNAME_KEY} must not name a relation user or start with "
                f"{_POLICY_STAMP_PREFIX}"
            )
    elif _holds_users(key) and any(names_relation_user(user) for user in value.split(",")):
        raise ValueError(f"{key} must not name a relation user")


def _ranger_user_name(value: str) -> str:
    """Return the user name Ranger takes from a `username` setting.

    Ranger cuts the value at the first `/`, or else at the first `@`, and then creates that user
    and grants it every built-in policy of the service.
    """
    for separator in ("/", "@"):
        if separator in value:
            return value[: value.index(separator)]
    return value


def _holds_users(key: str) -> bool:
    """Return whether Ranger creates and grants the comma-separated users of a setting."""
    return key in _USER_LIST_KEYS or (
        key.startswith(_DEFAULT_POLICY_PREFIX) and key.endswith(_USERS_SUFFIX)
    )
