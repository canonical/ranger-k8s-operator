# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""The admin client of one Ranger service."""

import json
import os
from unittest import mock

import pytest
import requests
from helpers import CA, LEAF, POLICY
from ranger_service_interface import (
    RangerServiceAdminClient,
    RangerServiceAdminError,
    RangerServiceForbiddenError,
    RangerServiceUnauthorizedError,
)
from ranger_service_interface import _admin_client as admin_client_module
from requests.adapters import HTTPAdapter

OWN_POLICY = {"id": 3, "service": "svc-a", "name": "p"}


class FakeRanger:
    """Answers HTTP requests in order and records what was sent.

    An answer is `(status, body)`, where a bytes body is sent as it is and any other body as
    JSON, or an exception to raise.
    """

    def __init__(self):
        self.answers = []
        self.sent = []

    def send(self, adapter, request, **kwargs):
        self.sent.append(
            {
                "method": request.method,
                "url": request.url,
                "body": json.loads(request.body) if request.body else None,
                "timeout": kwargs.get("timeout"),
                "verify": kwargs.get("verify"),
            }
        )
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        response = requests.Response()
        response.status_code = status
        if isinstance(body, bytes):
            response._content = body
        else:
            response._content = json.dumps(body).encode() if body is not None else b""
        response.request = request
        return response


@pytest.fixture
def ranger():
    fake = FakeRanger()
    with mock.patch.object(HTTPAdapter, "send", autospec=True, side_effect=fake.send):
        yield fake


def _client(ca_chain=None, endpoint="http://r:6080"):
    return RangerServiceAdminClient(endpoint, ca_chain, "admin-user", "pw", "svc-a")


@pytest.mark.parametrize(
    "policy, message",
    [
        pytest.param({**POLICY, "service": "svc-b"}, "belongs to service svc-b", id="service"),
        pytest.param({**POLICY, "zoneName": "zone-a"}, "security zone", id="zone"),
        pytest.param({**POLICY, "zoneName": 0}, "security zone", id="zone 0"),
        pytest.param({**POLICY, "zoneName": False}, "security zone", id="zone false"),
    ],
)
def test_admin_client_refuses_policies_outside_its_service(ranger, policy, message):
    with _client() as client:
        with pytest.raises(ValueError, match=message):
            client.create_policy(policy)
        with pytest.raises(ValueError, match=message):
            client.update_policy(policy)
    assert ranger.sent == []


@pytest.mark.parametrize("service_name", ["", "..", "svc/a", "svc a"])
def test_admin_client_refuses_an_invalid_service_name(ranger, service_name):
    with pytest.raises(ValueError, match="service_name"):
        RangerServiceAdminClient("http://r:6080", None, "admin-user", "pw", service_name)


def test_admin_client_sets_its_service_and_keeps_every_policy_key(ranger):
    policy = {**POLICY, "isDenyAllElse": True, "conditions": [{"type": "c", "values": ["v"]}]}
    ranger.answers = [(200, {**policy, "id": 5, "service": "svc-a"})] * 2
    with _client() as client:
        assert client.create_policy(policy)["id"] == 5
        client.update_policy({**policy, "service": "svc-a"})
    create, update = ranger.sent
    assert create["method"] == "POST"
    assert create["url"] == "http://r:6080/service/public/v2/api/policy"
    assert create["body"] == {**policy, "service": "svc-a"}
    assert update["method"] == "PUT"
    assert update["url"].endswith("/service/svc-a/policy/all%20-%20catalog")
    assert update["body"] == {**policy, "service": "svc-a"}


@pytest.mark.parametrize("endpoint", ["http://r:6080", "https://r:6182"])
def test_admin_client_applies_a_default_timeout(ranger, endpoint):
    ranger.answers = [(200, [])]
    with _client(endpoint=endpoint) as client:
        client.list_policies()
    assert ranger.sent[0]["timeout"] == admin_client_module.DEFAULT_TIMEOUT


@pytest.mark.parametrize(
    "pages, count",
    [
        pytest.param([[{"id": 1}, {"id": 2}], [{"id": 3}]], 3, id="last page short"),
        pytest.param([[{"id": 1}, {"id": 2}], []], 2, id="last page empty"),
    ],
)
def test_admin_client_lists_every_page(ranger, monkeypatch, pages, count):
    monkeypatch.setattr(admin_client_module, "_PAGE_SIZE", 2)
    ranger.answers = [(200, page) for page in pages]
    with _client() as client:
        policies = client.list_policies()
    assert [policy["id"] for policy in policies] == list(range(1, count + 1))
    assert [call["url"].split("?")[1] for call in ranger.sent] == [
        "startIndex=0&pageSize=2",
        "startIndex=2&pageSize=2",
    ]


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda client: client.get_policy(".."), id="get .."),
        pytest.param(lambda client: client.get_policy("."), id="get ."),
        pytest.param(lambda client: client.update_policy({**POLICY, "name": ".."}), id="put .."),
        pytest.param(
            lambda client: client.update_policy({"resources": POLICY["resources"]}), id="no name"
        ),
        pytest.param(lambda client: client.delete_policy("3/../../service/5"), id="delete path"),
    ],
)
def test_admin_client_refuses_names_that_leave_the_policy_path(ranger, call):
    with _client() as client:
        with pytest.raises(ValueError):
            call(client)
    assert ranger.sent == []


def test_admin_client_quotes_the_policy_name(ranger):
    """A `/` in a policy name stays inside the policy path."""
    ranger.answers = [(404, None)]
    with _client() as client:
        assert client.get_policy("../../xusers/users") is None
    assert ranger.sent[0]["url"].endswith("/service/svc-a/policy/..%2F..%2Fxusers%2Fusers")


def test_admin_client_verifies_with_its_ca_chain_whatever_the_environment(ranger, monkeypatch):
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/nonexistent/ca.pem")
    ranger.answers = [(200, [])]
    with _client(ca_chain=CA, endpoint="https://r:6182") as client:
        ca_file = client._session.verify
        client.list_policies()
    assert ranger.sent[0]["verify"] == ca_file


def test_admin_client_reports_an_unreachable_ranger(ranger):
    ranger.answers = [requests.ConnectionError("connection refused")]
    with _client() as client:
        with pytest.raises(RangerServiceAdminError, match="cannot reach Ranger") as exc:
            client.list_policies()
    assert exc.value.status_code is None


def test_admin_client_reports_an_answer_that_is_not_json(ranger):
    ranger.answers = [(200, b"<html>login</html>")]
    with _client() as client:
        with pytest.raises(RangerServiceAdminError, match="not JSON"):
            client.get_policy("all - catalog")


@pytest.mark.parametrize(
    "status, error, not_error",
    [
        pytest.param(401, RangerServiceUnauthorizedError, RangerServiceForbiddenError, id="401"),
        pytest.param(403, RangerServiceForbiddenError, RangerServiceUnauthorizedError, id="403"),
    ],
)
def test_admin_client_maps_401_and_403_to_different_errors(ranger, status, error, not_error):
    ranger.answers = [(status, {"msgDesc": "no"})]
    with _client() as client:
        with pytest.raises(error) as exc:
            client.list_policies()
    assert not isinstance(exc.value, not_error)
    assert exc.value.status_code == status


@pytest.mark.parametrize(
    "body, message",
    [
        pytest.param({"msgDesc": "policy exists"}, "HTTP 400: policy exists", id="Ranger message"),
        pytest.param(b"Bad Request", "HTTP 400: Bad Request", id="plain text"),
    ],
)
def test_admin_client_reports_rangers_message(ranger, body, message):
    ranger.answers = [(400, body)]
    with _client() as client:
        with pytest.raises(RangerServiceAdminError, match=message):
            client.create_policy(POLICY)


def test_admin_client_reports_an_unavailable_ranger(ranger):
    ranger.answers = [(503, None), (503, None)]
    with _client() as client:
        with pytest.raises(RangerServiceAdminError) as exc:
            client.create_policy(POLICY)
        with pytest.raises(RangerServiceAdminError):
            client.get_policy("all - catalog")
    assert exc.value.status_code == 503


def test_admin_client_reads_a_missing_policy_as_none(ranger):
    ranger.answers = [(404, None)]
    with _client() as client:
        assert client.get_policy("missing") is None


@pytest.mark.parametrize("method", ["create_policy", "update_policy"])
def test_admin_client_reports_a_404_on_a_write(ranger, method):
    """Only a read takes a 404 for a missing policy."""
    ranger.answers = [(404, {"msgDesc": "no such service"})]
    with _client() as client:
        with pytest.raises(RangerServiceAdminError) as exc:
            getattr(client, method)(POLICY)
    assert exc.value.status_code == 404


@pytest.mark.parametrize(
    "answers, methods",
    [
        pytest.param([(200, OWN_POLICY), (204, None)], ["GET", "DELETE"], id="own policy"),
        pytest.param([(404, None)], ["GET"], id="missing policy"),
        pytest.param([(200, OWN_POLICY), (404, None)], ["GET", "DELETE"], id="deleted meanwhile"),
    ],
)
def test_admin_client_deletes_its_own_policies(ranger, answers, methods):
    ranger.answers = answers
    with _client() as client:
        client.delete_policy(3)
    assert [call["method"] for call in ranger.sent] == methods


@pytest.mark.parametrize(
    "found, message",
    [
        pytest.param({**OWN_POLICY, "service": "svc-b"}, "belongs to service svc-b", id="other"),
        pytest.param({"id": 3, "name": "p"}, "belongs to service None", id="no service"),
        pytest.param({**OWN_POLICY, "zoneName": "zone-a"}, "security zone", id="zone"),
    ],
)
def test_admin_client_refuses_to_delete_another_services_policy(ranger, found, message):
    ranger.answers = [(200, found)]
    with _client() as client:
        with pytest.raises(ValueError, match=message):
            client.delete_policy(3)
    assert [call["method"] for call in ranger.sent] == ["GET"]


def test_admin_client_trusts_the_ca_chain_until_it_exits():
    with _client(ca_chain=f"{LEAF}\n{CA}") as client:
        ca_file = client._session.verify
        with open(ca_file) as stored:
            assert stored.read() == f"{LEAF}\n{CA}"
    assert not os.path.exists(ca_file)
