# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""The consumer side: publishing the request and reading the answer."""

import pytest
from helpers import (
    ADMIN_PASSWORD,
    CA,
    ENDPOINT,
    FOLLOWER_DATABAG,
    LEADER_DATABAG,
    LEAF,
    NEW_PASSWORD,
    PASSWORD,
    SECRET_ID,
    consumer_relation,
    ranger_relation,
)
from ops import ModelError
from ops.testing import Secret, State
from ranger_service_interface import (
    Credentials,
    InvalidRequestError,
    Mode,
    RangerServiceRequest,
    RangerServiceUser,
    RelationReadError,
    request_hash,
)


def _consumer_state(provider_data, secrets=()):
    relation = ranger_relation(local_app_data=LEADER_DATABAG, remote_app_data=provider_data)
    return relation, State(leader=True, relations=[relation], secrets=list(secrets))


def _fail_relation_get(charm, app_name=None):
    """Make Juju refuse to read the databags of `app_name`, or of every application."""
    real = charm.model._backend.relation_get

    def relation_get(relation_id, member_name, is_app, **kwargs):
        if app_name is None or member_name == app_name:
            raise ModelError("ERROR permission denied")
        return real(relation_id, member_name, is_app, **kwargs)

    charm.model._backend.relation_get = relation_get


# Publishing the request


def test_publish_request_writes_and_replaces_the_databag(consumer_ctx):
    relation = ranger_relation(local_app_data={"name": "old", "roles": '["stale"]'})
    request = RangerServiceRequest(
        name="svc-a",
        type="trino",
        roles=["system-users"],
        users=[RangerServiceUser(name="app-x-1", roles=["system-users"])],
        policies_initial=[],
    )
    with consumer_ctx(
        consumer_ctx.on.update_status(), State(leader=True, relations=[relation])
    ) as manager:
        manager.charm.ranger_service.publish_request(request)
        out = manager.run()
    databag = out.get_relation(relation.id).local_app_data
    assert databag == request.dump()
    assert RangerServiceRequest.load(databag) == request


def test_publish_request_on_a_unit_that_is_not_the_leader_writes_nothing(consumer_ctx):
    relation = ranger_relation()
    request = RangerServiceRequest(name="svc-a", type="trino")
    with consumer_ctx(
        consumer_ctx.on.update_status(), State(leader=False, relations=[relation])
    ) as manager:
        manager.charm.ranger_service.publish_request(request)
        out = manager.run()
    assert out.get_relation(relation.id).local_app_data == {}


def test_publish_request_without_a_relation_does_nothing(consumer_ctx):
    request = RangerServiceRequest(name="svc-a", type="trino")
    with consumer_ctx(consumer_ctx.on.update_status(), State(leader=True)) as manager:
        manager.charm.ranger_service.publish_request(request)


def test_publish_request_grants_the_configs_secret(consumer_ctx):
    relation = ranger_relation()
    secret = Secret(tracked_content={"password": PASSWORD}, owner="app")
    state = State(leader=True, relations=[relation], secrets=[secret])
    request = RangerServiceRequest(name="svc-a", type="trino")
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        model_secret = manager.charm.model.get_secret(id=secret.id)
        manager.charm.ranger_service.publish_request(request, configs_secret=model_secret)
        out = manager.run()
    assert out.get_secret(id=secret.id).remote_grants == {relation.id: frozenset({"ranger"})}
    assert out.get_relation(relation.id).local_app_data["configs-secret"] == secret.id


def test_publish_request_writes_the_id_of_a_secret_read_by_label(consumer_ctx):
    """A secret read by label has no ID in ops, so the library asks Juju for it."""
    relation = ranger_relation()
    secret = Secret(tracked_content={"password": PASSWORD}, owner="app", label="ranger-configs")
    state = State(leader=True, relations=[relation], secrets=[secret])
    request = RangerServiceRequest(name="svc-a", type="trino")
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        model_secret = manager.charm.model.get_secret(label="ranger-configs")
        assert model_secret.id is None
        manager.charm.ranger_service.publish_request(request, configs_secret=model_secret)
        out = manager.run()
    assert out.get_relation(relation.id).local_app_data["configs-secret"] == secret.id


def test_publish_request_leaves_the_tracked_revision(consumer_ctx):
    """The consumer keeps the revision it tracks until it refreshes the secret itself."""
    relation = ranger_relation()
    secret = Secret(
        tracked_content={"password": PASSWORD},
        latest_content={"password": NEW_PASSWORD},
        owner="app",
    )
    state = State(leader=True, relations=[relation], secrets=[secret])
    request = RangerServiceRequest(name="svc-a", type="trino")
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        model_secret = manager.charm.model.get_secret(id=secret.id)
        manager.charm.ranger_service.publish_request(request, configs_secret=model_secret)
        assert model_secret.get_content() == {"password": PASSWORD}
        out = manager.run()
    assert out.get_secret(id=secret.id).tracked_content == {"password": PASSWORD}


def test_publish_request_refuses_a_secret_for_a_follower(consumer_ctx):
    """A follower request holds no configs-secret, so nothing is granted or written."""
    relation = ranger_relation()
    secret = Secret(tracked_content={"password": PASSWORD}, owner="app")
    state = State(leader=True, relations=[relation], secrets=[secret])
    request = RangerServiceRequest(name="svc-a", type="trino", mode=Mode.FOLLOWER)
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        model_secret = manager.charm.model.get_secret(id=secret.id)
        with pytest.raises(ValueError, match="follower request holds no configs-secret"):
            manager.charm.ranger_service.publish_request(request, configs_secret=model_secret)
        out = manager.run()
    assert out.get_secret(id=secret.id).remote_grants == {}
    assert out.get_relation(relation.id).local_app_data == {}


@pytest.mark.parametrize(
    "secret, rule",
    [
        pytest.param(
            Secret(tracked_content={"password": PASSWORD}, owner="app"),
            "password is in configs-secret",
            id="setting in two fields",
        ),
        pytest.param(
            Secret(tracked_content={"username": "ranger-service-1"}, owner="app"),
            "username must not",
            id="username",
        ),
        pytest.param(
            Secret(
                tracked_content={"username": "svc-a-owner"},
                latest_content={"username": "ranger-service-1"},
                owner="app",
            ),
            "username must not",
            id="latest revision",
        ),
    ],
)
def test_publish_request_refuses_a_secret_with_a_refused_setting(consumer_ctx, secret, rule):
    """The settings of the latest revision are checked before the secret is granted.

    Juju allows only lowercase letters, digits and hyphens in secret keys, so these are the
    settings a secret can hold that the rules refuse.
    """
    relation = ranger_relation()
    state = State(leader=True, relations=[relation], secrets=[secret])
    request = RangerServiceRequest(
        name="svc-a", type="trino", configs_reconciled={"password": NEW_PASSWORD}
    )
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        model_secret = manager.charm.model.get_secret(id=secret.id)
        with pytest.raises(InvalidRequestError, match=rule):
            manager.charm.ranger_service.publish_request(request, configs_secret=model_secret)
        out = manager.run()
    assert out.get_secret(id=secret.id).remote_grants == {}
    assert out.get_relation(relation.id).local_app_data == {}


def test_publish_request_refuses_a_secret_id_it_cannot_grant(consumer_ctx):
    relation = ranger_relation()
    request = RangerServiceRequest(name="svc-a", type="trino", configs_secret=SECRET_ID)
    with consumer_ctx(
        consumer_ctx.on.update_status(), State(leader=True, relations=[relation])
    ) as manager:
        with pytest.raises(ValueError, match="pass the configs-secret"):
            manager.charm.ranger_service.publish_request(request)


# Reading the answer


def test_no_provider_data_before_ranger_answers(consumer_ctx):
    _, state = _consumer_state({})
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        requirer = manager.charm.ranger_service
        assert requirer.provider_data() is None
        assert requirer.download_credentials() is None
        assert requirer.admin_credentials() is None
        assert not requirer.request_applied()
        assert requirer.tls_ca_blocks() == []
    with consumer_ctx(consumer_ctx.on.update_status(), State(leader=True)) as manager:
        assert manager.charm.ranger_service.provider_data() is None


@pytest.mark.parametrize(
    "method", ["provider_data", "download_credentials", "admin_credentials", "request_applied"]
)
def test_unreadable_relation_data_raises_the_library_error(consumer_ctx, method):
    relation, state = _consumer_state({"endpoint": "e", "tls": "false"})
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        _fail_relation_get(manager.charm)
        with pytest.raises(RelationReadError, match="permission denied") as exc:
            getattr(manager.charm.ranger_service, method)()
    assert exc.value.relation_id == relation.id


def test_request_applied_raises_when_its_own_databag_cannot_be_read(consumer_ctx):
    _, state = _consumer_state({"endpoint": "e", "tls": "false", "applied": "x"})
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        _fail_relation_get(manager.charm, app_name="consumer")
        with pytest.raises(RelationReadError, match="cannot read the data of consumer"):
            manager.charm.ranger_service.request_applied()


def test_invalid_provider_data_raises(consumer_ctx):
    relation, state = _consumer_state({"endpoint": "e", "tls": "maybe"})
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        with pytest.raises(RelationReadError) as exc:
            manager.charm.ranger_service.provider_data()
    assert exc.value.relation_id == relation.id


def test_credentials_are_read_from_their_secrets(consumer_ctx):
    download = Secret(tracked_content={"username": "ranger-service-1", "password": PASSWORD})
    admin = Secret(
        tracked_content={"username": "ranger-service-1-admin", "password": ADMIN_PASSWORD}
    )
    data = {
        "endpoint": "e",
        "tls": "false",
        "credentials": download.id,
        "admin-credentials": admin.id,
    }
    _, state = _consumer_state(data, secrets=(download, admin))
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        requirer = manager.charm.ranger_service
        assert requirer.download_credentials() == Credentials("ranger-service-1", PASSWORD)
        assert requirer.admin_credentials() == Credentials(
            "ranger-service-1-admin", ADMIN_PASSWORD
        )
    assert PASSWORD not in repr(Credentials("ranger-service-1", PASSWORD))


def test_unreadable_secret_raises_the_library_error(consumer_ctx):
    """A secret ID that this unit cannot read is an error, never a missing value."""
    relation, state = _consumer_state({"endpoint": "e", "tls": "false", "credentials": SECRET_ID})
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        with pytest.raises(RelationReadError) as exc:
            manager.charm.ranger_service.download_credentials()
    assert exc.value.relation_id == relation.id
    assert exc.value.relation_name == ENDPOINT
    assert "cannot read the credentials secret" in str(exc.value)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param({"username": "ranger-service-1"}, id="no password"),
        pytest.param({"password": PASSWORD}, id="no username"),
    ],
)
def test_partial_secret_raises_the_library_error(consumer_ctx, content):
    """The consumer never receives a partial result."""
    partial = Secret(tracked_content=content)
    _, state = _consumer_state(
        {"endpoint": "e", "tls": "false", "credentials": partial.id}, secrets=(partial,)
    )
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        with pytest.raises(RelationReadError, match="no username or password"):
            manager.charm.ranger_service.download_credentials()


@pytest.mark.parametrize(
    "key, method",
    [
        pytest.param("credentials", "download_credentials", id="download"),
        pytest.param("admin-credentials", "admin_credentials", id="admin"),
    ],
)
def test_credentials_follow_a_rotated_secret(consumer_ctx, key, method):
    secret = Secret(
        tracked_content={"username": "ranger-service-1", "password": PASSWORD},
        latest_content={"username": "ranger-service-1", "password": NEW_PASSWORD},
    )
    _, state = _consumer_state({"endpoint": "e", "tls": "false", key: secret.id}, (secret,))
    with consumer_ctx(consumer_ctx.on.secret_changed(secret), state) as manager:
        credentials = getattr(manager.charm.ranger_service, method)()
    assert credentials == Credentials("ranger-service-1", NEW_PASSWORD)


@pytest.mark.parametrize(
    "applied, expected",
    [
        pytest.param(request_hash(LEADER_DATABAG), True, id="current"),
        pytest.param(request_hash(FOLLOWER_DATABAG), False, id="older request"),
    ],
)
def test_request_applied(consumer_ctx, applied, expected):
    _, state = _consumer_state({"endpoint": "e", "tls": "false", "applied": applied})
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        assert manager.charm.ranger_service.request_applied() is expected


def test_request_applied_is_false_on_a_unit_that_is_not_the_leader(consumer_ctx):
    """In a real hook, reading the application's own databag there raises."""
    relation, _ = _consumer_state(
        {"endpoint": "e", "tls": "false", "applied": request_hash(LEADER_DATABAG)}
    )
    with consumer_ctx(
        consumer_ctx.on.update_status(), State(leader=False, relations=[relation])
    ) as manager:
        assert manager.charm.ranger_service.request_applied() is False


def test_consumer_recognises_the_hash_ranger_publishes(consumer_ctx, provider_ctx):
    """The provider publishes the hash it reads; the consumer recognises it as its request."""
    state = State(leader=True, relations=[consumer_relation(remote_app_data=LEADER_DATABAG)])
    with provider_ctx(provider_ctx.on.update_status(), state) as manager:
        (consumer,) = manager.charm.ranger_service.requests()
    _, state = _consumer_state(
        {"endpoint": "http://r:6080", "tls": "false", "applied": consumer.request_hash}
    )
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        assert manager.charm.ranger_service.request_applied()


@pytest.mark.parametrize(
    "chain, blocks",
    [
        pytest.param(f"{CA}\n{LEAF}", [CA, LEAF], id="CA first"),
        pytest.param(f"{LEAF}\n{CA}", [LEAF, CA], id="leaf first"),
    ],
)
def test_tls_ca_blocks_returns_every_block(consumer_ctx, chain, blocks):
    _, state = _consumer_state({"endpoint": "e", "tls": "true", "tls-ca": chain})
    with consumer_ctx(consumer_ctx.on.update_status(), state) as manager:
        assert manager.charm.ranger_service.tls_ca_blocks() == blocks
