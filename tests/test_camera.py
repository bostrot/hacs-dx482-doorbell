"""Camera entity."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from custom_components.dx482_doorbell import camera


async def test_reload_with_open_live_view(monkeypatch) -> None:
    """Reloading removes the session from the entry while a live view still uses it."""
    session = MagicMock(start_video=AsyncMock(), add_consumer=AsyncMock(return_value=(1234, "-i x")))
    entry = SimpleNamespace(entry_id="e", runtime_data=SimpleNamespace(session=session))
    entity = camera.DX482Camera.__new__(camera.DX482Camera)
    entity.hass = MagicMock()
    entity._entry = entry

    async def reload_meanwhile(*args) -> None:
        del entry.runtime_data

    monkeypatch.setattr(camera, "CameraMjpeg", MagicMock(return_value=AsyncMock()))
    monkeypatch.setattr(camera, "get_ffmpeg_manager", MagicMock())
    monkeypatch.setattr(camera, "async_aiohttp_proxy_stream", reload_meanwhile)
    await entity.handle_async_mjpeg_stream(MagicMock())
    session.remove_consumer.assert_called_once_with(1234)
