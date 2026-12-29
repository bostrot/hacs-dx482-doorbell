"""A ring brings a picture, whatever order the doorbell's messages arrive in.

Seen on a DX482. Good order: INVITE, proxy login, status frame, video about 2 s after the ring.
Bad order (slow Wi-Fi): proxy login, INVITE 0.2 s later, status frame. In both cases the doorbell
never confirms our 200 OK with an ACK and gives up with CANCEL after 20 s.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from custom_components.dx482_doorbell import session as session_module


async def until(condition, timeout: float = 2) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.fixture
def quick(monkeypatch):
    """The real waiting times, shortened."""
    for name, value in (("RING_LOGIN_WAIT", 0.5), ("RING_PICTURE_WAIT", 0.2), ("RING_ACK_WAIT", 0.3)):
        monkeypatch.setattr(session_module, name, value, raising=False)


async def test_call_before_login(doorbell) -> None:
    doorbell.send_picture = True
    doorbell.ring()
    await until(lambda: "ring" in doorbell.events)
    doorbell.log_in()
    await until(lambda: doorbell.session.video_active)
    assert doorbell.commands == [2]
    assert doorbell.invites == []


async def test_login_before_call(doorbell) -> None:
    doorbell.send_picture = True
    doorbell.log_in()
    await until(lambda: doorbell.session.proxy_logged_in)
    doorbell.ring()
    await until(lambda: doorbell.session.video_active)
    assert doorbell.commands == [2]
    assert doorbell.invites == []


@pytest.mark.parametrize("login_first", [True, False])
@pytest.mark.parametrize("action", ["unlock", "start_video"])
async def test_early_request_uses_the_ring_call(doorbell, login_first, action) -> None:
    """A request right after the ring neither hangs up nor calls back."""
    if login_first:
        doorbell.log_in()
        await until(lambda: doorbell.session.proxy_logged_in)
    doorbell.ring()
    await until(lambda: "ring" in doorbell.events)
    request = asyncio.create_task(getattr(doorbell.session, action)())
    await asyncio.sleep(0.05)
    if not login_first:
        doorbell.log_in()
    await asyncio.wait_for(request, 2)
    assert doorbell.invites == []
    assert not any(m.startswith("BYE") for m in doorbell.received)


async def test_repeated_call_is_one_ring(doorbell) -> None:
    """UDP repeats the INVITE when our answer is slow or lost: same answer, no second ring."""
    doorbell.ring()
    doorbell.ring()
    await until(lambda: sum("200 OK" in m for m in doorbell.received) == 2)
    assert doorbell.events.count("ring") == 1
    answers = [m for m in doorbell.received if "200 OK" in m]
    assert answers[0] == answers[1]


async def test_second_press_while_first_is_answered(doorbell) -> None:
    doorbell.send_picture = True
    doorbell.ring("ring-1")
    doorbell.ring("ring-2")
    doorbell.cancel_ring("ring-1")
    await until(lambda: doorbell.events.count("ring") == 2)
    await asyncio.sleep(0.05)
    doorbell.log_in()
    await until(lambda: doorbell.session.video_active)
    assert doorbell.invites == []


@pytest.mark.parametrize("order", ["bye-ring-login", "ring-bye-login", "ring-login-bye", "login-ring-bye", "login-bye-ring"])
async def test_ring_during_live_view(doorbell, order) -> None:
    """The doorbell ends the live view's call for the ring; the messages may cross."""
    doorbell.send_picture = True
    await doorbell.session.start_video()
    live = doorbell.last_call_id
    doorbell.commands.clear()
    for step in order.split("-"):
        if step == "ring":
            doorbell.ring()
        elif step == "bye":
            doorbell.bye(live)
        else:
            doorbell.log_in()
        await asyncio.sleep(0.1)
    await until(lambda: 2 in doorbell.commands and doorbell.session.video_active)
    assert doorbell.events.count("ring") == 1
    assert len(doorbell.invites) == 1


async def test_ring_crosses_our_own_call(doorbell) -> None:
    """Somebody opens the live view in the moment of the ring: use the ring's call."""
    doorbell.send_picture = True
    doorbell.answer_calls = False
    request = asyncio.create_task(doorbell.session.start_video())
    await until(lambda: doorbell.invites)
    doorbell.ring()
    await asyncio.sleep(0.05)
    doorbell.log_in()
    await asyncio.wait_for(request, 2)
    assert doorbell.session.video_active
    assert len(doorbell.invites) == 1


async def test_old_bye_does_not_end_a_new_call(doorbell) -> None:
    await doorbell.session.ensure_call()
    doorbell.bye("some-earlier-call")
    await asyncio.sleep(0.05)
    assert doorbell.session.call_active
    assert doorbell.session.proxy_logged_in


async def test_missing_picture_is_requested_once_more(doorbell, quick, caplog) -> None:
    doorbell.ring()
    await until(lambda: "ring" in doorbell.events)
    doorbell.log_in()
    await until(lambda: "Ring without a picture" in caplog.text)
    assert doorbell.commands == [2, 2]
    assert "no video packets" in caplog.text


async def test_second_try_brings_the_picture(doorbell, quick, caplog) -> None:
    doorbell.auto_ack = False
    doorbell.ring()
    await until(lambda: "ring" in doorbell.events)
    doorbell.log_in()
    await doorbell.command_received.wait()
    doorbell.auto_ack = doorbell.send_picture = True
    await until(lambda: doorbell.session.video_active)
    await asyncio.sleep(0.3)
    assert "Ring without a picture" not in caplog.text


async def test_ring_without_login_is_logged(doorbell, quick, caplog) -> None:
    with caplog.at_level(logging.WARNING):
        doorbell.ring()
        await until(lambda: "Ring without a picture" in caplog.text)
    assert "did not open its media link" in caplog.text


async def test_ring_event_does_not_wait(doorbell) -> None:
    """The event is out before any answer, login or picture."""
    doorbell.session._sip_send = lambda data, addr: doorbell.events.append(data.split(b"\r\n")[0].decode())
    doorbell.ring()
    await until(lambda: "ring" in doorbell.events)
    assert doorbell.events.index("ring") < doorbell.events.index("SIP/2.0 200 OK")
    assert not doorbell.session.proxy_logged_in


async def test_no_answer_when_auto_answer_is_off(doorbell) -> None:
    doorbell.session.auto_answer = False
    doorbell.log_in()
    await until(lambda: doorbell.session.proxy_logged_in)
    doorbell.ring()
    await until(lambda: "ring" in doorbell.events)
    await asyncio.sleep(0.1)
    assert doorbell.commands == []
    assert not any("200 OK" in m for m in doorbell.received)


async def test_link_that_drops_during_the_ring(doorbell) -> None:
    """Seen on a slow link: the doorbell closes its media link and opens a new one."""
    doorbell.auto_ack = False
    doorbell.ring()
    await until(lambda: "ring" in doorbell.events)
    doorbell.log_in()
    await doorbell.command_received.wait()
    doorbell.writer.close()
    await until(lambda: not doorbell.session.proxy_logged_in)
    doorbell.auto_ack = doorbell.send_picture = True
    doorbell.log_in()
    await until(lambda: doorbell.session.video_active)
