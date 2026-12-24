// A top-event value the document's limits cut short is marked, and the page keeps its mode,
// title and date in step with the server.
//   node s_fix193_u1.js <url> <label> <root>
//
// Limits case A: the only cut set has order 7, the document's default order limit is 6, so no
//   cut set is left. The headline has no number (n/a (incomplete)), never a bare 0.
// Limits case B: the same gate under an OR with a 1e-9 event. The headline is the MCUB of what
//   is left, 1.0e-9, and says "MCUB, truncated" in Basic mode too.
// Also: the events file writes the value of a gate above a CCF member, a quick double mode
// change keeps the second change, a title or date with a line break or outer spaces is not
// "changed", and Save shows the date the server filled in.
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

function leaf(id, name, probability, extra) {
  return Object.assign({ id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] }, extra || {});
}

/** AND of seven events at 0.5, E1 repeated through a linked gate: one cut set of order 7. */
function sevenGate() {
  const kids = [];
  for (let i = 1; i <= 6; i += 1) kids.push(leaf('E' + i, 'Event ' + i, 0.5));
  kids.push(leaf('G', 'Seventh', 1.0, {
    type: 'Gate', logicGate: 'AND', links: [{ target_id: 'E1', relation: 'AND' }], children: [leaf('E7', 'Event 7', 0.5)],
  }));
  return leaf('A', 'All seven', 1.0, { type: 'Gate', logicGate: 'AND', children: kids });
}

function docNone(title) {
  const tree = leaf('root', 'Top', 1.0, { type: 'Root', children: [sevenGate()] });
  return JSON.stringify({ title, date: '2026-12-11', mode: 'FTA', tree }, null, 2);
}

function docSome(title) {
  const tree = leaf('root', 'Top', 1.0, { type: 'Root', logicGate: 'OR', children: [sevenGate(), leaf('X', 'Rare event', 1e-9)] });
  return JSON.stringify({ title, date: '2026-12-11', mode: 'FTA', tree }, null, 2);
}

/** A CCF pair under a gate; the tree has a repeated event so the headline is the MCUB. */
function docCcf(title) {
  const tree = leaf('root', 'Top', 1.0, {
    type: 'Root',
    children: [
      leaf('P', 'Pair gate', 1.0, { type: 'Gate', logicGate: 'AND', children: [leaf('M1', 'Member 1', 0.01), leaf('M2', 'Member 2', 0.01)] }),
      leaf('Q', 'Other', 1.0, { type: 'Gate', logicGate: 'OR', children: [leaf('Z', 'Other event', 0.001)] }),
    ],
  });
  return JSON.stringify({
    title, date: '2026-12-11', mode: 'FTA', fileFormatVersion: 2, tree,
    analysis: { ccfGroups: [{ id: 'g1', name: 'Pair', model: 'beta', beta: 0.1, alpha: null, testing: null, members: ['M1', 'M2'], source: 'limits test' }] },
  }, null, 2);
}

/** A CCF pair and one more event in an AND, with the order limit at 1: the CCF event (order 1) is the only cut set left or, with `none`, none is. */
function docCcfLimited(title, none) {
  const kids = [leaf('M1', 'Member 1', 0.01), leaf('M2', 'Member 2', 0.01)];
  const tree = leaf('root', 'Top', 1.0, {
    type: 'Root',
    logicGate: none ? 'AND' : 'OR',
    children: none
      ? [leaf('P', 'Pair gate', 1.0, { type: 'Gate', logicGate: 'AND', children: kids }), leaf('Z', 'Other event', 0.1)]
      : [leaf('P', 'Pair gate', 1.0, { type: 'Gate', logicGate: 'AND', children: kids }), leaf('Z', 'Other event', 0.001)],
  });
  return JSON.stringify({
    title, date: '2026-12-11', mode: 'FTA', fileFormatVersion: 2, tree,
    analysis: {
      cutsets: { maxOrder: 1 },
      ccfGroups: [{ id: 'g1', name: 'Pair', model: 'beta', beta: 0.1, alpha: null, testing: null, members: ['M1', 'M2'], source: 'limits test' }],
    },
  }, null, 2);
}

/** G = a AND b with a CCF group on a and b, and a leaf x (q = 1) with AND links to a and b. */
function docCcfLeafLink(title) {
  const tree = leaf('root', 'Top', 1.0, {
    type: 'Root',
    children: [
      leaf('G', 'Pair gate', 1.0, { type: 'Gate', logicGate: 'AND', children: [leaf('a', 'Member a', 0.01), leaf('b', 'Member b', 0.01)] }),
      leaf('x', 'Linked leaf', 1.0, { links: [{ target_id: 'a', relation: 'AND' }, { target_id: 'b', relation: 'AND' }] }),
    ],
  });
  return JSON.stringify({
    title, date: '2026-12-11', mode: 'FTA', fileFormatVersion: 2, tree,
    analysis: { ccfGroups: [{ id: 'g1', name: 'Pair', model: 'beta', beta: 0.1, alpha: null, testing: null, members: ['a', 'b'], source: 'limits test' }] },
  }, null, 2);
}

/** AND of seven independent events at 0.5: the tree walk is exact, the order limit drops the only cut set. */
function docPlainSeven(title) {
  const kids = [];
  for (let i = 1; i <= 7; i += 1) kids.push(leaf('E' + i, 'Event ' + i, 0.5));
  const tree = leaf('root', 'Top', 1.0, { type: 'Root', logicGate: 'AND', children: kids });
  return JSON.stringify({ title, date: '2026-12-11', mode: 'FTA', tree }, null, 2);
}

/** CSV text to rows of cells (quoted cells may hold commas, quotes and line breaks). */
function parseCsv(textIn) {
  const rows = [];
  let row = [];
  let cell = '';
  let quoted = false;
  const src = textIn.replace(/^\uFEFF/, '');
  for (let i = 0; i < src.length; i += 1) {
    const c = src[i];
    if (quoted) {
      if (c === '"' && src[i + 1] === '"') { cell += '"'; i += 1; } else if (c === '"') quoted = false; else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === ',') { row.push(cell); cell = ''; } else if (c === '\n' || c === '\r') {
      if (c === '\r' && src[i + 1] === '\n') i += 1;
      row.push(cell); rows.push(row); row = []; cell = '';
    } else cell += c;
  }
  if (cell !== '' || row.length) { row.push(cell); rows.push(row); }
  return rows.filter((r) => r.length > 1 || r[0] !== '');
}

async function run(url, label, root) {
  L.setSection('fix193_u1[' + label + ']');
  const write = (name, text) => {
    const file = path.join(root, 'fix193u1_' + name + '_' + label + '.json');
    fs.writeFileSync(file, text);
    return file;
  };
  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 } }); // Basic mode: no Advanced pref
  const { page } = app;

  const open = async (file) => {
    const opened = await app.api('post', '/file/open', { path: file, force: true });
    L.check('opened ' + path.basename(file), !opened.__error, opened);
    await page.reload();
    await L.waitBoot(page);
    await app.waitDiagram(60000);
    await app.settle(1500);
  };
  const text = (selector) => page.evaluate((s) => {
    const e = document.querySelector(s);
    return e ? e.textContent.replace(/\s+/g, ' ').trim() : null;
  }, selector);
  const title = (selector) => page.evaluate((s) => {
    const e = document.querySelector(s);
    return e ? e.getAttribute('title') || '' : null;
  }, selector);
  const surfaces = async (lang) => {
    await app.setLanguage(lang);
    await app.settle(600);
    const out = {};
    out.value = await text('#headline-value');
    out.ccf = await text('#headline-ccf');
    out.ccfTitle = await title('#headline-ccf');
    await app.clickTab('details');
    await app.selectTreeNode('root');
    out.detailsNote = await text('#details-root .fta-details-meta .fta-details-calc-note');
    out.detailsNoteTitle = await title('#details-root .fta-details-meta .fta-details-calc-note');
    out.caption = await text('.diagram__caption');
    return out;
  };

  // ---- A. no cut set left ------------------------------------------------------------------
  await open(write('none', docNone('Limits none')));
  const sum = await app.api('get', '/analysis/summary');
  L.check('A: the server says incomplete because of the limits',
    sum.headlineMethod === 'incomplete' && sum.incompleteReason === 'limits' && sum.headline === null, sum);
  let s = await surfaces('en');
  await app.shot('fix193_u1_none_en_' + label);
  L.check('A en: the top bar says n/a (incomplete), not 0', /n\/a \(incomplete\)/.test(s.ccf || '') && !/^0$/.test(s.value || ''), s);
  L.check('A en: the top bar explains it with the limits', /order above 6/.test(s.ccfTitle || '') && /Raise the limits/.test(s.ccfTitle || ''), s);
  L.check('A en: the root of Node Details says n/a (incomplete)', /n\/a \(incomplete\)/.test(s.detailsNote || ''), s);
  L.check('A en: the diagram says the top box is n/a (incomplete)', /n\/a \(incomplete\)/.test(s.caption || ''), s);
  L.check('A en: the diagram caption names the limit and has no placeholder', /order above 6/.test(s.caption || '') && !/[{}]/.test(s.caption || ''), s.caption);
  s = await surfaces('ja');
  await app.shot('fix193_u1_none_ja_' + label);
  L.check('A ja: the top bar says n/a（不完全）', /n\/a（不完全）/.test(s.ccf || '') && /次数 6 超/.test(s.ccfTitle || ''), s);
  L.check('A ja: the root of Node Details says n/a（不完全）', /n\/a（不完全）/.test(s.detailsNote || ''), s);
  L.check('A ja: the diagram caption says n/a（不完全）', /n\/a（不完全）/.test(s.caption || ''), s);
  L.check('A ja: the diagram caption names the limit and has no placeholder', /次数 6 超/.test(s.caption || '') && !/[{}]/.test(s.caption || ''), s.caption);
  await app.setLanguage('en');
  await app.setAdvanced(true);
  await app.clickTab('importance');
  await app.settle(1200);
  const basis = await text('#tabpanel-importance');
  L.check('A: Importance says n/a (incomplete), not Q = 0', /n\/a \(incomplete\)/.test(basis || '') && !/Q\s*=\s*0\b/.test(basis || ''), basis);
  const runUncertainty = async () => {
    await app.clickTab('uncertainty');
    await page.locator('#tabpanel-uncertainty [data-role="run"]').click();
    await page.waitForSelector('#tabpanel-uncertainty [data-stat]', { timeout: 60000 });
    await app.settle(500);
    return page.evaluate(() => {
      const panel = document.querySelector('#tabpanel-uncertainty');
      const stat = (key) => { const e = panel.querySelector('[data-stat="' + key + '"]'); return e ? e.textContent.replace(/\s+/g, ' ').trim() : null; };
      return { text: panel.textContent.replace(/\s+/g, ' ').trim(), mean: stat('mean'), median: stat('median'), point: stat('point'), none: stat('none') };
    });
  };
  let unc = await runUncertainty();
  L.check('A: Uncertainty says n/a (incomplete) and shows no statistic of 0',
    /n\/a \(incomplete\)/.test(unc.none || '') && /order above 6/.test(unc.none || '') && unc.mean === null && unc.median === null && unc.point === null, unc);
  await app.setLanguage('ja');
  await app.settle(600);
  unc = await page.evaluate(() => { const e = document.querySelector('#tabpanel-uncertainty [data-stat="none"]'); return e ? e.textContent : null; });
  L.check('A ja: Uncertainty says n/a（不完全） with the limit', /n\/a（不完全）/.test(unc || '') && /次数 6 超/.test(unc || ''), unc);
  await app.setLanguage('en');

  // ---- B. some cut sets left ---------------------------------------------------------------
  await open(write('some', docSome('Limits some')));
  s = await surfaces('en');
  await app.shot('fix193_u1_some_en_' + label);
  L.check('B en: the top bar value is the MCUB of what is left', /^1\.00e-9$|^1e-9$|1\.0*e-9/.test(s.value || ''), s);
  L.check('B en: the top bar says MCUB, truncated in Basic mode', /MCUB, truncated/.test(s.ccf || ''), s);
  L.check('B en: the top bar explains which limit', /order above 6/.test(s.ccfTitle || '') && /can be higher/.test(s.ccfTitle || ''), s);
  L.check('B en: the root of Node Details says MCUB, truncated', /MCUB, truncated/.test(s.detailsNote || ''), s);
  L.check('B en: the diagram caption says MCUB, truncated', /MCUB, truncated/.test(s.caption || ''), s);
  L.check('B en: the diagram caption names the limit and has no placeholder', /order above 6/.test(s.caption || '') && !/[{}]/.test(s.caption || ''), s.caption);
  s = await surfaces('ja');
  L.check('B ja: the top bar says MCUB、打ち切り', /MCUB、打ち切り/.test(s.ccf || '') && /次数 6 超/.test(s.ccfTitle || ''), s);
  L.check('B ja: the root of Node Details says MCUB、打ち切り', /MCUB、打ち切り/.test(s.detailsNote || ''), s);
  L.check('B ja: the diagram caption says MCUB、打ち切り', /MCUB、打ち切り/.test(s.caption || ''), s);
  L.check('B ja: the diagram caption names the limit and has no placeholder', /次数 6 超/.test(s.caption || '') && !/[{}]/.test(s.caption || ''), s.caption);
  await app.setLanguage('en');
  await app.setAdvanced(true);
  await app.clickTab('cutsets');
  await app.settle(1200);
  const cs = await text('#tabpanel-cutsets');
  L.check('B: the Cut Sets tab marks the MCUB as truncated', /MCUB, truncated/.test(cs || ''), cs && cs.slice(0, 300));
  unc = await runUncertainty();
  L.check('B: Uncertainty marks the point estimate and the statistics MCUB, truncated',
    /MCUB, truncated/.test(unc.point || '') && /order above 6/.test(unc.text || '') && unc.mean !== null, unc);
  await app.setLanguage('ja');
  await app.settle(600);
  unc = await runUncertainty();
  L.check('B ja: Uncertainty marks the point estimate MCUB、打ち切り', /MCUB、打ち切り/.test(unc.point || '') && /次数 6 超/.test(unc.text || ''), unc);
  await app.setLanguage('en');

  // ---- the events file ----------------------------------------------------------------
  await open(write('ccf', docCcf('Events file')));
  const csv = await page.evaluate(async () => {
    const report = await import('/static/js/tabs/report.js');
    const st = (await import('/static/js/store.js')).store.state;
    return {
      hasHelper: typeof report.ccfGateCsv === 'function',
      text: report.eventsCsv(st.tree, ''),
    };
  });
  const rows = csv.text.split(/\r\n/).filter(Boolean).map((line) => line.split(','));
  const head = rows[0];
  const col = (name) => head.indexOf(name);
  const pairRow = rows.find((r) => r[0] === 'P');
  const gate = await app.api('get', '/analysis/summary');
  const expected = gate.ccfGates && gate.ccfGates.P ? gate.ccfGates.P.value : null;
  L.check('events file: the events file writes the gate value of a gate above a CCF member',
    !!pairRow && expected !== null && Math.abs(Number(pairRow[col('calculatedProbability')]) - expected) <= expected * 1e-3, { pairRow, expected });

  // ---- the diagram caption of a CCF document under the limits ------------------------------
  for (const none of [false, true]) {
    const tag = none ? 'none left' : 'some left';
    await open(write(none ? 'ccfnone' : 'ccfsome', docCcfLimited('CCF ' + tag, none)));
    const sumC = await app.api('get', '/analysis/summary');
    L.check('ccf ' + tag + ': the server marks the headline by the limits',
      none ? sumC.headlineMethod === 'incomplete' && sumC.incompleteReason === 'limits' : sumC.headlineMethod === 'mcub' && sumC.truncated === true, sumC);
    for (const lang of ['en', 'ja']) {
      await app.setLanguage(lang);
      await app.settle(600);
      const cap = await text('.diagram__caption');
      const named = lang === 'en' ? /order above 1/ : /次数 1 超/;
      L.check('ccf ' + tag + ' ' + lang + ': the diagram caption names the limit and has no placeholder', named.test(cap || '') && !/[{}]/.test(cap || ''), cap);
    }
    await app.setLanguage('en');
  }

  // ---- the events file through the button -----------------------------------------------
  const exportEvents = async (name) => {
    await app.clickTab('report');
    await page.waitForSelector('[data-report-csv]');
    const [download] = await Promise.all([page.waitForEvent('download', { timeout: 30000 }), page.locator('[data-report-csv]').click()]);
    const file = path.join(L.OUT, 'fix193u1_' + name + '_' + label + '.csv');
    await download.saveAs(file);
    const table = parseCsv(fs.readFileSync(file, 'utf8'));
    const names = table[0];
    const at = (key) => names.indexOf(key);
    const byId = {};
    for (const r of table.slice(1)) {
      byId[r[at('id')]] = { value: r[at('calculatedProbability')], note: r[at('calculatedProbabilityNote')] };
    }
    return byId;
  };
  await open(write('leaflink', docCcfLeafLink('Leaf link')));
  const sumLeaf = await app.api('get', '/analysis/summary');
  const gatesLeaf = sumLeaf.ccfGates || {};
  L.check('events file: the server gives a gate value to the pair gate and to the leaf linked to its members',
    Boolean(gatesLeaf.G) && Boolean(gatesLeaf.x), gatesLeaf);
  const leafRows = await exportEvents('leaflink');
  const near = (got, want) => Number.isFinite(Number(got)) && Math.abs(Number(got) - want) <= Math.abs(want) * 1e-3;
  L.check('events file: the exported pair gate has the gate value with CCF and a note',
    Boolean(gatesLeaf.G) && near(leafRows.G && leafRows.G.value, gatesLeaf.G.value) && Boolean(leafRows.G.note), { row: leafRows.G, want: gatesLeaf.G });
  L.check('events file: the exported leaf with links to members has the gate value with CCF and a note',
    Boolean(gatesLeaf.x) && near(leafRows.x && leafRows.x.value, gatesLeaf.x.value) && Boolean(leafRows.x.note), { row: leafRows.x, want: gatesLeaf.x });

  // The summary is still on its way: the file says so for every gate above a member.
  let releaseSummary;
  const heldSummary = new Promise((resolve) => { releaseSummary = resolve; });
  await page.route('**/api/analysis/summary*', async (route) => { await heldSummary; await route.continue().catch(() => {}); });
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('#tree-root li.fta-tree-item[data-id="G"]', { timeout: 30000 });
  const waiting = await page.evaluate(() => ({ G: window.ftaShell.ccfGatePending('G'), x: window.ftaShell.ccfGatePending('x'), z: window.ftaShell.ccfGatePending('root') }));
  L.check('events file: the gates above a member are pending while the summary has not arrived', waiting.G === true && waiting.x === true, waiting);
  const waitRows = await exportEvents('leaflink_waiting');
  L.check('events file: an export while the summary is on its way says the value is the tree walk, not the gate value',
    /tree-walk/.test((waitRows.G && waitRows.G.note) || '') && /tree-walk/.test((waitRows.x && waitRows.x.note) || ''), waitRows);
  releaseSummary();
  await app.settle(1500);
  await page.unroute('**/api/analysis/summary*');

  // An edit made a moment ago: the headline is waiting for the new tree, so the old gate values do not apply.
  let releaseEdit;
  const heldEdit = new Promise((resolve) => { releaseEdit = resolve; });
  await page.route('**/api/analysis/summary*', async (route) => { await heldEdit; await route.continue().catch(() => {}); });
  await app.clickTab('details');
  // A leaf outside the group: a member's change would make the group's members unequal, and the group would no longer apply.
  await app.selectTreeNode('x');
  const probability = page.locator('form.fta-details-form input[inputmode="decimal"]').first();
  await probability.click();
  await page.keyboard.press('Control+A');
  await page.keyboard.type('0.9');
  await page.keyboard.press('Tab');
  await page.waitForTimeout(300);
  const editing = await page.evaluate(() => { const st = window.ftaShell.ccfState(); return { G: window.ftaShell.ccfGatePending('G'), x: window.ftaShell.ccfGatePending('x'), fresh: st && st.fresh, applied: st && st.applied.length, gates: st && st.gates }; });
  L.check('events file: the gates above a member are pending after an edit until the new summary arrives', editing.G === true && editing.x === true, editing);
  const editRows = await exportEvents('leaflink_edited');
  L.check('events file: an export right after an edit says the value is the tree walk, not the gate value',
    /tree-walk/.test((editRows.G && editRows.G.note) || '') && /tree-walk/.test((editRows.x && editRows.x.note) || ''), editRows);
  releaseEdit();
  await app.settle(1500);
  await page.unroute('**/api/analysis/summary*');

  // The summary cannot be had: the file says the gate value is not known, not that the analysis is running.
  await open(write('leaflink_failing', docCcfLeafLink('Leaf link failing')));
  await page.route('**/api/analysis/summary*', (route) => route.abort('failed').catch(() => {}));
  await page.reload({ waitUntil: 'domcontentloaded' });
  await L.waitBoot(page);
  await app.settle(800);
  const failRows = await exportEvents('leaflink_failing');
  L.check('events file: with the summary failing, the note says the gate value is not known and not that the analysis is running',
    /not the gate value/.test((failRows.G && failRows.G.note) || '') && /not known/.test((failRows.G && failRows.G.note) || '')
    && !/running/.test((failRows.G && failRows.G.note) || '') && !/running/.test((failRows.x && failRows.x.note) || ''), failRows);
  await page.unroute('**/api/analysis/summary*');

  // ---- no repeated event: the tree walk is exact and the limits name their number -----------
  await open(write('plain', docPlainSeven('Plain seven')));
  const plain = await app.api('get', '/analysis/summary');
  const plainTop = await text('#headline-value');
  const plainMark = await text('#headline-ccf');
  L.check('plain tree: the top bar shows the exact value with no mark',
    plain.headlineMethod === 'treeWalk' && /0\.00781/.test(plainTop || '') && !/n\/a|MCUB/.test(plainMark || ''), { plain: plain.headlineMethod, plainTop, plainMark });
  await app.setAdvanced(true);
  await app.clickTab('importance');
  await app.settle(1200);
  const plainImp = await text('#tabpanel-importance');
  L.check('plain tree: Importance names the limit with its number and does not say incomplete',
    /order above 6/.test(plainImp || '') && !/n\/a \(incomplete\)/.test(plainImp || ''), plainImp);
  await app.setLanguage('ja');
  await app.settle(800);
  const plainImpJa = await text('#tabpanel-importance');
  L.check('plain tree ja: Importance names the limit with its number and does not say incomplete',
    /次数 6 超/.test(plainImpJa || '') && !/n\/a（不完全）/.test(plainImpJa || ''), plainImpJa);
  await app.setLanguage('en');
  await app.setAdvanced(false);

  // ---- a quick double mode change keeps the second change ------------------------------
  await open(write('mode', docNone('Mode')));
  await page.evaluate(() => {
    const sel = document.getElementById('mode-select');
    sel.value = 'ETA';
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    sel.value = 'FTA';
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await app.settle(2500);
  const modeState = await app.api('get', '/state');
  const modeShown = await page.locator('#mode-select').inputValue();
  L.check('mode: the second quick mode change is kept (stored and shown)',
    modeState.metadata.mode === 'FTA' && modeShown === 'FTA', { stored: modeState.metadata.mode, shown: modeShown });
  await page.evaluate(() => {
    const sel = document.getElementById('mode-select');
    sel.value = 'ETA';
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    sel.value = 'FTA';
    sel.dispatchEvent(new Event('change', { bubbles: true }));
    sel.value = 'ETA';
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await app.settle(2500);
  const mode3 = await app.api('get', '/state');
  L.check('mode: three quick changes end on the last one', mode3.metadata.mode === 'ETA' && (await page.locator('#mode-select').inputValue()) === 'ETA', mode3.metadata.mode);
  await page.evaluate(() => {
    const sel = document.getElementById('mode-select');
    sel.value = 'FTA';
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await app.settle(1500);

  // ---- a stored title or date with a line break or outer spaces is not "changed" ----------
  const odd = JSON.parse(docNone('x'));
  odd.title = '  Title with\nbreak  ';
  odd.date = ' 2026-12-11\n';
  await open(write('odd', JSON.stringify(odd)));
  const before = await app.api('get', '/state');
  await page.locator('#title-input').click();
  await page.keyboard.press('Tab');
  await page.locator('#date-input').click();
  await page.keyboard.press('Tab');
  await app.settle(1500);
  const after = await app.api('get', '/state');
  L.check('odd title and date: leaving the title and the date untouched changes nothing on the server',
    JSON.stringify(after.metadata) === JSON.stringify(before.metadata), { before: before.metadata, after: after.metadata });

  // A title or date that only differs by a line break or outer spaces is not unsaved work:
  // closing the tab must not ask.
  const asks = await page.evaluate(() => {
    const event = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  });
  L.check('odd title and date: closing the tab does not ask about an untouched title and date', asks === false, asks);

  // ---- metadata edits while an earlier request is still out ---------------------------------
  const delays = [0, 150, 600];
  for (const delay of delays) {
    await open(write('meta' + delay, docNone('Meta start')));
    let posts = 0;
    await page.route('**/api/metadata', async (route) => {
      if (route.request().method() === 'POST') {
        posts += 1;
        await new Promise((resolve) => setTimeout(resolve, delay));
      }
      await route.continue();
    });
    const mode = page.locator('#mode-select');
    await mode.selectOption('ETA');
    await mode.selectOption('FTA');
    await app.settle(delay + 1500);
    let st = await app.api('get', '/state');
    L.check('metadata ' + delay + ' ms: mode ETA then FTA ends on FTA on the server and on screen',
      st.metadata.mode === 'FTA' && (await mode.inputValue()) === 'FTA', { stored: st.metadata.mode, shown: await mode.inputValue(), posts });

    const titleBox = page.locator('#title-input');
    const dateBox = page.locator('#date-input');
    await titleBox.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('Title ' + delay);
    await page.keyboard.press('Tab');
    await dateBox.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('2027-01-0' + (delays.indexOf(delay) + 1));
    await page.keyboard.press('Tab');
    await app.settle(delay + 1500);
    st = await app.api('get', '/state');
    L.check('metadata ' + delay + ' ms: a title and then a date both reach the server and stay on screen',
      st.metadata.title === 'Title ' + delay && st.metadata.date === '2027-01-0' + (delays.indexOf(delay) + 1)
      && (await titleBox.inputValue()) === 'Title ' + delay && (await dateBox.inputValue()) === st.metadata.date,
      { stored: st.metadata, title: await titleBox.inputValue(), date: await dateBox.inputValue(), posts });

    await mode.selectOption('ETA');
    await titleBox.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('Mode and title ' + delay);
    await page.keyboard.press('Tab');
    await app.settle(delay + 1500);
    st = await app.api('get', '/state');
    L.check('metadata ' + delay + ' ms: a mode and then a title both reach the server and stay on screen',
      st.metadata.mode === 'ETA' && st.metadata.title === 'Mode and title ' + delay
      && (await mode.inputValue()) === 'ETA' && (await titleBox.inputValue()) === 'Mode and title ' + delay,
      { stored: st.metadata, mode: await mode.inputValue(), title: await titleBox.inputValue(), posts });
    await page.unroute('**/api/metadata');
  }

  // ---- Uncertainty reads the limits from its own run, not from the headline on screen ----
  await app.setAdvanced(true);
  const UNC = '#tabpanel-uncertainty';
  const uncState = () => page.evaluate((sel) => {
    const panel = document.querySelector(sel);
    const stat = (key) => { const e = panel.querySelector('[data-stat="' + key + '"]'); return e ? e.textContent.replace(/\s+/g, ' ').trim() : null; };
    const note = panel.querySelector('[data-role="limits-note"]');
    const spread = panel.querySelector('[data-role="no-spread"]');
    return {
      none: stat('none'), mean: stat('mean'), point: stat('point'),
      note: note ? note.textContent.replace(/\s+/g, ' ').trim() : null,
      spreadHint: spread && !spread.hidden ? spread.textContent.trim() : null,
      chart: Boolean(panel.querySelector('svg.anl-chart')),
    };
  }, UNC);
  const runUnc = async () => {
    await app.clickTab('uncertainty');
    await page.locator(UNC + ' [data-role="run"]').click();
    await page.waitForSelector(UNC + ' [data-stat]', { timeout: 60000 });
    await app.settle(500);
  };
  const setOrderLimit = async (maxOrder) => {
    await page.evaluate(async (m) => {
      const { store } = await import('/static/js/store.js');
      const { api } = await import('/static/js/api.js');
      store.applyMutation(await api.post('/analysis/settings', { cutsets: { maxOrder: m } }));
    }, maxOrder);
    await app.settle(2500);
  };
  const noZeros = (u) => u.none !== null && u.mean === null && u.point === null && u.spreadHint === null && u.chart === false
    && /n\/a \(incomplete\)/.test(u.none) && /order above 6/.test(u.none);

  await open(write('uncnone', docNone('Uncertainty none')));
  await runUnc();
  await setOrderLimit(8);
  let uncAfter = await uncState();
  L.check('Uncertainty: a run on nothing still says n/a (incomplete) after the limit is raised, no statistic and no hint of a missing spread',
    noZeros(uncAfter), uncAfter);
  await setOrderLimit(6);

  for (const mode of ['held', 'failing']) {
    await open(write('uncnone_' + mode, docNone('Uncertainty ' + mode)));
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    await page.route('**/api/analysis/summary*', async (route) => {
      if (mode === 'held') { await gate; await route.continue().catch(() => {}); }
      else await route.abort('failed').catch(() => {});
    });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await L.waitBoot(page);
    await app.settle(700);
    await runUnc();
    uncAfter = await uncState();
    L.check('Uncertainty: a run on nothing says n/a (incomplete) while the summary is ' + mode, noZeros(uncAfter), uncAfter);
    release();
    await page.unroute('**/api/analysis/summary*');
  }

  await open(write('uncsome', docSome('Uncertainty some')));
  await runUnc();
  let marked = await uncState();
  L.check('Uncertainty: a truncated run marks its point estimate and has a limits note',
    /MCUB, truncated/.test(marked.point || '') && /order above 6/.test(marked.note || ''), marked);
  await setOrderLimit(8);
  marked = await uncState();
  L.check('Uncertainty: a truncated run keeps its mark and note after the limit is raised',
    /MCUB, truncated/.test(marked.point || '') && /order above 6/.test(marked.note || ''), marked);

  // A run that used cut sets stays what it was when the limits are lowered afterwards.
  await open(write('uncgood', docNone('Uncertainty good')));
  await setOrderLimit(8);
  await runUnc();
  let good = await uncState();
  L.check('Uncertainty: a run with a cut set left has statistics and no none-left text', good.mean !== null && good.none === null, good);
  await setOrderLimit(6);
  good = await uncState();
  L.check('Uncertainty: lowering the limits afterwards does not turn that run into n/a (incomplete)', good.mean !== null && good.none === null, good);
  await app.setAdvanced(false);

  // Importance is painted before the headline arrives: it is painted again when the headline says
  // that no top-event value exists.
  await app.setAdvanced(true);
  await open(write('impnone_late', docNone('Importance late')));
  let releaseLate;
  const lateGate = new Promise((resolve) => { releaseLate = resolve; });
  await page.route('**/api/analysis/summary*', async (route) => { await lateGate; await route.continue().catch(() => {}); });
  await page.reload({ waitUntil: 'domcontentloaded' });
  await L.waitBoot(page);
  await app.clickTab('importance');
  await app.settle(1500);
  const impEarly = await text('#tabpanel-importance');
  releaseLate();
  await app.settle(2000);
  await page.unroute('**/api/analysis/summary*');
  const impLate = await text('#tabpanel-importance');
  L.check('Importance: while the summary is on its way the text names the limit',
    /No cut set is within the document's limits \(order above 6\)/.test(impEarly || '') && !/n\/a \(incomplete\)/.test(impEarly || ''), impEarly);
  L.check('Importance: once the headline says incomplete the tab says n/a (incomplete) without a reload',
    /n\/a \(incomplete\)/.test(impLate || ''), impLate);
  await app.setAdvanced(false);

  // ---- Save shows the date the server filled in -------------------------------------------
  const nodate = JSON.parse(docNone('No date'));
  nodate.date = '';
  const nodateFile = write('nodate', JSON.stringify(nodate));
  await open(nodateFile);
  L.check('save: the date field is empty before the save', (await page.locator('#date-input').inputValue()) === '', await page.locator('#date-input').inputValue());
  await page.keyboard.press('Control+S');
  await page.waitForTimeout(250);
  const saved = await app.api('get', '/state');
  const shown = await page.locator('#date-input').inputValue();
  L.check('save: the saved date is on the server', /^\d{4}-\d{2}-\d{2}$/.test(saved.metadata.date || ''), saved.metadata);
  L.check('save: the date field shows the date the save filled in', shown === saved.metadata.date, { shown, stored: saved.metadata.date });

  // ---- a summary asked for just before a switch to an event tree --------------------------
  // The server refuses it (409 MODE_UNSUPPORTED). The event tree's own value stays on screen.
  let refuse = () => {};
  const asked = new Promise((resolve) => {
    page.route('**/api/analysis/summary*', async (route) => {
      await new Promise((release) => { refuse = release; resolve(); });
      await route.fulfill({
        status: 409, contentType: 'application/json',
        body: JSON.stringify({ ok: false, error: { code: 'MODE_UNSUPPORTED', message: 'event tree', detail: { mode: 'ETA' } } }),
      });
    });
  });
  await open(write('switch', docNone('Mode switch')));
  await asked;
  const switched = page.waitForResponse((r) => r.request().method() !== 'GET' && /\/api\//.test(r.url()));
  await page.locator('#mode-select').selectOption('ETA');
  await switched;
  await page.waitForTimeout(60);
  refuse();
  const seen = await page.evaluate(async () => {
    const texts = [];
    for (let i = 0; i < 15; i += 1) {
      texts.push(document.querySelector('#headline').innerText);
      await new Promise((r) => setTimeout(r, 20));
    }
    return Array.from(new Set(texts));
  });
  await page.unroute('**/api/analysis/summary*');
  L.check('mode switch: a summary refused because the document became an event tree is not shown as a failure',
    seen.every((s) => !/could not be checked|not confirmed/i.test(s)), seen);

  await app.context.close();
}

L.runSection('fix193_u1', run);
