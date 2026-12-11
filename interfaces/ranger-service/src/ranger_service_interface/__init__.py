# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""Library for the `ranger_service` interface.

A charm that runs an Apache Ranger plugin relates to `ranger-k8s` on the `ranger-service`
endpoint. Through the relation it gets a Ranger service of its own, a Ranger user that can download
that service's policies, and the address and CA chain of Ranger Admin. The consumer declares the
service settings, roles, service accounts and initial policies it needs, and Ranger creates them.

Each relation gets its own Ranger users, named after the relation ID: a download user,
`ranger-service-<relation id>` or an admin user, `ranger-service-<relation id>-admin`.
These are the relation users, managed by `ranger-k8s`. A consumer cannot request them.

## Consumer

Add the package to the charm's dependencies, pinned to a commit of the `ranger-k8s-operator`
repository, and add `git` to the `build-packages` of the charm's part in `charmcraft.yaml`:

    ranger-service-interface @ git+https://github.com/canonical/ranger-k8s-operator@<commit>#subdirectory=interfaces/ranger-service

Import it as `ranger_service_interface`, and declare the endpoint:

    requires:
      ranger-service:
        interface: ranger_service
        limit: 1
        optional: true

Publish the request from the leader, and read the answer on every unit:

    self.ranger_service = RangerServiceRequirer(self)

    def _reconcile(self):
        request = RangerServiceRequest(
            name=service_name,
            type=service_type,
            mode=self.config["ranger-service-mode"],
            configs_reconciled={...},
            roles=[...],
            users=[RangerServiceUser(name=..., roles=[...])],
            policies_initial=[...],
        )
        self.ranger_service.publish_request(request)
        data = self.ranger_service.provider_data()
        if data is None or not data.ready:
            return  # wait; data.service_status says why when it is set
        credentials = self.ranger_service.download_credentials()
        ca_blocks = self.ranger_service.tls_ca_blocks()

The library defines no events. Observe the endpoint's relation events and `secret-changed`, and
reconcile. `provider_data()`, `download_credentials()` and `admin_credentials()` raise
`RelationReadError` when the relation data or a secret cannot be read. Report it in the unit
status, naming the relation, rather than running without credentials.

## The request

Each field is one key of the consumer's application databag. Lists and maps are JSON strings, and
a key that is present must not hold `null`.

- `name`: the Ranger service name, 1 to 255 letters, digits, `_` or `-`. Ranger refuses a name
  with `_` for a service it would create, because Ranger then creates a tag service that every
  service with the same prefix shares. An existing service with `_` in its name can still be
  adopted.
- `mode`: `leader` (the default) or `follower`. A follower sends `name`, `type` and `mode` only,
  and shares a service that another relation leads.
- `type`: a Ranger service type known to the Ranger deployment.
- `configs-reconciled`: service settings that Ranger adds and updates, and never removes. Send a
  setting empty to clear it.
- `configs-initial`: service settings that Ranger sets only when it creates the service.
- `configs-secret`: the ID of a Juju secret owned by the consumer, holding password-type settings,
  which Ranger handles like `configs-reconciled`. Juju allows only lowercase letters, digits and
  single hyphens in secret keys, so a setting whose name holds any other character cannot be
  carried here.
- `roles`: Ranger roles to create, empty. Roles are global in Ranger.
- `users`: service accounts, each with the declared roles it belongs to. No account may be named
  like a relation user.
- `policies-initial`: the service's initial policies, in Ranger policy JSON. These are
  service-level policies belonging to the requested service and not to a security zone.
  Ranger creates them once, in place of the built-in policies the service comes with.
  Without the key, the built-in policies stay; with an empty list, the service starts with none.

A setting may appear in only one of the three `configs-` fields listed above.

These settings are set by `ranger-k8s` and refused in consumer requests:
- `ranger-charm.owner`: the relation that leads the service.
- `ranger-charm.provisioned`: the mark that the service and its initial policies have been created.
- `service.admin.users`: the users that administer the service.
- `policy.download.auth.users`: the users that may download the service's policies.
- `tag.download.auth.users`: the users that may download the service's tags.
- `userstore.download.auth.users`: the users that may download Ranger's users and groups.

These settings may be set by the consumer. Ranger Admin creates the users they name and grants
them the service's built-in policies, so none of them may name a relation user:
- `username`: the user that Ranger Admin connects to the service as, to look up its resources.
  It must not start with `relation_id_`, which marks the services of the legacy `policy` endpoint.
- `default.policy.users`: the additional users of the built-in policies, separated by commas.
- `service.check.user`: the users that run service checks, separated by commas.
- `default-policy.<n>.policyItem.<m>.users`: the users of an extra built-in policy that the
  settings declare, separated by commas.

## The answer

- `endpoint`: the URL of Ranger Admin.
- `credentials`: the ID of a Juju secret with `username` and `password` of the download user. Put
  them in the plugin's REST client settings, and restart the workload when they change.
- `admin-credentials`: the same for the admin user of the service, for a leader only. Keep it in
  the charm; it can change the service's policies through `RangerServiceAdminClient`.
- `applied`: `request_hash()` of the last request Ranger has fully applied. A changed value inside
  `configs-secret` keeps the secret ID, so it does not change the hash and has no `applied` signal.
- `tls`, `tls-ca`: whether the endpoint uses TLS, and the CA chain. Import every block of
  `tls-ca` into the trust store the workload uses, never one picked by position.
- `service-status`: `ready`, or `<code>: <detail>` with the codes `name-taken`, `no-leader`,
  `type-mismatch`, `invalid` and `error`.
"""

from ._ranger_service import (
    DEFAULT_RELATION_NAME,
    DEFAULT_TIMEOUT,
    DOWNLOAD_USERS_KEYS,
    FOLLOWER_KEYS,
    MODE_FOLLOWER,
    MODE_LEADER,
    OWNER_KEY,
    POLICY_STAMP_PREFIX,
    PROVISIONED_KEY,
    REQUEST_KEYS,
    RESERVED_CONFIG_KEYS,
    SERVICE_ADMIN_USERS_KEY,
    STATUS_ERROR,
    STATUS_INVALID,
    STATUS_NAME_TAKEN,
    STATUS_NO_LEADER,
    STATUS_READY,
    STATUS_TYPE_MISMATCH,
    USERNAME_KEY,
    ConsumerRequest,
    Credentials,
    InvalidRequestError,
    RangerServiceAdminClient,
    RangerServiceAdminError,
    RangerServiceError,
    RangerServiceForbiddenError,
    RangerServiceProvider,
    RangerServiceProviderData,
    RangerServiceRequest,
    RangerServiceRequirer,
    RangerServiceUnauthorizedError,
    RangerServiceUser,
    RelationReadError,
    TimeoutHTTPAdapter,
    admin_username,
    download_username,
    format_status,
    mount_timeout,
    new_name_allowed,
    relation_user_id,
    request_hash,
    split_pem_blocks,
)

__all__ = [
    "ConsumerRequest",
    "Credentials",
    "DEFAULT_RELATION_NAME",
    "DEFAULT_TIMEOUT",
    "DOWNLOAD_USERS_KEYS",
    "FOLLOWER_KEYS",
    "InvalidRequestError",
    "MODE_FOLLOWER",
    "MODE_LEADER",
    "OWNER_KEY",
    "POLICY_STAMP_PREFIX",
    "PROVISIONED_KEY",
    "REQUEST_KEYS",
    "RESERVED_CONFIG_KEYS",
    "RangerServiceAdminClient",
    "RangerServiceAdminError",
    "RangerServiceError",
    "RangerServiceForbiddenError",
    "RangerServiceProvider",
    "RangerServiceProviderData",
    "RangerServiceRequest",
    "RangerServiceRequirer",
    "RangerServiceUnauthorizedError",
    "RangerServiceUser",
    "RelationReadError",
    "SERVICE_ADMIN_USERS_KEY",
    "STATUS_ERROR",
    "STATUS_INVALID",
    "STATUS_NAME_TAKEN",
    "STATUS_NO_LEADER",
    "STATUS_READY",
    "STATUS_TYPE_MISMATCH",
    "TimeoutHTTPAdapter",
    "USERNAME_KEY",
    "admin_username",
    "download_username",
    "format_status",
    "mount_timeout",
    "new_name_allowed",
    "relation_user_id",
    "request_hash",
    "split_pem_blocks",
]
