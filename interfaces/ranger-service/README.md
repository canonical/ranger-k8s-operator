# ranger-service-interface

Provider and requirer classes for the `ranger_service` interface of `ranger-k8s`. A charm that
runs an Apache Ranger plugin relates to `ranger-k8s` through this interface. It gets a Ranger
service of its own, a user that can download the service's policies, and the address and CA chain
of Ranger Admin.

## Install

Add the package to the charm's dependencies, pinned to a commit of this repository:

```
ranger-service-interface @ git+https://github.com/canonical/ranger-k8s-operator@<commit>#subdirectory=interfaces/ranger-service
```

The build fetches the package with git, so add `git` to the `build-packages` of the charm's part
in `charmcraft.yaml`. `ranger-k8s` itself depends on the package by path.

## Use

```py
from ranger_service_interface import RangerServiceRequest, RangerServiceRequirer
```

The package docstring, in `src/ranger_service_interface/__init__.py`, describes every field of the
request and the answer and shows a consumer charm.

## Test

From the root of the repository, run the unit tests under pydantic 1 and pydantic 2:

```
tox -e interface-pydantic1,interface-pydantic2
```
