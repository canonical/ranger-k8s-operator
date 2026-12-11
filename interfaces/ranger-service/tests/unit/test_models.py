# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""The databag models, their values and the `applied` hash."""

import pytest
from helpers import (
    CA,
    FOLLOWER_DATABAG,
    LEADER_DATABAG,
    PASSWORD,
    POLICY,
    RESERVED_KEYS,
    SECRET_ID,
    leader_databag,
)
from ranger_service_interface import (
    InvalidRequestError,
    Mode,
    RangerServiceProviderData,
    RangerServiceRequest,
    RangerServiceUser,
    StatusCode,
    request_hash,
)

# The request


def _nested_policies(levels):
    """Return policies with a string under `levels` lists, nested `levels` + 3 levels deep."""
    value = "x"
    for _ in range(levels):
        value = [value]
    return [{**POLICY, "x": value}]


@pytest.mark.parametrize(
    "databag",
    [
        pytest.param(LEADER_DATABAG, id="full leader"),
        pytest.param({"name": "svc-a", "type": "trino"}, id="minimal leader"),
        pytest.param(FOLLOWER_DATABAG, id="follower"),
        pytest.param(leader_databag(name="z" * 255), id="name of 255 characters"),
        pytest.param(leader_databag(name="relation_7"), id="name with underscore"),
        pytest.param(leader_databag(policies_initial=[]), id="empty policies-initial"),
        pytest.param(
            leader_databag(policies_initial=[{**POLICY, "zoneName": ""}]), id="empty zoneName"
        ),
        pytest.param(
            leader_databag(configs_reconciled={"username": "svc-a-owner"}), id="username"
        ),
        pytest.param(leader_databag(policies_initial=_nested_policies(29)), id="32 levels"),
    ],
)
def test_valid_request(databag):
    request = RangerServiceRequest.load(databag)
    assert RangerServiceRequest.load(request.dump()) == request


def test_defaults():
    request = RangerServiceRequest.load({"name": "svc-a", "type": "trino"})
    assert request.mode is Mode.LEADER and request.is_leader
    assert request.policies_initial is None
    assert RangerServiceRequest.load(leader_databag(policies_initial=[])).policies_initial == []


def test_databag_keys():
    """The keys are the wire format, and `request_hash` covers exactly these."""
    assert RangerServiceRequest.databag_keys() == {
        "name",
        "type",
        "mode",
        "configs-reconciled",
        "configs-initial",
        "configs-secret",
        "roles",
        "users",
        "policies-initial",
    }


def test_dump_leaves_out_empty_fields_but_an_empty_policies_initial():
    assert RangerServiceRequest(name="svc-a", type="trino").dump() == {
        "name": "svc-a",
        "type": "trino",
        "mode": "leader",
    }
    request = RangerServiceRequest(name="svc-a", type="trino", mode=Mode.FOLLOWER)
    assert request.dump()["mode"] == "follower"
    request = RangerServiceRequest(name="svc-a", type="trino", policies_initial=[])
    assert request.dump()["policies-initial"] == "[]"


def test_dump_writes_plain_strings_with_sorted_json():
    """One request always gives one databag, so `applied` changes only with the request."""
    request = RangerServiceRequest(
        name="svc-a", type="trino", configs_reconciled={"b": "2", "a": "1"}
    )
    databag = request.dump()
    assert databag["configs-reconciled"] == '{"a": "1", "b": "2"}'
    assert all(type(value) is str for value in databag.values())


def test_dump_replaces_the_databag():
    databag = {"name": "old", "roles": '["stale"]', "extra": "x"}
    request = RangerServiceRequest(name="svc-a", type="trino")
    assert request.dump(databag) == databag == request.dump()


@pytest.mark.parametrize(
    "databag, rule",
    [
        pytest.param(leader_databag(name=""), "name: must be 1 to 255", id="empty name"),
        pytest.param(leader_databag(name="svc a"), "name: must be 1 to 255", id="name with space"),
        pytest.param(leader_databag(name="svc.a"), "name: must be 1 to 255", id="name with dot"),
        pytest.param(leader_databag(name="z" * 256), "name: must be 1 to 255", id="name of 256"),
        pytest.param(leader_databag(mode="boss"), "mode:", id="unknown mode"),
        pytest.param(leader_databag(type=" "), "type: must not be empty", id="empty type"),
        pytest.param(
            leader_databag(configs_reconciled={"a": 1}), "configs-reconciled", id="not str"
        ),
        pytest.param(leader_databag(configs_initial="{"), "not valid JSON", id="not JSON"),
        pytest.param(
            leader_databag(configs_secret="abc"),  # nosec B106
            "Juju secret ID",
            id="secret ID",
        ),
        pytest.param(leader_databag(roles=["r", "r"]), "not unique", id="duplicate role"),
        pytest.param(leader_databag(roles=[""]), "role name is empty", id="empty role"),
        pytest.param(
            leader_databag(users=[{"name": "u", "roles": []}, {"name": "u", "roles": []}]),
            "user names are not unique",
            id="duplicate user",
        ),
        pytest.param(leader_databag(users=[{"name": " "}]), "user name is empty", id="empty user"),
        pytest.param(
            leader_databag(users=[{"name": "u", "group": "g"}]),
            "users.0.group: extra fields not permitted",
            id="unknown user key",
        ),
        pytest.param(
            leader_databag(users=[{"name": "u", "roles": ["other"]}]),
            "undeclared role other",
            id="undeclared role",
        ),
        pytest.param(
            leader_databag(policies_initial=[{"x": 1}]), "has no name", id="policy no name"
        ),
        pytest.param(
            leader_databag(policies_initial="null"), "policies-initial must not be null", id="null"
        ),
        pytest.param(
            leader_databag(policies_initial=[POLICY, POLICY]), "not unique", id="duplicate policy"
        ),
        pytest.param(
            leader_databag(policies_initial=[{**POLICY, "service": "svc-a"}]),
            "names a service",
            id="policy service",
        ),
        pytest.param(
            leader_databag(policies_initial=[{**POLICY, "zoneName": "zone-a"}]),
            "security zone",
            id="policy zone",
        ),
        pytest.param(
            leader_databag(policies_initial=[{**POLICY, "zoneName": 0}]),
            "security zone",
            id="policy zone 0",
        ),
        pytest.param(
            leader_databag(policies_initial=[{**POLICY, "zoneName": False}]),
            "security zone",
            id="policy zone false",
        ),
        pytest.param(
            leader_databag(policies_initial=_nested_policies(30)),
            "policies-initial is nested too deeply",
            id="33 levels",
        ),
        pytest.param(
            leader_databag(policies_initial="[" * 100000 + "]" * 100000),
            "policies-initial is nested too deeply",
            id="past the recursion limit",
        ),
        pytest.param({**LEADER_DATABAG, "extra": "x"}, "unknown keys: extra", id="unknown key"),
        pytest.param(
            {**FOLLOWER_DATABAG, "roles": "[]"}, "follower request holds only", id="follower key"
        ),
        pytest.param(
            leader_databag(configs_initial={"jdbc.url": "x"}),
            "jdbc.url is in configs-reconciled and configs-initial",
            id="setting in two fields",
        ),
    ],
)
def test_invalid_request(databag, rule):
    with pytest.raises(InvalidRequestError) as exc:
        RangerServiceRequest.load(databag)
    assert rule in exc.value.rule


def test_models_refuse_unknown_fields():
    with pytest.raises(ValueError, match="extra fields not permitted"):
        RangerServiceRequest(name="svc-a", type="trino", extra="x")
    with pytest.raises(ValueError, match="extra fields not permitted"):
        RangerServiceUser(name="u", group="g")


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"roles": ["r"]}, id="roles"),
        pytest.param({"policies_initial": []}, id="empty policies-initial"),
        pytest.param({"configs_reconciled": {}}, id="empty configs"),
    ],
)
def test_follower_model_refuses_leader_fields(fields):
    with pytest.raises(ValueError, match="follower request holds only"):
        RangerServiceRequest(name="svc-a", type="trino", mode="follower", **fields)


@pytest.mark.parametrize(
    "content, rule",
    [
        pytest.param(
            {"password": PASSWORD, "jdbc.url": "x"}, "jdbc.url is in configs-secret", id="two"
        ),
        pytest.param(
            {"ranger.plugin.audit.filters": "[]"},
            "ranger.plugin.audit.filters is in configs-secret",
            id="also in configs-initial",
        ),
        pytest.param({"username": "ranger-service-1"}, "username must not", id="username"),
        *(
            pytest.param({key: "x"}, f"{key} is managed by Ranger", id=key)
            for key in RESERVED_KEYS
        ),
    ],
)
def test_secret_settings_refused(content, rule):
    request = RangerServiceRequest.load(LEADER_DATABAG)
    with pytest.raises(InvalidRequestError, match=rule):
        request.check_secret_settings(content)


def test_secret_settings_accepted():
    RangerServiceRequest.load(LEADER_DATABAG).check_secret_settings({"password": PASSWORD})


# The applied hash


def test_request_hash_golden_value():
    databag = {
        "name": "svc-a",
        "type": "trino",
        "mode": "leader",
        "roles": '["system-users"]',
        "configs-reconciled": '{"jdbc.url": "jdbc:trino://svc:8080"}',
    }
    assert request_hash(databag) == (
        "6029b981802bab22481432f68f519a98d3aa965e03fb5cadbb49c3803b143f41"
    )


def test_request_hash_golden_value_escapes_non_ascii():
    r"""The payload is ASCII, with every other character as a \uXXXX escape."""
    databag = {
        "name": "svc-a",
        "type": "trino",
        "configs-reconciled": '{"jdbc.url": "café"}',
    }
    assert request_hash(databag) == (
        "e37f82baaa87b253e6409b7ec5fa911e39426edc81e31d7f0aef021df4c0e69b"
    )


def test_request_hash_covers_raw_strings():
    compact = leader_databag(configs_reconciled='{"a":"1","b":"2"}')
    spaced = leader_databag(configs_reconciled='{ "b": "2", "a": "1" }')
    assert RangerServiceRequest.load(compact) == RangerServiceRequest.load(spaced)
    assert request_hash(compact) != request_hash(spaced)


def test_request_hash_ignores_databag_order_and_unknown_keys():
    reversed_databag = dict(reversed(list(LEADER_DATABAG.items())))
    assert request_hash(reversed_databag) == request_hash(LEADER_DATABAG)
    assert request_hash({**LEADER_DATABAG, "extra": "x"}) == request_hash(LEADER_DATABAG)


# The answer


def test_provider_data_round_trip():
    data = RangerServiceProviderData(
        endpoint="https://r:6182",
        credentials=SECRET_ID,
        admin_credentials=SECRET_ID,
        applied="ab",
        tls=True,
        tls_ca=CA,
        service_status=StatusCode.READY.with_detail(),
    )
    databag = data.dump()
    assert databag["tls"] == "true"
    assert RangerServiceProviderData.load(databag) == data
    assert data.ready


def test_provider_data_leaves_out_unset_and_empty_fields():
    """Juju deletes a key that is set to an empty string."""
    data = RangerServiceProviderData(endpoint="http://r:6080", service_status="")
    assert data.dump() == {"endpoint": "http://r:6080", "tls": "false"}


@pytest.mark.parametrize(
    "databag",
    [
        pytest.param({"endpoint": "e", "tls": "maybe"}, id="tls not boolean"),
        pytest.param({"endpoint": "e", "tls": "true"}, id="tls without tls-ca"),
        pytest.param({"endpoint": "e", "tls": "false", "tls-ca": CA}, id="tls-ca without tls"),
        pytest.param({"tls": "false"}, id="no endpoint"),
    ],
)
def test_provider_data_invalid(databag):
    with pytest.raises(ValueError):
        RangerServiceProviderData.load(databag)


def test_provider_data_ignores_unknown_keys():
    data = RangerServiceProviderData.load({"endpoint": "e", "future-key": "x"})
    assert "future-key" not in data.dump()


@pytest.mark.parametrize(
    "status, code",
    [
        pytest.param("ready", StatusCode.READY, id="ready"),
        pytest.param("error: Ranger said no", StatusCode.ERROR, id="code with detail"),
        pytest.param("paused: a code from a newer provider", None, id="unknown code"),
        pytest.param(None, None, id="no status"),
    ],
)
def test_provider_data_status_code(status, code):
    data = RangerServiceProviderData(endpoint="e", service_status=status)
    assert data.status_code is code
    assert data.ready is (code is StatusCode.READY)


def test_status_code_with_detail():
    assert StatusCode.NAME_TAKEN.with_detail() == "name-taken"
    assert StatusCode.ERROR.with_detail("HTTP 503") == "error: HTTP 503"
