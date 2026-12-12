"""Config flow to configure Eon Next."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    API_KEY_HELP_URL,
    CONF_API_KEY,
    CONF_BACKFILL_CHUNK_DAYS,
    CONF_BACKFILL_DELAY_SECONDS,
    CONF_BACKFILL_ENABLED,
    CONF_BACKFILL_LOOKBACK_DAYS,
    CONF_BACKFILL_REBUILD_STATISTICS,
    CONF_BACKFILL_REQUESTS_PER_RUN,
    CONF_BACKFILL_RUN_INTERVAL_MINUTES,
    CONF_REFRESH_TOKEN,
    CONF_SHOW_CARD,
    CONF_SHOW_PANEL,
    DEFAULT_BACKFILL_CHUNK_DAYS,
    DEFAULT_BACKFILL_DELAY_SECONDS,
    DEFAULT_BACKFILL_ENABLED,
    DEFAULT_BACKFILL_LOOKBACK_DAYS,
    DEFAULT_BACKFILL_REBUILD_STATISTICS,
    DEFAULT_BACKFILL_REQUESTS_PER_RUN,
    DEFAULT_BACKFILL_RUN_INTERVAL_MINUTES,
    DEFAULT_SHOW_CARD,
    DEFAULT_SHOW_PANEL,
    DOMAIN,
)
from .eonnext import EonNext, EonNextApiError, EonNextAuthError

_LOGGER = logging.getLogger(__name__)


_API_KEY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)
_ACCOUNT_BALANCE_SUFFIX = "__account_balance"


@dataclass(slots=True)
class _ValidatedKey:
    """Result of logging in with an API key."""

    api_key: str
    refresh_token: str
    account_numbers: list[str]

    @property
    def entry_data(self) -> dict[str, str]:
        """Return the config entry data to store."""
        return {
            CONF_API_KEY: self.api_key,
            CONF_REFRESH_TOKEN: self.refresh_token,
        }


class EonNextConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle Eon Next config flow."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> EonNextOptionsFlow:
        """Return options flow for this handler."""
        return EonNextOptionsFlow()

    async def _validate_api_key(
        self, api_key: str
    ) -> tuple[_ValidatedKey | None, dict[str, str]]:
        """Log in with the key and return the result plus any form errors."""
        api = EonNext()
        try:
            if not await api.login_with_api_key(api_key, initialise=False):
                return None, {"base": "invalid_auth"}
            account_numbers = await api.async_get_account_numbers()
            if not account_numbers:
                return None, {"base": "no_accounts"}
            return (
                _ValidatedKey(api_key, api.auth["refresh"]["token"], account_numbers),
                {},
            )
        except EonNextAuthError as err:
            _LOGGER.debug("API key validation was rejected: %s", err)
            return None, {"base": "invalid_auth"}
        except EonNextApiError as err:
            _LOGGER.debug("API error during API key validation: %s", err)
            return None, {"base": "cannot_connect"}
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("Unexpected error during authentication")
            return None, {"base": "unknown"}
        finally:
            await api.async_close()

    def _known_account_numbers(self, entry: ConfigEntry) -> set[str]:
        """Return the E.ON account numbers an existing entry is known to cover.

        Entries created with email/password use the email as their unique_id,
        so their accounts are recovered from the account balance entities.
        """
        known = {
            entity.unique_id.removesuffix(_ACCOUNT_BALANCE_SUFFIX)
            for entity in er.async_entries_for_config_entry(
                er.async_get(self.hass), entry.entry_id
            )
            if entity.unique_id.endswith(_ACCOUNT_BALANCE_SUFFIX)
        }
        if entry.unique_id and "@" not in entry.unique_id:
            known.add(entry.unique_id)
        return known

    def _accounts_in_use(
        self, account_numbers: list[str], exclude: ConfigEntry | None = None
    ) -> bool:
        """Return True if another entry already covers any of these accounts."""
        return any(
            self._known_account_numbers(entry).intersection(account_numbers)
            for entry in self._async_current_entries()
            if exclude is None or entry.entry_id != exclude.entry_id
        )

    def _show_api_key_form(self, step_id: str, errors: dict[str, str]):
        """Show the API key form."""
        return self.async_show_form(
            step_id=step_id,
            data_schema=_API_KEY_SCHEMA,
            errors=errors,
            description_placeholders={"help_url": API_KEY_HELP_URL},
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Invoked when a user initiates a flow via the user interface."""
        errors: dict[str, str] = {}

        if user_input is not None:
            validated, errors = await self._validate_api_key(
                user_input[CONF_API_KEY].strip()
            )
            if validated is not None:
                await self.async_set_unique_id(validated.account_numbers[0])
                self._abort_if_unique_id_configured()
                # One key can cover several accounts, and older entries are
                # not keyed by account number, so compare accounts as well.
                if self._accounts_in_use(validated.account_numbers):
                    return self.async_abort(reason="already_configured")

                return self.async_create_entry(
                    title="Eon Next", data=validated.entry_data
                )

        return self._show_api_key_form("user", errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]):
        """Handle initiation of re-auth flow."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ):
        """Handle confirmation of re-auth flow."""
        return await self._async_update_api_key(
            "reauth_confirm", self._get_reauth_entry(), user_input
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ):
        """Let the user replace the API key."""
        return await self._async_update_api_key(
            "reconfigure", self._get_reconfigure_entry(), user_input
        )

    async def _async_update_api_key(
        self,
        step_id: str,
        entry: ConfigEntry,
        user_input: dict[str, Any] | None,
    ):
        """Validate a replacement key and store it on an existing entry."""
        errors: dict[str, str] = {}

        if user_input is not None:
            validated, errors = await self._validate_api_key(
                user_input[CONF_API_KEY].strip()
            )
            if validated is not None:
                # Stay on the same account: rebinding the entry to another one
                # would mix two accounts' entities and statistics.
                accounts = set(validated.account_numbers)
                known = self._known_account_numbers(entry)
                if known and not known & accounts:
                    return self.async_abort(reason="account_mismatch")
                if self._accounts_in_use(validated.account_numbers, exclude=entry):
                    return self.async_abort(reason="already_configured")

                # Replace (not merge) the data so a legacy email and password
                # are dropped, and move email unique_ids to an account number.
                unique_id = (
                    entry.unique_id
                    if entry.unique_id in accounts
                    else validated.account_numbers[0]
                )
                return self.async_update_reload_and_abort(
                    entry, unique_id=unique_id, data=validated.entry_data
                )

        return self._show_api_key_form(step_id, errors)


class EonNextOptionsFlow(config_entries.OptionsFlow):
    """Handle Eon Next options."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        """Manage Eon Next options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        options = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SHOW_PANEL,
                        default=options.get(
                            CONF_SHOW_PANEL, DEFAULT_SHOW_PANEL
                        ),
                    ): bool,
                    vol.Required(
                        CONF_SHOW_CARD,
                        default=options.get(
                            CONF_SHOW_CARD, DEFAULT_SHOW_CARD
                        ),
                    ): bool,
                    vol.Required(
                        CONF_BACKFILL_ENABLED,
                        default=options.get(
                            CONF_BACKFILL_ENABLED, DEFAULT_BACKFILL_ENABLED
                        ),
                    ): bool,
                    vol.Required(
                        CONF_BACKFILL_REBUILD_STATISTICS,
                        default=options.get(
                            CONF_BACKFILL_REBUILD_STATISTICS,
                            DEFAULT_BACKFILL_REBUILD_STATISTICS,
                        ),
                    ): bool,
                    vol.Required(
                        CONF_BACKFILL_LOOKBACK_DAYS,
                        default=options.get(
                            CONF_BACKFILL_LOOKBACK_DAYS,
                            DEFAULT_BACKFILL_LOOKBACK_DAYS,
                        ),
                    ): vol.All(vol.Coerce(int), vol.Range(min=1, max=36500)),
                    vol.Required(
                        CONF_BACKFILL_CHUNK_DAYS,
                        default=options.get(
                            CONF_BACKFILL_CHUNK_DAYS,
                            DEFAULT_BACKFILL_CHUNK_DAYS,
                        ),
                    ): vol.All(vol.Coerce(int), vol.Range(min=1, max=31)),
                    vol.Required(
                        CONF_BACKFILL_REQUESTS_PER_RUN,
                        default=options.get(
                            CONF_BACKFILL_REQUESTS_PER_RUN,
                            DEFAULT_BACKFILL_REQUESTS_PER_RUN,
                        ),
                    ): vol.All(vol.Coerce(int), vol.Range(min=1, max=10)),
                    vol.Required(
                        CONF_BACKFILL_RUN_INTERVAL_MINUTES,
                        default=options.get(
                            CONF_BACKFILL_RUN_INTERVAL_MINUTES,
                            DEFAULT_BACKFILL_RUN_INTERVAL_MINUTES,
                        ),
                    ): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
                    vol.Required(
                        CONF_BACKFILL_DELAY_SECONDS,
                        default=options.get(
                            CONF_BACKFILL_DELAY_SECONDS,
                            DEFAULT_BACKFILL_DELAY_SECONDS,
                        ),
                    ): vol.All(vol.Coerce(int), vol.Range(min=0, max=3600)),
                }
            ),
        )
