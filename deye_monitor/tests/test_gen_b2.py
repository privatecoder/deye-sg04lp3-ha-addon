"""0.5.0 part B2, domain 2: GEN port settings (R121-R124, R129, R131-R133)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from deye_monitor.protocol.guard import GuardViolation, WriteGrant, check_grant
from deye_monitor.write_ops import BY_KEY, Refused, check_range, parse_value
from tests.plant_helpers import plant_rig
from tests.test_writes_v2 import prepare_direct, ready, rows
from tests.write_helpers import build_plant, err, preview, svc_of, write


def test_hours_are_half_hour_steps_of_a_ten_times_register() -> None:
    d = BY_KEY["generator_max_run_time"]
    assert parse_value(d, "24") == 240 and parse_value(d, "0.5") == 5
    for bad in ("0.25", "24.5"):
        with pytest.raises(Refused):
            check_range(d, parse_value(d, bad), None)


def test_gen_texts_name_the_lcd_companion_gap() -> None:
    risk = BY_KEY["gen_port_usage"].risk
    assert "FC16" in risk.en and "FC16" in risk.de and "R129" in risk.en


@pytest.mark.parametrize("old,new", [(0, 3), (3, 0), (0, 0xFFFF)])
def test_the_guard_admits_only_0_1_2_for_the_port_usage(old: int, new: int) -> None:
    with pytest.raises(GuardViolation):
        check_grant(WriteGrant(1, 133, 0xFFFF, old, new))
    check_grant(WriteGrant(1, 133, 0xFFFF, 0, 2))


def test_whole_word_switches_refuse_other_words() -> None:
    for reg in (129, 132):
        with pytest.raises(GuardViolation):
            check_grant(WriteGrant(1, reg, 0x0001, 0, 3))


async def test_frequency_range_follows_the_fresh_nominal_frequency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 2, "r183": 0}})
        status, body = await preview(rig, "deye1", "ac_coupling_upper_frequency", "55.01")
        assert (status, err(body)) == (422, "value_out_of_range")
        assert (await preview(rig, "deye1", "ac_coupling_upper_frequency", "55.00"))[0] == 200
        rig.servers["gw1"].responder.regs[183] = 1  # 60 Hz
        status, body = await preview(rig, "deye1", "ac_coupling_upper_frequency", "52")
        assert (status, err(body)) == (422, "value_out_of_range")
        assert (await preview(rig, "deye1", "ac_coupling_upper_frequency", "61"))[0] == 200
        rig.servers["gw1"].responder.regs[183] = 7  # unknown nominal frequency
        status, body = await preview(rig, "deye1", "ac_coupling_upper_frequency", "61")
        assert body["error"]["params"]["reason"] == "nominal_frequency_unknown"


async def test_the_port_role_needs_the_description_and_the_generator_settings_the_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 1}})
        _status, body = await preview(rig, "deye1", "gen_port_usage", "generator")
        assert body["error"]["params"]["reason"] == "port_role_not_described"
        _status, body = await preview(rig, "deye1", "generator_max_run_time", 2)
        assert body["error"]["params"]["reason"] == "gen_role_or_grid_contactor"
        assert rig.servers["gw1"].responder.writes == []
        assert svc_of(rig) is not None


async def test_an_invalid_port_incumbent_is_never_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 5}})
        inv = svc_of(rig).runtime.inverters["deye1"]
        inv.features = inv.features.model_copy(update={"gen_port_mode": "generator"})
        status, body = await preview(rig, "deye1", "gen_port_usage", "generator")
        assert body["error"]["params"]["reason"] == "existing_value_outside_range"
        assert write is not None and status == 409


SIGNAL_OUTPUT_WRITES = (
    ("generator_max_run_time", 7),
    ("generator_cooling_time", 3),
    ("generator_charge_enable", 1),
)


async def test_a_grid_contactor_on_the_signal_output_admits_the_signal_limits_whatever_r133(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 1}})
        inv = svc_of(rig).runtime.inverters["deye1"]
        inv.features = inv.features.model_copy(update={"external_signal_use": "grid_contactor"})
        for key, value in SIGNAL_OUTPUT_WRITES:
            status, body = await preview(rig, "deye1", key, value)
            assert status == 200, (key, body)
        # the other GEN settings stay tied to the GEN port role
        _status, body = await preview(rig, "deye1", "generator_charge_soc", 55)
        assert body["error"]["params"]["reason"] == "gen_port_not_generator"
        assert rig.servers["gw1"].responder.writes == []


@pytest.mark.parametrize(
    "use", ["none", "unknown", "generator_start", "other", "shared_grid_and_generator_logic"]
)
async def test_every_other_signal_answer_keeps_the_signal_limits_on_the_gen_port_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use: str
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 1}})
        inv = svc_of(rig).runtime.inverters["deye1"]
        inv.features = inv.features.model_copy(update={"external_signal_use": use})
        for key, value in SIGNAL_OUTPUT_WRITES:
            _status, body = await preview(rig, "deye1", key, value)
            assert body["error"]["params"]["reason"] == "gen_role_or_grid_contactor", key


async def test_the_signal_limits_stay_open_on_the_gen_port_role_without_a_contactor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 0}})
        inv = svc_of(rig).runtime.inverters["deye1"]
        inv.features = inv.features.model_copy(update={"external_signal_use": "none"})
        for key, value in SIGNAL_OUTPUT_WRITES:
            status, body = await preview(rig, "deye1", key, value)
            assert status == 200, (key, body)


def test_the_signal_limit_texts_no_longer_claim_gen_only() -> None:
    for key in ("generator_max_run_time", "generator_cooling_time", "generator_charge_enable"):
        risk = BY_KEY[key].risk
        assert "grid contactor" in risk.en and "Netzschütz" in risk.de, key
        assert "Grid Signal" in risk.en, key
    assert "0 and 1" in BY_KEY["generator_charge_enable"].risk.en
    assert "island shutdown" in BY_KEY["generator_charge_enable"].risk.en


REASON = "gen_role_or_grid_contactor"
SLOT_REASON = "slot_gen_role_or_grid_contactor"


def _describe(rig: Any, **update: Any) -> None:
    inv = svc_of(rig).runtime.inverters["deye1"]
    inv.features = inv.features.model_copy(update=update)


async def test_a_fresh_zero_admits_the_signal_limits_for_an_unknown_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 0}})
        _describe(rig, external_signal_use="unknown")
        for key, value in SIGNAL_OUTPUT_WRITES:
            assert (await preview(rig, "deye1", key, value))[0] == 200, key


async def test_the_contactor_branch_writes_r129_and_every_stage_agrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 1, "r129": 0}})
        _describe(rig, external_signal_use="grid_contactor")
        table = await rows(rig)
        snap = await svc_of(rig).snapshot("deye1")
        for key, _ in SIGNAL_OUTPUT_WRITES:
            assert table[key]["state"] == "ready", key
            assert snap.settings[key].ready is True, key
        op = await write(rig, "deye1", "generator_charge_enable", 1)
        assert op["status"] == "readback_confirmed"
        assert rig.servers["gw1"].responder.regs[129] == 1
        assert [r.start for r in rig.servers["gw1"].responder.writes] == [129]


async def test_an_invalid_r129_incumbent_stays_locked_on_the_contactor_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 1, "r129": 3}})
        _describe(rig, external_signal_use="grid_contactor")
        assert (await rows(rig))["generator_charge_enable"]["reason"] == "unexpected_bits"
        status, body = await preview(rig, "deye1", "generator_charge_enable", 1)
        assert status == 409 and body["error"]["params"]["reason"] == "unexpected_bits"
        assert rig.servers["gw1"].responder.writes == []


async def test_a_changed_or_unreadable_r133_is_decided_fresh_at_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:  # the GEN branch: 0 -> 1 before the send
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 0, "r129": 0}})
        _describe(rig, external_signal_use="none")
        svc = await ready(rig)
        permit, _, _ = await prepare_direct(svc, "generator_charge_enable", 1)
        rig.servers["gw1"].responder.regs[133] = 1
        op = await svc._run(permit)
        assert op["status"] == "rejected" and op["reason"] == REASON, op
        assert rig.servers["gw1"].responder.writes == []
    async with plant_rig(tmp_path / "b", monkeypatch) as rig:  # contactor: unreadable at send
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 1, "r129": 0}})
        _describe(rig, external_signal_use="grid_contactor")
        svc = await ready(rig)
        permit, _, _ = await prepare_direct(svc, "generator_charge_enable", 1)
        rig.servers["gw1"].responder.fail_addresses = {133}
        op = await svc._run(permit)
        assert op["status"] == "rejected", op
        assert rig.servers["gw1"].responder.writes == []
        rig.servers["gw1"].responder.fail_addresses = set()
        assert (await preview(rig, "deye1", "generator_charge_enable", 1))[0] == 200
    async with plant_rig(tmp_path / "c", monkeypatch) as rig:  # contactor: a fresh nonzero word
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 1, "r129": 0}})
        _describe(rig, external_signal_use="grid_contactor")
        svc = await ready(rig)
        permit, _, _ = await prepare_direct(svc, "generator_charge_enable", 1)
        rig.servers["gw1"].responder.regs[133] = 2  # admissible: regardless of R133
        op = await svc._run(permit)
        assert op["status"] == "readback_confirmed", op


async def test_r129_on_a_battery_less_contactor_plant_is_locked_in_every_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 1, "r129": 0}})
        _describe(rig, external_signal_use="grid_contactor", battery=False, bms=False)
        row = (await rows(rig))["generator_charge_enable"]
        assert (row["state"], row["reason"]) == ("locked", "no_battery")
        status, body = await preview(rig, "deye1", "generator_charge_enable", 1)
        assert (status, err(body)) == (409, "no_battery")
        snap = await svc_of(rig).snapshot("deye1")
        assert "generator_charge_enable" not in snap.settings
        assert rig.servers["gw1"].responder.writes == []


SLOT_REGISTER = 172  # slot 1 flags


@pytest.mark.parametrize(
    ("update", "r133", "ok"),
    [
        ({"external_signal_use": "grid_contactor", "gen_port_mode": "smart_load"}, 1, True),
        ({"external_signal_use": "grid_contactor", "gen_port_mode": "unused"}, 0xFFFF, True),
        ({"external_signal_use": "none", "gen_port_mode": "generator"}, 0, True),
        ({"external_signal_use": "none", "gen_port_mode": "generator"}, 1, False),
        ({"external_signal_use": "none", "gen_port_mode": "unused"}, 0, False),
        ({"external_signal_use": "generator_start", "gen_port_mode": "smart_load"}, 1, False),
        ({"external_signal_use": "unknown", "gen_port_mode": "unused"}, 0, False),
        ({"external_signal_use": "grid_contactor", "battery": False, "bms": False}, 1, False),
    ],
)
async def test_the_slot_generator_bit_follows_the_contactor_or_the_described_generator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    update: dict[str, Any],
    r133: int,
    ok: bool,
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(
            rig, inverters=("deye1",), regs={"deye1": {"r133": r133, f"r{SLOT_REGISTER}": 0x0001}}
        )
        _describe(rig, **update)
        status, body = await preview(rig, "deye1", "tou_slot1_gen_charge", 1)
        assert (status == 200) is ok, body
        row = (await rows(rig))["tou_slot1_gen_charge"]
        assert (row["state"] == "ready") is ok, row
        if not ok:
            expected = "no_battery" if update.get("battery") is False else SLOT_REASON
            assert row["reason"] == expected
            assert rig.servers["gw1"].responder.writes == []


async def test_the_slot_generator_bit_write_preserves_the_other_slot_bits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(
            rig, inverters=("deye1",), regs={"deye1": {"r133": 1, f"r{SLOT_REGISTER}": 0x0001}}
        )
        _describe(rig, external_signal_use="grid_contactor")
        op = await write(rig, "deye1", "tou_slot1_gen_charge", 1)
        assert op["status"] == "readback_confirmed"
        assert rig.servers["gw1"].responder.regs[SLOT_REGISTER] == 0x0003
        # the grid-contactor branch still honours the Spain mode lock
    async with plant_rig(tmp_path / "b", monkeypatch) as rig:
        await build_plant(
            rig,
            inverters=("deye1",),
            regs={"deye1": {"r133": 1, f"r{SLOT_REGISTER}": 0x0001, "r146": 0x0100}},
        )
        _describe(rig, external_signal_use="grid_contactor")
        status, body = await preview(rig, "deye1", "tou_slot1_gen_charge", 1)
        assert status == 409 and body["error"]["params"]["reason"] == "spain_mode"


def test_the_timer_texts_state_the_240_endpoint_in_both_languages() -> None:
    from deye_monitor.help_texts import WRITE_HELP

    for key in ("generator_max_run_time", "generator_cooling_time"):
        risk, help_ = BY_KEY[key].risk, WRITE_HELP[key]
        assert "240" in risk.en and "240" in risk.de and "240" in help_[0] and "240" in help_[1]
    assert "no time limit in firmware 1175" in BY_KEY["generator_max_run_time"].risk.en
    assert "no time limit in firmware 1175" in WRITE_HELP["generator_max_run_time"][1]
    assert "keine Zeitgrenze" in WRITE_HELP["generator_max_run_time"][0]
    assert "only the restart" in BY_KEY["generator_cooling_time"].risk.en
    assert "nur den Neustart" in BY_KEY["generator_cooling_time"].risk.de


# A count is bound to the nearest following "R129 = n" with no other digit in between, so the
# pattern fails when the two assignments are swapped (201 with R129 = 1, 600 with R129 = 0).
COUNT_201_R0 = re.compile(r"\b201\D{0,30}R129 = 0\b")
COUNT_600_R1 = re.compile(r"\b600\D{0,30}R129 = 1\b")
COUNT_201_R1 = re.compile(r"\b201\D{0,30}R129 = 1\b")
COUNT_600_R0 = re.compile(r"\b600\D{0,30}R129 = 0\b")


def shutdown_counts_bound(text: str) -> bool:
    """201 belongs to R129 = 0 and 600 to R129 = 1, and neither is bound the other way."""
    return bool(
        COUNT_201_R0.search(text)
        and COUNT_600_R1.search(text)
        and not COUNT_201_R1.search(text)
        and not COUNT_600_R0.search(text)
    )


def _swap_r129(text: str) -> str:
    return (
        text.replace("R129 = 0", "R129 = §")
        .replace("R129 = 1", "R129 = 0")
        .replace("R129 = §", "R129 = 1")
    )


def test_the_count_check_rejects_swapped_r129_assignments() -> None:
    from deye_monitor.help_texts import WRITE_HELP

    risk = BY_KEY["generator_charge_enable"].risk
    for text in (risk.de, risk.en, *WRITE_HELP["generator_charge_enable"]):
        assert shutdown_counts_bound(text)
        assert not shutdown_counts_bound(_swap_r129(text)), _swap_r129(text)


def test_the_r129_texts_make_no_wall_clock_claim_and_name_the_remaining_releases() -> None:
    from deye_monitor.help_texts import WRITE_HELP

    risk = BY_KEY["generator_charge_enable"].risk
    for text in (risk.de, risk.en, *WRITE_HELP["generator_charge_enable"]):
        assert "Sekunden höchstens" not in text and "few seconds" not in text
        assert "einige Sekunden" not in text
    assert "only the ordinary SOC-recovery release" in risk.en
    assert "nur die gewöhnliche Freigabe" in risk.de
    assert "0 and 1" in risk.en and "island shutdown" in risk.en
    # the two first qualifying counts (R129 = 0: 201, R129 = 1: 600), never "more than 600"
    for text in (risk.de, risk.en, *WRITE_HELP["generator_charge_enable"]):
        assert shutdown_counts_bound(text), text
        assert "201" in text and "600" in text and "mehr als 600" not in text
        assert "more than 600" not in text and "600 instead of 200" not in text
        assert "600 statt 200" not in text
    assert "unmeasured" in risk.en and "unmeasured" in WRITE_HELP["generator_charge_enable"][1]


def test_the_r122_text_names_the_off_time_counter_and_the_r121_german_wording() -> None:
    cooling, run = BY_KEY["generator_cooling_time"].risk, BY_KEY["generator_max_run_time"].risk
    assert "while the output is off" in cooling.en and "bei ausgeschaltetem Ausgang" in cooling.de
    assert "while the output is on" not in cooling.en
    assert "überschreitet den Vergleichswert nie" in run.de and "erreicht den" not in run.de
    assert "first counted step" in run.en and "ersten gezählten Schritt" in run.de


def test_the_r140_and_r127_texts_name_the_battery_released_flag_on_the_ordinary_path() -> None:
    from deye_monitor.help_texts import WRITE_HELP

    for key in ("external_signal", "grid_charge_start_soc"):
        risk, help_ = BY_KEY[key].risk, WRITE_HELP[key]
        for text in (risk.de, risk.en, *help_):
            assert "R116" in text and "41 V" in text, (key, text)
        assert "battery-released flag" in risk.en and "battery-released flag" in help_[1]
        assert "Batterie-Freigabe" in risk.de and "Batterie-Freigabe" in help_[0]
        assert "ordinary path" in risk.en and "gewöhnlichen Pfad" in risk.de
