"""Pre-release review 71 (0.5.12): the reserved peak-shaving status, the ticking ToU clock, the
parameters of nested refusals, the reserved proposed word and the shared lock messages."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from deye_monitor.write_ops import BY_KEY
from deye_monitor.writes import WriteService
from tests.plant_helpers import plant_rig
from tests.test_review32_b2b import _describe, _late, _lock, _plant
from tests.test_review34_b2b import _clock, _clock_words
from tests.test_review36_b2b import EV
from tests.test_writes_v2 import prepare_direct, ready, rows
from tests.write_helpers import build_plant, confirm, err, fc16, preview, svc_of, write

BOTH_ON = 0x2ABE  # R178 with the generator and the GRID pair 11
POWERS = (
    ("generator_peak_shaving_power", 190),
    ("grid_peak_shaving_power", 191),
)
PEAK = {"r178": BOTH_ON, "r133": 0, "r189": 0, "r190": 5000, "r191": 5000}
LIMITS: dict[str, Any] = {
    "gen_port_mode": "generator",
    "generator_capacity_w": 6000,
    "grid_limit_w": 6000,
}

# -- 1: R178 = 0xFFFF ------------------------------------------------------------------------


@pytest.mark.parametrize(("key", "register"), POWERS)
async def test_a_reserved_peak_status_locks_both_power_writes_in_every_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, register: int
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, {**PEAK, "r178": 0xFFFF}, **LIMITS)
        assert (await rows(rig))[key]["reason"] == "peak_context_unknown"
        assert await _lock(rig, key, 3000) == "peak_context_unknown"
        snap = await svc_of(rig).snapshot("deye1")
        assert snap.settings[key].reason == "peak_context_unknown"
        assert rig.servers["gw1"].responder.writes == []
    async with plant_rig(tmp_path / "ok", monkeypatch) as rig:  # a real status stays writable
        await _plant(rig, PEAK, **LIMITS)
        assert (await preview(rig, "deye1", key, 3000))[0] == 200


@pytest.mark.parametrize(("key", "register"), POWERS)
async def test_the_status_word_turning_reserved_after_the_preview_is_never_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, register: int
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:  # Web: the preview's reads are stale
        await _plant(rig, PEAK, **LIMITS)
        status, body = await preview(rig, "deye1", key, 3000)
        assert status == 200, body
        rig.servers["gw1"].responder.regs[178] = 0xFFFF
        status, body = await confirm(rig, body["preview"]["operation_id"])
        assert body["operation"]["status"] == "rejected", body
        assert fc16(rig.servers["gw1"]) == []
    async with plant_rig(tmp_path / "b", monkeypatch) as rig:  # direct: decided at the send point
        await _plant(rig, PEAK, **LIMITS)
        op = await _late(rig, key, 3000, {178: 0xFFFF})
        assert op["reason"] == "peak_context_unknown"
        assert rig.servers["gw1"].responder.regs[register] == 5000


# -- 2: the clock ticks between preview and confirmation -------------------------------------

TOU = (("tou_spain_mode", 1), ("tou_weekday_mon", 0))


@pytest.mark.parametrize(("key", "value"), TOU)
async def test_a_clock_tick_between_preview_and_confirmation_is_no_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, value: int
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, _clock(2026, 12, 4))
        status, body = await preview(rig, "deye1", key, value)
        assert status == 200, body
        rig.servers["gw1"].responder.regs[64] += 1  # 12:30:15 -> 12:30:16
        status, body = await confirm(rig, body["preview"]["operation_id"])
        assert (status, body["operation"]["status"]) == (200, "readback_confirmed"), body
        assert len(fc16(rig.servers["gw1"])) == 1


@pytest.mark.parametrize(("key", "value"), TOU)
async def test_a_really_changed_tou_setting_is_still_a_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, value: int
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, _clock(2026, 12, 4))
        status, body = await preview(rig, "deye1", key, value)
        assert status == 200, body
        rig.servers["gw1"].responder.regs[64] += 1  # a tick AND a changed slot start
        rig.servers["gw1"].responder.regs[148] += 5
        status, body = await confirm(rig, body["preview"]["operation_id"])
        assert body["operation"]["reason"] == "conflict", body
        assert fc16(rig.servers["gw1"]) == []


@pytest.mark.parametrize(("key", "value"), TOU)
async def test_an_invalid_clock_at_the_send_point_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, value: int
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, _clock(2026, 12, 4))
        status, body = await preview(rig, "deye1", key, value)
        assert status == 200, body
        rig.servers["gw1"].responder.regs.update(_clock_words(2026, 2, 31))
        status, body = await confirm(rig, body["preview"]["operation_id"])
        assert body["operation"]["reason"] == "tou_clock_invalid", body
        assert fc16(rig.servers["gw1"]) == []


# -- 3: the parameters of nested refusals ----------------------------------------------------


async def test_the_ev_refusals_carry_setting_value_and_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, EV, ev_charger="grid_port", ev_charger_limit_w=3000,
                     ev_offgrid_reserve_soc=80)  # fmt: skip
        status, body = await preview(rig, "deye1", "ev_free_work", 1)
        assert (status, body["error"]["params"]) == (
            409,
            {
                "reason": "peak_power_exceeds_envelope",
                "companion": "ev_max_power",
                "companion_value": 7000,
                "limit": 3000,
            },
        )
    async with plant_rig(tmp_path / "b", monkeypatch) as rig:
        await _plant(rig, {**EV, "r260": 2000}, ev_charger="grid_port", ev_charger_limit_w=3000,
                     ev_offgrid_reserve_soc=80)  # fmt: skip
        status, body = await preview(rig, "deye1", "ev_free_work", 1)
        assert (status, body["error"]["params"]) == (
            409,
            {
                "reason": "ev_soc_below_reserve",
                "companion": "ev_offgrid_soc",
                "companion_value": 20,
                "limit": 80,
            },
        )


async def test_a_locked_export_target_option_carries_its_parameters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:  # an enabled power above its limit
        await _plant(rig, {**PEAK, "r190": 7000, "r142": 1}, export_policy="export_allowed",
                     **LIMITS)  # fmt: skip
        row = (await rows(rig))["export_mode"]
        assert row["options"]["sell"] == "peak_power_exceeds_envelope", row
        assert row["option_params"]["sell"] == {
            "companion": "generator_peak_shaving_power",
            "companion_value": 7000,
            "limit": 6000,
        }


async def test_an_unknown_model_is_reported_as_missing_context_not_a_too_low_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    regs = {"r178": 0x2AAE, "r20": 1, "r21": 0}  # GRID pair off; the rating is no known model
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, {**PEAK, **regs, "r191": 1000}, **LIMITS)
        assert await _lock(rig, "grid_peak_shaving", 1) == "model_unknown"
        assert rig.servers["gw1"].responder.writes == []


# -- 4: the proposed reserved word -----------------------------------------------------------


async def test_a_proposed_reserved_word_is_refused_with_the_shared_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r341": 0xFFFB}})
        status, body = await preview(rig, "deye1", "mppt_scan", 1)
        assert (status, err(body)) == (409, "unexpected_bits")
        assert rig.servers["gw1"].responder.writes == []


# -- 6: the shared messages ------------------------------------------------------------------


async def test_the_smart_load_thresholds_name_ac_coupling_the_force_setting_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r133": 0}})
        table = await rows(rig)
        thresholds = [
            "smart_load_off_voltage",
            "smart_load_off_soc",
            "smart_load_on_voltage",
            "smart_load_on_soc",
        ]
        assert {table[k]["reason"] for k in thresholds} == {"gen_not_smart_load_or_ac"}
        force = [k for k, d in BY_KEY.items() if d.needs_smart_load]
        assert force and {table[k]["reason"] for k in force} == {"gen_not_smart_load"}


async def test_an_unreadable_parallel_role_is_told_apart_from_a_confirmed_slave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:  # a confirmed slave: no detail
        await build_plant(rig, inverters=("deye1",), regs={"deye1": {"r336": 0x0001}})
        status, body = await preview(rig, "deye1", "battery_low_soc", 40)
        assert (status, err(body)) == (409, "parallel_slave")
        assert body["error"]["params"] == {}
        row = (await rows(rig))["battery_low_soc"]
        assert (row["reason"], row.get("reason_params")) == ("parallel_slave", None)
    # a role that decodes to neither state (``None``) is named as unreadable, a slave is not
    assert WriteService._role_detail({"parallel": None, "master": None}) == {"role": "unknown"}
    assert WriteService._role_detail({"parallel": True, "master": False}) == {}
    assert WriteService._slave_locked({"parallel": None, "master": None}) is True


# -- 5, 6, 7: the rendered texts -------------------------------------------------------------

ROOT = Path(__file__).parents[1]
I18N = (ROOT / "src/deye_monitor/web/static/i18n.js").read_text(encoding="utf-8")


def _messages(lang: str) -> str:
    start = I18N.index("const de = {" if lang == "de" else "const en = {")
    end = I18N.index("\n};", start)
    return I18N[start:end]


@pytest.mark.parametrize("lang", ["de", "en"])
def test_every_new_reason_has_a_text_in_both_languages(lang: str) -> None:
    text = _messages(lang)
    for key in (
        "gen_not_smart_load_or_ac",
        "parallel_role_unknown",
        "ev_soc_below_reserve",
        "companion_invalid_named",
        "unlisted",
        "peak_context_unknown",
    ):
        assert f"'writes.reason.{key}'" in text, (lang, key)


def test_grid_signal_off_withdraws_the_request_and_promises_no_contactor_movement() -> None:
    risk = BY_KEY["external_signal"].risk
    assert "G-start-Anforderung zurück" in risk.de and "Verdrahtung" in risk.de
    assert "withdraws the G-start request" in risk.en and "wiring" in risk.en
    assert "löst es" not in risk.de and "releases it" not in risk.en
    docs = (ROOT / "DOCS.md").read_text(encoding="utf-8")
    assert "withdraws the G-start request" in docs and "releases an external contactor" not in docs


@pytest.mark.parametrize("lang", ["de", "en"])
def test_the_shared_messages_state_cause_and_range(lang: str) -> None:
    text = _messages(lang)
    assert "CAN-BMS" not in text and "CAN BMS" not in text
    assert ("1 bis 2000 Ah" if lang == "de" else "1 to 2000 Ah") in text
    assert (
        "Smart Load noch als AC-Kopplung" if lang == "de" else "neither Smart Load nor AC"
    ) in text
    assert (
        "die aktuelle Auslesung zeigt, dass der GEN-Anschluss als Generator eingestellt"
        if lang == "de"
        else "the latest reading shows that the GEN port is set to generator"
    ) in text
    assert (
        "(R189: 0 = GEN, 1 = GRID) nennt keinen bekannten Anschluss"
        if lang == "de"
        else "(R189: 0 = GEN, 1 = GRID) names no known port"
    ) in text


def test_the_reserved_word_banner_is_the_shared_current_or_proposed_text() -> None:
    for lang in ("de", "en"):
        text = _messages(lang)
        reason = re.search(r"'writes\.reason\.unexpected_bits': ('[^\n]*'),\n", text)
        error = re.search(r"'error\.unexpected_bits': ('[^\n]*'),\n", text)
        assert reason and error and reason.group(1) == error.group(1), lang


# -- review 71b -----------------------------------------------------------------------------


async def test_an_export_option_locked_after_the_dialog_opened_keeps_its_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, {**PEAK, "r142": 1}, export_policy="export_allowed", **LIMITS)
        row = (await rows(rig))["export_mode"]
        assert row["options"]["sell"] is None  # selectable when the dialog was opened
        rig.servers["gw1"].responder.regs[190] = 7000  # then the power moves above its limit
        status, body = await preview(rig, "deye1", "export_mode", "sell")
        assert (status, err(body)) == (409, "operation_locked")
        assert body["error"]["params"] == {
            "reason": "peak_power_exceeds_envelope",
            "companion": "generator_peak_shaving_power",
            "companion_value": 7000,
            "limit": 6000,
        }


async def test_a_late_ev_threshold_refusal_has_the_shape_of_the_activation_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:  # R117 = 35, stored threshold 80
        await _plant(rig, {"r259": 0x50DD, "r111": 1}, ev_offgrid_reserve_soc=60)
        status, body = await preview(rig, "deye1", "ev_offgrid_soc", 70)
        assert status == 200, body
        _describe(rig, ev_offgrid_reserve_soc=80)  # a second client raises the reserve
        status, body = await confirm(rig, body["preview"]["operation_id"])
        op = body["operation"]
        assert (op["status"], op["reason"]) == ("rejected", "ev_soc_below_reserve"), op
        assert op["reason_params"]["companion"] == "ev_offgrid_soc"
        assert (op["reason_params"]["companion_value"], op["reason_params"]["limit"]) == (70, 80)
        assert fc16(rig.servers["gw1"]) == []


async def test_the_direct_no_battery_refusal_and_the_row_name_the_same_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, {})
        assert (await rows(rig))["battery_low_soc"]["state"] == "ready"
        _describe(rig, battery=False, bms=False)  # a second client changes the description
        status, body = await preview(rig, "deye1", "battery_low_soc", 40)
        assert (status, err(body)) == (409, "no_battery")


def test_the_error_and_reason_texts_for_no_battery_agree() -> None:
    for lang in ("de", "en"):
        text = _messages(lang)
        reason = re.search(r"'writes\.reason\.no_battery': ('[^\n]*'),\n", text)
        error = re.search(r"'error\.no_battery': ('[^\n]*'),\n", text)
        assert reason and error and reason.group(1) == error.group(1), lang


async def test_a_noop_submit_is_audited_with_its_own_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(rig, inverters=("deye1",))
        svc = await ready(rig)
        op = await svc.submit("deye1", "battery_low_soc", 35, source="mqtt")  # already 35
        assert op["status"] == "noop"
        assert rig.servers["gw1"].responder.writes == []


# the clock rolling over (year, month, day, hour, minute and second words all change)
NEW_YEAR_EVE = _clock(2026, 12, 31, 23, 59, 59)
NEW_YEAR = {62: (27 << 8) | 1, 63: (1 << 8) | 0, 64: 0}


@pytest.mark.parametrize("key", ["tou_spain_mode", "tou_weekday_mon", "tou_weekday_sun"])
async def test_a_clock_rollover_of_all_three_words_is_no_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    value = 1 if key == "tou_spain_mode" else 0
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, NEW_YEAR_EVE)
        status, body = await preview(rig, "deye1", key, value)
        assert status == 200, body
        rig.servers["gw1"].responder.regs.update(NEW_YEAR)
        status, body = await confirm(rig, body["preview"]["operation_id"])
        assert body["operation"]["status"] == "readback_confirmed", body
        assert len(fc16(rig.servers["gw1"])) == 1


@pytest.mark.parametrize("key", ["tou_spain_mode", "tou_weekday_mon"])
async def test_a_queued_command_survives_a_clock_rollover_between_queueing_and_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    value = 1 if key == "tou_spain_mode" else 0
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, NEW_YEAR_EVE)
        svc = await ready(rig)
        permit, _, _ = await prepare_direct(svc, key, value)
        rig.servers["gw1"].responder.regs.update(NEW_YEAR)
        op = await svc._run(permit)
        assert op["status"] == "readback_confirmed", op
    async with plant_rig(tmp_path / "bad", monkeypatch) as rig:  # an impossible date still refuses
        await _plant(rig, NEW_YEAR_EVE)
        op = await _late(rig, key, value, _clock_words(2026, 2, 31))
        assert op["reason"] == "tou_clock_invalid"


@pytest.mark.parametrize(("register", "value"), [(111, 0), (150, 1500), (146, 0x0001)])
async def test_a_changed_stable_context_word_is_a_conflict_not_a_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, register: int, value: int
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, _clock(2026, 12, 4))
        status, body = await preview(rig, "deye1", "tou_weekday_mon", 0)
        assert status == 200, body
        rig.servers["gw1"].responder.regs[register] = value
        status, body = await confirm(rig, body["preview"]["operation_id"])
        assert body["operation"]["status"] == "rejected", body
        assert fc16(rig.servers["gw1"]) == []


async def test_spain_off_stays_possible_with_an_invalid_clock_at_preview_and_at_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:  # invalid when previewed
        await _plant(rig, {"r146": 0x01FE, **_clock(2026, 2, 31)})
        assert (await write(rig, "deye1", "tou_spain_mode", 0))["status"] == "readback_confirmed"
    async with plant_rig(tmp_path / "late", monkeypatch) as rig:  # invalid only at the send point
        await _plant(rig, {"r146": 0x01FE, **_clock(2026, 12, 4)})
        svc = await ready(rig)
        permit, _, _ = await prepare_direct(svc, "tou_spain_mode", 0)
        rig.servers["gw1"].responder.regs.update(_clock_words(2026, 2, 31))
        assert (await svc._run(permit))["status"] == "readback_confirmed"


# -- review 71c -----------------------------------------------------------------------------


async def test_bound_child_carries_the_failed_direction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await build_plant(
            rig, inverters=("deye1",), regs={"deye1": {"r111": 0, "r108": 100, "r128": 40}}
        )
        _describe(rig, bms=False)
        status, body = await preview(rig, "deye1", "battery_charge_current", 30)
        assert (status, err(body)) == (422, "bound_child")
        assert body["error"]["params"]["direction"] == "max"  # the child must stay at most this
        status, body = await preview(rig, "deye1", "battery_low_voltage", "50.1")
        assert (status, err(body)) == (422, "bound_child")
        assert body["error"]["params"]["direction"] == "min"  # a slot voltage must stay above it


async def test_the_stored_and_the_proposed_ev_threshold_are_told_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:  # activation: the stored value (no flag)
        await _plant(rig, {**EV, "r260": 2000}, ev_charger="grid_port", ev_charger_limit_w=3000,
                     ev_offgrid_reserve_soc=80)  # fmt: skip
        _, body = await preview(rig, "deye1", "ev_free_work", 1)
        assert "proposed" not in body["error"]["params"]
    async with plant_rig(tmp_path / "b", monkeypatch) as rig:  # send time: the proposal
        await _plant(rig, {"r259": 0x50DD, "r111": 1}, ev_offgrid_reserve_soc=60)
        _, body = await preview(rig, "deye1", "ev_offgrid_soc", 70)
        _describe(rig, ev_offgrid_reserve_soc=80)
        _, body = await confirm(rig, body["preview"]["operation_id"])
        assert body["operation"]["reason_params"]["proposed"] == 1


async def test_an_unreadable_battery_low_soc_is_a_null_value_for_the_named_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, {"r259": 0x50DD, "r111": 1, "r117": 0xFFFF}, ev_offgrid_reserve_soc=60)
        status, body = await preview(rig, "deye1", "ev_offgrid_soc", 70)
        assert (status, err(body)) == (409, "companion_invalid")
        assert body["error"]["params"] == {"companion": "battery_low_soc", "companion_value": None}


async def test_the_export_limit_refusal_carries_current_limit_and_allowance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with plant_rig(tmp_path, monkeypatch) as rig:
        await _plant(rig, {"r142": 1, "r143": 2000, "r145": 0, "r340": 2000}, export_limit_w=3000,
                     export_policy="export_allowed")  # fmt: skip
        assert (await rows(rig))["export_mode"]["options"]["sell"] is None
        rig.servers["gw1"].responder.regs[143] = 7000
        status, body = await preview(rig, "deye1", "export_mode", "sell")
        assert (status, err(body)) == (409, "operation_locked")
        assert body["error"]["params"] == {
            "reason": "export_limit_exceeded",
            "companion": "export_max_power",
            "companion_value": 7000,
            "limit": 3000,
        }


def test_the_new_texts_exist_in_both_languages() -> None:
    for lang in ("de", "en"):
        text = _messages(lang)
        for key in (
            "error.bound_child_min",
            "writes.reason.ev_soc_proposed_below_reserve",
            "writes.reason.export_limit_exceeded_values",
        ):
            assert f"'{key}'" in text, (lang, key)
