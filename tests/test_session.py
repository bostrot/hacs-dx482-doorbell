"""Commands on the proxy link: overlapping requests, hang-ups and missing pictures."""

from __future__ import annotations

import asyncio
import logging
import time

import pytest

from custom_components.dx482_doorbell import session as session_module
from custom_components.dx482_doorbell import vdp

from .conftest import ack


async def _started(coro) -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(coro)
    await asyncio.sleep(0)
    return task


async def test_two_video_requests_at_once(doorbell) -> None:
    """Both get their answer, although no picture arrives in between."""
    results = await asyncio.gather(
        doorbell.session.start_video(), doorbell.session.start_video(), return_exceptions=True
    )
    assert results == [None, None]
    assert doorbell.commands == [2, 2]
    assert len(doorbell.invites) == 1


async def test_second_video_request_uses_running_picture(doorbell) -> None:
    doorbell.send_picture = True
    await asyncio.gather(doorbell.session.start_video(), doorbell.session.start_video())
    assert doorbell.commands == [2]


async def test_two_unlocks_at_once(doorbell) -> None:
    results = await asyncio.gather(
        doorbell.session.unlock(1), doorbell.session.unlock(2), return_exceptions=True
    )
    assert results == [None, None]
    assert doorbell.commands == [1, 1]


async def test_unlock_does_not_wait_for_video(doorbell) -> None:
    await doorbell.session.ensure_call()
    doorbell.auto_ack = False
    video = await _started(doorbell.session.start_video())
    await doorbell.command_received.wait()
    doorbell.auto_ack = True
    await asyncio.wait_for(doorbell.session.unlock(1), 1)
    assert not video.done()
    doorbell.writer.write(ack(2))
    await video


async def test_timeout_leaves_nothing_behind(doorbell) -> None:
    session = doorbell.session
    await session.ensure_call()
    doorbell.auto_ack = False
    with pytest.raises(TimeoutError, match="sub=7"):
        await session._send_ctrl(vdp.ctrl_light(1), timeout=0.1)
    assert session._pending_acks == {}
    doorbell.auto_ack = True
    await session.light(1)


@pytest.mark.parametrize("action", ["start_video", "unlock"])
async def test_hangup_ends_the_wait_and_drops_the_queue(doorbell, action) -> None:
    """Nobody waits for the timeout and no waiting request starts a new call."""
    session = doorbell.session
    await session.ensure_call()
    doorbell.auto_ack = False
    first = await _started(getattr(session, action)())
    await doorbell.command_received.wait()
    second = await _started(getattr(session, action)())
    await session.hangup()
    results = await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), 1)
    assert [type(r) for r in results] == [ConnectionError, ConnectionError]
    assert len(doorbell.commands) == 1
    assert len(doorbell.invites) == 1
    assert not session.call_active


async def test_lost_link_ends_the_wait(doorbell) -> None:
    await doorbell.session.ensure_call()
    doorbell.auto_ack = False
    waiting = await _started(doorbell.session.start_video())
    await doorbell.command_received.wait()
    doorbell.writer.close()
    with pytest.raises(ConnectionError):
        await asyncio.wait_for(waiting, 1)


async def test_stopped_picture_is_requested_again(doorbell) -> None:
    session = doorbell.session
    doorbell.send_picture = True
    await session.start_video()
    assert session.video_active
    session._last_video_packet -= session_module.VIDEO_STALE
    await session.start_video()
    assert doorbell.commands == [2, 2]


async def test_stopped_picture_turns_video_off(doorbell) -> None:
    session = doorbell.session
    doorbell.send_picture = True
    await session.start_video()
    session._check_video()
    assert session.video_active
    session._last_video_packet -= session_module.VIDEO_STALE
    session._check_video()
    assert not session.video_active


async def test_stray_packet_does_not_count_as_picture(doorbell) -> None:
    """A packet that came before we asked for video must not skip the request."""
    await doorbell.session.ensure_call()
    doorbell.picture()
    await doorbell.session.start_video()
    assert doorbell.commands == [2]


async def test_missing_picture_is_logged_once(doorbell, caplog) -> None:
    session = doorbell.session
    await session.start_video()
    session._video_sent_at = time.monotonic() - session_module.VIDEO_FIRST_PACKET
    with caplog.at_level(logging.WARNING):
        session._check_video()
        session._check_video()
    assert caplog.text.count("sends no picture") == 1


async def test_missing_ack_with_picture_is_no_error(doorbell, monkeypatch) -> None:
    session = doorbell.session
    await session.ensure_call()

    async def no_ack(*_args) -> bytes:
        doorbell.picture()
        raise TimeoutError

    monkeypatch.setattr(session, "_send_ctrl", no_ack)
    await session.start_video()


async def test_auto_video_places_no_call(doorbell) -> None:
    """The ring is already over: starting video for it must not call the doorbell."""
    session = doorbell.session
    session.auto_answer = True
    doorbell.ring("over")
    doorbell.cancel_ring("over")
    await asyncio.sleep(0.05)
    doorbell.log_in()
    await asyncio.sleep(0.1)
    assert doorbell.invites == []
    assert doorbell.commands == []


async def test_answered_ring_starts_video_without_sip_ack(doorbell) -> None:
    """The ring call is up once the doorbell logs in, even if its SIP ACK got lost."""
    session = doorbell.session
    session.auto_answer = True
    doorbell.transport.sendto(
        b"INVITE sip:6e0000000000@127.0.0.1 SIP/2.0\r\n"
        b"From: <sip:640000000000@127.0.0.1>;tag=1\r\nTo: <sip:6e0000000000@127.0.0.1>\r\n"
        b"Call-ID: ring\r\nCSeq: 1 INVITE\r\n\r\n",
        ("127.0.0.1", session.sip_port),
    )
    await asyncio.sleep(0.05)
    doorbell._spawn(doorbell.link())
    await asyncio.wait_for(doorbell.command_received.wait(), 1)
    assert doorbell.commands == [2]
    assert doorbell.invites == []


async def test_call_goes_to_the_configured_port(doorbell) -> None:
    await doorbell.session.ensure_call()
    assert f":{doorbell.port} SIP/2.0" in doorbell.invites[0].splitlines()[0]


def test_two_acks_in_one_read() -> None:
    first = bytes.fromhex("1110ffff010001000000")
    second = bytes.fromhex("1110000002000000313030300000")
    assert vdp.split_frames(first + second) == [first, second]
    assert vdp.split_frames(second + first) == [second, first]
