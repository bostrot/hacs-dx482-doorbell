"""The doorbell's own SIP port in setup, options and existing entries."""

from __future__ import annotations

import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dx482_doorbell import async_setup_entry, config_flow
from custom_components.dx482_doorbell.const import CONF_DEVICE_SIP_PORT, DOMAIN

SETUP = {
    "host": "192.0.2.10",
    "local_ip": "192.0.2.20",
    "device_account": "640000000000",
    "phone_account": "6e0000000000",
    "mon_code": "0x34",
}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """The setup form probes local ports; do not touch real ones."""
    fake = SimpleNamespace(**{k: getattr(socket, k) for k in dir(socket) if k.isupper()}, socket=MagicMock())
    fake.socket.return_value.getsockname.return_value = ("192.0.2.20", 1)
    monkeypatch.setattr(config_flow, "socket", fake)


@pytest.fixture(autouse=True)
def no_setup():
    with (
        patch("homeassistant.config_entries.ConfigEntries.async_setup", return_value=True),
        patch("homeassistant.setup.async_process_deps_reqs", AsyncMock()),
        patch("homeassistant.config_entries.async_process_deps_reqs", AsyncMock()),
    ):
        yield


async def _submit_setup(hass, data):
    form = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert form["type"] is FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(form["flow_id"], data)


@pytest.mark.parametrize(("given", "stored"), [({}, 5069), ({CONF_DEVICE_SIP_PORT: 5068}, 5068)])
async def test_setup_stores_port(hass, given, stored) -> None:
    result = await _submit_setup(hass, SETUP | given)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE_SIP_PORT] == stored


@pytest.mark.parametrize("port", [0, -1, 65536, "abc"])
async def test_invalid_port_is_refused(hass, port) -> None:
    with pytest.raises(InvalidData):
        await _submit_setup(hass, SETUP | {CONF_DEVICE_SIP_PORT: port})

    entry = MockConfigEntry(domain=DOMAIN, version=2, data=SETUP)
    entry.add_to_hass(hass)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(form["flow_id"], {CONF_DEVICE_SIP_PORT: port})


async def test_options_change_port_of_existing_entry(hass) -> None:
    entry = MockConfigEntry(domain=DOMAIN, version=2, data=SETUP)
    entry.add_to_hass(hass)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    default = next(k.default() for k in form["data_schema"].schema if k == CONF_DEVICE_SIP_PORT)
    assert default == 5069
    await hass.config_entries.options.async_configure(form["flow_id"], {CONF_DEVICE_SIP_PORT: 5068})
    assert entry.options[CONF_DEVICE_SIP_PORT] == 5068
    assert entry.data == SETUP


@pytest.mark.parametrize(
    ("data", "options", "used"),
    [
        ({}, {}, 5069),  # entry from before the setting existed
        ({CONF_DEVICE_SIP_PORT: 5068}, {}, 5068),
        ({CONF_DEVICE_SIP_PORT: 5069}, {CONF_DEVICE_SIP_PORT: 5070}, 5070),
    ],
)
async def test_port_reaches_the_session(hass, data, options, used) -> None:
    entry = MockConfigEntry(domain=DOMAIN, version=2, data=SETUP | data, options=options)
    entry.add_to_hass(hass)
    base = "custom_components.dx482_doorbell"
    with (
        patch(f"{base}._install_sounds"),
        patch(f"{base}.DX482Session") as session,
        patch(f"{base}.DeviceConfig") as device_config,
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
    ):
        session.return_value.start = AsyncMock()
        device_config.return_value.async_refresh = AsyncMock()
        assert await async_setup_entry(hass, entry)
    assert session.call_args.kwargs["device_sip_port"] == used
