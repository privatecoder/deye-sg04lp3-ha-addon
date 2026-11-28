"""Grid-contactor writes (R129, slot 1 generator bit) through the PUBLIC entry points: the Web
preview/confirm pair binds the previewed words, a queued MQTT command reads them fresh. Review 64b:
the contactor branch admits any freshly read R133 (regardless of its value), a failed read refuses
on both transports, and every refusal leaves zero FC16 frames."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from deye_monitor.mqtt_settings import SettingsPlane  # noqa: F401  (documents the MQTT plane)
from deye_monitor.writes import WriteService
from tests.plant_helpers import plant_rig
from tests.test_mqtt_writes_plant import MASTER, attach
from tests.write_helpers import build_plant, confirm, fast, fc16, preview, svc_of

SLOT1 = 172  # R172: slot 1 flags
CASES = (
    # key, MQTT payload, Web value, register, start word, expected word after the write
    ("generator_charge_enable", "ON", 1, 129, 0, 1),
    ("tou_slot1_gen_charge", "ON", 1, SLOT1, 0x0001, 0x0003),
)


def _describe(rig: Any, **update: Any) -> None:
    inv = svc_of(rig).runtime.inverters["deye1"]
    inv.features = inv.features.model_copy(
        update={"external_signal_use": "grid_contactor", **update}
    )


@pytest.mark.parametrize(("key", "_payload", "value", "register", "start", "_after"), CASES)
async def test_web_confirm_after_r133_changed_is_a_conflict_with_zero_fc16(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    _payload: str,
    value: int,
    register: int,
    start: int,
    _after: int,
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        regs = {"r133": 1, f"r{register}": start}
        await build_plant(rig, inverters=("deye1",), regs={"deye1": regs})
        _describe(rig)
        status, body = await preview(rig, "deye1", key, value)
        assert status == 200, body
        rig.servers["gw1"].responder.regs[133] = 2  # the preview's reads are no longer true
        status, body = await confirm(rig, body["preview"]["operation_id"])
        op = body["operation"]
        assert (status, op["status"], op["reason"]) == (200, "rejected", "conflict"), op
        assert fc16(rig.servers["gw1"]) == []
        assert rig.servers["gw1"].responder.regs[register] == start


@pytest.mark.parametrize(("key", "_payload", "value", "register", "start", "_after"), CASES)
async def test_web_confirm_with_an_unreadable_r133_is_read_failed_with_zero_fc16(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    _payload: str,
    value: int,
    register: int,
    start: int,
    _after: int,
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        regs = {"r133": 1, f"r{register}": start}
        await build_plant(rig, inverters=("deye1",), regs={"deye1": regs})
        _describe(rig)
        status, body = await preview(rig, "deye1", key, value)
        assert status == 200, body
        rig.servers["gw1"].responder.fail_addresses = {133}
        status, body = await confirm(rig, body["preview"]["operation_id"])
        op = body["operation"]
        assert (status, op["status"], op["reason"]) == (200, "rejected", "read_failed"), op
        assert fc16(rig.servers["gw1"]) == []


@pytest.mark.parametrize(("key", "payload", "_value", "register", "start", "after"), CASES)
async def test_a_queued_mqtt_command_accepts_a_freshly_read_r133_and_writes_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    payload: str,
    _value: int,
    register: int,
    start: int,
    after: int,
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        regs = {"r336": MASTER, "r133": 1, f"r{register}": start}
        await build_plant(rig, inverters=("deye1",), regs={"deye1": regs})
        _describe(rig)
        fast(rig)
        async with attach(rig) as bridge:
            rig.servers["gw1"].responder.regs[133] = 2  # a freshly read nonzero word: admissible
            bridge.send(key, payload)
            await _settle(lambda: len(bridge.events()) == 1)
            assert bridge.events()[0]["event_type"] == "write_readback_confirmed"
            frames = fc16(rig.servers["gw1"])
            assert len(frames) == 1
            assert [(w.start, w.value) for w in rig.servers["gw1"].responder.writes] == [
                (register, after)
            ]


@pytest.mark.parametrize(("key", "payload", "_value", "register", "start", "_after"), CASES)
async def test_a_queued_mqtt_command_with_an_unreadable_r133_is_read_failed_with_zero_fc16(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    payload: str,
    _value: int,
    register: int,
    start: int,
    _after: int,
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        regs = {"r336": MASTER, "r133": 1, f"r{register}": start}
        await build_plant(rig, inverters=("deye1",), regs={"deye1": regs})
        _describe(rig)
        fast(rig)
        async with attach(rig) as bridge:
            rig.servers["gw1"].responder.fail_addresses = {133}
            bridge.send(key, payload)
            await _settle(lambda: len(bridge.events()) == 1)
            event = bridge.events()[0]
            assert event["event_type"] == "write_rejected" and event["reason"] == "read_failed"
            assert fc16(rig.servers["gw1"]) == []


async def _park(rig: Any, bridge: Any, key: str, payload: str) -> WriteService:
    """Hold the plant write lock, send the command and wait until the service has prepared it
    (the operation task exists and waits for the lock): nothing has been transmitted yet."""
    svc = svc_of(rig)
    await svc._lock.acquire()
    bridge.send(key, payload)
    await _settle(lambda: len(svc._tasks) == 1)
    assert rig.servers["gw1"].responder.writes == [] and fc16(rig.servers["gw1"]) == []
    return svc


def _reads_of(server: Any, address: int) -> int:
    """FC03/FC04 request frames (Modbus TCP) whose range covers ``address``."""
    n = 0
    for f in server.frames:
        if len(f) == 12 and f[7] in (3, 4):
            start, count = int.from_bytes(f[8:10], "big"), int.from_bytes(f[10:12], "big")
            n += start <= address < start + count
    return n


@pytest.mark.parametrize(("key", "payload", "_value", "register", "start", "after"), CASES)
async def test_a_prepared_mqtt_command_accepts_r133_changed_after_preparation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    payload: str,
    _value: int,
    register: int,
    start: int,
    after: int,
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        regs = {"r336": MASTER, "r133": 1, f"r{register}": start}
        await build_plant(rig, inverters=("deye1",), regs={"deye1": regs})
        _describe(rig)
        fast(rig)
        async with attach(rig) as bridge:
            svc = await _park(rig, bridge, key, payload)
            before = _reads_of(rig.servers["gw1"], 133)
            rig.servers["gw1"].responder.regs[133] = 2  # changed after preparation
            svc._lock.release()
            await _settle(lambda: not svc._tasks and len(bridge.events()) == 1)
            # the real send critical section re-read R133 and executed the one operation
            assert _reads_of(rig.servers["gw1"], 133) > before
            assert [op["status"] for op in svc.operations()] == ["readback_confirmed"]
            assert bridge.events()[0]["event_type"] == "write_readback_confirmed"
            assert len(fc16(rig.servers["gw1"])) == 1
            assert [(w.start, w.value) for w in rig.servers["gw1"].responder.writes] == [
                (register, after)
            ]


@pytest.mark.parametrize(("key", "payload", "_value", "register", "start", "_after"), CASES)
async def test_a_prepared_mqtt_command_with_r133_unreadable_at_send_is_read_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    payload: str,
    _value: int,
    register: int,
    start: int,
    _after: int,
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        regs = {"r336": MASTER, "r133": 1, f"r{register}": start}
        await build_plant(rig, inverters=("deye1",), regs={"deye1": regs})
        _describe(rig)
        fast(rig)
        async with attach(rig) as bridge:
            svc = await _park(rig, bridge, key, payload)
            before = _reads_of(rig.servers["gw1"], 133)
            rig.servers["gw1"].responder.fail_addresses = {133}  # fails after preparation
            svc._lock.release()
            await _settle(lambda: not svc._tasks and len(bridge.events()) == 1)
            # rejected in the executed operation (the send-time re-read), not in preparation:
            # a preparation refusal creates no operation record
            assert _reads_of(rig.servers["gw1"], 133) > before
            ops = svc.operations()
            assert [(op["status"], op["reason"]) for op in ops] == [("rejected", "read_failed")]
            event = bridge.events()[0]
            assert event["event_type"] == "write_rejected" and event["reason"] == "read_failed"
            assert fc16(rig.servers["gw1"]) == [] and rig.servers["gw1"].responder.writes == []
            assert rig.servers["gw1"].responder.regs[register] == start


async def _settle(predicate: Any) -> None:
    from tests.fakes.mqtt import settle

    await settle(predicate, timeout=10)
