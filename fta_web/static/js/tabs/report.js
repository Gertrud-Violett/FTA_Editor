/**
 * tabs/report.js -- the Report tab.
 *
 *   * "Generate report" POSTs /api/report/docx with the chosen sections, the
 *     top-N limits, the language and the diagram preview as a base64 PNG
 *     (ctx.diagramPng()); the .docx comes back as a download.
 *   * "Export Excel" is GET /api/export/xlsx (core sheet + Events + Analysis).
 *   * "Export events CSV" is built client-side from the store's tree.
 *
 * The section selection persists in localStorage `fta.report.sections`.
 * Tab contract: see tabs/host.js.
 */
import catalog from '../i18n/report.js';
import { csvCell } from './analysis_common.js';
import { fvValuesByNode } from '../ccf_util.js';

export const id = 'report';
export const advanced = true;

try {
  window.ftaShell?.registerStrings?.(catalog);
} catch (_err) {
  /* the shell registers nothing before boot; keys then show as themselves */
}

export const SECTIONS = Object.freeze([
  'metadata', 'headline', 'assumptions', 'diagram', 'events',
  'cutsets', 'importance', 'uncertainty', 'validation', 'traceability',
]);
const DEFAULT_SECTIONS = SECTIONS.filter((s) => s !== 'uncertainty');
const STORAGE_KEY = 'fta.report.sections';
const INSTALL_CMD = 'uv sync --inexact --extra report';

function readSections() {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return [...DEFAULT_SECTIONS];
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) return SECTIONS.filter((s) => parsed.includes(s));
  } catch (_err) {
    /* private mode or junk: defaults */
  }
  return [...DEFAULT_SECTIONS];
}

function writeSections(list) {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(list));
  } catch (_err) {
    /* not persisted */
  }
}

/** Blob -> base64 (no data: prefix). */
export function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error || new Error('could not read the diagram image'));
    reader.onload = () => {
      const text = String(reader.result || '');
      resolve(text.slice(text.indexOf(',') + 1));
    };
    reader.readAsDataURL(blob);
  });
}

const CSV_COLUMNS = [
  'id', 'name', 'parentId', 'depth', 'nodeType', 'gateType', 'k', 'eventKind', 'model',
  'lambda', 'T', 'tau', 'mu', 'mttr', 'probability', 'calculatedProbability',
  'requirementId', 'testRef', 'owner', 'status', 'tags', 'fmeaId', 'rpn',
  'calculatedProbabilityNote',
];

/**
 * The note beside the ROOT's calculatedProbability, which is the tree-walk value:
 * '' where it is the top-event probability (shell.rootHeadline() is null), otherwise
 * the words that say it is not (English: the columns of this file are not localised).
 */
export function rootCalculatedNote(head) {
  if (!head) return '';
  const unknown = head.pending || head.unchecked || head.updating;
  return unknown
    ? 'tree-walk value, not confirmed as the top-event probability'
    : 'tree-walk value, not the top-event probability';
}

/**
 * What the events file says of a gate above a CCF member, from the shell: the gate's value
 * from the summary (`n/a (CCF)` when the cut sets are incomplete), or, while the summary is
 * pending or stale, a note that the tree-walk value is not that gate's value. null for any
 * other node.
 */
export function ccfGateCsv(shell, id) {
  const gate = shell && typeof shell.ccfGate === 'function' ? shell.ccfGate(id) : null;
  if (gate && gate.method === 'mcub' && typeof gate.value === 'number') {
    return {
      value: gate.value,
      note: gate.truncated ? 'MCUB including CCF, truncated by the document\'s limits' : 'MCUB including CCF',
    };
  }
  if (gate) return { value: 'n/a (CCF)', note: 'n/a (CCF)' };
  if (shell && typeof shell.ccfGatePending === 'function' && shell.ccfGatePending(id)) {
    return { value: undefined, note: 'tree-walk value, not the gate value with CCF (the gate value is not known)' };
  }
  return null;
}

/**
 * The tree as CSV text (one row per node, pre-order); `rootNote` goes in the root's note
 * column. `gateInfo(id)` gives `{value, note}` for a gate above a CCF member (the shell's
 * answer by default).
 */
export function eventsCsv(tree, rootNote = '', gateInfo = null) {
  const gateOf = gateInfo || (typeof ccfGateCsv === 'function' && typeof window !== 'undefined'
    ? (id) => ccfGateCsv(window.ftaShell, id) : null);
  const lines = [CSV_COLUMNS.join(',')];
  const stack = tree ? [[tree, '', 0]] : [];
  while (stack.length) {
    const [node, parentId, depth] = stack.pop();
    const children = Array.isArray(node.children) ? node.children : [];
    const quant = node.quant && typeof node.quant === 'object' ? node.quant : {};
    const trace = node.trace && typeof node.trace === 'object' ? node.trace : {};
    const fmea = node.fmea && typeof node.fmea === 'object' ? node.fmea : {};
    const isGate = children.length > 0 || String(node.gateType || '').toUpperCase() === 'TRANSFER';
    // A leaf with a link to a CCF member is a gate for the cut sets: ask for every node.
    const gate = gateOf ? gateOf(node.id) : null;
    const row = {
      id: node.id,
      name: node.name,
      parentId,
      depth,
      nodeType: isGate ? 'gate' : 'event',
      gateType: isGate ? String(node.gateType || node.logicGate || 'OR').toUpperCase() : '',
      k: node.k,
      eventKind: node.eventKind || (isGate ? '' : 'basic'),
      model: quant.model || (isGate ? '' : 'fixed'),
      lambda: quant.lambda,
      T: quant.T,
      tau: quant.tau,
      mu: quant.mu,
      mttr: quant.mttr,
      probability: node.probability,
      calculatedProbability: gate && gate.value !== undefined ? gate.value : node.calculatedProbability,
      requirementId: trace.requirementId,
      testRef: trace.testRef,
      owner: trace.owner,
      status: trace.status,
      tags: trace.tags,
      fmeaId: fmea.id,
      rpn: fmea.rpn,
      calculatedProbabilityNote: gate && !(gate.value === undefined && depth === 0 && rootNote) ? gate.note : depth === 0 ? rootNote : '',
    };
    lines.push(CSV_COLUMNS.map((c) => csvCell(row[c])).join(','));
    for (let i = children.length - 1; i >= 0; i -= 1) {
      if (children[i] && typeof children[i] === 'object') stack.push([children[i], node.id, depth + 1]);
    }
  }
  return lines.join('\r\n') + '\r\n';
}

function safeStem(text) {
  const stem = String(text || '').replace(/[\\/:*?"<>|\u0000-\u001f]+/g, '_').trim();
  return stem || 'fta';
}

const STYLE_ID = 'report-tab-style';
const CSS = `
.report-tab { display: flex; flex-direction: column; gap: 12px; padding: 4px 2px; max-width: 760px; }
.report-tab h3 { margin: 0; font-size: 1em; }
.report-tab p { margin: 0; }
.report-tab__hint { font-size: .9em; opacity: .8; }
.report-tab__warn { color: var(--danger, #b00); font-size: .9em; }
.report-tab__sections { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 4px 12px; border: 0; margin: 0; padding: 0; }
.report-tab__sections label, .report-tab__row label { display: flex; align-items: center; gap: 6px; }
.report-tab__row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; }
.report-tab__row input[type=number] { width: 6em; }
.report-tab__actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
`;

function ensureStyle() {
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement('style');
  style.id = STYLE_ID;
  style.textContent = CSS;
  document.head.appendChild(style);
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else node.setAttribute(key, value);
  }
  for (const child of children) node.append(child);
  return node;
}

const FV_PREF = 'fta.report.fvDiagram';

function readFvPref() {
  try {
    return window.localStorage.getItem(FV_PREF) === '1';
  } catch (_err) {
    return false;
  }
}

function writeFvPref(on) {
  try {
    window.localStorage.setItem(FV_PREF, on ? '1' : '0');
  } catch (_err) {
    /* not persisted */
  }
}

export function mount(panel, ctx) {
  ensureStyle();
  const t = (key, vars) => (ctx && typeof ctx.t === 'function' ? ctx.t(key, vars) : key);
  const root = el('div', { class: 'report-tab', 'data-report-tab': '' });
  const labels = []; // [element, key, vars?] repainted on language change
  const label = (node, key, vars) => {
    labels.push([node, key, vars]);
    node.textContent = t(key, vars);
    return node;
  };

  // ---- Word report ----
  const heading = label(el('h3'), 'report.heading');
  const intro = label(el('p', { class: 'report-tab__hint' }), 'report.intro');
  const missing = el('p', { class: 'report-tab__warn', 'data-report-missing': '', hidden: '' });
  const etaNote = label(el('p', { class: 'report-tab__hint', hidden: '' }), 'report.etaNote');

  const chosen = new Set(readSections());
  const fieldset = el('fieldset', { class: 'report-tab__sections' });
  const legend = label(el('legend'), 'report.sections');
  fieldset.append(legend);
  const boxes = {};
  for (const section of SECTIONS) {
    const box = el('input', { type: 'checkbox', 'data-section': section });
    box.checked = chosen.has(section);
    box.addEventListener('change', () => {
      if (box.checked) chosen.add(section);
      else chosen.delete(section);
      writeSections(SECTIONS.filter((s) => chosen.has(s)));
      if (section === 'uncertainty' && box.checked && !mcBox.checked) mcBox.checked = true;
    });
    boxes[section] = box;
    const text = label(el('span'), 'report.section.' + section);
    fieldset.append(el('label', {}, [box, text]));
  }

  const topCut = el('input', { type: 'number', min: '1', max: '10000', value: '50', 'data-top': 'cutsets' });
  const topImp = el('input', { type: 'number', min: '1', max: '10000', value: '30', 'data-top': 'importance' });
  const limits = el('div', { class: 'report-tab__row' }, [
    el('label', {}, [label(el('span'), 'report.topCutsets'), topCut]),
    el('label', {}, [label(el('span'), 'report.topImportance'), topImp]),
  ]);

  const mcBox = el('input', { type: 'checkbox', 'data-run-uncertainty': '' });
  mcBox.checked = chosen.has('uncertainty');
  mcBox.addEventListener('change', () => {
    if (mcBox.checked && !boxes.uncertainty.checked) {
      boxes.uncertainty.checked = true;
      boxes.uncertainty.dispatchEvent(new Event('change'));
    }
  });
  // The diagram in the report coloured by Fussell-Vesely importance, with
  // its legend: what "Colour diagram by FV" shows on screen, which had no
  // way into a file. Remembered per browser, like the sections.
  const fvBox = el('input', { type: 'checkbox', 'data-report-fv': '' });
  fvBox.checked = readFvPref();
  fvBox.addEventListener('change', () => writeFvPref(fvBox.checked));
  const langSelect = el('select', { 'data-report-lang': '' });
  const langEn = el('option', { value: 'en' });
  const langJa = el('option', { value: 'ja' });
  label(langEn, 'report.lang.en');
  label(langJa, 'report.lang.ja');
  langSelect.append(langEn, langJa);
  langSelect.value = window.ftaShell?.language === 'ja' ? 'ja' : 'en';
  let langTouched = false;
  langSelect.addEventListener('change', () => { langTouched = true; });
  const options = el('div', { class: 'report-tab__row' }, [
    el('label', {}, [mcBox, label(el('span'), 'report.runUncertainty')]),
    el('label', {}, [fvBox, label(el('span'), 'report.fvDiagram')]),
    el('label', {}, [label(el('span'), 'report.language'), langSelect]),
  ]);

  /** {kind: 'fv', values} from a fresh importance run, or null when there is none. */
  async function fvOverlay() {
    if (ctx?.store?.metadata?.().mode === 'ETA') return null;
    try {
      const res = await ctx.api.post('/analysis/importance', {});
      const values = fvValuesByNode(res && res.events);
      return Object.keys(values).length ? { kind: 'fv', values } : null;
    } catch (_err) {
      return null;
    }
  }

  const generate = el('button', { type: 'button', class: 'btn btn--primary', 'data-report-generate': '' });
  label(generate, 'report.generate');
  const saveAgain = el('a', { class: 'btn', hidden: '', 'data-report-link': '' });
  const actions = el('div', { class: 'report-tab__actions' }, [generate, saveAgain]);

  // ---- other exports ----
  const otherHeading = label(el('h3'), 'report.otherExports');
  const xlsxBtn = el('button', { type: 'button', class: 'btn', 'data-report-xlsx': '' });
  label(xlsxBtn, 'report.exportXlsx');
  const csvBtn = el('button', { type: 'button', class: 'btn', 'data-report-csv': '' });
  label(csvBtn, 'report.exportCsv');
  const other = el('div', { class: 'report-tab__actions' }, [xlsxBtn, csvBtn]);

  root.append(heading, intro, missing, etaNote, fieldset, limits, options, actions, otherHeading, other);
  panel.appendChild(root);

  // The report's object URL lives as long as the "Save … again" link shows
  // it; every other download gets its own short-lived URL. One shared URL
  // would let exporting Excel or CSV revoke the report the link still
  // points at, and "Save again" would fail with a network error.
  let reportUrl = null;
  let reportLabel = null; // {name} for the link text, re-translated on a language switch
  const offer = (blob, name, keep) => {
    const url = URL.createObjectURL(blob);
    const link = el('a', { href: url, download: name });
    link.style.display = 'none';
    document.body.appendChild(link);
    link.click();
    link.remove();
    if (keep) {
      if (reportUrl) URL.revokeObjectURL(reportUrl);
      reportUrl = url;
    } else {
      // Revoked late: a download still starting must not lose its blob.
      window.setTimeout(() => URL.revokeObjectURL(url), 60000);
    }
    return url;
  };

  function applyCapabilities() {
    const caps = (ctx && typeof ctx.capabilities === 'function' && ctx.capabilities()) || {};
    const noDocx = caps.reportExport === false;
    generate.disabled = noDocx;
    missing.hidden = !noDocx;
    missing.textContent = noDocx ? t('report.unavailable', { cmd: INSTALL_CMD }) : '';
    const noXlsx = caps.excelExport === false;
    xlsxBtn.disabled = noXlsx;
    xlsxBtn.title = noXlsx ? t('report.exportXlsxUnavailable') : '';
    const mode = ctx?.store?.metadata?.().mode;
    etaNote.hidden = mode !== 'ETA';
  }

  let busy = false;
  generate.addEventListener('click', async () => {
    if (busy) return;
    const sections = SECTIONS.filter((s) => chosen.has(s));
    if (!sections.length) {
      ctx.toast(t('report.noSections'), 'notice');
      return;
    }
    busy = true;
    generate.disabled = true;
    generate.setAttribute('aria-busy', 'true');
    ctx.toast(t('report.generating'), 'info');
    try {
      // A value still in a field goes to the server before the report is made,
      // so the tables and the picture are of the same tree.
      if (typeof ctx.flushEdits === 'function') await ctx.flushEdits();
      const body = {
        sections,
        sigFigs: ctx.fmt?.sigFigs?.() || 3,
        lang: langSelect.value,
        topN: { cutsets: Number(topCut.value) || 50, importance: Number(topImp.value) || 30 },
        runUncertainty: Boolean(mcBox.checked && chosen.has('uncertainty')),
      };
      if (sections.includes('diagram') && typeof ctx.diagramPng === 'function') {
        // Plain unless asked: whatever overlay happens to be on screen does
        // not leak into the report.
        let overlay = null;
        if (fvBox.checked) {
          overlay = await fvOverlay();
          if (!overlay) ctx.toast(t('report.fvUnavailable'), 'warn');
        }
        const png = await ctx.diagramPng({ overlay });
        if (png) body.diagramPng = await blobToBase64(png);
        // No picture of the current diagram: the server draws its own, and says so.
        else ctx.toast(t('report.diagramByServer'), 'warn');
      }
      const { blob, filename } = await ctx.api.download('POST', '/report/docx', body);
      const name = filename || safeStem(ctx.store?.metadata?.().title) + '_report.docx';
      saveAgain.href = offer(blob, name, true);
      saveAgain.setAttribute('download', name);
      saveAgain.hidden = false;
      reportLabel = { name };
      saveAgain.textContent = t('report.saveAgain', reportLabel);
      ctx.toast(t('report.done', { name }), 'ok');
    } catch (err) {
      ctx.showError(err);
    } finally {
      busy = false;
      generate.removeAttribute('aria-busy');
      applyCapabilities();
    }
  });

  xlsxBtn.addEventListener('click', async () => {
    xlsxBtn.disabled = true;
    try {
      // An edit still on its way to the server is stored before the file is made.
      if (typeof ctx.flushEdits === 'function') await ctx.flushEdits();
      const { blob, filename } = await ctx.api.download(
        'GET',
        '/export/xlsx?sigFigs=' + encodeURIComponent(ctx.fmt?.sigFigs?.() || 3)
      );
      const name = filename || safeStem(ctx.store?.metadata?.().title) + '.xlsx';
      offer(blob, name);
      ctx.toast(t('report.saved', { name }), 'ok');
    } catch (err) {
      ctx.showError(err);
    } finally {
      applyCapabilities();
    }
  });

  csvBtn.addEventListener('click', async () => {
    // The file is built from the tree as stored after an edit still on its way.
    try {
      if (typeof ctx.flushEdits === 'function') await ctx.flushEdits();
    } catch (err) {
      ctx.showError(err);
      return;
    }
    const tree = ctx.store?.tree?.();
    if (!tree) {
      ctx.toast(t('report.csvEmpty'), 'notice');
      return;
    }
    // BOM so Excel opens Japanese names as UTF-8.
    const rootNote = rootCalculatedNote(window.ftaShell?.rootHeadline?.());
    const blob = new Blob(['﻿' + eventsCsv(tree, rootNote)], { type: 'text/csv;charset=utf-8' });
    const name = safeStem(ctx.store?.metadata?.().title) + '_events.csv';
    offer(blob, name);
    ctx.toast(t('report.saved', { name }), 'ok');
  });

  const repaint = () => {
    for (const [node, key, vars] of labels) node.textContent = t(key, vars);
    if (reportLabel) saveAgain.textContent = t('report.saveAgain', reportLabel);
    if (!langTouched) langSelect.value = window.ftaShell?.language === 'ja' ? 'ja' : 'en';
    applyCapabilities();
  };
  window.addEventListener('fta:language', repaint);
  const unsubscribe = ctx?.store?.subscribe ? ctx.store.subscribe(() => applyCapabilities()) : null;
  applyCapabilities();

  return {
    activate() { applyCapabilities(); },
    deactivate() {},
    onStale() { applyCapabilities(); },
    dispose() {
      window.removeEventListener('fta:language', repaint);
      if (typeof unsubscribe === 'function') unsubscribe();
      if (reportUrl) URL.revokeObjectURL(reportUrl);
      root.remove();
    },
  };
}

export default mount;
