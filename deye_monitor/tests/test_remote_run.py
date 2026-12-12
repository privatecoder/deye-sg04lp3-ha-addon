"""R80 (inverter soft on/off) as an owner-released, per-unit write: guard, descriptor, stopped and
faulted units, the state change after OFF, a slave, the direct (MQTT) path and the presets."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from deye_monitor.profiles.features import Features
from deye_monitor.profiles.setting_presets import suggested_operations
from deye_monitor.write_ops import BY_KEY
from tests.plant_helpers import plant_rig
from tests.test_presets import combinations
from tests.test_writes_v2 import ready, rows
from tests.write_helpers import build_plant, confirm, err, fc16, preview, write

R500 = 500  # operating state of the unit
R556, R557 = 556, 557  # fault words: F19 = R556 bit 2, F41 = R557 bit 8
F19, F41 = 0x0004, 0x0100
SLAVE = 0x0001  # R336: parallel enabled, not master
MASTER = 0x0003
NORMAL, FAULT = 2, 4
STOPPED = {"r80": 0, "r500": FAULT, "r557": F41}  # "parallel stop" F41 active


def test_the_descriptor_is_one_whole_word_bit_and_per_unit() -> None:
    d = BY_KEY["remote_run"]
    assert (d.register, d.mask, d.whole_word_bool, d.group) == (80, 0x0001, True, "operation")
    assert d.name.de == "Wechselrichter ein (Soft-Off) (R80)"
    assert d.name.en == "Inverter on (soft off) (R80)"
    assert d.per_unit and not d.synchronized  # inside R65-R209, yet never copied by the master
    assert d.view()["synchronized"] is False
    assert not d.gates and not d.guards and not d.needs_battery and d.requires_r111 is None


def test_the_risk_text_states_the_facts_in_both_languages() -> None:
    risk = BY_KEY["remote_run"].risk
    for text, words in (
        (risk.de, ("elektrisch", "Parallelanlage", "Master", "F41", "LOAD", "Netz", "F19")),
        (risk.en, ("electrically", "parallel plant", "master", "F41", "LOAD", "grid", "F19")),
    ):
        for word in words:
            assert word in text, word
    assert "unverified" in risk.en and "not confirmed" in risk.en
    assert "nicht verifiziert" in risk.de and "nicht bestätigt" in risk.de


def test_it_is_never_part_of_a_suggested_set() -> None:
    for features in combinations():
        assert "remote_run" not in suggested_operations(features)
    full = {"utility_grid": False, "battery": True, "bms": True, "ev_charger": "grid_port"}
    for extra in itertools.product(("none", "grid_contactor", "generator_start"), (0, 5000)):
        features = Features.model_validate(
            {**full, "external_signal_use": extra[0], "export_limit_w": extra[1]}
        )
        assert "remote_run" not in suggested_operations(features)
        assert "remote_run" not in suggested_operations(features, confirmed=set(full))


@pytest.mark.parametrize("fault", [{"r557": F41}, {"r556": F19}], ids=["F41", "F19"])
async def test_on_is_writable_while_the_unit_is_stopped_and_faulted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: dict[str, int]
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(
            rig, inverters=("deye1",), regs={"deye1": {"r80": 0, "r500": FAULT, **fault}}
        )
        regs = rig.servers["gw1"].responder.regs
        assert (regs[80], regs[R500]) == (0, FAULT)
        status, body = await rig.call("POST", "/api/inverters/deye1/writes/current", {})
        row = {r["key"]: r for r in body["operations"]}["remote_run"]
        assert (status, row["state"], row.get("reason")) == (200, "ready", None)
        status, body = await preview(rig, "deye1", "remote_run", 1)
        assert status == 200, body
        op = await write(rig, "deye1", "remote_run", 1)
        assert op["status"] == "readback_confirmed" and regs[80] == 1
        assert (op["old_word"], op["new_word"]) == (0, 1)
        assert op["target"]["matches_request"] is True
        assert len(fc16(rig.servers["gw1"])) == 1


async def test_a_state_change_after_off_is_no_failed_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r500": NORMAL}})
        regs = rig.servers["gw1"].responder.regs
        status, body = await preview(rig, "deye1", "remote_run", 0)
        assert status == 200, body
        # the unit leaves the normal state between the preview and the confirmation (the
        # firmware reacts to the stop): no conflict, no failure, only R80 is read back
        regs[R500], regs[R557] = FAULT, F41
        status, body = await confirm(rig, body["preview"]["operation_id"])
        assert status == 200, body
        op = body["operation"]
        assert op["status"] == "readback_confirmed" and regs[80] == 0
        assert op["target"]["matches_request"] is True
        assert (
            "fault" not in op
        )  # no fault probe: the faults of the unit are not this write's result
        # and the unit can be switched on again while it is still faulted
        op = await write(rig, "deye1", "remote_run", 1)
        assert op["status"] == "readback_confirmed" and regs[80] == 1


async def test_the_direct_path_writes_on_to_a_stopped_unit_and_off_after_a_state_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": STOPPED})
        svc = await ready(rig)
        regs = rig.servers["gw1"].responder.regs
        op = await svc.submit("deye1", "remote_run", 1, source="mqtt")
        assert op["status"] == "readback_confirmed" and regs[80] == 1
        regs[R500] = NORMAL
        op = await svc.submit("deye1", "remote_run", 0, source="mqtt")
        assert op["status"] == "readback_confirmed" and regs[80] == 0
        regs[R500] = FAULT  # the state changed again; a repeated OFF is a no-op, not a failure
        op = await svc.submit("deye1", "remote_run", 0, source="mqtt")
        assert op["status"] == "noop"


@pytest.mark.parametrize("word", [2, 3, 0x0100, 0xFFFF])
async def test_an_unknown_word_in_r80_locks_the_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, word: int
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r80": word}})
        status, body = await preview(rig, "deye1", "remote_run", 0)
        assert status == 409 and err(body) == "operation_locked"
        assert body["error"]["params"]["reason"] == "unexpected_bits"
        assert rig.servers["gw1"].responder.writes == []


async def test_a_slave_is_written_on_its_own_and_the_master_is_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(
            rig,
            inverters=("deye1", "deye2"),
            enable=("deye1", "deye2"),
            regs={"deye1": {"r336": MASTER}, "deye2": {"r336": SLAVE}},
        )
        by_key = await rows(rig, "deye2")
        assert by_key["remote_run"]["state"] == "ready"
        assert by_key["battery_charge_current"]["reason"] == "parallel_slave"  # copied: locked
        op = await write(rig, "deye2", "remote_run", 0)
        assert op["status"] == "readback_confirmed"
        assert rig.servers["gw2"].responder.regs[80] == 0
        assert (
            rig.servers["gw1"].responder.regs[80] == 1 and rig.servers["gw1"].responder.writes == []
        )


async def test_a_fault_after_the_command_and_before_the_readback_still_confirms_r80(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r500": NORMAL}})
        regs = rig.servers["gw1"].responder.regs
        seen: list[int] = []

        def fault_after_the_write(req: object) -> None:  # the firmware reacts to the stop
            seen.append(regs[80])
            regs[R500], regs[R557], regs[R556] = FAULT, F41, F19

        rig.servers["gw1"].responder.after_write = fault_after_the_write
        op = await write(rig, "deye1", "remote_run", 0)
        assert seen == [0] and regs[R500] == FAULT  # the fault was in place for the readback
        assert op["status"] == "readback_confirmed" and op["target"]["matches_request"] is True
        assert (op["target"]["word"], op["target"]["value"]) == (0, 0)


async def test_an_invalid_peer_word_is_shown_raw_and_unknown_and_never_compared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(
            rig,
            inverters=("deye1", "deye2"),
            regs={"deye1": {"r336": MASTER}, "deye2": {"r336": SLAVE, "r80": 0x0002}},
        )
        status, body = await preview(rig, "deye1", "remote_run", 0)
        assert status == 200, body
        (peer,) = body["preview"]["peers"]
        assert (peer["baseline_word"], peer["baseline_word_hex"]) == (2, "0x0002")
        assert peer["baseline_value"] is None  # not "off"
        status, body = await confirm(rig, body["preview"]["operation_id"])
        assert status == 200, body
        (peer,) = body["operation"]["peers"]
        assert (peer["baseline_word"], peer["later_word"]) == (2, 2)
        assert peer["baseline_value"] is None and peer["later_value"] is None
        assert peer["state"] == "unknown"  # neither same nor different
        assert (
            rig.servers["gw2"].responder.regs[80] == 2 and rig.servers["gw2"].responder.writes == []
        )
