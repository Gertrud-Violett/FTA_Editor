/**
 * tabs/importance.js -- the Importance tab.
 *
 * POST /api/analysis/importance (document cut-set limits) and a table of
 * FV / Birnbaum / RAW / RRW per event, sortable by any measure. "Colour
 * diagram by FV" publishes ctx.setOverlay({kind: 'fv', values: {id: fv}});
 * turning it off, or leaving the tab, clears the overlay. A row click selects
 * the event (ctx.jumpTo).
 */
import cat from '../i18n/imp.js';
import { eventLabel, fvValuesByNode, membersOfEvent } from '../ccf_util.js';
import {
  clear,
  copyText,
  csvCell,
  debounce,
  el,
  ensureStyles,
  etaNotice,
  isEta,
  renderWarnings,
  reportError,
  translator,
} from './analysis_common.js';

window.ftaShell?.registerStrings?.(cat);

export const id = 'importance';
export const advanced = true;

const STALE_DELAY_MS = 700;
const OVERLAY_KEY = 'fta.importance.fvOverlay';

/** Column definitions; `label` null means a translated header. */
const MEASURES = [
  { key: 'fv', label: 'FV' },
  { key: 'birnbaum', label: 'Birnbaum' },
  { key: 'raw', label: 'RAW' },
  { key: 'rrw', label: 'RRW' },
];

function readOverlayPref() {
  try {
    return window.localStorage.getItem(OVERLAY_KEY) === '1';
  } catch (_err) {
    return false;
  }
}

function writeOverlayPref(on) {
  try {
    window.localStorage.setItem(OVERLAY_KEY, on ? '1' : '0');
  } catch (_err) {
    /* not persisted */
  }
}

export function mount(panel, ctx) {
  ensureStyles();
  const t = translator(ctx);
  const fmt = (v) => ctx.fmt.prob(v);

  let active = false;
  let result = null;
  let running = false;
  let seq = 0;
  let hasRun = false;
  let stale = false;
  let justActivated = false;
  let sortKey = 'fv';
  let sortDesc = true;
  let overlayOn = readOverlayPref();

  const root = el('div', { class: 'anl anl-importance', dataset: { tab: 'importance' } });
  const runBtn = el('button', { type: 'button', class: 'btn btn--primary', dataset: { role: 'run' } });
  const overlayBox = el('input', { type: 'checkbox', dataset: { role: 'fv-overlay' } });
  const overlayLabel = el('label', null, [overlayBox, el('span')]);
  const status = el('span', { class: 'anl-note', 'aria-live': 'polite' });
  // As on the Cut Sets tab: the table as CSV on the clipboard, for a
  // spreadsheet or a report. The ranking had no way out of the editor.
  const copyBtn = el('button', { type: 'button', class: 'btn', dataset: { role: 'copy' } });
  const toolbar = el('div', { class: 'anl-toolbar' }, [runBtn, overlayLabel, el('span', { class: 'anl-grow' }), status, copyBtn]);
  const basis = el('p', { class: 'anl-note' });
  const warnings = el('ul', { class: 'anl-warnings' });
  const message = el('p', { class: 'anl-empty' });
  const tableWrap = el('div', { class: 'anl-tablewrap' });
  const hint = el('p', { class: 'anl-note' });
  panel.appendChild(root);

  function applyOverlay() {
    // Stale values (an edit since the run, or a re-run that failed) describe
    // an older tree: they must not colour the changed one.
    if (!active || !overlayOn || !result || stale || isEta(ctx)) {
      ctx.setOverlay(null);
      return;
    }
    const values = fvValuesByNode(result.events);
    ctx.setOverlay({ kind: 'fv', values });
  }

  async function run() {
    if (isEta(ctx)) {
      paint();
      return;
    }
    const mine = ++seq;
    running = true;
    paintToolbar();
    const asked = ctx.store.state || {}; // the tree this answer describes
    try {
      const res = await ctx.api.post('/analysis/importance', {});
      if (mine !== seq) return;
      result = res;
      hasRun = true;
      // An edit made while the request was in flight leaves the answer stale
      // (onStale has scheduled the re-run that replaces it, which may fail).
      const now = ctx.store.state || {};
      stale = now.tree !== asked.tree || now.analysis !== asked.analysis;
    } catch (err) {
      if (mine !== seq) return;
      reportError(ctx, err);
    } finally {
      if (mine === seq) {
        running = false;
        paint();
        applyOverlay();
      }
    }
  }
  const runSoon = debounce(run, STALE_DELAY_MS);

  function paintToolbar() {
    runBtn.textContent = running ? t('anl.running') : t('anl.run');
    runBtn.disabled = running;
    overlayBox.checked = overlayOn;
    overlayLabel.lastChild.textContent = t('imp.colorFv');
    overlayLabel.title = t('imp.colorFvTitle');
    copyBtn.textContent = t('imp.copyCsv');
    copyBtn.title = t('imp.copyCsvTitle');
    copyBtn.disabled = !result || !(result.events || []).length;
    status.textContent = '';
  }

  /** The table as CSV: the rows as sorted on screen, the numbers in full. */
  function csvText() {
    const lines = [
      [t('imp.col.event'), 'id', 'q', 'FV', 'Birnbaum', 'RAW', 'RRW', t('imp.col.cutSets')].map(csvCell).join(','),
    ];
    for (const row of sortedRows()) {
      lines.push([
        eventLabel(row, t),
        row.id,
        row.q,
        row.fv,
        row.birnbaum,
        row.raw,
        row.rrwInfinite ? 'inf' : row.rrw,
        row.cutSetCount,
      ].map(csvCell).join(','));
    }
    return lines.join('\r\n') + '\r\n';
  }

  function sortedRows() {
    const rows = ((result && result.events) || []).slice();
    const value = (row) => {
      if (sortKey === 'rrw' && row.rrwInfinite) return Infinity;
      const v = row[sortKey];
      return v === null || v === undefined ? -Infinity : v;
    };
    rows.sort((a, b) => {
      const d = value(a) - value(b);
      if (d !== 0 && !Number.isNaN(d)) return sortDesc ? -d : d;
      return String(a.name).localeCompare(String(b.name));
    });
    return rows;
  }

  function paintTable() {
    clear(tableWrap);
    const rows = sortedRows();
    tableWrap.hidden = rows.length === 0;
    if (!rows.length) return;
    const table = el('table', { class: 'anl-table' });
    const headCells = [
      el('th', { text: t('imp.col.event') }),
      el('th', { class: 'num', text: 'q', title: t('imp.title.q') }),
    ];
    for (const m of MEASURES) {
      const sorted = sortKey === m.key;
      headCells.push(el('th', {
        class: 'num is-sortable' + (sorted ? ' is-sorted' : ''),
        text: m.label + (sorted ? (sortDesc ? ' ▼' : ' ▲') : ''),
        title: t('imp.title.' + m.key),
        tabindex: '0',
        role: 'button',
        'aria-sort': sorted ? (sortDesc ? 'descending' : 'ascending') : 'none',
        dataset: { sort: m.key },
      }));
    }
    headCells.push(el('th', { class: 'num', text: t('imp.col.cutSets') }));
    table.appendChild(el('thead', null, [el('tr', null, headCells)]));
    const tbody = el('tbody');
    const selected = ctx.store.selectedId;
    for (const row of rows) {
      const fvPct = row.fv === null || row.fv === undefined ? 0 : row.fv * 100;
      const rrw = row.rrwInfinite
        ? el('td', { class: 'num', text: '∞', title: t('imp.infiniteTitle') })
        : el('td', { class: 'num', text: fmt(row.rrw) });
      tbody.appendChild(el('tr', {
        tabindex: '0',
        dataset: { id: row.id },
        class: row.id === selected ? 'is-selected' : null,
      }, [
        el('td', { class: 'anl-name', text: eventLabel(row, t), title: row.id }),
        el('td', { class: 'num', text: fmt(row.q) }),
        el('td', { class: 'num anl-bar' }, [
          el('span', { class: 'anl-bar__fill', style: 'width:' + fvPct + '%' }),
          el('span', { class: 'anl-bar__text', text: fmt(row.fv) }),
        ]),
        el('td', { class: 'num', text: fmt(row.birnbaum) }),
        el('td', { class: 'num', text: fmt(row.raw) }),
        rrw,
        el('td', { class: 'num', text: String(row.cutSetCount) }),
      ]));
    }
    table.appendChild(tbody);
    tableWrap.appendChild(table);
  }

  /** True while the headline on screen is the one the limits left without a value. */
  function headlineIsNone() {
    const shell = window.ftaShell;
    return Boolean(shell) && typeof shell.headlineLimitsKind === 'function' && shell.headlineLimitsKind() === 'none';
  }

  // What the none-left text was chosen from (null when that text is not shown): the headline
  // can arrive after the run's answer, and the text is then painted again.
  let paintedHeadlineNone = null;

  function paint() {
    paintedHeadlineNone = null;
    clear(root);
    if (isEta(ctx)) {
      root.appendChild(etaNotice(ctx));
      return;
    }
    root.append(toolbar, basis, warnings, message, tableWrap, hint);
    paintToolbar();
    const rows = (result && result.events) || [];
    basis.hidden = !result;
    if (result) {
      const shell = window.ftaShell;
      const kinds = (Array.isArray(result.truncatedBy) ? result.truncatedBy : [])
        .filter((kind) => kind === 'order' || kind === 'count' || kind === 'cutoff');
      // The limits as the run applied them: the document's own, which the request leaves unchanged.
      const analysis = ctx.store.state && ctx.store.state.analysis;
      const which = shell && typeof shell.limitsPhrase === 'function'
        ? shell.limitsPhrase(kinds, analysis && analysis.cutsets) : '';
      // No cut set left: no measure can be computed. The top-event value is missing too only
      // when the headline is the MCUB; for a tree whose headline is the exact tree walk it stands.
      const noneLeft = result.truncated && Number(result.cutSetTotal) === 0;
      const headlineNone = headlineIsNone();
      paintedHeadlineNone = noneLeft ? headlineNone : null;
      basis.textContent = (noneLeft
        ? t(headlineNone ? 'limits.impNone' : 'limits.impNoSets', { which })
        : t('imp.basis', { q: fmt(result.topValue), n: result.cutSetTotal })
          + (result.truncated ? ' (' + t('limits.mark') + ')' : ''))
        + (result.truncated && !noneLeft ? ' ' + t('imp.truncated') : '')
        + (stale ? ' ' + t('anl.staleNote') : '');
    }
    const noCutSet = Boolean(result && result.truncated && Number(result.cutSetTotal) === 0);
    // With no cut set left the basis line says so; "values cover only the sets kept" would be false.
    renderWarnings(ctx, warnings, result
      ? (result.warnings || []).filter((w) => !(noCutSet && w && w.code === 'CUTSETS_TRUNCATED')) : []);
    message.hidden = rows.length > 0;
    message.textContent = result ? t('imp.none') : t('imp.notRun');
    hint.hidden = rows.length === 0;
    hint.textContent = t('imp.hint');
    paintTable();
  }

  // ---- events -----------------------------------------------------------
  function onHeader(event) {
    const th = event.target instanceof Element ? event.target.closest('th[data-sort]') : null;
    if (!th) return false;
    if (sortKey === th.dataset.sort) sortDesc = !sortDesc;
    else {
      sortKey = th.dataset.sort;
      sortDesc = true;
    }
    paintTable();
    const again = tableWrap.querySelector('th[data-sort="' + sortKey + '"]');
    if (again && event.type === 'keydown') again.focus();
    return true;
  }

  function onRow(event) {
    const tr = event.target instanceof Element ? event.target.closest('tr[data-id]') : null;
    if (!tr) return;
    const found = ((result && result.events) || []).find((e) => String(e.id) === tr.dataset.id);
    if (found && found.ccf && found.ccf.role === 'event') {
      // The CCF event is not a tree node: light up the members of its group.
      ctx.highlight(membersOfEvent(found), 'importance');
    } else {
      ctx.clearHighlight('importance');
      ctx.jumpTo(tr.dataset.id);
    }
    for (const other of tableWrap.querySelectorAll('tr[data-id]')) {
      other.classList.toggle('is-selected', other === tr);
    }
  }

  tableWrap.addEventListener('click', (event) => {
    if (!onHeader(event)) onRow(event);
  });
  tableWrap.addEventListener('keydown', (event) => {
    if (event.isComposing || event.keyCode === 229) return; // IME composition
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    if (!onHeader(event)) onRow(event);
  });
  runBtn.addEventListener('click', () => {
    runSoon.cancel();
    run();
  });
  copyBtn.addEventListener('click', async () => {
    const n = result ? (result.events || []).length : 0;
    if (!n) return;
    const ok = await copyText(csvText());
    if (ok) ctx.toast(t('imp.copied', { n }), 'info');
    else ctx.toast(t('imp.copyFailed'), 'error');
  });
  overlayBox.addEventListener('change', () => {
    overlayOn = overlayBox.checked;
    writeOverlayPref(overlayOn);
    applyOverlay();
  });

  const repaint = () => paint();
  window.addEventListener('fta:language', repaint);
  const onHeadline = () => {
    if (paintedHeadlineNone !== null && headlineIsNone() !== paintedHeadlineNone) paint();
  };
  window.addEventListener('fta:headline', onHeadline);
  // New / Open: never colour the new tree with the old document's values.
  const onDocument = () => {
    runSoon.cancel();
    seq += 1;
    running = false;
    result = null;
    hasRun = false;
    stale = false;
    ctx.setOverlay(null);
    if (active) run();
    else paint();
  };
  window.addEventListener('fta:document', onDocument);
  const unSig = ctx.onSigFigs(repaint);

  paint();

  return {
    activate() {
      active = true;
      // host.js calls onStale() synchronously right after activate() for a
      // tab that went stale in the background: re-run at once then, rather
      // than showing the old (possibly previous-document) results for the
      // debounce delay.
      justActivated = true;
      Promise.resolve().then(() => { justActivated = false; });
      if (!hasRun && !running) run();
      else {
        paint();
        applyOverlay();
      }
    },
    deactivate() {
      active = false;
      runSoon.cancel();
      ctx.setOverlay(null);
      ctx.clearHighlight('importance');
    },
    onStale() {
      // A first run still in flight answers for the tree before this change:
      // run again rather than keep that answer (see cutsets.js).
      if (!hasRun && !running) return;
      stale = true;
      paint();
      applyOverlay(); // clears it: old values must not colour the changed tree
      if (active && justActivated) {
        runSoon.cancel();
        run();
      } else if (active) runSoon();
    },
    dispose() {
      runSoon.cancel();
      window.removeEventListener('fta:language', repaint);
      window.removeEventListener('fta:headline', onHeadline);
      window.removeEventListener('fta:document', onDocument);
      if (typeof unSig === 'function') unSig();
      ctx.setOverlay(null);
      root.remove();
    },
  };
}

export default mount;
