# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""The rules for the settings and user names that a request declares."""

import itertools
import re

import pytest
from helpers import leader_databag
from ranger_service_interface import (
    InvalidRequestError,
    RangerServiceRequest,
    admin_username,
    download_username,
    new_name_allowed,
    relation_user_id,
)
from ranger_service_interface._rules import RESERVED_CONFIG_KEYS

CONFIGS_FIELDS = ("configs_reconciled", "configs_initial")


def _with_setting(field, key, value):
    """Return the leader databag with one setting in one configs field and none in the other."""
    return leader_databag(**{"configs_reconciled": {}, "configs_initial": {}, field: {key: value}})


@pytest.mark.parametrize(
    "field, key", list(itertools.product(CONFIGS_FIELDS, sorted(RESERVED_CONFIG_KEYS)))
)
def test_reserved_setting_refused(field, key):
    with pytest.raises(InvalidRequestError, match="managed by Ranger"):
        RangerServiceRequest.load(_with_setting(field, key, "x"))


@pytest.mark.parametrize(
    "field, key",
    list(itertools.product(CONFIGS_FIELDS, ("USERNAME", "UserName", "Username", "uſername"))),
)
def test_username_key_in_another_case_refused(field, key):
    """Ranger reads every spelling that Java's equalsIgnoreCase matches as `username`."""
    with pytest.raises(InvalidRequestError, match=f"{key} must be written as username"):
        RangerServiceRequest.load(_with_setting(field, key, "svc-a"))


@pytest.mark.parametrize(
    "field, username",
    list(
        itertools.product(
            CONFIGS_FIELDS,
            (
                "ranger-service-4",
                "ranger-service-4-admin",
                "relation_id_4",
                "RANGER-SERVICE-4",
                "ranger-service-4@REALM",
                "ranger-service-4-admin/host@REALM",
                "relation_id_4@REALM",
                "ranger-service-4/host/more",
                "ranger-service-4@REALM@MORE",
            ),
        )
    ),
)
def test_username_rule(field, username):
    """Ranger cuts the value at the first / or @, and the comparison ignores case."""
    with pytest.raises(InvalidRequestError, match="username must not name a relation user"):
        RangerServiceRequest.load(_with_setting(field, "username", username))


@pytest.mark.parametrize(
    "username",
    ["svc-a-owner", "ranger-service-4x", "ranger-service-4@x/y", "svc@ranger-service-4"],
)
def test_username_rule_allows_other_users(username):
    RangerServiceRequest.load(leader_databag(configs_reconciled={"username": username}))


@pytest.mark.parametrize(
    "field, key, users",
    list(
        itertools.product(
            CONFIGS_FIELDS,
            (
                "default.policy.users",
                "service.check.user",
                "ambari.service.check.user",
                "default-policy.1.policyItem.1.users",
                "default-policy.a.b.policyItem.2.users",
            ),
            (
                "ranger-service-4",
                "svc-a,ranger-service-4-admin",
                "svc-a, RANGER-SERVICE-4@REALM",
                "svc-a,ranger-service-4/host,svc-b",
                "svc-a,\x01ranger-service-4",
                "svc-a,ranger-service-4 ",
            ),
        )
    ),
)
def test_user_list_rule(field, key, users):
    """Ranger creates and grants every user listed, so no entry may name a relation user."""
    with pytest.raises(
        InvalidRequestError, match=re.escape(f"{key} must not name a relation user")
    ):
        RangerServiceRequest.load(_with_setting(field, key, users))


@pytest.mark.parametrize(
    "key, users",
    [
        ("default.policy.users", "svc-a,svc-b"),
        ("default.policy.users", "relation_id_4,ranger-service-4x"),
        ("service.check.user", ""),
        ("Default.Policy.Users", "ranger-service-4"),
        ("default.policy.groups", "ranger-service-4"),
        ("default-policy.1.policyItem.1.users", "svc-a,svc-b"),
        ("default-policy.1.policyItem.1.groups", "ranger-service-4"),
        ("default-policy.1.name", "ranger-service-4"),
        ("Default-Policy.1.policyItem.1.users", "ranger-service-4"),
    ],
)
def test_user_list_rule_allows_other_users(key, users):
    """Ranger reads these keys by their exact names, and relation users belong to no group."""
    RangerServiceRequest.load(leader_databag(configs_reconciled={key: users}))


@pytest.mark.parametrize(
    "name",
    [
        "ranger-service-3",
        "RANGER-SERVICE-3",
        "ranger-service-3@REALM",
        " ranger-service-3",
        "ranger-service-3-admin",
    ],
)
def test_service_account_named_like_a_relation_user_refused(name):
    with pytest.raises(InvalidRequestError, match="relation user"):
        RangerServiceRequest.load(leader_databag(users=[{"name": name}]))


def test_new_name_allowed():
    assert new_name_allowed("relation-7")
    assert not new_name_allowed("relation_7")


def test_relation_user_names():
    assert download_username(7) == "ranger-service-7"
    assert admin_username(7) == "ranger-service-7-admin"
    assert relation_user_id("ranger-service-7") == 7
    assert relation_user_id("ranger-service-7-admin") == 7
    assert relation_user_id("ranger-service-7-other") is None
    assert relation_user_id("ranger-service-x") is None
    assert relation_user_id("ranger-service-٧") is None  # an Arabic-Indic seven
