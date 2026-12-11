# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""The client that manages the policies of one Ranger service as its admin user."""

import contextlib
import os
import tempfile
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import quote, urljoin

import requests
from apache_ranger.client.ranger_client import RangerClient
from requests.adapters import HTTPAdapter

from ._errors import (
    RangerServiceAdminError,
    RangerServiceForbiddenError,
    RangerServiceUnauthorizedError,
)
from ._rules import valid_service_name

DEFAULT_TIMEOUT = 30

_HEADERS = {"Accept": "application/json", "Content-Type": "application/json"}
_PAGE_SIZE = 1000


class _TimeoutHTTPAdapter(HTTPAdapter):
    """A requests adapter that gives every request sent without a timeout `DEFAULT_TIMEOUT`."""

    def send(self, *args: Any, **kwargs: Any) -> requests.Response:
        """Send a request, with the default timeout when it has none.

        `requests.Session` passes every argument but the request by keyword.
        """
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = DEFAULT_TIMEOUT
        return super().send(*args, **kwargs)


def mount_timeout(session: requests.Session) -> None:
    """Give every request of a session a timeout of `DEFAULT_TIMEOUT` seconds.

    The `apache-ranger` client sends its requests without a timeout.
    """
    adapter = _TimeoutHTTPAdapter()
    session.mount("http://", adapter)
    session.mount("https://", adapter)


class RangerServiceAdminClient:
    """Manage the policies of one Ranger service as its admin user.

    Every call stays inside the service the client was built for: a policy that names another
    service or a security zone is refused. Requests go through the `apache-ranger` client's
    session and check every status code, because the client's own methods read HTTP 404 and 503
    as an empty answer and drop policy fields their models do not list.

    Use it as a context manager, so the file holding the CA chain is removed:

        admin = requirer.admin_credentials()
        with RangerServiceAdminClient(
            data.endpoint, data.tls_ca, admin.username, admin.password, service_name
        ) as client:
            client.create_policy(policy)
    """

    def __init__(
        self,
        endpoint: str,
        ca_chain: Optional[str],
        username: str,
        password: str,
        service_name: str,
    ) -> None:
        """Build the client.

        Raises:
            ValueError: if `service_name` breaks Ranger's rule for service names. Every name that
                follows the rule can stand in a URL path without quoting.
        """
        if not valid_service_name(service_name):
            raise ValueError("service_name must be 1 to 255 letters, digits, '_' or '-'")
        self.service_name = service_name
        ranger = RangerClient(endpoint, (username, password))
        self._base_url = ranger.client_http.url
        self._session = ranger.session
        mount_timeout(self._session)
        self._ca_file: Optional[str] = None
        if ca_chain:
            descriptor, self._ca_file = tempfile.mkstemp(
                prefix="ranger-service-ca-", suffix=".pem"
            )
            with os.fdopen(descriptor, "w") as ca_file:
                ca_file.write(ca_chain)
            self._session.verify = self._ca_file

    def __enter__(self) -> "RangerServiceAdminClient":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the session and remove the CA file."""
        self._session.close()
        if self._ca_file:
            with contextlib.suppress(FileNotFoundError):
                os.remove(self._ca_file)
            self._ca_file = None

    def list_policies(self) -> List[Dict[str, Any]]:
        """Return every policy of the service.

        Ranger answers one page of policies at a time, so the client reads pages until one is
        shorter than the page size it asks for.
        """
        path = RangerClient.URI_POLICIES_IN_SERVICE.format(serviceName=self.service_name)
        policies: List[Dict[str, Any]] = []
        while True:
            params = {"startIndex": len(policies), "pageSize": _PAGE_SIZE}
            page = self._request("GET", path, params=params) or []
            policies.extend(page)
            if len(page) < _PAGE_SIZE:
                return policies

    def get_policy(self, name: str) -> Optional[Dict[str, Any]]:
        """Return the policy with this name, or None when the service has none.

        Raises:
            ValueError: if the name is empty, `.` or `..`.
        """
        return self._request("GET", self._policy_path(name), missing_ok=True)

    def create_policy(self, policy: Mapping[str, Any]) -> Dict[str, Any]:
        """Create a policy in the service and return it as Ranger stored it."""
        return self._request("POST", RangerClient.URI_POLICY, self._own(policy))

    def update_policy(self, policy: Mapping[str, Any]) -> Dict[str, Any]:
        """Replace the policy that has this policy's name, and return it as Ranger stored it.

        Raises:
            ValueError: if the policy belongs to another service or to a security zone, or its
                name is missing, empty, `.` or `..`.
        """
        own = self._own(policy)
        return self._request("PUT", self._policy_path(own.get("name")), own)

    def delete_policy(self, policy_id: int) -> None:
        """Delete a policy of the service; do nothing when it does not exist.

        Raises:
            ValueError: if the policy does not name this service, or belongs to a security zone.
        """
        path = RangerClient.URI_POLICY_BY_ID.format(id=int(policy_id))
        policy = self._request("GET", path, missing_ok=True)
        if policy is None:
            return
        service = policy.get("service")
        if service != self.service_name:
            raise ValueError(f"the policy belongs to service {service}, not {self.service_name}")
        self._own(policy)
        self._request("DELETE", path, missing_ok=True)

    def _policy_path(self, name: Any) -> str:
        # A URL path reads "." and ".." as steps between directories, so they cannot name a policy.
        if not isinstance(name, str) or name in ("", ".", ".."):
            raise ValueError("a policy name must be set and must not be '.' or '..'")
        return RangerClient.URI_POLICY_BY_NAME.format(
            serviceName=self.service_name, policyName=quote(name, safe="")
        )

    def _own(self, policy: Mapping[str, Any]) -> Dict[str, Any]:
        service = policy.get("service")
        if service and service != self.service_name:
            raise ValueError(f"the policy belongs to service {service}, not {self.service_name}")
        if policy.get("zoneName") not in (None, ""):
            raise ValueError("the admin client does not manage security zone policies")
        return {**policy, "service": self.service_name}

    def _request(
        self,
        method: str,
        path: str,
        payload: Optional[Mapping[str, Any]] = None,
        missing_ok: bool = False,
        params: Optional[Mapping[str, Any]] = None,
    ) -> Any:
        try:
            # requests prefers REQUESTS_CA_BUNDLE to the session's verify unless the request
            # passes verify itself.
            response = self._session.request(
                method,
                urljoin(self._base_url, path),
                params=params,
                json=payload,
                headers=_HEADERS,
                verify=self._session.verify,
            )
        except requests.RequestException as exc:
            raise RangerServiceAdminError(f"{method} {path}: cannot reach Ranger: {exc}") from exc
        status = response.status_code
        if status == 401:
            raise RangerServiceUnauthorizedError(f"{method} {path}: HTTP 401", status)
        if status == 403:
            raise RangerServiceForbiddenError(
                f"{method} {path}: HTTP 403: {_response_message(response)}", status
            )
        if status == 404 and missing_ok:
            return None
        if not response.ok:
            raise RangerServiceAdminError(
                f"{method} {path}: HTTP {status}: {_response_message(response)}", status
            )
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise RangerServiceAdminError(f"{method} {path}: the answer is not JSON") from None


def _response_message(response: requests.Response) -> str:
    try:
        return str(response.json().get("msgDesc") or response.text[:200])
    except (ValueError, AttributeError):
        return response.text[:200]
