# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""The databag models of the `ranger_service` interface, and the values they carry."""

import hashlib
import json
from enum import Enum
from typing import (
    Any,
    ClassVar,
    Dict,
    FrozenSet,
    List,
    Mapping,
    MutableMapping,
    Optional,
    Type,
    TypeVar,
    get_origin,
)

from pydantic.v1 import (
    BaseModel,
    Extra,
    Field,
    StrictBool,
    StrictStr,
    ValidationError,
    root_validator,
    validator,
)
from pydantic.v1.fields import ModelField

from ._errors import InvalidRequestError
from ._rules import check_setting, names_relation_user, valid_service_name

# A policy in Ranger's policy JSON. The package passes it to Ranger as it is.
_Policy = Dict[str, Any]
_FOLLOWER_KEYS = frozenset(("name", "type", "mode"))
# Ranger's policy JSON nests about 7 levels deep. A deeper value is refused, so that the provider
# can serialise every valid request again without reaching Python's recursion limit.
_MAX_JSON_DEPTH = 32
_Model = TypeVar("_Model", bound="_DatabagModel")


class Mode(str, Enum):
    """How a relation uses its Ranger service."""

    LEADER = "leader"
    FOLLOWER = "follower"


class StatusCode(str, Enum):
    """The code at the start of `service-status`."""

    READY = "ready"
    NAME_TAKEN = "name-taken"
    NO_LEADER = "no-leader"
    TYPE_MISMATCH = "type-mismatch"
    INVALID = "invalid"
    ERROR = "error"

    def with_detail(self, detail: Optional[str] = None) -> str:
        """Return the `service-status` value: the code, then the detail when there is one."""
        return f"{self.value}: {detail}" if detail else self.value


class _DatabagModel(BaseModel):
    """A model whose fields are the keys of one Juju databag, named by their aliases.

    A list or a map is a JSON string in the databag, a boolean is `true` or `false`, and any other
    value is a plain string. `dump` leaves out a field that holds None or an empty string, which
    Juju deletes, and an empty list or map whose default is empty, so an empty `policies-initial`
    stays distinct from an absent one.
    """

    # The error that `load` raises.
    _error: ClassVar[Type[ValueError]] = ValueError

    class Config:
        """Pydantic settings."""

        allow_population_by_field_name = True

    @classmethod
    def databag_keys(cls) -> FrozenSet[str]:
        """Return the databag keys that the model defines."""
        return frozenset(field.alias for field in cls.__fields__.values())

    @classmethod
    def load(cls: Type[_Model], databag: Mapping[str, str]) -> _Model:
        """Parse a databag.

        Raises:
            ValueError: if the databag does not hold a valid model. `RangerServiceRequest` raises
                `InvalidRequestError`.
        """
        fields = {field.alias: field for field in cls.__fields__.values()}
        unknown = sorted(set(databag) - set(fields))
        if unknown and cls.__config__.extra == Extra.forbid:
            raise cls._error(f"unknown keys: {', '.join(unknown)}")
        data = {
            key: cls._decode(key, value, fields[key])
            for key, value in databag.items()
            if key in fields
        }
        try:
            return cls.parse_obj(data)
        except ValidationError as exc:
            raise cls._error(_first_error(exc)) from None

    def dump(self, databag: Optional[MutableMapping[str, str]] = None) -> Dict[str, str]:
        """Return the databag content of the model, and write it over `databag` when one is given.

        Writing deletes every key of `databag` that the content does not hold.
        """
        plain = json.loads(self.json(by_alias=True))
        content: Dict[str, str] = {}
        for field in self.__fields__.values():
            value = plain[field.alias]
            if value is None or value == "":
                continue
            if _is_json(field):
                if not value and field.default_factory is not None:
                    continue
                content[field.alias] = json.dumps(value, sort_keys=True)
            elif isinstance(value, bool):
                content[field.alias] = "true" if value else "false"
            else:
                content[field.alias] = value
        if databag is not None:
            for key in set(databag) - set(content):
                del databag[key]
            databag.update(content)
        return content

    @classmethod
    def _decode(cls, key: str, value: str, field: ModelField) -> Any:
        if _is_json(field):
            try:
                decoded = json.loads(value)
            except RecursionError:
                raise cls._error(f"{key} is nested too deeply") from None
            except ValueError:
                raise cls._error(f"{key} is not valid JSON") from None
            if decoded is None:
                raise cls._error(f"{key} must not be null")
            if _json_depth(decoded) > _MAX_JSON_DEPTH:
                raise cls._error(f"{key} is nested too deeply")
            return decoded
        if field.outer_type_ is StrictBool:
            if value not in ("true", "false"):
                raise cls._error(f"{key} must be true or false")
            return value == "true"
        return value


def _is_json(field: ModelField) -> bool:
    return get_origin(field.outer_type_) in (list, dict)


def _json_depth(value: Any) -> int:
    # A loop rather than recursion, so that any value can be measured.
    depth, level = 0, [value]
    while level:
        depth += 1
        level = [
            child
            for item in level
            if isinstance(item, (dict, list))
            for child in (item.values() if isinstance(item, dict) else item)
        ]
    return depth


def _first_error(exc: ValidationError) -> str:
    error = exc.errors()[0]
    location = ".".join(str(part) for part in error["loc"] if part != "__root__")
    return f"{location}: {error['msg']}" if location else error["msg"]


class RangerServiceUser(BaseModel):
    """A service account, and the declared roles it belongs to."""

    name: StrictStr
    roles: List[StrictStr] = Field(default_factory=list)

    class Config:
        """Pydantic settings."""

        extra = Extra.forbid


class RangerServiceRequest(_DatabagModel):
    """The request a consumer publishes."""

    _error: ClassVar[Type[ValueError]] = InvalidRequestError

    name: StrictStr
    type: StrictStr
    mode: Mode = Mode.LEADER
    configs_reconciled: Dict[StrictStr, StrictStr] = Field(
        default_factory=dict, alias="configs-reconciled"
    )
    configs_initial: Dict[StrictStr, StrictStr] = Field(
        default_factory=dict, alias="configs-initial"
    )
    configs_secret: Optional[StrictStr] = Field(None, alias="configs-secret")
    roles: List[StrictStr] = Field(default_factory=list)
    users: List[RangerServiceUser] = Field(default_factory=list)
    policies_initial: Optional[List[_Policy]] = Field(None, alias="policies-initial")

    class Config(_DatabagModel.Config):
        """Pydantic settings."""

        extra = Extra.forbid

    @root_validator(pre=True)
    def _check_follower(cls, values: Dict[str, Any]) -> Dict[str, Any]:  # noqa: N805
        if values.get("mode") == Mode.FOLLOWER:
            extra = sorted(set(values) - _FOLLOWER_KEYS)
            if extra:
                raise ValueError(
                    f"a follower request holds only name, type and mode, not {', '.join(extra)}"
                )
        return values

    @validator("name")
    def _check_name(cls, value: str) -> str:  # noqa: N805
        if not valid_service_name(value):
            raise ValueError("must be 1 to 255 letters, digits, '_' or '-'")
        return value

    @validator("type")
    def _check_type(cls, value: str) -> str:  # noqa: N805
        if not value.strip():
            raise ValueError("must not be empty")
        return value

    @validator("configs_secret")
    def _check_configs_secret(cls, value: Optional[str]) -> Optional[str]:  # noqa: N805
        if value is not None and not value.startswith("secret:"):
            raise ValueError("must be a Juju secret ID")
        return value

    @validator("roles")
    def _check_roles(cls, value: List[str]) -> List[str]:  # noqa: N805
        if any(not role.strip() for role in value):
            raise ValueError("a role name is empty")
        if len(set(value)) != len(value):
            raise ValueError("role names are not unique")
        return value

    @validator("users")
    def _check_users(cls, value: List[RangerServiceUser]) -> List[RangerServiceUser]:  # noqa: N805
        names = [user.name for user in value]
        if any(not name.strip() for name in names):
            raise ValueError("a user name is empty")
        if len(set(names)) != len(names):
            raise ValueError("user names are not unique")
        if any(names_relation_user(name) for name in names):
            raise ValueError("a user is named like a relation user")
        return value

    @validator("policies_initial")
    def _check_policies(cls, value: Optional[List[_Policy]]) -> Optional[List[_Policy]]:  # noqa: N805
        if value is None:
            return value
        names = [policy.get("name") for policy in value]
        if any(not isinstance(name, str) or not name.strip() for name in names):
            raise ValueError("a policy has no name")
        if len(set(names)) != len(names):
            raise ValueError("policy names are not unique")
        if any("service" in policy for policy in value):
            raise ValueError("a policy names a service")
        if any(policy.get("zoneName") not in (None, "") for policy in value):
            raise ValueError("a policy names a security zone")
        return value

    @root_validator(skip_on_failure=True)
    def _check_settings_and_roles(cls, values: Dict[str, Any]) -> Dict[str, Any]:  # noqa: N805
        reconciled, initial = values["configs_reconciled"], values["configs_initial"]
        overlap = sorted(set(reconciled) & set(initial))
        if overlap:
            raise ValueError(f"{overlap[0]} is in configs-reconciled and configs-initial")
        for key, value in {**reconciled, **initial}.items():
            check_setting(key, value)
        roles = set(values["roles"])
        for user in values["users"]:
            undeclared = sorted(set(user.roles) - roles)
            if undeclared:
                raise ValueError(f"user {user.name} names undeclared role {undeclared[0]}")
        return values

    @property
    def is_leader(self) -> bool:
        """Whether the request leads its service."""
        return self.mode == Mode.LEADER

    def check_secret_settings(self, content: Mapping[str, str]) -> None:
        """Check the settings of this request's `configs-secret`.

        Raises:
            InvalidRequestError: if a setting breaks a rule or is declared in another field.
        """
        declared = set(self.configs_reconciled) | set(self.configs_initial)
        for key, value in content.items():
            if key in declared:
                raise InvalidRequestError(f"{key} is in configs-secret and another configs field")
            try:
                check_setting(key, value)
            except ValueError as exc:
                raise InvalidRequestError(f"configs-secret: {exc}") from None


def request_hash(databag: Mapping[str, str]) -> str:
    """Return the hash of a consumer request, as published in `applied`.

    The hash covers the request keys of the databag as the exact strings the consumer wrote, so
    both sides agree whatever package version parses them. The serialisation is part of the
    interface and changes only with a new major version of the package.
    """
    keys = RangerServiceRequest.databag_keys()
    request = {key: value for key, value in databag.items() if key in keys}
    payload = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


class RangerServiceProviderData(_DatabagModel):
    """The answer Ranger publishes.

    Unknown keys are ignored, so a newer provider can add fields.
    """

    endpoint: StrictStr
    credentials: Optional[StrictStr] = None
    admin_credentials: Optional[StrictStr] = Field(None, alias="admin-credentials")
    applied: Optional[StrictStr] = None
    tls: StrictBool = False
    tls_ca: Optional[StrictStr] = Field(None, alias="tls-ca")
    service_status: Optional[StrictStr] = Field(None, alias="service-status")

    class Config(_DatabagModel.Config):
        """Pydantic settings."""

        extra = Extra.ignore

    @root_validator(skip_on_failure=True)
    def _check_tls(cls, values: Dict[str, Any]) -> Dict[str, Any]:  # noqa: N805
        if values["tls"] != bool(values["tls_ca"]):
            raise ValueError("tls-ca must be present exactly when tls is true")
        return values

    @property
    def status_code(self) -> Optional[StatusCode]:
        """The code of `service-status`.

        None when there is no status, or when the code is one this package version does not
        know. `service_status` holds the whole value in both cases.
        """
        if self.service_status is None:
            return None
        try:
            return StatusCode(self.service_status.split(":", 1)[0])
        except ValueError:
            return None

    @property
    def ready(self) -> bool:
        """Whether Ranger reports the relation ready."""
        return self.status_code is StatusCode.READY
