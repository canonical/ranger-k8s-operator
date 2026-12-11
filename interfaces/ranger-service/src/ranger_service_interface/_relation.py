# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""The requirer and provider classes of the `ranger_service` interface."""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ops import Application, CharmBase, ModelError, Relation, Secret

from ._errors import InvalidRequestError, RelationReadError
from ._models import RangerServiceProviderData, RangerServiceRequest, request_hash

DEFAULT_RELATION_NAME = "ranger-service"

_PEM_RE = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.DOTALL)


def _read(relation: Relation, app: Application) -> Dict[str, str]:
    """Return an application's databag, raising `RelationReadError` when Juju cannot read it."""
    try:
        return dict(relation.data[app])
    except ModelError as exc:
        raise RelationReadError(relation, f"cannot read the data of {app.name}: {exc}") from exc


@dataclass(frozen=True)
class Credentials:
    """A Ranger user's name and password."""

    username: str
    password: str = field(repr=False)


class RangerServiceRequirer:
    """The consumer side of the `ranger_service` interface."""

    def __init__(self, charm: CharmBase, relation_name: str = DEFAULT_RELATION_NAME) -> None:
        self.charm = charm
        self.relation_name = relation_name

    @property
    def relation(self) -> Optional[Relation]:
        """The relation to Ranger, or None when there is none."""
        return self.charm.model.get_relation(self.relation_name)

    def publish_request(
        self, request: RangerServiceRequest, configs_secret: Optional[Secret] = None
    ) -> None:
        """Publish a request on the leader; do nothing on other units.

        Args:
            request: the request to publish.
            configs_secret: the consumer's secret of password-type settings. The library grants
                it to the relation and writes its ID into the request.

        Raises:
            ValueError: if the request names a `configs-secret` but no secret is given, if a
                secret is given with a follower request, or if a setting in the secret breaks a
                rule of the interface. Nothing is granted or written in these cases.
            ModelError: if Juju cannot read or grant the secret. Nothing is written then.
        """
        relation = self.relation
        if relation is None or not self.charm.unit.is_leader():
            return
        if configs_secret is not None:
            if not request.is_leader:
                raise ValueError("a follower request holds no configs-secret")
            # `peek_content` reads the latest revision and leaves the revision the consumer
            # tracks, and the content cached on its Secret, as they are.
            request.check_secret_settings(configs_secret.peek_content())
            # `grant` also sets the ID of a secret that was read by label.
            configs_secret.grant(relation)
            request = request.copy(update={"configs_secret": configs_secret.id})
        elif request.configs_secret:
            raise ValueError("pass the configs-secret Secret so that it can be granted")
        request.dump(relation.data[self.charm.app])

    def provider_data(self) -> Optional[RangerServiceProviderData]:
        """Return what Ranger has published, or None before it publishes anything.

        Raises:
            RelationReadError: if the published data cannot be read or is not valid.
        """
        relation = self.relation
        if relation is None or relation.app is None:
            return None
        databag = _read(relation, relation.app)
        if not databag:
            return None
        try:
            return RangerServiceProviderData.load(databag)
        except ValueError as exc:
            raise RelationReadError(relation, f"invalid provider data: {exc}") from None

    def download_credentials(self) -> Optional[Credentials]:
        """Return the download user's credentials, or None before Ranger publishes them.

        Raises:
            RelationReadError: if the secret cannot be read or misses a field.
        """
        data = self.provider_data()
        return self._credentials("credentials", data.credentials if data else None)

    def admin_credentials(self) -> Optional[Credentials]:
        """Return the admin user's credentials, or None when Ranger publishes none.

        Raises:
            RelationReadError: if the secret cannot be read or misses a field.
        """
        data = self.provider_data()
        return self._credentials("admin-credentials", data.admin_credentials if data else None)

    def request_applied(self) -> bool:
        """Return whether Ranger has applied the request this application published.

        Only the leader can read its own application databag, so on any other unit this returns
        False.

        Raises:
            RelationReadError: if either databag cannot be read.
        """
        relation = self.relation
        if relation is None or relation.app is None or not self.charm.unit.is_leader():
            return False
        applied = _read(relation, relation.app).get("applied")
        return bool(applied) and applied == request_hash(_read(relation, self.charm.app))

    def tls_ca_blocks(self) -> List[str]:
        """Return every certificate of `tls-ca`, in the order of the chain, or none without TLS."""
        data = self.provider_data()
        if data is None or not data.tls_ca:
            return []
        return _PEM_RE.findall(data.tls_ca)

    def _credentials(self, key: str, secret_id: Optional[str]) -> Optional[Credentials]:
        relation = self.relation
        if relation is None or not secret_id:
            return None
        try:
            content = self.charm.model.get_secret(id=secret_id).get_content(refresh=True)
        except ModelError as exc:
            raise RelationReadError(relation, f"cannot read the {key} secret: {exc}") from exc
        username, password = content.get("username"), content.get("password")
        if not username or not password:
            raise RelationReadError(relation, f"the {key} secret has no username or password")
        return Credentials(username, password)


@dataclass(frozen=True)
class ConsumerRequest:
    """A consumer's request as Ranger read it.

    `request` is set when the request is valid and `error` when it is not. Both are None while
    the consumer has published nothing. `request_hash` is the hash of the databag as read.
    """

    relation: Relation
    request: Optional[RangerServiceRequest]
    error: Optional[str]
    request_hash: str


class RangerServiceProvider:
    """The Ranger side of the `ranger_service` interface."""

    def __init__(self, charm: CharmBase, relation_name: str = DEFAULT_RELATION_NAME) -> None:
        self.charm = charm
        self.relation_name = relation_name

    @property
    def relations(self) -> List[Relation]:
        """The live relations, in ascending relation ID."""
        relations = self.charm.model.relations[self.relation_name]
        return sorted(
            (relation for relation in relations if relation.app is not None),
            key=lambda relation: relation.id,
        )

    def requests(self) -> List[ConsumerRequest]:
        """Parse the request of every live relation, in ascending relation ID.

        Raises:
            RelationReadError: if the databag of a relation cannot be read.
        """
        result = []
        for relation in self.relations:
            databag = _read(relation, relation.app)
            digest = request_hash(databag)
            if not databag:
                result.append(ConsumerRequest(relation, None, None, digest))
                continue
            try:
                request = RangerServiceRequest.load(databag)
            except InvalidRequestError as exc:
                result.append(ConsumerRequest(relation, None, exc.rule, digest))
                continue
            result.append(ConsumerRequest(relation, request, None, digest))
        return result

    def configs_secret_content(self, consumer: ConsumerRequest) -> Dict[str, str]:
        """Read and check the settings in a request's `configs-secret`.

        Raises:
            RelationReadError: if the secret cannot be read.
            InvalidRequestError: if a setting in it breaks a rule of the interface.
        """
        request = consumer.request
        if request is None or not request.configs_secret:
            return {}
        try:
            secret = self.charm.model.get_secret(id=request.configs_secret)
            content = secret.get_content(refresh=True)
        except ModelError as exc:
            raise RelationReadError(
                consumer.relation, f"cannot read configs-secret: {exc}"
            ) from exc
        request.check_secret_settings(content)
        return content

    def publish(self, relation: Relation, data: RangerServiceProviderData) -> None:
        """Publish an answer on the leader, replacing the previous one; do nothing elsewhere."""
        if not self.charm.unit.is_leader():
            return
        data.dump(relation.data[self.charm.app])
