# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""Test charms and fixtures that the unit tests of the package share."""

import pytest
from helpers import ENDPOINT
from ops import CharmBase
from ops.testing import Context
from ranger_service_interface import RangerServiceProvider, RangerServiceRequirer


class ConsumerCharm(CharmBase):
    def __init__(self, framework):
        super().__init__(framework)
        self.ranger_service = RangerServiceRequirer(self)


class ProviderCharm(CharmBase):
    def __init__(self, framework):
        super().__init__(framework)
        self.ranger_service = RangerServiceProvider(self)


@pytest.fixture
def consumer_ctx():
    meta = {
        "name": "consumer",
        "requires": {ENDPOINT: {"interface": "ranger_service", "limit": 1}},
    }
    return Context(ConsumerCharm, meta=meta)


@pytest.fixture
def provider_ctx():
    meta = {"name": "ranger", "provides": {ENDPOINT: {"interface": "ranger_service"}}}
    return Context(ProviderCharm, meta=meta)
