/**
 * tabs/uncertainty.js -- the Uncertainty (Monte Carlo) tab.
 *
 * POST /api/analysis/uncertainty {n, seed?, timeLimit}. A run can take tens of
 * seconds, so it never starts by itself: the Run button is disabled while one
 * is in flight and an elapsed-time ticker shows progress. The server allows
 * one run at a time (409 BUSY otherwise). Results: summary statistics and an
 * inline SVG histogram (theme tokens only, so dark mode just works) with the
 * point estimate and the 5th/95th percentiles marked.
 *
 * The samples and seed inputs start from the document's `analysis.mc`;
 * "Save as document defaults" writes them back through POST
 * /api/analysis/settings (undoable). A blank seed saves "random".
 */
import cat from '../i18n/unc.js';
import {
  clear,
  el,
  ensureStyles,
  etaNotice,
  isEta,
  parseNumber,
  renderWarnings,
  reportError,
  translator,
} from './analysis_common.js';

window.ftaShell?.registerStrings?.(cat);

export const id = 'uncertainty';
export const advanced = true;

const SVG_NS = 'http://www.w3.org/2000/svg';
/** Largest n one interactive run accepts (routes/analysis.py MAX_MC_N). */
const RUN_MAX_N = 100000;
/** Largest n the document may store (engine.MAX_MC_N, used by the CLI). */
const SAVE_MAX_N = 1000000;
const MAX_TIME = 60;
/** The error factor "Apply to all" gives (routes/tree.py DEFAULT_ERROR_FACTOR). */
const DEFAULT_EF = 3;

/**
 * A seed the browser can send exactly: a whole number from 0 up to
 * Number.MAX_SAFE_INTEGER, or null (blank). The server takes up to 2^63 - 1,
 * but a larger number typed here would silently become a different seed.
 */
export function seedIsValid(seed) {
  return seed === null || (Number.isSafeInteger(seed) && seed >= 0);
}

/** A random seed the server accepts and the browser sends exactly. */
function drawSeed() {
  const words = new Uint32Array(1);
  window.crypto.getRandomValues(words);
  return words[0];
}

function svg(tag, attrs, text) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value !== null && value !== undefined) node.setAttribute(key, String(value));
  }
  if (text !== undefined) node.textContent = text;
  return node;
}

export function mount(panel, ctx) {
  ensureStyles();
  const t = translator(ctx);
  const fmt = (v) => ctx.fmt.prob(v);

  let result = null;
  let running = false;
  let stale = false;
  let startedAt = 0;
  let ticker = null;
  let docGen = 0; // bumped by New / Open; a run for an older document is dropped

  const root = el('div', { class: 'anl anl-uncertainty', dataset: { tab: 'uncertainty' } });
  const runBtn = el('button', { type: 'button', class: 'btn btn--primary', dataset: { role: 'run' } });
  const inN = el('input', { type: 'text', inputmode: 'numeric', dataset: { field: 'n' } });
  const inSeed = el('input', { type: 'text', inputmode: 'numeric', dataset: { field: 'seed' } });
  const inTime = el('input', { type: 'text', inputmode: 'decimal', value: '30', dataset: { field: 'timeLimit' } });
  const lblN = el('label', null, [el('span'), inN]);
  const lblSeed = el('label', null, [el('span'), inSeed]);
  const lblTime = el('label', null, [el('span'), inTime]);
  const saveBtn = el('button', { type: 'button', class: 'btn', dataset: { role: 'save-defaults' } });
  // Uncertainty is set one event at a time, in another tab. This gives every
  // basic event that has none a lognormal with error factor 3, in one step.
  const applyAllBtn = el('button', { type: 'button', class: 'btn', dataset: { role: 'apply-all' } });
  const edited = new Set(); // inputs typed in since they were filled from the document
  const status = el('span', { class: 'anl-note', 'aria-live': 'polite' });
  const toolbar = el('div', { class: 'anl-toolbar' }, [runBtn, lblN, lblSeed, saveBtn, lblTime, applyAllBtn, el('span', { class: 'anl-grow' }), status]);
  // Shown in place of the chart when every sample came out the same.
  const noSpread = el('p', { class: 'anl-note', dataset: { role: 'no-spread' }, hidden: true });
  const message = el('p', { class: 'anl-empty' });
  const stats = el('div', { class: 'anl-statgrid' });
  const meta = el('p', { class: 'anl-note' });
  const warnings = el('ul', { class: 'anl-warnings' });
  // CCF groups: beta is not sampled. The server's note is English only,
  // so the catalog text is shown (ccf.assume.sampling).
  const ccfNote = el('p', { class: 'anl-note', hidden: true, dataset: { role: 'ccf-sampling' } });
  const chartBox = el('div');
  panel.appendChild(root);

  function defaults() {
    const analysis = (ctx.store.state && ctx.store.state.analysis) || {};
    const mc = analysis.mc || {};
    // Shown as stored: clamping here would make "Save" silently lower a
    // document n above the interactive run limit.
    return { n: Number(mc.n) || 10000, seed: mc.seed };
  }

  /** Flag an input as invalid (red border, aria-invalid, optional reason). */
  function markInvalid(input, bad, reason) {
    input.classList.toggle('anl-invalid', bad);
    if (bad) input.setAttribute('aria-invalid', 'true');
    else input.removeAttribute('aria-invalid');
    input.title = bad && reason ? reason : '';
  }

  function readInputs() {
    const n = parseNumber(inN.value);
    const seed = parseNumber(inSeed.value);
    const time = parseNumber(inTime.value);
    const effN = n === null ? defaults().n : n;
    const badN = Number.isNaN(n) || !Number.isInteger(effN) || effN < 1 || effN > RUN_MAX_N;
    const badSeed = !seedIsValid(seed);
    const badTime = Number.isNaN(time) || (time !== null && (time <= 0 || time > MAX_TIME));
    const overRunMax = badN && Number.isInteger(effN) && effN > RUN_MAX_N;
    markInvalid(inN, badN, overRunMax ? t('unc.runMax', { max: RUN_MAX_N }) : '');
    markInvalid(inSeed, badSeed);
    markInvalid(inTime, badTime);
    if (overRunMax) ctx.toast(t('unc.runMax', { max: RUN_MAX_N }), 'warn');
    if (badN || badSeed || badTime) return null;
    const body = { n: effN };
    // A blank field asks for an independent run: the browser draws the seed when
    // the document has one, because the server would fall back to the document's.
    if (seed !== null) body.seed = seed;
    else if (defaults().seed !== null && defaults().seed !== undefined) body.seed = drawSeed();
    body.timeLimit = time === null ? 30 : time;
    return body;
  }

  /** Save samples and seed as `analysis.mc` (undoable). */
  async function saveDefaults() {
    const n = parseNumber(inN.value);
    const seed = parseNumber(inSeed.value);
    const badN = Number.isNaN(n) || (n !== null && (!Number.isInteger(n) || n < 1 || n > SAVE_MAX_N));
    const badSeed = !seedIsValid(seed);
    markInvalid(inN, badN);
    markInvalid(inSeed, badSeed);
    if (badN || badSeed) return;
    const mc = { seed }; // null = random (the default)
    if (n !== null) mc.n = n;
    saveBtn.disabled = true;
    try {
      const res = await ctx.api.post('/analysis/settings', { mc });
      ctx.store.applyMutation(res);
      edited.clear();
      ctx.toast(t('unc.savedDefaults'), 'ok');
    } catch (err) {
      reportError(ctx, err);
    } finally {
      saveBtn.disabled = running;
      paintToolbar();
    }
  }

  /** Basic events with no uncertainty distribution, as the server counts them. */
  function eventsWithout() {
    const root = ctx.store.tree ? ctx.store.tree() : null;
    let n = 0;
    const walk = (node) => {
      if (!node || typeof node !== 'object') return;
      const kids = Array.isArray(node.children) ? node.children : [];
      if (kids.length) {
        for (const kid of kids) walk(kid);
        return;
      }
      if (node === root) return;
      if (String(node.gateType || '').toUpperCase() === 'TRANSFER') return;
      if (String(node.eventKind || 'basic').toLowerCase() !== 'basic') return;
      const unc = node.quant && typeof node.quant === 'object' ? node.quant.unc : null;
      const dist = unc && typeof unc === 'object' ? String(unc.dist || '').trim().toLowerCase() : '';
      if (dist === '' || dist === 'none') n += 1;
    };
    walk(root);
    return n;
  }

  let applying = false;
  async function applyToAll() {
    if (applying || running) return;
    applying = true;
    paintToolbar();
    try {
      const res = await ctx.api.post('/batch/uncertainty', { ef: DEFAULT_EF });
      ctx.store.applyMutation(res);
      const n = Array.isArray(res.updatedIds) ? res.updatedIds.length : 0;
      ctx.toast(n ? t('unc.appliedAll', { n, ef: DEFAULT_EF }) : t('unc.appliedNone'), n ? 'ok' : 'info');
    } catch (err) {
      reportError(ctx, err);
    } finally {
      applying = false;
      paintToolbar();
    }
  }

  function tick() {
    const s = ((performance.now() - startedAt) / 1000).toFixed(1);
    status.textContent = t('unc.elapsed', { s });
  }

  async function run() {
    if (running) return;
    if (isEta(ctx)) {
      paint();
      return;
    }
    const body = readInputs();
    if (!body) return;
    running = true;
    startedAt = performance.now();
    ticker = setInterval(tick, 200);
    paintToolbar();
    message.hidden = true;
    tick();
    const gen = docGen;
    // The server samples the tree as it is now. An edit made while the run is
    // in flight (store identity, as tabs/host.js tracks it) leaves the answer
    // describing the tree before that edit: show it as stale.
    const sampled = ctx.store.state || {};
    try {
      const res = await ctx.api.post('/analysis/uncertainty', body);
      if (gen === docGen) {
        result = res;
        const now = ctx.store.state || {};
        stale = now.tree !== sampled.tree || now.analysis !== sampled.analysis;
      }
    } catch (err) {
      if (gen === docGen) reportError(ctx, err);
    } finally {
      running = false;
      clearInterval(ticker);
      ticker = null;
      paint();
    }
  }

  function paintToolbar() {
    runBtn.textContent = running ? t('anl.running') : t('anl.run');
    runBtn.disabled = running;
    runBtn.setAttribute('aria-busy', running ? 'true' : 'false');
    for (const input of [inN, inSeed, inTime]) input.disabled = running;
    saveBtn.disabled = running;
    saveBtn.textContent = t('unc.saveDefaults');
    saveBtn.title = t('unc.saveDefaultsTitle');
    const without = eventsWithout();
    applyAllBtn.textContent = t('unc.applyAll', { ef: DEFAULT_EF });
    applyAllBtn.title = t('unc.applyAllTitle', { n: without, ef: DEFAULT_EF });
    applyAllBtn.disabled = running || applying || without === 0;
    applyAllBtn.dataset.count = String(without);
    lblN.firstChild.textContent = t('unc.n');
    lblSeed.firstChild.textContent = t('unc.seed');
    lblSeed.title = t('unc.seedTitle');
    lblTime.firstChild.textContent = t('unc.timeLimit');
    const d = defaults();
    inN.placeholder = String(d.n);
    const docSeed = d.seed === null || d.seed === undefined ? '' : String(d.seed);
    // Blank always means a drawn seed, so the placeholder never shows the document's.
    inSeed.placeholder = t('unc.seedPlaceholder');
    // Prefilled from the document until the user types (and again after an
    // undo or a save changes the document value).
    if (!edited.has(inN) && document.activeElement !== inN) inN.value = String(d.n);
    if (!edited.has(inSeed) && document.activeElement !== inSeed) inSeed.value = docSeed;
    if (!running) status.textContent = '';
  }

  function stat(label, value, key) {
    return el('div', { class: 'anl-stat', dataset: { stat: key } }, [label + ' ', el('b', { text: value })]);
  }

  /**
   * What the document's limits did to the cut sets this run sampled, read from the run's own
   * result (its CUTSETS_TRUNCATED warning carries the limits it applied), never from the
   * headline now on screen: `{noneLeft, text}`, or null when nothing was cut. `noneLeft`: no
   * cut set was left, so every statistic is 0 only because nothing was sampled.
   */
  function runLimits() {
    const shell = window.ftaShell;
    if (!result || result.method !== 'cutsets' || !result.cutsetsTruncated) return null;
    if (!shell || typeof shell.limitsNote !== 'function') return null;
    const warning = (result.warnings || []).find((w) => w && w.code === 'CUTSETS_TRUNCATED' && w.params);
    if (!warning) return null;
    const params = warning.params;
    const by = (Array.isArray(params.by) ? params.by : []).filter((k) => k === 'order' || k === 'count' || k === 'cutoff');
    if (!by.length) return null;
    // From the number of cut sets the run sampled; a kept cut set of probability 0 is still a cut set.
    const noneLeft = result.cutsetsKept === 0;
    const limits = { maxOrder: params.maxOrder, maxCount: params.maxCount, cutoff: params.cutoff };
    return { noneLeft, text: shell.limitsNote({ truncatedBy: by, limits, noneLeft }) };
  }

  function paintStats() {
    clear(stats);
    if (!result) return;
    const cut = runLimits();
    if (cut && cut.noneLeft) {
      // No cut set is left: every sample is 0 only because nothing was sampled.
      stats.append(el('div', { class: 'anl-stat', dataset: { stat: 'none' } }, [
        el('b', { text: t('limits.noneMark') }), ' ' + cut.text,
      ]));
      return;
    }
    const mark = cut ? ' (' + t('limits.mark') + ')' : '';
    stats.append(
      stat(t('unc.stat.mean'), fmt(result.mean), 'mean'),
      stat(t('unc.stat.median'), fmt(result.median), 'median'),
      stat(t('unc.stat.p05'), fmt(result.p05), 'p05'),
      stat(t('unc.stat.p95'), fmt(result.p95), 'p95'),
      stat(t('unc.stat.std'), fmt(result.std), 'std'),
      stat(t('unc.stat.point'), fmt(result.pointEstimate) + mark, 'point')
    );
    if (cut) {
      const note = el('div', { class: 'anl-note', dataset: { role: 'limits-note' }, text: t('limits.mark') + ': ' + cut.text });
      note.style.gridColumn = '1 / -1';
      stats.append(note);
    }
  }

  function chart() {
    const hist = result && result.histogram;
    if (!hist || !hist.counts || !hist.counts.length) return null;
    const W = 640;
    const H = 220;
    const L = 12;
    const R = 12;
    const T = 22;
    const B = 34;
    const w = W - L - R;
    const h = H - T - B;
    const counts = hist.counts;
    const edges = hist.edges;
    const lo = edges[0];
    const hi = edges[edges.length - 1];
    const maxCount = Math.max(1, ...counts);
    const logBins = Boolean(hist.logBins) && lo > 0;
    const xOf = (v) => {
      if (!(hi > lo)) return L + w / 2;
      let f = logBins ? (Math.log(v) - Math.log(lo)) / (Math.log(hi) - Math.log(lo)) : (v - lo) / (hi - lo);
      if (!Number.isFinite(f)) f = 0;
      return L + Math.min(1, Math.max(0, f)) * w;
    };
    const root = svg('svg', {
      class: 'anl-chart',
      viewBox: '0 0 ' + W + ' ' + H,
      role: 'img',
      'aria-label': t('unc.chart'),
      preserveAspectRatio: 'xMidYMid meet',
    });
    root.appendChild(svg('title', null, t('unc.chart') + (logBins ? ' (' + t('unc.logScale') + ')' : '')));
    const barW = w / counts.length;
    counts.forEach((count, i) => {
      if (!count) return;
      const bh = (count / maxCount) * h;
      root.appendChild(svg('rect', {
        class: 'bar',
        x: (L + i * barW + 0.5).toFixed(2),
        y: (T + h - bh).toFixed(2),
        width: Math.max(0.5, barW - 1).toFixed(2),
        height: bh.toFixed(2),
      }, undefined)).appendChild(svg('title', null, fmt(edges[i]) + ' – ' + fmt(edges[i + 1]) + ': ' + count));
    });
    root.appendChild(svg('line', { class: 'axis', x1: L, y1: T + h + 0.5, x2: L + w, y2: T + h + 0.5 }));
    // Ticks: both ends and three inner positions (edges are on the bin grid).
    const tickIdx = [0, Math.round(counts.length / 4), Math.round(counts.length / 2), Math.round((3 * counts.length) / 4), counts.length];
    const used = new Set();
    for (const i of tickIdx) {
      if (used.has(i) || edges[i] === undefined) continue;
      used.add(i);
      const x = L + i * barW;
      root.appendChild(svg('line', { class: 'axis', x1: x, y1: T + h, x2: x, y2: T + h + 4 }));
      const anchor = i === 0 ? 'start' : i === counts.length ? 'end' : 'middle';
      root.appendChild(svg('text', { class: 'tick', x, y: T + h + 17, 'text-anchor': anchor }, fmt(edges[i])));
    }
    if (logBins) {
      root.appendChild(svg('text', { class: 'tick', x: L + w, y: H - 2, 'text-anchor': 'end' }, t('unc.logScale')));
    }
    for (const key of ['p05', 'p95']) {
      const v = result[key];
      if (v === null || v === undefined) continue;
      const x = xOf(v);
      root.appendChild(svg('line', { class: 'pct', x1: x, y1: T, x2: x, y2: T + h }));
    }
    const point = result.pointEstimate;
    const cut = runLimits();
    if (point !== null && point !== undefined) {
      const x = xOf(point);
      root.appendChild(svg('line', { class: 'marker', x1: x, y1: T - 4, x2: x, y2: T + h }));
      const anchor = x > L + w * 0.75 ? 'end' : x < L + w * 0.25 ? 'start' : 'middle';
      root.appendChild(svg('text', { class: 'marker-label', x, y: T - 8, 'text-anchor': anchor },
        t('unc.point') + ' ' + fmt(point) + (cut ? ' (' + t('limits.mark') + ')' : '')));
    }
    return root;
  }

  function paint() {
    clear(root);
    if (isEta(ctx)) {
      root.appendChild(etaNotice(ctx));
      return;
    }
    root.append(toolbar, message, stats, meta, warnings, ccfNote, noSpread, chartBox);
    ccfNote.hidden = !(result && result.ccfSampling);
    ccfNote.textContent = result && result.ccfSampling ? t('ccf.assume.sampling') : '';
    paintToolbar();
    message.hidden = Boolean(result) || running;
    message.textContent = t('unc.notRun');
    paintStats();
    meta.hidden = !result;
    const extra = [];
    if (result) {
      extra.push(t(result.method === 'tree' ? 'unc.method.tree' : 'unc.method.cutsets'));
      extra.push(t('unc.completed', {
        completed: result.completed,
        requested: result.requested,
        seed: result.seed,
        s: (result.elapsedMs / 1000).toFixed(1),
      }));
      if (stale) extra.push(t('unc.staleNote'));
      meta.textContent = extra.join(' · ');
    }
    const limitsNow = runLimits();
    // With no cut set left the line above already says so; "values cover only the sets kept" would be false.
    const list = result ? (result.warnings || []).filter((w) => !(limitsNow && limitsNow.noneLeft && w && w.code === 'CUTSETS_TRUNCATED')) : [];
    renderWarnings(ctx, warnings, list);
    if (result) {
      const certain = (result.certainEvents || []).length;
      if (certain && (result.uncertainEvents || []).length) {
        warnings.appendChild(el('li', { text: t('unc.certain', { n: certain }) }));
      }
      if (result.truncatedByTime) warnings.appendChild(el('li', { text: t('unc.truncatedByTime') }));
      warnings.hidden = warnings.childNodes.length === 0;
    }
    clear(chartBox);
    // Every sample equal (no event has a distribution, or none the top event
    // depends on): a histogram of one bar under "Std. deviation 0" looked
    // like a result. Say what is missing instead, and how to add it.
    const flat = Boolean(result) && (!(result.uncertainEvents || []).length || !(Number(result.std) > 0));
    // With no cut set left the statistics line already says there is no value: neither the
    // hint about a missing spread nor a chart of zeros is shown.
    const cutNow = runLimits();
    const noValue = Boolean(cutNow && cutNow.noneLeft);
    noSpread.hidden = !flat || noValue;
    // With uncertain events present, the missing spread is not for want of an uncertainty:
    // they are outside the cut sets sampled, have no spread, or another event fixes the
    // result. The pointer to the warnings is given only when a warning names such events.
    const uncertain = Boolean(result && (result.uncertainEvents || []).length);
    const notSampled = Boolean(result && (result.warnings || []).some((w) => w && w.code === 'MC_EVENT_NOT_SAMPLED'));
    const setKey = notSampled ? 'unc.noSpreadSetWarn' : 'unc.noSpreadSet';
    noSpread.textContent = flat && !noValue
      ? (uncertain ? t(setKey) : t('unc.noSpread', { ef: DEFAULT_EF }))
      : '';
    const figure = result && !flat ? chart() : null;
    if (figure && !noValue) chartBox.appendChild(figure);
  }

  runBtn.addEventListener('click', () => run());
  applyAllBtn.addEventListener('click', () => applyToAll());
  saveBtn.addEventListener('click', () => saveDefaults());
  for (const input of [inN, inSeed]) input.addEventListener('input', () => edited.add(input));
  for (const input of [inN, inSeed, inTime]) {
    // Escape discards what was typed since the field was focused (as in the
    // Details and Quantification forms) instead of reaching the shell.
    let before = null;
    input.addEventListener('focus', () => {
      before = { value: input.value, edited: edited.has(input) };
    });
    input.addEventListener('keydown', (event) => {
      if (event.isComposing || event.keyCode === 229) return; // IME composition
      if (event.key === 'Enter') {
        event.preventDefault();
        run();
      } else if (event.key === 'Escape' && before && input.value !== before.value) {
        event.preventDefault();
        event.stopPropagation();
        input.value = before.value;
        if (!before.edited) edited.delete(input);
        input.classList.remove('anl-invalid');
        input.removeAttribute('aria-invalid');
      }
    });
  }

  const repaint = () => paint();
  window.addEventListener('fta:language', repaint);
  // New / Open: the old document's run and typed inputs do not apply.
  const onDocument = () => {
    docGen += 1;
    result = null;
    stale = false;
    edited.clear();
    repaint();
  };
  window.addEventListener('fta:document', onDocument);
  const unSig = ctx.onSigFigs(repaint);

  paint();

  return {
    activate() {
      paint();
    },
    deactivate() {},
    onStale() {
      if (result) stale = true;
      paint();
    },
    dispose() {
      if (ticker) clearInterval(ticker);
      window.removeEventListener('fta:language', repaint);
      window.removeEventListener('fta:document', onDocument);
      if (typeof unSig === 'function') unSig();
      root.remove();
    },
  };
}

export default mount;
