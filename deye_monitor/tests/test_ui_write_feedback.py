"""Browser checks for review 71 (0.5.12), in German and English: the rendered refusals carry the
real setting, value and limit (no placeholder, no raw code), the proposed reserved word uses the
shared wording, a clock tick is no conflict, a reserved peak status locks the power settings and
the Grid Signal risk text promises no contactor movement. Isolated fake inverters only."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Browser, Page, expect

from tests.plant_helpers import plant_ui
from tests.test_review32_b2b import _describe
from tests.test_review34_b2b import _clock
from tests.test_review36_b2b import EV
from tests.test_ui import browser, shot  # noqa: F401
from tests.test_ui_plant import open_page
from tests.test_writes_v2 import ready
from tests.write_helpers import build_plant, fast, fc16

pytestmark = pytest.mark.ui

LANGS = pytest.mark.parametrize("lang", ["de-DE", "en-US"])
PREVIEW = {"de-DE": "Vorschau", "en-US": "Preview"}
# no placeholder, snake_case code token (reason, status, setting key) or null/undefined/NaN
LEAK = re.compile(r"\{[^}]*\}|\b[a-z]{2,}(?:_[a-z0-9]+)+\b|\bnull\b|\bundefined\b|\bNaN\b")


async def _open(browser: Browser, url: str, lang: str) -> tuple[Any, Page]:
    s = await open_page(browser, url + "#/inv/deye1", lang=lang)
    s.expected.append("409")  # a refused preview is a provoked failure
    await s.page.locator("#open-writes").click()
    return s, s.page


def _row(page: Page, key: str) -> Any:
    return page.locator("dialog").locator(f'article.write-row[data-operation="{key}"]')


async def _preview(page: Page, lang: str, key: str, value: str) -> None:
    row = _row(page, key)
    await row.locator("select").select_option(value)
    await row.get_by_role("button", name=PREVIEW[lang]).click()


@LANGS
async def test_ev_power_refusal_names_the_setting_value_and_limit(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["ev_free_work"],
                          regs={"deye1": EV})  # fmt: skip
        _describe(rig, ev_charger="grid_port", ev_charger_limit_w=3000, ev_offgrid_reserve_soc=80)
        s, page = await _open(browser, url, lang)
        await _preview(page, lang, "ev_free_work", "1")
        banner = page.locator("dialog .banner.error")
        await expect(banner).to_contain_text("7000 W")
        await expect(banner).to_contain_text("3000 W")
        await expect(banner).to_contain_text("R260")
        assert not LEAK.search(await banner.inner_text())
        assert all(f.responder.writes == [] for f in rig.servers.values())
        await shot(page, f"release72-ev-power-{lang}")
        await s.check()


@LANGS
async def test_ev_reserve_refusal_names_the_threshold_and_the_floor(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["ev_free_work"],
                          regs={"deye1": {**EV, "r260": 2000}})  # fmt: skip
        _describe(rig, ev_charger="grid_port", ev_charger_limit_w=3000, ev_offgrid_reserve_soc=80)
        s, page = await _open(browser, url, lang)
        await _preview(page, lang, "ev_free_work", "1")
        banner = page.locator("dialog .banner.error")
        await expect(banner).to_contain_text("20 %")
        await expect(banner).to_contain_text("80 %")
        assert not LEAK.search(await banner.inner_text())
        await s.check()


@LANGS
async def test_a_proposed_reserved_word_uses_the_shared_current_or_proposed_wording(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["mppt_scan"],
                          regs={"deye1": {"r341": 0xFFFB}})  # fmt: skip
        s, page = await _open(browser, url, lang)
        await _preview(page, lang, "mppt_scan", "1")  # 0xFFFB -> 0xFFFF
        banner = page.locator("dialog .banner.error")
        expected = "aktuelle oder vorgeschlagene Wert" if lang == "de-DE" else "current or proposed"
        await expect(banner).to_contain_text(expected)
        await expect(banner).not_to_contain_text(
            "Das Register enthält" if lang == "de-DE" else "register holds"
        )
        assert rig.servers["gw1"].responder.writes == []
        await s.check()


@LANGS
async def test_a_clock_tick_between_preview_and_confirmation_writes_normally(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["tou_spain_mode"],
                          regs={"deye1": {"r178": 0x2AAA, **_clock(2026, 12, 4)}})  # fmt: skip
        fast(rig)
        s, page = await _open(browser, url, lang)
        await _preview(page, lang, "tou_spain_mode", "1")
        await expect(page.locator("dialog section.write-preview")).to_be_visible()
        rig.servers["gw1"].responder.regs[64] += 1  # the device clock moves on one second
        go = "Jetzt schreiben" if lang == "de-DE" else "Write now"
        await page.locator("dialog").get_by_role("button", name=go).click()
        status = "Rücklesewert bestätigt" if lang == "de-DE" else "Read-back confirmed"
        await expect(page.locator("dialog .write-status")).to_have_text(status)
        assert len(fc16(rig.servers["gw1"])) == 1
        await s.check()


@LANGS
async def test_a_reserved_peak_status_locks_the_power_rows_with_a_plain_reason(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        keys = ["generator_peak_shaving_power", "grid_peak_shaving_power"]
        await build_plant(rig, inverters=("deye1",), operations=keys,
                          regs={"deye1": {"r178": 0xFFFF, "r133": 0, "r189": 0}})  # fmt: skip
        _describe(rig, gen_port_mode="generator", generator_capacity_w=6000, grid_limit_w=6000)
        s, page = await _open(browser, url, lang)
        for key in keys:
            row = _row(page, key)
            await expect(row).to_contain_text("R178")
            await expect(row.locator("input")).to_have_count(0)
            assert not LEAK.search(await row.inner_text())
        assert all(f.responder.writes == [] for f in rig.servers.values())
        await s.check()


@LANGS
async def test_the_grid_signal_risk_text_promises_no_contactor_movement(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["external_signal"],
                          regs={"deye1": {"r140": 1, "r133": 0}})  # fmt: skip
        _describe(rig, gen_port_mode="generator", external_signal_use="grid_contactor")
        s, page = await _open(browser, url, lang)
        row = _row(page, "external_signal")
        await row.locator("select").select_option("off")
        await row.get_by_role("button", name=PREVIEW[lang]).click()
        risk = page.locator("dialog section.write-preview .risk")
        if lang == "de-DE":
            await expect(risk).to_contain_text("G-start-Anforderung zurück")
            await expect(risk).to_contain_text("Verdrahtung und Gerät")
        else:
            await expect(risk).to_contain_text("withdraws the G-start request")
            await expect(risk).to_contain_text("wiring and equipment")
        await s.check()


def _no_leak(text: str) -> None:
    assert not LEAK.search(text), text


@LANGS
async def test_an_option_locked_after_the_dialog_opened_names_setting_value_and_limit(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        regs = {"r178": 0x2ABE, "r133": 0, "r189": 0, "r190": 2000, "r191": 5000, "r142": 1}
        await build_plant(rig, inverters=("deye1",), operations=["export_mode"],
                          regs={"deye1": regs})  # fmt: skip
        _describe(rig, gen_port_mode="generator", generator_capacity_w=3000, grid_limit_w=6000,
                  export_policy="export_allowed", utility_grid=True)  # fmt: skip
        s, page = await _open(browser, url, lang)
        rig.servers["gw1"].responder.regs[190] = 7000  # locked after the dialog was opened
        await _row(page, "export_mode").locator("select").select_option("sell")
        await _row(page, "export_mode").get_by_role("button", name=PREVIEW[lang]).click()
        banner = page.locator("dialog .banner.error")
        await expect(banner).to_contain_text("7000 W")
        await expect(banner).to_contain_text("3000 W")
        await expect(banner).to_contain_text("R190")
        _no_leak(await banner.inner_text())
        assert all(f.responder.writes == [] for f in rig.servers.values())
        await s.check()


@LANGS
async def test_a_late_ev_threshold_refusal_names_the_threshold_and_both_values(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["ev_offgrid_soc"],
                          regs={"deye1": {"r259": 0x50DD, "r111": 1}})  # fmt: skip
        _describe(rig, ev_charger="grid_port", ev_offgrid_reserve_soc=60)
        s, page = await _open(browser, url, lang)
        row = _row(page, "ev_offgrid_soc")
        await row.locator("input[type=text]").fill("70")
        await row.get_by_role("button", name=PREVIEW[lang]).click()
        await expect(page.locator("dialog section.write-preview")).to_be_visible()
        _describe(rig, ev_offgrid_reserve_soc=80)  # a second client raises the reserve
        go = "Jetzt schreiben" if lang == "de-DE" else "Write now"
        await page.locator("dialog").get_by_role("button", name=go).click()
        result = page.locator("dialog section.write-result")
        await expect(result).to_contain_text("R259")
        await expect(result).to_contain_text("70 %")
        await expect(result).to_contain_text("80 %")
        await expect(result).not_to_contain_text("R117")
        _no_leak(await result.inner_text())
        assert all(f.responder.writes == [] for f in rig.servers.values())
        await s.check()


@LANGS
async def test_a_noop_row_in_the_audit_has_a_text(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["battery_low_soc"])
        svc = await ready(rig)
        await svc.submit("deye1", "battery_low_soc", 35, source="mqtt")  # already 35: a no-op
        s, page = await _open(browser, url, lang)
        cell = page.locator("dialog .audit-table tbody tr td").nth(3)
        await expect(cell).to_have_text("Unverändert (nichts geschrieben)" if lang == "de-DE"
                                        else "Unchanged (nothing written)")  # fmt: skip
        await s.check()


@LANGS
async def test_a_second_client_removing_the_battery_gives_the_installation_description_text(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["battery_low_soc"],
                          regs={"deye1": {"r111": 1}})  # fmt: skip
        s, page = await _open(browser, url, lang)
        _describe(rig, battery=False, bms=False)
        row = _row(page, "battery_low_soc")
        await row.locator("input[type=text]").fill("40")
        await row.get_by_role("button", name=PREVIEW[lang]).click()
        banner = page.locator("dialog .banner.error")
        await expect(banner).to_contain_text(
            "Anlagenbeschreibung" if lang == "de-DE" else "installation description"
        )
        _no_leak(await banner.inner_text())
        await s.check()


@LANGS
async def test_bound_previews_show_the_localised_setting_name(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",),
                          operations=["grid_charge_current", "battery_charge_current"],
                          regs={"deye1": {"r108": 40, "r111": 1, "r128": 20}})  # fmt: skip
        s, page = await _open(browser, url, lang)
        s.expected.append("422")
        row = _row(page, "grid_charge_current")
        await row.locator("input[type=text]").fill("41")  # above the battery charge current
        await row.get_by_role("button", name=PREVIEW[lang]).click()
        banner = page.locator("dialog .banner.error")
        await expect(banner).to_contain_text("R108")
        await expect(banner).to_contain_text("40 A")
        _no_leak(await banner.inner_text())
        row = _row(page, "battery_charge_current")  # and the other way round
        await row.locator("input[type=text]").fill("10")
        await row.get_by_role("button", name=PREVIEW[lang]).click()
        await expect(banner).to_contain_text("R128")
        _no_leak(await banner.inner_text())
        await s.check()


@LANGS
async def test_a_slot_voltage_minimum_is_shown_as_a_minimum(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",),
                          operations=["battery_low_voltage", "battery_charge_current"],
                          regs={"deye1": {"r111": 0, "r108": 100, "r128": 40}})  # fmt: skip
        _describe(rig, bms=False)
        s, page = await _open(browser, url, lang)
        s.expected.append("422")
        banner = page.locator("dialog .banner.error")
        row = _row(page, "battery_low_voltage")
        await row.locator("input[type=text]").fill("50.1")
        await row.get_by_role("button", name=PREVIEW[lang]).click()
        await expect(banner).to_contain_text("erlaubt ab 50.1 V" if lang == "de-DE"
                                             else "allowed from 50.1 V")  # fmt: skip
        _no_leak(await banner.inner_text())
        row = _row(page, "battery_charge_current")  # the maximum direction keeps its wording
        await row.locator("input[type=text]").fill("30")
        await row.get_by_role("button", name=PREVIEW[lang]).click()
        await expect(banner).to_contain_text("erlaubt bis" if lang == "de-DE"
                                             else "allowed up to")  # fmt: skip
        _no_leak(await banner.inner_text())
        await s.check()


@LANGS
async def test_the_rejected_ev_proposal_is_not_called_the_stored_threshold(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["ev_offgrid_soc"],
                          regs={"deye1": {"r259": 0x50DD, "r111": 1}})  # fmt: skip
        _describe(rig, ev_charger="grid_port", ev_offgrid_reserve_soc=60)
        s, page = await _open(browser, url, lang)
        row = _row(page, "ev_offgrid_soc")
        await row.locator("input[type=text]").fill("70")
        await row.get_by_role("button", name=PREVIEW[lang]).click()
        await expect(page.locator("dialog section.write-preview")).to_be_visible()
        _describe(rig, ev_offgrid_reserve_soc=80)
        go = "Jetzt schreiben" if lang == "de-DE" else "Write now"
        await page.locator("dialog").get_by_role("button", name=go).click()
        result = page.locator("dialog section.write-result")
        await expect(result).to_contain_text("vorgeschlagene" if lang == "de-DE" else "proposed")
        await expect(result).to_contain_text("70 %")
        await expect(result).not_to_contain_text("steht auf" if lang == "de-DE" else "is at")
        _no_leak(await result.inner_text())
        await s.check()


@LANGS
async def test_an_unreadable_battery_low_soc_is_named_not_null(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["ev_offgrid_soc"],
                          regs={"deye1": {"r259": 0x50DD, "r111": 1, "r117": 0xFFFF}})  # fmt: skip
        _describe(rig, ev_charger="grid_port", ev_offgrid_reserve_soc=60)
        s, page = await _open(browser, url, lang)
        row = _row(page, "ev_offgrid_soc")
        await row.locator("input[type=text]").fill("70")
        await row.get_by_role("button", name=PREVIEW[lang]).click()
        banner = page.locator("dialog .banner.error")
        await expect(banner).to_contain_text("R117")
        await expect(banner).to_contain_text("noch unbekannt" if lang == "de-DE"
                                             else "not known yet")  # fmt: skip
        _no_leak(await banner.inner_text())
        await s.check()


@LANGS
async def test_a_stale_export_limit_preview_shows_both_wattages(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["export_mode"],
                          regs={"deye1": {"r142": 1, "r143": 2000, "r145": 0, "r340": 2000,
                                          "r178": 0x2AAA}})  # fmt: skip
        _describe(rig, export_limit_w=3000, export_policy="export_allowed", utility_grid=True)
        s, page = await _open(browser, url, lang)
        rig.servers["gw1"].responder.regs[143] = 7000
        await _row(page, "export_mode").locator("select").select_option("sell")
        await _row(page, "export_mode").get_by_role("button", name=PREVIEW[lang]).click()
        banner = page.locator("dialog .banner.error")
        await expect(banner).to_contain_text("7000 W")
        await expect(banner).to_contain_text("3000 W")
        _no_leak(await banner.inner_text())
        await s.check()


@LANGS
async def test_a_gen_mode_refusal_names_the_option_not_its_slug(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await build_plant(rig, inverters=("deye1",), operations=["gen_port_usage"],
                          regs={"deye1": {"r133": 0, "r111": 1, "r135": 80,
                                          "r137": 20}})  # fmt: skip
        _describe(rig, gen_port_mode="smart_load", bms=False)
        s, page = await _open(browser, url, lang)
        s.expected.append("422")
        await _row(page, "gen_port_usage").locator("select").select_option("smart_load")
        await _row(page, "gen_port_usage").get_by_role("button", name=PREVIEW[lang]).click()
        banner = page.locator("dialog .banner.error")
        await expect(banner).to_contain_text("Smart Load")
        _no_leak(await banner.inner_text())
        await s.check()


GO = {"de-DE": "Jetzt schreiben", "en-US": "Write now"}


async def _master_plant(rig: Any, operations: list[str]) -> None:
    from tests.test_ui_writes import roles_known

    await build_plant(rig, enable=("deye1",), operations=operations,
                      regs={"deye1": {"r336": 0x0003}, "deye2": {"r336": 0x0001}})  # fmt: skip
    fast(rig)
    await roles_known(rig)


@LANGS
async def test_a_per_unit_setting_on_the_master_promises_no_distribution(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await _master_plant(rig, ["remote_run"])
        s, page = await _open(browser, url, lang)
        hint = page.locator(".master-hint")
        await expect(page.locator("#open-writes")).to_be_enabled()
        assert await hint.count() == 0  # the panel behind the dialog: only per-unit settings
        await _preview(page, lang, "remote_run", "0")
        await expect(page.locator("dialog section.write-preview")).to_be_visible()
        assert await hint.count() == 0
        await expect(page.locator("dialog .peer-table tbody tr")).to_have_count(1)  # a peer
        await page.locator("dialog").get_by_role("button", name=GO[lang]).click()
        await expect(page.locator("dialog .write-result")).to_be_visible()
        assert await hint.count() == 0
        assert "18" not in await page.locator("dialog .write-result").inner_text()
        assert len(fc16(rig.servers["gw1"])) == 1 and fc16(rig.servers["gw2"]) == []
        await s.check()


@LANGS
async def test_a_synchronised_setting_on_the_master_still_shows_the_distribution_hint(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    async with plant_ui(tmp_path, monkeypatch) as (rig, url):
        await _master_plant(rig, ["remote_run", "battery_low_soc"])
        s, page = await _open(browser, url, lang)
        hint = page.locator(".master-hint")
        panel = page.locator(".writes-panel .master-hint")  # R80 + a copied setting released
        await expect(panel).to_have_count(1)
        limit = "nur die kopierten Einstellungen" if lang == "de-DE" else "only the copied settings"
        await expect(panel).to_contain_text(limit)
        text = await panel.inner_text()
        assert ("je Gerät" if lang == "de-DE" else "Per-unit") in text
        assert "diesen Wert" not in text and "this value" not in text  # no selected value
        row = _row(page, "battery_low_soc")
        await row.locator("input[type=text]").fill("40")
        await row.get_by_role("button", name=PREVIEW[lang]).click()
        await expect(page.locator("dialog section.write-preview .master-hint")).to_have_count(1)
        await page.locator("dialog").get_by_role("button", name=GO[lang]).click()
        await expect(page.locator("dialog .write-result .master-hint")).to_have_count(1)
        word = "Slaves" if lang == "de-DE" else "slaves"
        await expect(hint.last).to_contain_text(word)
        await s.check()
