"""Phase B transport: the gateway publishes to NATS JetStream, devices pull from their consumers.

The gateway's HTTP server is threaded and synchronous, so `NatsPublisher` runs its own asyncio loop
in a background thread and offers a plain `publish(envelope)` like the ntfy publisher.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import Callable, Protocol

import nats
from nats.js import api
from nats.js.errors import NotFoundError

from crossmess.envelope import Envelope
from crossmess.nats_setup import (
    STREAM,
    Device,
    Devices,
    all_channels,
    channel_of,
    device_consumer,
    fan_subject,
    inbox_prefix,
    queue_consumer,
    queue_subject,
    subject_for,
)
from crossmess.ntfy import PublishFailed, envelope_bytes

log = logging.getLogger("crossmess.nats")

ACK_WAIT_S = 60
MAX_DELIVER = 5


def stream_config(max_age_s: int) -> api.StreamConfig:
    return api.StreamConfig(
        name=STREAM,
        subjects=["cm.fan.*", "cm.q.*"],
        retention=api.RetentionPolicy.LIMITS,
        storage=api.StorageType.FILE,
        max_age=float(max_age_s),
        duplicate_window=600.0,  # a resubmitted envelope id within 10 minutes is stored once
        max_msg_size=128 * 1024,
        discard=api.DiscardPolicy.OLD,
    )


def device_consumer_config(device: Device) -> api.ConsumerConfig:
    return api.ConsumerConfig(
        name=device_consumer(device.name),
        durable_name=device_consumer(device.name),
        description=f"fanout for device {device.name}",
        filter_subjects=[fan_subject(c) for c in device.channels],
        deliver_policy=api.DeliverPolicy.NEW,
        ack_policy=api.AckPolicy.EXPLICIT,
        ack_wait=float(ACK_WAIT_S),
        max_deliver=MAX_DELIVER,
    )


def queue_consumer_config(channel: str) -> api.ConsumerConfig:
    return api.ConsumerConfig(
        name=queue_consumer(channel),
        durable_name=queue_consumer(channel),
        description=f"queue for channel {channel}: one device claims each message",
        filter_subject=queue_subject(channel),
        deliver_policy=api.DeliverPolicy.NEW,
        ack_policy=api.AckPolicy.EXPLICIT,
        ack_wait=float(ACK_WAIT_S),
        max_deliver=MAX_DELIVER,
    )


async def ensure_topology(js, devices: dict[str, Device], max_age_s: int) -> None:
    """Make the stream and consumers match devices.json: create, update, and delete what's gone."""
    config = stream_config(max_age_s)
    try:
        await js.stream_info(STREAM)
        await js.update_stream(config)
    except NotFoundError:
        await js.add_stream(config)

    wanted = {device_consumer(d.name): device_consumer_config(d) for d in devices.values()}
    wanted.update({queue_consumer(c): queue_consumer_config(c) for c in all_channels(devices)})
    existing = {info.name for info in await js.consumers_info(STREAM)}
    for name, consumer in wanted.items():
        await js.add_consumer(STREAM, consumer)
    for name in existing - set(wanted):
        if name.startswith(("dev-", "q-")):
            await js.delete_consumer(STREAM, name)
            log.info("removed consumer %s", name)


class NatsPublisher:
    """publish(envelope) for the gateway; keeps the topology in step with devices.json."""

    def __init__(self, url: str, seed_path: Path, devices_path: Path, *, max_age_s: int = 86400,
                 timeout: float = 5.0):
        self.url = url
        self.seed = seed_path.read_text(encoding="utf-8").strip()
        self.devices = Devices(devices_path)
        self.devices_path = devices_path
        self.max_age_s = max_age_s
        self.timeout = timeout
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="nats", daemon=True)
        self._nc = None
        self._js = None
        self._devices_mtime: float | None = None

    def start(self) -> "NatsPublisher":
        self._thread.start()
        self._run(self._connect(), self.timeout * 3)
        return self

    def close(self) -> None:
        if self._nc is not None:
            try:
                self._run(self._nc.drain(), self.timeout)
            except Exception:  # noqa: BLE001 - closing anyway
                pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)

    def __call__(self, envelope: Envelope) -> None:
        try:
            self._run(self._publish(envelope), self.timeout * 2)
        except PublishFailed:
            raise
        except Exception as error:  # noqa: BLE001 - every broker failure is a 502 to the sender
            raise PublishFailed(f"NATS: {error.__class__.__name__}: {error}") from None

    def _run(self, coroutine, timeout: float):
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result(timeout)

    async def _connect(self) -> None:
        async def on_error(error):
            log.warning("NATS: %s", error)

        self._nc = await nats.connect(self.url, nkeys_seed_str=self.seed, name="crossmess-gateway",
                                      max_reconnect_attempts=-1, reconnect_time_wait=2,
                                      error_cb=on_error, connect_timeout=self.timeout)
        self._js = self._nc.jetstream(timeout=self.timeout)
        await self._sync_topology()

    async def _sync_topology(self) -> None:
        try:
            mtime = self.devices_path.stat().st_mtime
        except FileNotFoundError:
            mtime = 0.0
        if mtime == self._devices_mtime:
            return
        await ensure_topology(self._js, self.devices.records(), self.max_age_s)
        self._devices_mtime = mtime
        log.info("NATS topology in step with %s", self.devices_path)

    async def _publish(self, envelope: Envelope) -> None:
        await self._sync_topology()  # cheap: one stat() unless devices.json changed
        await self._js.publish(subject_for(envelope.channel, envelope.mode), envelope_bytes(envelope),
                               stream=STREAM, headers={"Nats-Msg-Id": envelope.id})


# --- Device side ----------------------------------------------------------------------------------

class Outcome(Protocol):
    result: str
    reason: str


def disposition(kind: str, outcome: Outcome) -> str:
    """What to tell JetStream about a message this device handled: ack, nak (send again) or term.

    Fanout: one copy per device, so anything but a failure to act is final. Queue: one device should
    act on it, so a message this device didn't act on goes back for another device; one that no
    device could accept (bad signature, expired, rejected by screening) is dropped. A queue message
    can come back to the device that passed on it; that device then sees a replay and passes it on
    again rather than dropping it.
    """
    if outcome.result == "failed":
        return "nak"
    if outcome.result in ("invalid", "rejected"):
        if kind == "queue" and "already delivered" in outcome.reason:
            return "nak"
        return "term"
    if kind == "queue" and outcome.result != "done":
        return "nak"
    return "ack"


async def run_device(url: str, name: str, seed: str, channels: list[str], handle: Callable[[str, str], Outcome],
                     stop: asyncio.Event, *, fetch_wait: float = 20.0) -> None:
    """Pull from this device's fanout consumer and the queue consumers of `channels` until `stop`.

    `handle(channel, text)` is DeviceAgent.handle; `disposition` turns its outcome into ack/nak/term.
    """
    loop = asyncio.get_running_loop()

    async def on_error(error):
        log.warning("NATS: %s", error)

    nc = await nats.connect(url, nkeys_seed_str=seed, name=f"crossmess-device-{name}",
                            inbox_prefix=inbox_prefix(name), max_reconnect_attempts=-1,
                            reconnect_time_wait=2, error_cb=on_error)
    js = nc.jetstream()
    prefix = (inbox_prefix(name) + ".").encode()
    consumers = [("fanout", device_consumer(name))] + [("queue", queue_consumer(c)) for c in sorted(channels)]
    pulls = [(kind, consumer, await js.pull_subscribe_bind(durable=consumer, stream=STREAM, inbox_prefix=prefix))
             for kind, consumer in consumers]
    log.info("NATS: %s pulling %s", name, ", ".join(consumer for _, consumer, _ in pulls))

    async def pull(kind: str, consumer: str, sub) -> None:
        while not stop.is_set():
            try:
                messages = await sub.fetch(10, timeout=fetch_wait)
            except asyncio.TimeoutError:
                continue
            except Exception as error:  # noqa: BLE001 - keep pulling; the client reconnects by itself
                log.warning("NATS fetch from %s: %s", consumer, error)
                await asyncio.sleep(5)
                continue
            for message in messages:
                try:
                    channel = channel_of(message.subject)
                except ValueError:
                    await message.term()
                    continue
                outcome = await loop.run_in_executor(None, handle, channel,
                                                     message.data.decode("utf-8", "replace"))
                verdict = disposition(kind, outcome)
                if verdict == "ack":
                    await message.ack()
                elif verdict == "term":
                    await message.term()
                else:  # failed: retry later; queue: give another device the chance first
                    await message.nak(delay=30 if outcome.result == "failed" else 2)

    try:
        await asyncio.gather(*(pull(kind, consumer, sub) for kind, consumer, sub in pulls))
    finally:
        # Every ack has been sent by now; close() flushes them. drain() would also wait for the
        # open pull requests, which the server holds until they expire (30 s by default).
        await nc.close()
