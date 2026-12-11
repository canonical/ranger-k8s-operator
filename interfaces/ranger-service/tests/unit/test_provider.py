# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""The Ranger side: reading the requests and publishing the answer."""

import pytest
from helpers import (
    CA,
    ENDPOINT,
    FOLLOWER_DATABAG,
    LEADER_DATABAG,
    NEW_PASSWORD,
    PASSWORD,
    consumer_relation,
    leader_databag,
)
from ops import ModelError
from ops.testing import Relation, Secret, State
from ranger_service_interface import (
    ConsumerRequest,
    InvalidRequestError,
    RangerServiceProviderData,
    RangerServiceRequest,
    RelationReadError,
    StatusCode,
    request_hash,
)


def _provider_state(secret):
    relation = consumer_relation(remote_app_data=leader_databag(configs_secret=secret.id))
    return State(leader=True, relations=[relation], secrets=[secret])


def test_requests_parses_every_live_relation_in_relation_id_order(provider_ctx):
    invalid = Relation(ENDPOINT, remote_app_name="b", remote_app_data={"name": "svc b"}, id=9)
    valid = Relation(ENDPOINT, remote_app_name="a", remote_app_data=LEADER_DATABAG, id=4)
    empty = Relation(ENDPOINT, remote_app_name="c", id=12)
    state = State(leader=True, relations=[invalid, empty, valid])
    with provider_ctx(provider_ctx.on.update_status(), state) as manager:
        result = manager.charm.ranger_service.requests()
    assert [consumer.relation.id for consumer in result] == [4, 9, 12]
    first, second, third = result
    assert first.request == RangerServiceRequest.load(LEADER_DATABAG)
    assert first.error is None
    assert first.request_hash == request_hash(LEADER_DATABAG)
    assert second.request is None and "name: must be 1 to 255" in second.error
    assert third.request is None and third.error is None


def test_requests_reports_a_request_too_deep_to_parse(provider_ctx):
    """One consumer's request never stops Ranger from reading the others."""
    deep = leader_databag(policies_initial="[" * 100000 + "]" * 100000)
    state = State(leader=True, relations=[consumer_relation(remote_app_data=deep)])
    with provider_ctx(provider_ctx.on.update_status(), state) as manager:
        (consumer,) = manager.charm.ranger_service.requests()
    assert consumer.request is None
    assert consumer.error == "policies-initial is nested too deeply"


def test_unreadable_relation_data_raises_the_library_error(provider_ctx):
    relation = consumer_relation(remote_app_data=LEADER_DATABAG)
    state = State(leader=True, relations=[relation])
    with provider_ctx(provider_ctx.on.update_status(), state) as manager:

        def relation_get(*args, **kwargs):
            raise ModelError("ERROR permission denied")

        manager.charm.model._backend.relation_get = relation_get
        with pytest.raises(RelationReadError, match="permission denied") as exc:
            manager.charm.ranger_service.requests()
    assert exc.value.relation_id == relation.id


def test_consumer_request_carries_its_relation(provider_ctx):
    relation = consumer_relation(remote_app_data=FOLLOWER_DATABAG)
    state = State(leader=True, relations=[relation])
    with provider_ctx(provider_ctx.on.update_status(), state) as manager:
        (consumer,) = manager.charm.ranger_service.requests()
    assert isinstance(consumer, ConsumerRequest)
    assert consumer.relation.id == relation.id
    assert not consumer.request.is_leader


def test_configs_secret_content_is_read_and_checked(provider_ctx):
    state = _provider_state(Secret(tracked_content={"password": PASSWORD}))
    with provider_ctx(provider_ctx.on.update_status(), state) as manager:
        (consumer,) = manager.charm.ranger_service.requests()
        content = manager.charm.ranger_service.configs_secret_content(consumer)
    assert content == {"password": PASSWORD}

    state = _provider_state(Secret(tracked_content={"username": "ranger-service-2"}))
    with provider_ctx(provider_ctx.on.update_status(), state) as manager:
        (consumer,) = manager.charm.ranger_service.requests()
        with pytest.raises(InvalidRequestError, match="username must not"):
            manager.charm.ranger_service.configs_secret_content(consumer)


def test_configs_secret_content_is_empty_without_a_configs_secret(provider_ctx):
    relation = consumer_relation(remote_app_data=leader_databag(configs_secret=None))
    state = State(leader=True, relations=[relation])
    with provider_ctx(provider_ctx.on.update_status(), state) as manager:
        (consumer,) = manager.charm.ranger_service.requests()
        assert manager.charm.ranger_service.configs_secret_content(consumer) == {}


def test_configs_secret_content_follows_a_rotated_secret(provider_ctx):
    secret = Secret(
        tracked_content={"password": PASSWORD}, latest_content={"password": NEW_PASSWORD}
    )
    with provider_ctx(provider_ctx.on.secret_changed(secret), _provider_state(secret)) as manager:
        (consumer,) = manager.charm.ranger_service.requests()
        content = manager.charm.ranger_service.configs_secret_content(consumer)
    assert content == {"password": NEW_PASSWORD}


def test_unreadable_configs_secret_raises_the_library_error(provider_ctx):
    state = State(leader=True, relations=[consumer_relation(remote_app_data=LEADER_DATABAG)])
    with provider_ctx(provider_ctx.on.update_status(), state) as manager:
        (consumer,) = manager.charm.ranger_service.requests()
        with pytest.raises(RelationReadError, match="cannot read configs-secret"):
            manager.charm.ranger_service.configs_secret_content(consumer)


def test_publish_replaces_the_provider_databag(provider_ctx):
    relation = consumer_relation(local_app_data={"tls-ca": CA, "applied": "old"})
    data = RangerServiceProviderData(
        endpoint="http://r:6080", service_status=StatusCode.NO_LEADER.with_detail()
    )
    state = State(leader=True, relations=[relation])
    with provider_ctx(provider_ctx.on.update_status(), state) as manager:
        manager.charm.ranger_service.publish(manager.charm.model.get_relation(ENDPOINT), data)
        out = manager.run()
    assert out.get_relation(relation.id).local_app_data == data.dump()

    state = State(leader=False, relations=[relation])
    with provider_ctx(provider_ctx.on.update_status(), state) as manager:
        manager.charm.ranger_service.publish(manager.charm.model.get_relation(ENDPOINT), data)
        out = manager.run()
    assert out.get_relation(relation.id).local_app_data == {"tls-ca": CA, "applied": "old"}
