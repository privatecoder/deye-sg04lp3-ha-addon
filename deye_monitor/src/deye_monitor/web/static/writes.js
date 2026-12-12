// Settings writing in the web interface: the release per inverter (plant page) and the dialog
// "Einstellungen ändern" (inverter page). The web path always goes through this dialog: fresh
// value, preview (old -> new, raw word, peers), explicit confirmation, result with read-back and
// peers. Settings are grouped (battery protection, GRID charging, Smart Load, ToU schedule).

import { ApiError, api } from './api.js';
import { t, errorText, localText } from './i18n.js';
import { helpButton } from './common.js';
import { h, modal, toast, busy } from './ui.js';
import { state, canEdit, loadPlant, mutate, reloadAfterPlantChange } from './state.js';

const GROUPS = ['battery', 'battery_curve', 'battery_setup', 'grid_charge', 'gen', 'smart_load', 'tou', 'island', 'operation', 'signal', 'pv', 'export', 'peak_shaving', 'grid', 'engineering', 'ev'];
const SLOT_RE = /^tou_slot(\d)_(start|power|soc|voltage|grid_charge|gen_charge|spain_gm|spain_bu|spain_ch)$/;

export const writeConfig = (id) => {
  const writes = state.plant && state.plant.writes;
  return (writes && writes.inverters && writes.inverters[id]) || { allow_writes: false, operations: [] };
};

// Role of an inverter as the status view knows it: 'master', 'slave', 'single' or 'unknown'. In a
// parallel plant the master distributes these settings to every slave, so a slave is not written.
export function parallelRole(id) {
  const inv = state.inverters.find((i) => i.id === id);
  const role = inv && inv.status && inv.status.identity && inv.status.identity.role;
  if (!role) return 'unknown';
  if (!role.parallel_enable) return 'single';
  return role.master === true || role.master === 1 || role.master === 'master' ? 'master' : 'slave';
}

function masterLink() {
  const master = state.inverters.find((i) => parallelRole(i.id) === 'master');
  return master ? h('a', { href: `#/inv/${master.id}`, class: 'master-link' }, t('writes.slave_master_link', { name: master.name })) : null;
}

function slaveNotice() {
  return h('p', { class: 'banner info slave-locked', role: 'status' }, t('writes.slave_locked'), ' ', masterLink());
}

const catalogue = () => (state.plant && state.plant.writes && state.plant.writes.operations) || [];

// Model limits by rated power, as the server derives them from its constants.
function capsText() {
  const writes = (state.plant && state.plant.writes) || {};
  const caps = (writes.current_caps || []).map((c) => `${c.rated_w / 1000} kW ${c.amps} A`).join(' · ');
  return writes.charge_branch_cap ? `${caps}; ${t('writes.range.branch', { amps: writes.charge_branch_cap })}` : caps;
}

// A machine reason code as plain text (the API and MQTT keep the code): the known reason text, else a
// neutral sentence. Never a raw token.
function plainReason(code) {
  const key = `writes.reason.${code}`;
  return t(key) === key ? t('writes.reason.unlisted') : t(key);
}

// What the Home Assistant entities of this inverter show and why (from the last fresh read).
function entityLine(id) {
  const view = state.plant && state.plant.writes && state.plant.writes.entities && state.plant.writes.entities[id];
  if (!view) return null;
  const text = view.status === 'exposed'
    ? t('writes.entities.exposed')
    : t('writes.entities.other', { status: t(`writes.entities.${view.status}`), reason: view.reason ? plainReason(view.reason) : '–' });
  return h('p', { class: `note entities-state ${view.status}`, 'data-entities': id }, t('writes.entities.label'), ' ', text);
}

function rangeText(op) {
  if (op.whole_word_bool) return t('writes.range.word01');
  if (op.kind === 'bit' && op.mask !== 1) return t('writes.range.field', { mask: hex(op.mask) });
  if (op.kind === 'bit') return t('writes.range.bit');
  if (op.kind === 'time') return t('writes.range.time');
  if (op.kind === 'select') return t('writes.range.select');
  if (op.current_cap) return t('writes.range.cap', { caps: capsText() });
  if (op.power_cap) return t('writes.range.power');
  return t('writes.range.unit', { min: fmtNumber(op, op.min), max: fmtNumber(op, op.max), unit: op.unit });
}

// The range accepted now: the fresh effective bounds of the row (a zero cap is a cap, not absent;
// the commissioned floor is aligned up to the first accepted step).
function rowRange(op, row) {
  const hasCap = row.cap !== null && row.cap !== undefined;
  const hasFloor = row.floor !== null && row.floor !== undefined;
  if (!hasCap && !hasFloor) return rangeText(op);
  let low = op.min;
  if (hasFloor && row.floor > low) low += Math.ceil((row.floor - low) / op.step) * op.step;
  const unit = op.unit;
  if (hasCap && row.cap < low) return t('writes.range.empty', { cap: row.cap, min: low, unit });
  if (hasCap) return t(op.power_cap ? 'writes.range.limit_power' : 'writes.range.limit', { min: low, max: row.cap, unit });
  return t('writes.range.floor', { min: low, max: fmtNumber(op, op.max), unit });
}

// A short sentence on the gates a setting depends on (fresh reads decide at the moment of writing).
function gateText(op) {
  const gates = [];
  if (op.needs_smart_load) gates.push(t('writes.gate.smart_load'));
  if (op.requires_r111 === 1) gates.push(t('writes.gate.soc_mode'));
  if (op.requires_r111 === 0) gates.push(t('writes.gate.voltage_mode'));
  if (op.tou) gates.push(t('writes.gate.no_spain'));
  return gates.join(' ');
}

function sortedOps(ops) {
  return GROUPS.map((group) => ({ group, ops: ops.filter((op) => op.group === group) })).filter((g) => g.ops.length);
}

function fmtNumber(op, value) {
  if (value === null || value === undefined) return '–';
  return op.unit === 'V' ? Number(value).toFixed(2) : String(value);
}

// The shown name of one option of a select (the slug itself for a value the setting does not name).
function optionLabel(op, slug) {
  const option = (op.options || []).find((o) => o.slug === slug);
  return option ? localText(option.label) : String(slug);
}

function fmtValue(op, value) {
  if (value === null || value === undefined) return '–';
  if (op.kind === 'bit') return t(`writes.bit.${value ? 1 : 0}`);
  if (op.kind === 'time') return String(value);
  if (op.kind === 'select') return optionLabel(op, value);
  return `${fmtNumber(op, value)} ${op.unit}`;
}

const hex = (word) => (word === null || word === undefined ? '–' : `0x${Number(word).toString(16).toUpperCase().padStart(4, '0')}`);
const when = (seconds) => (seconds ? new Date(seconds * 1000).toLocaleString(state.lang) : '');

// -- plant page: the release ------------------------------------------------------------------

export function writesSection(inv, { onChanged }) {
  const cfg = writeConfig(inv.id);
  const ops = catalogue();
  const enabled = new Set(cfg.operations);
  const master = h('input', { type: 'checkbox', id: `writes-allow-${inv.id}`, checked: cfg.allow_writes, disabled: !canEdit() });
  const slave = parallelRole(inv.id) === 'slave';
  const boxes = ops.map((op) => {
    const box = h('input', { type: 'checkbox', value: op.key, checked: enabled.has(op.key), disabled: !canEdit() || (slave && op.synchronized), 'data-operation': op.key });
    return h('label', { class: 'option write-op' },
      box,
      h('span', { class: 'opt-text' },
        h('span', { class: 'opt-title' }, localText(op.name), helpButton(op.help, localText(op.name))),
        h('span', { class: 'opt-help' }, t('writes.op_line', { register: op.register, range: rangeText(op) })),
        h('span', { class: 'opt-help risk' }, localText(op.risk)),
        gateText(op) ? h('span', { class: 'opt-help' }, gateText(op)) : null));
  });
  const byKey = new Map(boxes.map((b, i) => [ops[i].key, b]));
  const groupBlocks = sortedOps(ops).map((g) => h('div', { class: 'write-group', 'data-group': g.group },
    h('h4', {}, t(`writes.group.${g.group}`)),
    g.ops.map((op) => byKey.get(op.key))));
  const message = h('div', { class: 'messages' });
  // Suggestion from the plant description: it only ticks boxes; nothing is saved or released here.
  const suggested = (cfg.suggested_operations || []).filter((key) => byKey.has(key));
  const suggestion = suggested.length
    ? h('div', { class: 'write-suggestion', 'data-suggestion': inv.id },
      h('p', { class: 'help' }, t('writes.suggest_intro', { n: suggested.length })),
      h('button', { class: 'btn small', type: 'button', 'data-action': 'apply-suggestion', disabled: !canEdit(), onClick: () => {
        for (const [key, label] of byKey) {
          const input = label.querySelector('input');
          if (!input.disabled) input.checked = suggested.includes(key);
        }
        message.replaceChildren(h('p', { class: 'banner info', role: 'status' }, t('writes.suggest_applied')));
      } }, t('writes.suggest_apply')))
    : h('p', { class: 'help write-suggestion', 'data-suggestion': inv.id }, t('writes.suggest_none'));
  const save = h('button', { class: 'btn small primary', type: 'button', disabled: !canEdit() }, t('writes.save'));
  save.addEventListener('click', async () => {
    const chosen = boxes.map((b) => b.querySelector('input')).filter((i) => i.checked).map((i) => i.value);
    busy(save, true);
    message.replaceChildren();
    try {
      await mutate('PUT', `api/plant/inverters/${inv.id}/writes`, { allow_writes: master.checked, operations: chosen }, state.plant.revision);
      await reloadAfterPlantChange();
      toast(t('writes.saved'), 'ok');
      onChanged();
    } catch (error) {
      message.replaceChildren(h('p', { class: 'banner error', role: 'alert' }, errorText(error)));
      if (error instanceof ApiError && error.key === 'stale_revision') await loadPlant().then(onChanged).catch(() => {});
    }
    busy(save, false);
  });
  const summary = cfg.allow_writes && cfg.operations.length
    ? t('writes.summary_on', { n: cfg.operations.length })
    : t('writes.summary_off');
  return h('details', { class: 'writes-section', 'data-writes': inv.id },
    h('summary', {}, h('span', { class: 'writes-title' }, t('plant.inv.writes')), ' ', h('span', { class: `chip ${cfg.allow_writes && cfg.operations.length ? 'warn' : ''}` }, summary)),
    h('p', { class: 'help' }, t('writes.intro')),
    entityLine(inv.id),
    slave ? slaveNotice() : null,
    suggestion,
    h('label', { class: 'option writes-master', for: `writes-allow-${inv.id}` }, master,
      h('span', { class: 'opt-text' }, h('span', { class: 'opt-title' }, t('writes.allow')), h('span', { class: 'opt-help' }, t('writes.allow_help')))),
    h('div', { class: 'write-ops' }, groupBlocks),
    h('p', { class: 'note' }, t('writes.reset_note')),
    message,
    h('div', { class: 'actions left' }, save));
}

// -- inverter page: the entrance to the dialog ----------------------------------------------------

// A slave still has the per-unit settings (registers the master does not copy).
function hasPerUnit(invId) {
  const enabled = new Set(writeConfig(invId).operations);
  return catalogue().some((op) => enabled.has(op.key) && !op.synchronized);
}

// Only the settings the master copies carry the "slaves receive this value" hint.
function hasSynchronized(invId) {
  const enabled = new Set(writeConfig(invId).operations);
  return catalogue().some((op) => enabled.has(op.key) && op.synchronized);
}

export function writesPanel(invId) {
  const root = h('section', { class: 'card writes-panel', 'aria-labelledby': 'writes-panel-title' });
  function paint() {
    const cfg = writeConfig(invId);
    const active = cfg.allow_writes && cfg.operations.length > 0;
    const role = parallelRole(invId);
    root.replaceChildren(
      h('h2', { id: 'writes-panel-title' }, t('writes.panel_title')),
      active
        ? h('p', { class: 'help' }, t('writes.panel_intro', { n: cfg.operations.length }))
        : h('p', { class: 'help' }, t('writes.panel_off'), ' ', h('a', { href: '#/plant' }, t('nav.plant'))),
      active && role === 'slave' ? slaveNotice() : null,
      active && role === 'master' && hasSynchronized(invId) ? h('p', { class: 'muted small master-hint' }, t('writes.master_hint_panel')) : null,
      h('div', { class: 'actions left' },
        h('button', { class: 'btn', id: 'open-writes', type: 'button', disabled: !active || !canEdit() || (role === 'slave' && !hasPerUnit(invId)), onClick: () => openSettingsDialog(invId) }, t('writes.panel_open'))));
  }
  paint();
  // the release is changed on the plant page: look at the stored plant again with every poll
  const refresh = () => { loadPlant().then(paint).catch(() => {}); };
  return { el: root, refresh };
}

// -- the dialog -----------------------------------------------------------------------------------

export function openSettingsDialog(invId) {
  const inv = state.inverters.find((i) => i.id === invId);
  const ops = new Map(catalogue().map((op) => [op.key, op]));
  const view = { rows: null, info: {}, loadError: null, audit: [], preview: null, result: null, busy: false, error: null, expires: 0, lateDue: 0, rereading: null };
  let timer = null;
  let lateTimer = null;
  let body = null;

  const valueText = (value) => (value === null || value === undefined ? t('value.unknown') : String(value));

  // A reason code with the values behind it (setting, value, limit). No raw code or placeholder
  // ever reaches the page: an unknown code falls back to its error text, then to a plain notice.
  const reasonText = (reason, params) => {
    const p = { ...(params || {}) };
    if (p.companion !== undefined) {
      const other = ops.get(p.companion);
      p.companion = other ? localText(other.name) : String(p.companion);
    }
    let key = `writes.reason.${reason}`;
    if (reason === 'companion_invalid' && p.companion !== undefined) key = 'writes.reason.companion_invalid_named';
    if (reason === 'parallel_slave' && p.role === 'unknown') key = 'writes.reason.parallel_role_unknown';
    if (reason === 'ev_soc_below_reserve' && p.proposed) key = 'writes.reason.ev_soc_proposed_below_reserve';
    if (reason === 'export_limit_exceeded' && p.companion_value !== undefined) key = 'writes.reason.export_limit_exceeded_values';
    for (const name of ['companion_value', 'child_value']) if (p[name] === null) p[name] = t('value.unknown');
    if (t(key) === key) key = `error.${reason}`;
    if (t(key) === key) return t('writes.reason.unlisted');
    const text = t(key, p);
    // a known template whose values are missing never shows its placeholders
    return /\{\w+\}/.test(text) ? t('writes.reason.params_missing') : text;
  };
  // the reason of a recorded refusal: a wrapper code names the real reason in its parameters
  const resultReason = (r) => {
    const code = String(r.reason).split(':')[0];
    const params = r.reason_params || {};
    if (code === 'inverter_not_ready' || code === 'operation_locked') return reasonText(params.reason || code, params);
    return reasonText(code, params);
  };

  function errorBanner(error) {
    if (!error) return null;
    let text = errorText(error);
    if (error instanceof ApiError && (error.key === 'operation_locked' || error.key === 'inverter_not_ready')) text = t(`error.${error.key}`, { reason: reasonText(error.params.reason, error.params) });
    if (error instanceof ApiError && error.key === 'parallel_slave') text = error.params.role === 'unknown' ? reasonText('parallel_slave', error.params) : t('writes.slave_locked');
    if (error instanceof ApiError && (error.key === 'companion_invalid' || ((error.key === 'threshold_order' || error.key === 'tou_order') && error.params.ordering === 'group'))) {
      const other = ops.get(error.params.companion);
      text = t(error.key === 'companion_invalid' ? 'error.companion_invalid' : 'error.group_order', { companion: other ? localText(other.name) : error.params.companion, companion_value: valueText(error.params.companion_value) });
    } else if (error instanceof ApiError && (error.key === 'threshold_order' || error.key === 'tou_order')) {
      const other = ops.get(error.params.companion);
      text = t(`error.${error.key}`, { companion: other ? localText(other.name) : error.params.companion, companion_value: valueText(error.params.companion_value), ordering: t(`writes.ordering.${error.params.ordering}`) });
    }
    if (error instanceof ApiError && error.key === 'peer_unavailable') text = t('error.peer_unavailable', { peers: (error.params.peers || []).join(', ') });
    return h('p', { class: 'banner error', role: 'alert' }, text);
  }

  async function reload() {
    try {
      const [current, audit] = await Promise.all([
        mutate('POST', `api/inverters/${invId}/writes/current`, {}),
        api('GET', `api/inverters/${invId}/writes/operations`),
      ]);
      view.rows = current.operations;
      view.info = current.info || {};
      view.audit = audit.operations;
      view.loadError = null;
    } catch (error) {
      view.loadError = error;
    }
    paint();
  }

  async function runPreview(op, raw) {
    view.error = null;
    view.busy = true;
    paint();
    try {
      const plant = await loadPlant();
      const text = String(raw).trim();
      const value = op.kind === 'button' ? 'press' : op.kind === 'bit' ? Number(raw) : op.kind === 'time' ? text : text.replace(',', '.');
      const data = await mutate('POST', `api/inverters/${invId}/writes/preview`, { operation: op.key, value }, plant.revision);
      view.preview = data.preview;
      view.expires = Date.now() + data.preview.expires_in_s * 1000;
      clearInterval(timer);
      timer = setInterval(tick, 1000);
    } catch (error) {
      view.error = error;
    }
    view.busy = false;
    paint();
  }

  function tick() {
    if (!view.preview) { clearInterval(timer); return; }
    const left = document.querySelector('.write-expiry');
    const seconds = Math.max(0, Math.ceil((view.expires - Date.now()) / 1000));
    if (left) left.textContent = seconds > 0 ? t('writes.preview.expires', { s: seconds }) : t('writes.preview.expired');
    const go = document.querySelector('#write-confirm');
    if (go && seconds === 0) go.disabled = true;
  }

  async function runConfirm() {
    const preview = view.preview;
    view.error = null;
    view.busy = true;
    paint();
    try {
      const data = await mutate('POST', `api/writes/operations/${preview.operation_id}/confirm`, {}, preview.plant_revision);
      view.result = data.operation;
      view.preview = null;
      clearInterval(timer);
      watchLate();
    } catch (error) {
      view.error = error;
      if (error instanceof ApiError && ['permit_expired', 'unknown_operation', 'operation_already_used', 'stale_revision'].includes(error.key)) view.preview = null;
    }
    view.busy = false;
    paint();
    reload();
  }

  // The record of an operation changed (later observation, read again): result and log follow.
  function applyOperation(operation) {
    if (view.result && view.result.operation_id === operation.operation_id) view.result = operation;
    view.audit = view.audit.map((o) => (o.operation_id === operation.operation_id ? operation : o));
    paint();
    watchLate();
  }

  // The second peer observation arrives on its own: count down, then fetch the record until it is in.
  function watchLate() {
    clearInterval(lateTimer);
    const late = view.result && view.result.late_observation;
    if (!late || late.status !== 'pending') return;
    const operationId = view.result.operation_id;
    view.lateDue = Date.now() + late.in_s * 1000;
    let fetching = false;
    lateTimer = setInterval(async () => {
      const left = Math.max(0, Math.ceil((view.lateDue - Date.now()) / 1000));
      for (const el of document.querySelectorAll('.late-countdown')) el.textContent = t('writes.peer.late_wait', { s: left });
      if (left > 0 || fetching) return;
      fetching = true;
      try {
        const data = await api('GET', `api/writes/operations/${operationId}`);
        if (view.result && view.result.operation_id === operationId && data.operation.late_observation.status !== 'pending') applyOperation(data.operation);
      } catch (error) { /* the next tick asks again */ }
      fetching = false;
    }, 1000);
  }

  async function runReread(operationId) {
    view.error = null;
    view.rereading = operationId;
    paint();
    try {
      const data = await mutate('POST', `api/writes/operations/${operationId}/peers`, {});
      view.rereading = null;
      applyOperation(data.operation);
      return;
    } catch (error) {
      view.error = error;
    }
    view.rereading = null;
    paint();
  }

  async function runVerify(operationId, verdict) {
    try {
      const data = await mutate('POST', `api/writes/operations/${operationId}/verification`, { state: verdict, note: '' });
      view.result = data.operation;
    } catch (error) {
      view.error = error;
    }
    paint();
    reload();
  }

  // -- pieces -----------------------------------------------------------------------------------

  // The label says what was really waited when the look came more than a second off its schedule.
  function lateSeconds(late) {
    const planned = (late && late.after_s) || 30;
    const real = late && late.observed_after_s;
    return typeof real === 'number' && Math.abs(real - planned) > 1 ? Math.round(real) : planned;
  }

  function unavailableText(reason) {
    return reason === 'identity_changed' ? t('writes.peer.identity_changed') : t('writes.peer.unavailable');
  }

  function lateCell(op, p, late) {
    if (!late) return h('td', {}, '–');
    if (late.status === 'pending') return h('td', { class: 'late pending' }, h('span', { class: 'late-countdown' }, t('writes.peer.late_wait', { s: Math.max(0, Math.ceil((view.lateDue - Date.now()) / 1000)) })));
    if (late.status !== 'done') return h('td', { class: 'late' }, t('writes.peer.late_missing'));
    const word = p.late_word;
    return h('td', { class: `late late-state ${p.late_state}` },
      word === null || word === undefined ? unavailableText(p.late_reason) : `${fmtValue(op, p.late_value)} (${hex(word)}) · ${t(`writes.peer.${p.late_state}`)}`);
  }

  function peerTable(op, peers, withLater, late) {
    if (!peers.length) return h('p', { class: 'muted' }, t('writes.peers_none'));
    return h('table', { class: 'peer-table' },
      h('thead', {}, h('tr', {}, h('th', {}, t('writes.peer.name')), h('th', {}, t('writes.peer.baseline')), withLater ? h('th', {}, t('writes.peer.later')) : null, withLater ? h('th', {}, t('writes.peer.state')) : null, withLater ? h('th', {}, t('writes.peer.late', { s: lateSeconds(late) })) : null)),
      h('tbody', {}, peers.map((p) => h('tr', { 'data-peer': p.id },
        h('th', { scope: 'row' }, p.name || p.id),
        h('td', {}, p.baseline_word === null || p.baseline_word === undefined ? t('writes.peer.unavailable') : `${fmtValue(op, p.baseline_value)} (${hex(p.baseline_word)})`),
        withLater ? h('td', {}, p.later_word === null || p.later_word === undefined ? '–' : `${fmtValue(op, p.later_value)} (${hex(p.later_word)})`) : null,
        withLater ? h('td', { class: `peer-state ${p.state}` }, t(`writes.peer.${p.state}`)) : null,
        withLater ? lateCell(op, p, late) : null))));
  }

  function rereadButton(o) {
    if (!(o.peers || []).length || ['rejected', 'pending'].includes(o.status)) return null;
    return h('button', { class: 'btn small', type: 'button', 'data-reread': o.operation_id, disabled: view.rereading === o.operation_id, onClick: () => runReread(o.operation_id) }, t('writes.reread'));
  }

  function rereadsView(op, r) {
    const reads = (r.peer_rereads || []).slice(-3).reverse();
    if (!reads.length) return null;
    const names = new Map((r.peers || []).map((p) => [p.id, p.name || p.id]));
    return h('div', { class: 'rereads' }, reads.map((read) => h('div', { class: 'reread', 'data-reread-at': String(read.at) },
      h('p', { class: 'muted small' }, t('writes.reread.at', { time: when(read.at) })),
      h('ul', {}, read.peers.map((p) => h('li', { 'data-peer': p.id }, `${names.get(p.id) || p.id}: `,
        p.word === null || p.word === undefined ? unavailableText(p.reason) : `${fmtValue(op, p.value)} (${hex(p.word)}) · ${t(`writes.peer.${p.state}`)}`))))));
  }

  function inputFor(op, id, locked, row) {
    if (op.kind === 'select') {
      const locks = (row && row.options) || {};
      return h('select', { id, disabled: locked || view.busy }, op.options.filter((o) => o.writable).map((o) => h('option', { value: o.slug, disabled: Boolean(locks[o.slug]), 'data-option': o.slug }, locks[o.slug] ? `${localText(o.label)} (${reasonText(locks[o.slug], ((row && row.option_params) || {})[o.slug])})` : localText(o.label))));
    }
    if (op.kind === 'button') return h('input', { id, type: 'hidden', value: 'press' });
    if (op.kind === 'bit') return h('select', { id, disabled: locked || view.busy }, h('option', { value: '1' }, t('writes.bit.1')), h('option', { value: '0' }, t('writes.bit.0')));
    const attrs = { id, type: 'text', inputmode: op.kind === 'time' ? 'numeric' : 'decimal', autocomplete: 'off', disabled: locked || view.busy, 'aria-describedby': `${id}-help` };
    if (op.kind === 'time') attrs.placeholder = 'HH:MM';
    return h('input', attrs);
  }

  // Per-unit settings that should agree on all units: the configured value of every unit.
  function equalHint(key) {
    const hint = view.info && view.info.equal && view.info.equal[key];
    if (!hint) return null;
    const names = new Map(state.inverters.map((i) => [i.id, i.name]));
    const shown = Object.entries(hint.values).map(([id, v]) => `${names.get(id) || id}: ${v === null ? t('value.unknown') : v}`).join(', ');
    const verdict = hint.equal === null ? 'unknown' : hint.equal ? 'same' : 'different';
    return h('p', { class: `muted small equal-hint ${verdict}`, 'data-equal': verdict }, t('writes.equal.keep'), ' ', t(`writes.equal.${verdict}`), ' ', shown);
  }

  function rowView(row, compact = false) {
    const op = ops.get(row.key);
    if (!op) return null;
    const locked = row.state !== 'ready';
    const id = `write-input-${row.key}`;
    const input = inputFor(op, id, locked, row);
    const go = h('button', { class: 'btn small', type: 'button', disabled: locked || view.busy || !canEdit(), 'data-preview': row.key }, t('writes.preview_btn'));
    go.addEventListener('click', () => runPreview(op, input.value));
    const limit = rowRange(op, row);
    const slot = SLOT_RE.exec(row.key);
    const title = compact && slot ? t(`writes.slot.${slot[2]}`) : localText(op.name);
    return h('article', { class: `write-row ${compact ? 'write-cell' : ''} ${locked ? 'locked' : ''}`, 'data-operation': row.key },
      compact ? h('h5', {}, title, helpButton(op.help, localText(op.name))) : h('h3', {}, title, helpButton(op.help, title)),
      locked
        ? h('p', { class: 'banner warn' }, t('writes.locked', { reason: reasonText(row.reason, row.reason_params) }))
        : h('p', { class: 'current' }, t('writes.current'), ': ', h('strong', { class: 'current-value' }, fmtValue(op, row.value)), ` (${hex(row.word)})`),
      h('p', { class: 'muted small', id: `${id}-help` }, limit),
      equalHint(row.key),
      compact ? null : h('p', { class: 'muted small risk' }, localText(op.risk)),
      locked ? null : h('div', { class: 'write-edit' }, op.kind === 'button' ? null : h('label', { for: id }, t('writes.input', { unit: op.unit || '' })), input, go));
  }

  // Read-only context of the ToU group: switch, weekday filter and the inverter's own clock.
  function touInfo() {
    const info = view.info && view.info.tou;
    if (!info) return null;
    const days = info.weekdays.map((on, i) => h('li', { class: on ? 'on' : 'off', 'data-day': String(i) }, t(`writes.tou.day.${i}`)));
    return h('div', { class: 'tou-info', role: 'group', 'aria-label': t('writes.tou.info_title') },
      h('h4', {}, t('writes.tou.info_title')),
      info.spain_mode ? h('p', { class: 'banner warn' }, t('writes.tou.spain')) : null,
      h('p', { class: 'tou-weekdays' }, t('writes.tou.weekdays'), ' ',
        info.weekday_filter ? h('ul', { class: 'weekday-list' }, days) : h('strong', {}, t('writes.tou.all_days'))),
      h('p', { class: 'muted small' }, t('writes.tou.weekdays_note')),
      h('p', { class: 'tou-clock' }, t('writes.tou.clock'), ': ', h('strong', { class: 'clock-value' }, info.clock || t('writes.tou.clock_invalid'))));
  }

  function slotView(n, rows) {
    return h('section', { class: 'tou-slot', 'data-slot': String(n), 'aria-label': t('writes.slot.title', { n }) },
      h('h4', {}, t('writes.slot.title', { n })),
      h('div', { class: 'slot-cells' }, rows.map((r) => rowView(r, true))));
  }

  // Read-only AFCI context: the module version (R12) and the arc-fault bit of R558.
  function afciInfo() {
    const info = view.info && view.info.afci;
    if (!info) return null;
    const fault = info.fault === null ? t('value.unknown') : t(`writes.afci.fault.${info.fault}`);
    return h('p', { class: 'muted small afci-info' }, t('writes.afci.hint', { version: info.module_version === null || info.module_version === undefined ? '–' : hex(info.module_version), fault }));
  }

  function groupView(group, rows) {
    if (group !== 'tou') return h('section', { class: 'write-group', 'data-group': group }, h('h3', { class: 'group-title' }, t(`writes.group.${group}`)), group === 'engineering' ? afciInfo() : null, rows.map((r) => rowView(r)));
    const plain = rows.filter((r) => !SLOT_RE.test(r.key));
    const slots = [1, 2, 3, 4, 5, 6].map((n) => [n, rows.filter((r) => { const m = SLOT_RE.exec(r.key); return m && Number(m[1]) === n; })]).filter(([, r]) => r.length);
    return h('section', { class: 'write-group', 'data-group': 'tou' },
      h('h3', { class: 'group-title' }, t('writes.group.tou')),
      touInfo(),
      plain.map((r) => rowView(r)),
      slots.length ? h('div', { class: 'tou-slots' }, h('p', { class: 'muted small' }, t('writes.slot.order_note')), slots.map(([n, r]) => slotView(n, r))) : null);
  }

  function rowsView() {
    const byKey = new Map(view.rows.map((r) => [r.key, r]));
    return GROUPS.map((group) => {
      const rows = catalogue().filter((op) => op.group === group && byKey.has(op.key)).map((op) => byKey.get(op.key));
      return rows.length ? groupView(group, rows) : null;
    });
  }

  function previewView(p) {
    const op = ops.get(p.operation.key);
    const role = p.inverter.role || {};
    const roleText = role.parallel === null || role.parallel === undefined ? t('value.unknown') : role.parallel ? (role.master ? t('role.master') : t('role.slave')) : t('role.single');
    const go = h('button', { class: 'btn danger', id: 'write-confirm', type: 'button', disabled: view.busy, onClick: runConfirm }, t('writes.confirm_btn'));
    return h('section', { class: 'write-preview', 'aria-labelledby': 'write-preview-title' },
      h('h3', { id: 'write-preview-title' }, t('writes.preview.title')),
      h('p', { class: 'banner warn' }, t('writes.scope')),
      h('dl', { class: 'facts' },
        h('div', { class: 'fact' }, h('dt', {}, t('writes.preview.target')), h('dd', {}, `${inv ? inv.name : p.inverter.name} · ${p.inverter.serial} · ${roleText}`)),
        h('div', { class: 'fact' }, h('dt', {}, localText(p.operation.name)), h('dd', { class: 'change' }, t('writes.preview.change', { old: fmtValue(op, p.old_value), new: fmtValue(op, p.new_value) }))),
        h('div', { class: 'fact' }, h('dt', {}, t('writes.preview.raw_title')), h('dd', {}, t('writes.preview.raw', { old: p.old_word_hex, new: p.new_word_hex, mask: p.mask_hex })))),
      h('p', { class: 'muted small risk' }, localText(p.operation.risk)),
      (p.companions || []).length ? h('div', { class: 'companions' },
        h('h4', {}, t('writes.preview.companions')),
        h('ul', {}, p.companions.map((c) => h('li', { 'data-register': String(c.register) }, `R${c.register}: ${c.value === null || c.value === undefined ? hex(c.word) : c.value}`)))) : null,
      h('h4', {}, t('writes.preview.peers')),
      peerTable(op, p.peers, false),
      role.parallel && role.master && p.peers.length && op && op.synchronized ? h('p', { class: 'muted small master-hint' }, t('writes.master_hint')) : null,
      h('p', { class: 'muted small write-expiry', 'aria-live': 'off' }, t('writes.preview.expires', { s: Math.max(0, Math.ceil((view.expires - Date.now()) / 1000)) })),
      h('div', { class: 'actions' },
        h('button', { class: 'btn', type: 'button', disabled: view.busy, onClick: () => { view.preview = null; clearInterval(timer); paint(); } }, t('common.cancel')),
        go));
  }

  function resultView(r) {
    const op = ops.get(r.operation);
    const good = r.status === 'readback_confirmed';
    const target = r.target;
    const verification = r.verification;
    const verify = (verdict) => h('button', { class: 'btn small', type: 'button', 'data-verify': verdict, onClick: () => runVerify(r.operation_id, verdict) }, t(`writes.verify.${verdict}`));
    return h('section', { class: 'write-result', 'aria-labelledby': 'write-result-title', 'data-status': r.status },
      h('h3', { id: 'write-result-title' }, t('writes.result.title')),
      h('p', { class: `banner ${good ? 'ok' : r.status === 'rejected' ? 'info' : 'warn'}`, role: 'status' },
        h('strong', { class: 'write-status' }, t(`writes.status.${r.status}`)), ' ', t(`writes.status_help.${r.status}`)),
      r.reason ? h('p', { class: 'muted small' }, t('writes.result.reason', { reason: resultReason(r) })) : null,
      h('p', { class: 'change' }, h('strong', {}, op ? localText(op.name) : r.operation), ': ', t('writes.preview.change', { old: fmtValue(op, r.old_value), new: fmtValue(op, r.requested_value) })),
      r.target && r.target.command_state && t(`writes.command.${r.target.command_state}`) !== `writes.command.${r.target.command_state}`
        ? h('p', { class: 'afci-command', 'data-command': r.target.command_state }, t(`writes.command.${r.target.command_state}`)) : null,
      r.fault ? h('p', { class: 'afci-fault', 'data-fault': r.fault.state }, t('writes.result.fault', { fault: t(`writes.afci.fault.${r.fault.state}`) }),
        ' ', t('writes.afci.fault.before', { fault: t(`writes.afci.fault.${r.fault.word_before === null || r.fault.word_before === undefined ? 'unknown' : (r.fault.word_before & r.fault.mask ? 'still_reported' : 'not_reported')}`) })) : null,
      target ? h('p', { class: 'readback' }, t('writes.result.readback', { value: target.word === null ? '–' : fmtValue(op, target.value), word: hex(target.word) })) : null,
      r.attribution === 'not_established' ? h('p', { class: 'banner warn' }, t('writes.result.unknown_note')) : null,
      h('h4', {}, t('writes.result.peers')),
      peerTable(op, r.peers || [], true, r.late_observation),
      (r.peers || []).length ? h('p', { class: 'muted small' }, t('writes.peer.late_note', { s: lateSeconds(r.late_observation) })) : null,
      parallelRole(r.inverter) === 'master' && (r.peers || []).length && op && op.synchronized ? h('p', { class: 'muted small master-hint' }, t('writes.master_hint')) : null,
      h('div', { class: 'actions left' }, rereadButton(r)),
      rereadsView(op, r),
      h('p', { class: 'note' }, t('writes.result.limits')),
      r.drift ? h('p', { class: 'banner warn' }, t('writes.result.drift', { word: hex(r.drift.word) })) : null,
      r.status === 'rejected'
        ? null
        : h('div', { class: 'verify' },
          verification ? h('p', { class: 'muted' }, t('writes.verify.recorded', { state: t(`writes.verify.${verification.state}`) })) : h('p', { class: 'muted small' }, t('writes.verify.ask')),
          h('div', { class: 'actions left' }, verify('confirmed'), verify('not_confirmed'))));
  }

  function auditView() {
    if (!view.audit.length) return h('p', { class: 'muted' }, t('writes.audit.empty'));
    return h('table', { class: 'audit-table' },
      h('thead', {}, h('tr', {}, h('th', {}, t('writes.audit.time')), h('th', {}, t('writes.audit.operation')), h('th', {}, t('writes.audit.change')), h('th', {}, t('writes.audit.status')), h('th', {}, ''))),
      h('tbody', {}, view.audit.slice(0, 10).map((o) => {
        const op = ops.get(o.operation);
        return h('tr', { 'data-operation-id': o.operation_id },
          h('td', {}, when(o.created_at)),
          h('td', {}, op ? localText(op.name) : o.operation),
          h('td', {}, `${hex(o.old_word)} → ${hex(o.new_word)}`),
          h('td', {}, t(`writes.status.${o.status}`)),
          h('td', {}, rereadButton(o)));
      })));
  }

  function paint() {
    if (!body) return;
    const parts = [];
    parts.push(h('p', { class: 'banner info write-scope' }, t('writes.scope')));
    if (view.loadError) parts.push(errorBanner(view.loadError));
    if (view.error) parts.push(errorBanner(view.error));
    if (view.preview) parts.push(previewView(view.preview));
    else if (view.rows === null && !view.loadError) parts.push(h('p', { class: 'loading', role: 'status' }, t('writes.loading')));
    else if (view.rows) {
      if (view.result) parts.push(resultView(view.result));
      parts.push(h('div', { class: 'write-rows' }, rowsView()));
    }
    parts.push(h('h3', {}, t('writes.audit.title')), auditView());
    body.replaceChildren(...parts.filter(Boolean));
  }

  return modal({
    title: t('writes.dialog_title', { name: inv ? inv.name : invId }),
    wide: true,
    onClose: () => { clearInterval(timer); clearInterval(lateTimer); },
    build() {
      body = h('div', { class: 'modal-body writes-dialog' });
      paint();
      reload();
      return body;
    },
  });
}
