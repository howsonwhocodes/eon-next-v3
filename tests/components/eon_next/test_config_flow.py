"""Config-flow tests: first login, duplicate abort, and re-auth.

These cover the most security-sensitive paths (initial login and re-auth),
which previously had no test coverage (spec 07, finding 7.1).
"""

from __future__ import annotations

from collections.abc import Generator
import logging
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import recorder as recorder_helper
from homeassistant.setup import async_setup_component

from custom_components.eon_next.const import (
    CONF_API_KEY,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)
from custom_components.eon_next.eonnext import EonNextApiError, EonNextAuthError


@pytest.fixture(autouse=True)
def _quiet_sqlalchemy_engine_logs() -> Generator[None, None, None]:
    """Keep recorder-backed flow tests from flooding output with SQL logs."""
    logger = logging.getLogger("sqlalchemy.engine")
    previous_level = logger.level
    logger.setLevel(logging.WARNING)
    try:
        yield
    finally:
        logger.setLevel(previous_level)


@pytest.fixture(autouse=True)
def _mock_entry_lifecycle() -> Generator[None, None, None]:
    """These tests exercise the config flow itself, not entry setup.

    Creating (or re-auth reloading) an entry would otherwise run the real
    ``async_setup_entry``, which performs a refresh-token login and opens a
    real socket - rejected by the test harness. Mock the entry lifecycle so
    the flow assertions run without touching the network.
    """
    with (
        patch("custom_components.eon_next.async_setup_entry", return_value=True),
        patch("custom_components.eon_next.async_unload_entry", return_value=True),
    ):
        yield


class _FakeFlowApi:
    """Stand-in for EonNext used inside the config flow's key check."""

    def __init__(
        self,
        *,
        success: bool = True,
        token: str = "new-refresh-token",
        accounts: list[str] | None = None,
        raises: Exception | None = None,
        accounts_raises: Exception | None = None,
    ) -> None:
        self._success = success
        self._raises = raises
        self._accounts = ["A-1"] if accounts is None else accounts
        self._accounts_raises = accounts_raises
        self.auth: dict[str, Any] = {"refresh": {"token": token}}
        self.keys: list[str] = []
        self.closed = False

    async def login_with_api_key(self, api_key: str, initialise: bool = True) -> bool:
        assert initialise is False
        self.keys.append(api_key)
        if self._raises is not None:
            raise self._raises
        return self._success

    async def async_get_account_numbers(self) -> list[str]:
        if self._accounts_raises is not None:
            raise self._accounts_raises
        return self._accounts

    async def async_close(self) -> None:
        self.closed = True


def _patch_api(fake: _FakeFlowApi):
    return patch(
        "custom_components.eon_next.config_flow.EonNext", return_value=fake
    )


async def _ensure_recorder(hass: HomeAssistant) -> None:
    """The eon_next integration depends on recorder; a flow init loads it."""
    if "recorder" in hass.config.components:
        return
    recorder_helper.async_initialize_recorder(hass)
    with patch("homeassistant.components.recorder.ALLOW_IN_MEMORY_DB", True):
        assert await async_setup_component(
            hass,
            "recorder",
            {"recorder": {"db_url": "sqlite://", "commit_interval": 0}},
        )
    await hass.async_block_till_done()
    await hass.data[recorder_helper.DATA_RECORDER].db_connected


def _legacy_entry(hass: HomeAssistant, *, account: str | None = None) -> MockConfigEntry:
    """Add an email/password entry, optionally with its balance entity."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user@example.com",
        data={
            "email": "user@example.com",
            "password": "old",
            CONF_REFRESH_TOKEN: "old-rt",
        },
    )
    entry.add_to_hass(hass)
    if account is not None:
        er.async_get(hass).async_get_or_create(
            "sensor", DOMAIN, f"{account}__account_balance", config_entry=entry
        )
    return entry


async def _submit_user(hass: HomeAssistant, fake: _FakeFlowApi) -> Any:
    await _ensure_recorder(hass)
    with _patch_api(fake):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        assert result["type"] == FlowResultType.FORM
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "  sk_live_new  "}
        )


async def _submit_update(
    hass: HomeAssistant, entry: MockConfigEntry, source: str, fake: _FakeFlowApi
) -> Any:
    await _ensure_recorder(hass)
    with _patch_api(fake):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": source, "entry_id": entry.entry_id},
            data=entry.data if source == SOURCE_REAUTH else None,
        )
        assert result["type"] == FlowResultType.FORM
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "sk_live_new"}
        )
        await hass.async_block_till_done()
        return result


@pytest.mark.asyncio
async def test_user_flow_creates_entry(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """A valid key creates an entry keyed by account number."""
    del enable_custom_integrations
    fake = _FakeFlowApi(token="rt-1", accounts=["A-1", "A-2"])
    result = await _submit_user(hass, fake)

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_API_KEY: "sk_live_new", CONF_REFRESH_TOKEN: "rt-1"}
    assert result["result"].unique_id == "A-1"
    assert fake.keys == ["sk_live_new"]
    assert fake.closed is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fake", "error"),
    [
        (_FakeFlowApi(success=False), "invalid_auth"),
        (_FakeFlowApi(accounts_raises=EonNextAuthError("no")), "invalid_auth"),
        (_FakeFlowApi(raises=EonNextApiError("boom")), "cannot_connect"),
        (_FakeFlowApi(accounts_raises=EonNextApiError("boom")), "cannot_connect"),
        (_FakeFlowApi(accounts=[]), "no_accounts"),
        (_FakeFlowApi(raises=RuntimeError("boom")), "unknown"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    fake: _FakeFlowApi,
    error: str,
) -> None:
    """Failures keep the form open with a matching error."""
    del enable_custom_integrations
    result = await _submit_user(hass, fake)

    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert fake.closed is True


@pytest.mark.asyncio
async def test_user_flow_duplicate_aborts(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """Any overlap with an existing entry's accounts aborts."""
    del enable_custom_integrations
    MockConfigEntry(
        domain=DOMAIN, unique_id="A-2", data={CONF_API_KEY: "x"}
    ).add_to_hass(hass)

    result = await _submit_user(hass, _FakeFlowApi(accounts=["A-1", "A-2"]))

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.asyncio
async def test_user_flow_aborts_for_unmigrated_legacy_entry(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """Adding an account still held by an email-based entry aborts."""
    del enable_custom_integrations
    _legacy_entry(hass, account="A-1")

    result = await _submit_user(hass, _FakeFlowApi())

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.asyncio
@pytest.mark.parametrize("account", ["A-1", None])
async def test_reauth_migrates_legacy_entry(
    hass: HomeAssistant, enable_custom_integrations: None, account: str | None
) -> None:
    """Re-auth stores the key, drops the password and re-keys the entry."""
    del enable_custom_integrations
    entry = _legacy_entry(hass, account=account)

    result = await _submit_update(
        hass, entry, SOURCE_REAUTH, _FakeFlowApi(token="fresh-rt")
    )

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert dict(entry.data) == {
        CONF_API_KEY: "sk_live_new",
        CONF_REFRESH_TOKEN: "fresh-rt",
    }
    assert entry.unique_id == "A-1"


@pytest.mark.asyncio
async def test_reauth_rejects_different_account(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """A key from another account leaves the entry untouched."""
    del enable_custom_integrations
    entry = _legacy_entry(hass, account="A-1")

    result = await _submit_update(
        hass, entry, SOURCE_REAUTH, _FakeFlowApi(accounts=["B-1"])
    )

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "account_mismatch"
    assert entry.data["password"] == "old"
    assert entry.unique_id == "user@example.com"


@pytest.mark.asyncio
async def test_reauth_rejects_account_owned_by_another_entry(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """Two entries must not end up covering the same account."""
    del enable_custom_integrations
    MockConfigEntry(
        domain=DOMAIN, unique_id="A-1", data={CONF_API_KEY: "x"}
    ).add_to_hass(hass)
    entry = _legacy_entry(hass)

    result = await _submit_update(hass, entry, SOURCE_REAUTH, _FakeFlowApi())

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.unique_id == "user@example.com"


@pytest.mark.asyncio
async def test_reconfigure_replaces_key_and_keeps_unique_id(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """A new account sorting first must not change the entry's unique_id."""
    del enable_custom_integrations
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="A-2", data={CONF_API_KEY: "sk_live_old"}
    )
    entry.add_to_hass(hass)

    result = await _submit_update(
        hass, entry, SOURCE_RECONFIGURE, _FakeFlowApi(accounts=["A-1", "A-2"])
    )

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_API_KEY] == "sk_live_new"
    assert entry.unique_id == "A-2"
