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


def test_public_r80_and_distribution_texts_cite_no_owner_plant() -> None:
    """Task 76: risk, help, profile note, hints and docs state the technical fact generically."""
    import re
    from pathlib import Path

    from deye_monitor.help_texts import WRITE_HELP, sensor_help

    root = Path(__file__).parents[1]
    banned = re.compile(
        r"owner'?s? (test|recollection|field)|recollection|Erinnerung|Test des Eigent|"
        r"Eigentümers (an|stoppte)|4-unit|all four units|18 s\b|etwa 18",
        re.IGNORECASE,
    )
    risk = BY_KEY["remote_run"].risk
    texts = [
        risk.de,
        risk.en,
        *WRITE_HELP["remote_run"],
        *(sensor_help("remote_run_enable") or {}).values(),
    ]
    yaml = (root / "src/deye_monitor/profiles/sg04lp3_lv_v105_8.yaml").read_text(encoding="utf-8")
    note = yaml.split("- key: remote_run_enable", 1)[1].split("\n- key:", 1)[0]
    i18n = (root / "src/deye_monitor/web/static/i18n.js").read_text(encoding="utf-8")
    hints = [ln for ln in i18n.splitlines() if "writes.master_hint" in ln]
    assert len(hints) == 4
    for text in (*texts, note, *hints):
        assert not banned.search(text), banned.search(text)
    for doc in ("DOCS.md", "../docs/SPEC.md", "../docs/FIRST-WRITE-RUNBOOK.md"):
        assert not banned.search((root / doc).read_text(encoding="utf-8")), doc
    for en in (risk.en, WRITE_HELP["remote_run"][1]):  # the qualifications stay
        assert "parallel plant" in en and "stop" in en
    assert "F41" in risk.de and "F19" in risk.de and "nicht verifiziert" in risk.de
    assert "unverified" in risk.en and "another model" in risk.en


def test_sensor_help_profile_notes_and_docs_tell_no_installation_story() -> None:
    """Task 76b: no "one installation", "observed parallel installation" or logger / gateway /
    live-sample accounts; the technical qualification stays (conditions, unresolved cause)."""
    import re
    from pathlib import Path

    from deye_monitor.help_texts import SENSOR_HELP

    root = Path(__file__).parents[1]
    story = re.compile(
        r"one installation|observed parallel|beobachteten Parallel|an einer Anlage|Waveshare|"
        r"live SUN|\(live|Live,|live code|observed raw|unwired slave|230 V on|"
        r"1 s observation was",
        re.IGNORECASE,
    )
    for key in ("bms_power_derived", "bms_temperature", "battery_temperature"):
        for text in SENSOR_HELP[key]:
            assert not story.search(text), (key, story.search(text))
    assert "Meldet das BMS" in SENSOR_HELP["bms_power_derived"][0]
    assert "If the BMS reports" in SENSOR_HELP["bms_power_derived"][1]
    bms, inverter = SENSOR_HELP["bms_temperature"], SENSOR_HELP["battery_temperature"]

    for text in bms:  # R217: raw 0 is no data, no unresolved cause, no -82 degC claim
        assert "ungeklärt" not in text and "unresolved" not in text and "82" not in text
    assert "no data" in bms[1] and "keine Daten" in bms[0]
    assert "whole BMS block zero on a verified slave" in bms[1] and "single raw word" in bms[1]
    assert "nur dort" in inverter[0] and "0 °C" in inverter[1]  # the offset condition
    for text, unresolved in zip(inverter, ("ungeklärt", "unresolved"), strict=True):
        assert "R586" in text and "\u221282 °C" in text and unresolved in text
        assert text.index("\u221282 °C") < text.index(
            unresolved
        )  # the qualifier follows the -82 only
        assert "R217" not in text
    yaml = (root / "src/deye_monitor/profiles/sg04lp3_lv_v105_8.yaml").read_text(encoding="utf-8")
    notes = [ln for ln in yaml.splitlines() if ln.lstrip().startswith(("notes:", "\\ offset"))]
    for ln in notes:
        assert not story.search(ln), (ln[:80], story.search(ln))
    assert "0x1175 (raw-1000)/10" in yaml and "undefined" in yaml  # the technical facts stay
    for doc in ("DOCS.md", "../docs/SPEC.md"):
        assert not story.search((root / doc).read_text(encoding="utf-8")), doc


def test_the_r80_profile_note_and_spec_say_load_can_lose_supply_with_the_bypass_unverified() -> (
    None
):
    root = Path(__file__).parents[1]
    yaml = (root / "src/deye_monitor/profiles/sg04lp3_lv_v105_8.yaml").read_text(encoding="utf-8")
    note = yaml.split("- key: remote_run_enable", 1)[1].split("\n- key:", 1)[0]
    spec = (root.parent / "docs/SPEC.md").read_text(encoding="utf-8")
    r80 = spec.split("**R80 inverter soft on/off released", 1)[1].split("\n- **", 1)[0]
    for text in (note, r80):
        assert "LOAD can lose supply" in text, text[:60]
        # the accepted-grid bypass and its unverified status stand together in one clause
        assert "with the grid accepted LOAD may stay fed through the relay, unverified" in text
        assert "goes dead" not in text
