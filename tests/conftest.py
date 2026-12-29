"""Shared fixtures: a fake doorbell on loopback, driven by the real session code."""

from __future__ import annotations

import asyncio
import re
import socket
import struct

import pytest

from custom_components.dx482_doorbell.session import DX482Session

HOST = "127.0.0.1"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load the integration from this repository."""


def free_port(kind: int) -> int:
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def ack(sub: int, payload: bytes = b"\x00\x00") -> bytes:
    return b"\x11\x10\x00\x00" + struct.pack("<H", sub) + payload


class FakeDoorbell(asyncio.DatagramProtocol):
    """Answers the call, logs in to the proxy and records every command it gets."""

    def __init__(self) -> None:
        self.session: DX482Session | None = None
        self.events: list[str] = []
        self.received: list[str] = []
        self.invites: list[str] = []
        self.commands: list[int] = []
        self.command_received = asyncio.Event()
        self.answer_calls = True
        self.auto_ack = True
        self.ack_delay = 0.05
        self.send_picture = False
        self.writer: asyncio.StreamWriter | None = None
        self.port = 0
        self._tasks: set[asyncio.Task] = set()

    async def listen(self) -> None:
        self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: self, local_addr=(HOST, 0)
        )
        self.port = self.transport.get_extra_info("sockname")[1]

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def datagram_received(self, data: bytes, addr) -> None:
        text = data.decode()
        self.received.append(text)
        if not text.startswith("INVITE"):
            return
        self.invites.append(text)
        if not self.answer_calls:
            return
        keep = [
            line for line in text.split("\r\n")
            if re.match(r"(Via|From|To|Call-ID|CSeq):", line)
        ]
        self.transport.sendto(("SIP/2.0 200 OK\r\n" + "\r\n".join(keep) + "\r\n\r\n").encode(), addr)
        self._spawn(self.link())

    async def link(self) -> None:
        reader, writer = await asyncio.open_connection(HOST, self.session.proxy_port)
        self.writer = writer
        writer.write(b"\x02\x10\x00\x00" + bytes(80))
        await reader.readexactly(90)
        while chunk := await reader.read(4096):
            # Several commands can share one read; each starts with the same header.
            for part in chunk.split(b"\x10\x10\x01\x00")[1:]:
                sub = int.from_bytes(part[:2], "little")
                self.commands.append(sub)
                self.command_received.set()
                if self.auto_ack:
                    self._spawn(self._answer(sub, writer))

    def ring(self, call_id: str = "ring-1") -> None:
        """Press the button: the doorbell calls us. It never confirms our answer with an ACK."""
        self._to_session("INVITE", call_id)

    def cancel_ring(self, call_id: str = "ring-1") -> None:
        self._to_session("CANCEL", call_id)

    def bye(self, call_id: str) -> None:
        self._to_session("BYE", call_id)

    def _to_session(self, method: str, call_id: str) -> None:
        self.transport.sendto(
            (
                f"{method} sip:6e0000000000@{HOST} SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP {HOST}:{self.port};branch=z9hG4bK{call_id}\r\n"
                f"From: <sip:640000000000@{HOST}>;tag=1\r\nTo: <sip:6e0000000000@{HOST}>\r\n"
                f"Call-ID: {call_id}\r\nCSeq: 1 {method}\r\n\r\n"
            ).encode(),
            (HOST, self.session.sip_port),
        )

    def log_in(self) -> None:
        """Open the proxy link; a doorbell with an open link replaces it."""
        self._spawn(self.link())

    @property
    def last_call_id(self) -> str:
        return re.search(r"^Call-ID: (.*?)\r?$", self.invites[-1], re.M)[1]

    async def _answer(self, sub: int, writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(self.ack_delay)
        writer.write(ack(sub))
        if sub == 2 and self.send_picture:
            self.picture()

    def picture(self) -> None:
        """One RTP packet with a (meaningless) H.264 slice."""
        self.session._on_rtp("video", bytes(12) + b"\x41\x00", (HOST, 1))

    async def close(self) -> None:
        self.transport.close()
        if self.writer:
            self.writer.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


@pytest.fixture
async def doorbell(socket_enabled):
    """A running session connected to a fake doorbell."""
    fake = FakeDoorbell()
    await fake.listen()
    session = DX482Session(
        local_ip=HOST,
        device_ip=HOST,
        device_user="640000000000",
        phone_user="6e0000000000",
        mon_code="0x34",
        sip_port=free_port(socket.SOCK_DGRAM),
        proxy_port=free_port(socket.SOCK_STREAM),
        audio_port=free_port(socket.SOCK_DGRAM),
        video_port=free_port(socket.SOCK_DGRAM),
        device_sip_port=fake.port,
        auto_answer=True,
        on_event=lambda event, data: fake.events.append(event),
    )
    fake.session = session
    await session.start()
    yield fake
    await session.stop()
    await fake.close()
