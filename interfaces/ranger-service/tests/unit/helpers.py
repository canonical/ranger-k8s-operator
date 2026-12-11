# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""Data and builders that the unit tests of the package share.

The tests import nothing from the charm, so the `interface-*` tox environments run them under each
pydantic release they install.
"""

import json

from ops.testing import Relation

ENDPOINT = "ranger-service"
SECRET_ID = "secret:d2vhhm3tod3nhub0sbpg"  # nosec B105
PASSWORD = "p4ssw0rd-value"  # nosec B105
NEW_PASSWORD = "n3w-p4ssw0rd-value"  # nosec B105
ADMIN_PASSWORD = "4dm1n-p4ssw0rd"  # nosec B105
POLICY = {
    "name": "all - catalog",
    "resources": {"catalog": {"values": ["*"]}},
    "policyItems": [{"roles": ["system-users"], "accesses": [{"type": "use", "isAllowed": True}]}],
}
LEADER_DATABAG = {
    "name": "svc-a",
    "type": "trino",
    "mode": "leader",
    "configs-reconciled": json.dumps({"jdbc.url": "jdbc:trino://svc:8080"}),
    "configs-initial": json.dumps({"ranger.plugin.audit.filters": "[]"}),
    "configs-secret": SECRET_ID,
    "roles": json.dumps(["system-users"]),
    "users": json.dumps([{"name": "app-x-1", "roles": ["system-users"]}]),
    "policies-initial": json.dumps([POLICY]),
}
FOLLOWER_DATABAG = {"name": "svc-a", "type": "trino", "mode": "follower"}
# The settings that ranger-k8s manages, written out so that a key dropped from the library fails.
RESERVED_KEYS = (
    "ranger-charm.owner",
    "ranger-charm.provisioned",
    "service.admin.users",
    "policy.download.auth.users",
    "tag.download.auth.users",
    "userstore.download.auth.users",
)
CA = "-----BEGIN CERTIFICATE-----\nQ0EtYmxvY2s=\n-----END CERTIFICATE-----"
LEAF = "-----BEGIN CERTIFICATE-----\nTEVBRi1ibG9jaw==\n-----END CERTIFICATE-----"


def leader_databag(**changes):
    """Return the valid leader databag with keys changed, or removed when the value is None."""
    databag = dict(LEADER_DATABAG)
    for key, value in changes.items():
        key = key.replace("_", "-")
        if value is None:
            databag.pop(key, None)
        else:
            databag[key] = value if isinstance(value, str) else json.dumps(value)
    return databag


def ranger_relation(**data):
    """Return the consumer's relation to Ranger."""
    return Relation(ENDPOINT, interface="ranger_service", remote_app_name="ranger", **data)


def consumer_relation(**data):
    """Return Ranger's relation to a consumer."""
    return Relation(ENDPOINT, interface="ranger_service", remote_app_name="consumer", **data)
