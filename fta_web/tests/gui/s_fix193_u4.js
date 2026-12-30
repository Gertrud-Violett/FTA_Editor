// Analysis tabs: the FV overlay of a common-cause group, the model change in the Quantification form, the
// Uncertainty tab while a run is in flight and its blank seed, Traceability cells that are left unchanged, the
// coverage percentage, the placeholder, heading and focus of the Quantification form, and the exports of the Report tab.
//   node s_fix193_u4.js <url> <label> <root>
//
// Answers are held back with page.route so the window in which a fault happens is wide.
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function leaf(id, name, probability, extra) {
  return Object.assign({ id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] }, extra || {});
}
function gate(id, name, logicGate, children, extra) {
  return Object.assign(leaf(id, name, 1.0), { type: 'Gate', logicGate, children }, extra || {});
}
function doc(title, tree, analysis) {
  const out = { title, date: '2026-12-01', mode: 'FTA', fileFormatVersion: 2, tree };
  if (analysis) out.analysis = analysis;
  return JSON.stringify(out, null, 2);
}

async function open(app, root, file, text) {
  const full = path.join(root, file);
  fs.writeFileSync(full, text);
  const opened = await app.api('post', '/file/open', { path: full, force: true });
  if (opened.__error) throw new Error('open failed: ' + JSON.stringify(opened));
  await app.page.reload();
  await L.waitBoot(app.page);
  await app.waitDiagram(60000);
  return full;
}

/** Hold every request that matches until release() is called. */
async function hold(page, pattern, method) {
  let resolve = null;
  const waiting = new Promise((r) => { resolve = r; });
  const seen = [];
  const handler = async (route) => {
    if (route.request().method() !== method) return route.fallback();
    seen.push(route.request().postData());
    await waiting;
    return route.continue();
  };
  await page.route(pattern, handler);
  return { seen, release: () => resolve(), async stop() { resolve(); await sleep(400); await page.unroute(pattern, handler); } };
}

async function run(url, label, root) {
  L.setSection('fix193_u4[' + label + ']');
  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 }, prefs: { 'fta.advanced': '1' } });
  const { page } = app;
  const step = async (fn) => {
    try { await fn(); } catch (err) { L.check('block ran without an exception', false, String(err && err.message).slice(0, 300)); }
  };
  const serverNode = async (id) => {
    const state = await app.api('get', '/state');
    let found = null;
    const walk = (n) => { if (String(n.id) === id) found = n; (n.children || []).forEach(walk); };
    walk(state.tree);
    return found;
  };
  const select = (id) => page.evaluate(async (nodeId) => (await import('/static/js/store.js')).store.select(nodeId), id);
  /** A write made from the page itself, applied to the store as the shell does. */
  const mutate = (method, pth, body) => page.evaluate(async ([m, p, b]) => {
    const token = sessionStorage.getItem('fta.session.token');
    const init = { method: m, headers: { 'X-FTA-Token': token, Accept: 'application/json', 'Content-Type': 'application/json' } };
    if (b !== undefined) init.body = JSON.stringify(b);
    const res = await (await fetch('/api' + p, init)).json();
    (await import('/static/js/store.js')).store.applyMutation(res);
    return res.ok !== false;
  }, [method, pth, body]);

  // ---- the FV overlay gives a group's members the value of the common-cause event ---------------------
  await step(async () => {
    const tree = gate('root', 'Top', 'OR', [
      gate('g', 'Pumps fail', 'AND', [leaf('p1', 'Pump 1', 1e-2), leaf('p2', 'Pump 2', 1e-2)]),
      leaf('v', 'Valve', 3e-4),
    ], { type: 'Root' });
    await open(app, root, 'fix193_u4_ccf_' + label + '.json', doc('Fix193 u4 ccf', tree, {
      ccfGroups: [{ id: 'g1', name: 'Pumps', model: 'beta', beta: 0.1, alpha: null, testing: null, members: ['p1', 'p2'], source: '' }],
    }));
    const imp = await app.api('post', '/analysis/importance', {});
    const rows = imp.events || [];
    const ccfRow = rows.find((r) => r.ccf && r.ccf.role === 'event');
    const topFv = Math.max(...rows.map((r) => Number(r.fv) || 0));
    L.check('the document has a common-cause event with the largest FV', Boolean(ccfRow) && Math.abs(ccfRow.fv - topFv) < 1e-12, rows.map((r) => [r.id, r.fv]));
    await app.clickTab('importance');
    const box = page.locator('#tabpanel-importance input[data-role="fv-overlay"]');
    if (!(await box.isChecked())) await box.click();
    await sleep(900);
    const values = await page.evaluate(async () => ((await import('/static/js/store.js')).store.overlay || {}).values || null);
    L.check('the overlay publishes no key of a common-cause row', values && Object.keys(values).every((k) => !k.startsWith('ccf:')), values);
    L.check('each pump carries the FV of the common-cause event', values && ccfRow && Math.abs(values.p1 - ccfRow.fv) < 1e-12 && Math.abs(values.p2 - ccfRow.fv) < 1e-12, { values, fv: ccfRow && ccfRow.fv });
    L.check('the pumps rank above the valve in the overlay', values && values.p1 > values.v, values);
    await box.click();

    // the report builds its overlay with the same helper
    const helper = await page.evaluate(async (rowsIn) => {
      const mod = await import('/static/js/ccf_util.js');
      return typeof mod.fvValuesByNode === 'function' ? mod.fvValuesByNode(rowsIn) : null;
    }, rows);
    L.check('the shared helper maps the common-cause row onto its members', helper && ccfRow && Math.abs(helper.p1 - ccfRow.fv) < 1e-12 && !Object.keys(helper).some((k) => k.startsWith('ccf:')), helper);
    const source = (file) => page.evaluate(async (f) => (await fetch('/static/js/tabs/' + f)).text(), file);
    const reportSource = await source('report.js');
    const importanceSource = await source('importance.js');
    L.check('the report and the Importance tab both use the helper', /fvValuesByNode/.test(reportSource) && /fvValuesByNode/.test(importanceSource));
  });

  // ---- a model change between q and a rate drops the old centre value; the form shows none -----------------
  await step(async () => {
    const tree = gate('root', 'Top', 'OR', [
      leaf('e', 'Event E', 1e-3, { quant: { model: 'fixed', unc: { dist: 'lognormal', median: 1e-3, ef: 3 } } }),
      leaf('s', 'Event S', 1e-3, { quant: { model: 'rate', lambda: 1e-6, unc: { dist: 'lognormal', median: 1e-6, ef: 3 } } }),
    ], { type: 'Root' });
    await open(app, root, 'fix193_u4_model_' + label + '.json', doc('Fix193 u4 model', tree));
    await select('e');
    await app.clickTab('quant');
    await page.waitForSelector('#tabpanel-quant select[data-field="model"]', { timeout: 5000 });
    const bodies = [];
    const onRequest = (req) => { if (req.method() === 'PATCH' && /\/api\/nodes\//.test(req.url())) bodies.push(JSON.parse(req.postData() || '{}')); };
    page.on('request', onRequest);
    await page.locator('#tabpanel-quant select[data-field="model"]').selectOption('rate');
    await sleep(900);
    const first = bodies[0] && bodies[0].quant;
    L.check('changing from q to a rate sends the model and blanks the centre value', Boolean(first) && first.model === 'rate' && first.unc && first.unc.median === null && first.unc.mean === null, first);
    const centre = await page.locator('#tabpanel-quant input[data-field="uncValue"]').inputValue();
    L.check('the form shows no centre value after the change', centre === '', centre);
    const e = await serverNode('e');
    L.check('the stored distribution keeps its error factor', e.quant.unc && e.quant.unc.dist === 'lognormal' && e.quant.unc.ef === 3, e.quant);
    await page.locator('#tabpanel-quant select[data-field="model"]').selectOption('standby');
    await sleep(700);
    const second = bodies[1] && bodies[1].quant;
    L.check('a change between two rate models leaves the uncertainty out of the request', Boolean(second) && second.model === 'standby' && second.unc === undefined, second);
    await select('s');
    await sleep(600);
    await page.waitForSelector('#tabpanel-quant select[data-field="model"]');
    bodies.length = 0;
    await page.locator('#tabpanel-quant select[data-field="model"]').selectOption('fixed');
    await sleep(900);
    const back = bodies[0] && bodies[0].quant;
    L.check('changing from a rate to q blanks the centre value too', Boolean(back) && back.model === 'fixed' && back.unc && back.unc.median === null && back.unc.mean === null, back);
    page.off('request', onRequest);
  });

  // ---- the Uncertainty tab while a run is in flight --------------------------------------------------
  await step(async () => {
    const tree = gate('root', 'Top', 'OR', [
      leaf('a', 'Alpha', 0.1, { quant: { model: 'fixed', unc: { dist: 'lognormal', median: 0.1, ef: 3 } } }),
      leaf('b', 'Beta', 0.2, { quant: { model: 'fixed', unc: { dist: 'lognormal', median: 0.2, ef: 3 } } }),
    ], { type: 'Root' });
    await open(app, root, 'fix193_u4_unc_' + label + '.json', doc('Fix193 u4 unc', tree, { mc: { n: 2000, seed: 42 } }));
    await app.clickTab('uncertainty');
    const panel = '#tabpanel-uncertainty';
    await page.locator(panel + ' [data-role="run"]').click();
    await page.waitForSelector(panel + ' [data-stat="mean"]', { timeout: 30000 });
    const held = await hold(page, '**/api/analysis/uncertainty', 'POST');
    await page.locator(panel + ' [data-role="run"]').click();
    await sleep(300);
    await mutate('PATCH', '/nodes/a', { probability: 0.15 });
    await sleep(500);
    const meta = await page.locator(panel).innerText();
    L.check('an edit made while a run is in flight marks the shown result as old', /tree has changed since this run/.test(meta), meta.slice(0, 300));
    L.check('the old statistics stay visible while the run is in flight, with the note', (await page.locator(panel + ' [data-stat="mean"]').count()) === 1);
    await page.evaluate(() => window.dispatchEvent(new Event('fta:document')));
    await sleep(400);
    L.check('opening another document clears the numbers at once', (await page.locator(panel + ' [data-stat="mean"]').count()) === 0 && (await page.locator(panel + ' svg.anl-chart').count()) === 0, await page.locator(panel).innerText());
    const notRun = await page.locator(panel).innerText();
    L.check('no "press Run" text while a run is going', !/press Run\./.test(notRun), notRun);
    await held.stop();
    await sleep(1500);
    await mutate('PATCH', '/nodes/a', { probability: 0.1 });
  });

  // ---- a blank seed draws a random seed ---------------------------------------------------------------
  await step(async () => {
    await app.clickTab('uncertainty');
    const panel = '#tabpanel-uncertainty';
    const sent = [];
    const onRequest = (req) => { if (req.method() === 'POST' && /analysis\/uncertainty/.test(req.url())) sent.push(JSON.parse(req.postData() || '{}')); };
    page.on('request', onRequest);
    const seedField = page.locator(panel + ' input[data-field="seed"]');
    await page.waitForFunction(() => { const i = document.querySelector('#tabpanel-uncertainty input[data-field="seed"]'); return i && !i.disabled; }, null, { timeout: 30000 });
    L.check('the document seed fills the field', (await seedField.inputValue()) === '42', await seedField.inputValue());
    await page.locator(panel + ' [data-role="run"]').click();
    await page.waitForFunction(() => { const i = document.querySelector('#tabpanel-uncertainty input[data-field="seed"]'); return i && !i.disabled; }, null, { timeout: 30000 });
    await seedField.fill('');
    await page.locator(panel + ' [data-role="run"]').click();
    await page.waitForFunction(() => { const i = document.querySelector('#tabpanel-uncertainty input[data-field="seed"]'); return i && !i.disabled; }, null, { timeout: 30000 });
    await seedField.fill('');
    await page.locator(panel + ' [data-role="run"]').click();
    await page.waitForFunction(() => { const i = document.querySelector('#tabpanel-uncertainty input[data-field="seed"]'); return i && !i.disabled; }, null, { timeout: 30000 });
    page.off('request', onRequest);
    L.check('the untouched field sends the document seed', sent[0] && sent[0].seed === 42, sent[0]);
    L.check('a cleared field sends a drawn seed, not the document seed', sent[1] && Number.isSafeInteger(sent[1].seed) && sent[1].seed >= 0 && sent[1].seed !== 42, sent[1]);
    L.check('two cleared runs draw two seeds', sent[1] && sent[2] && sent[1].seed !== sent[2].seed, [sent[1], sent[2]]);
  });

  // ---- Traceability and the data source: leaving a cell without a change changes nothing ------------------
  await step(async () => {
    const tree = gate('root', 'Top', 'OR', [
      leaf('n', 'Node N', 0.1, {
        trace: { status: 'in review', evidence: 'line one\nline two', requirementId: 'R-1' },
        quant: { model: 'fixed', source: 'src one\nsrc two' },
      }),
      leaf('m', 'Node M', 0.1),
    ], { type: 'Root' });
    await open(app, root, 'fix193_u4_trace_' + label + '.json', doc('Fix193 u4 trace', tree));
    await app.clickTab('trace');
    const cell = (field) => page.locator('#tabpanel-trace tr[data-id="n"] td[data-field="' + field + '"]');
    await cell('status').click();
    await sleep(200);
    await page.locator('#tabpanel-trace .trace-summary').first().click();
    await sleep(700);
    let n = await serverNode('n');
    L.check('a click on the status cell and out again keeps a status the app does not know', n.trace && n.trace.status === 'in review', n.trace);
    await cell('evidence').click();
    await sleep(200);
    await page.locator('#tabpanel-trace .trace-summary').first().click();
    await sleep(700);
    n = await serverNode('n');
    L.check('a click on the evidence cell and out again keeps its line break', n.trace && n.trace.evidence === 'line one\nline two', n.trace);
    await select('n');
    await app.clickTab('quant');
    const source = page.locator('#tabpanel-quant input[data-field="source"]');
    await source.waitFor({ state: 'visible', timeout: 5000 });
    await source.focus();
    await page.keyboard.press('Tab');
    await sleep(700);
    n = await serverNode('n');
    L.check('focus and Tab through the data source keeps its line break', n.quant && n.quant.source === 'src one\nsrc two', n.quant);
  });

  // ---- the coverage percentage is not 100 while a node has no requirement ---------------------------------
  await step(async () => {
    const kids = [];
    for (let i = 0; i < 300; i += 1) kids.push(leaf('k' + i, 'Kid ' + i, 0.01, { trace: { requirementId: 'R-' + i } }));
    kids.push(leaf('last', 'No requirement', 0.01));
    await open(app, root, 'fix193_u4_cov_' + label + '.json', doc('Fix193 u4 coverage', gate('root', 'Top', 'OR', kids, { type: 'Root', trace: { requirementId: 'R-top' } })));
    await app.clickTab('trace');
    await page.waitForSelector('#tabpanel-trace .trace-summary');
    const text = await page.locator('#tabpanel-trace .trace-summary').first().innerText();
    L.check('301 nodes of which 301 have a requirement but one: the share is below 100', /\(99\.\d%\)/.test(text) && !/100%/.test(text.split('·')[0]), text);
  });

  // ---- the Quantification form: placeholder, heading, focus, a node that became an event ------------------
  await step(async () => {
    const tree = gate('root', 'Top', 'OR', [
      leaf('r', 'Rate event', 0.5, { quant: { model: 'rate', lambda: 1e-5 } }),
      gate('gg', 'Gate GG', 'OR', [leaf('only', 'Only child', 0.01)]),
    ], { type: 'Root' });
    await open(app, root, 'fix193_u4_form_' + label + '.json', doc('Fix193 u4 form', tree));
    await select('r');
    await app.clickTab('quant');
    const tField = page.locator('#tabpanel-quant input[data-field="T"]');
    await tField.waitFor({ state: 'visible', timeout: 5000 });
    L.check('the exposure time field names the mission time', /8760/.test((await tField.getAttribute('placeholder')) || ''), await tField.getAttribute('placeholder'));
    const mission = page.locator('#tabpanel-quant input[data-field="missionTime"]');
    await mission.fill('100');
    await page.keyboard.press('Tab');
    await sleep(1800);
    L.check('after the mission time changes the placeholder names the new hours', /\(100\)/.test((await tField.getAttribute('placeholder')) || ''), await tField.getAttribute('placeholder'));
    const focus = await page.evaluate(() => { const a = document.activeElement; return a ? a.tagName + ' ' + (a.dataset.field || '') : ''; });
    L.check('the unit selector keeps the focus after the mission time is stored', focus === 'SELECT timeUnit', focus);
    await page.keyboard.press('ArrowDown');
    await sleep(1200);
    const settings = (await app.api('get', '/state')).analysis || {};
    L.check('an arrow key on the focused unit selector changes the unit', settings.timeUnit === 'd' && settings.missionTime === 100, settings);
    const focus2 = await page.evaluate(() => { const a = document.activeElement; return a ? a.tagName + ' ' + (a.dataset.field || '') : ''; });
    L.check('the unit selector still has the focus after the unit changed', focus2 === 'SELECT timeUnit', focus2);

    // the heading follows a rename
    await page.locator('#tree-root li.fta-tree-item[data-id="r"] > .fta-tree-row').click();
    await page.keyboard.press('F2');
    await page.keyboard.press('Control+A');
    await page.keyboard.type('Renamed pump');
    await page.keyboard.press('Enter');
    await sleep(1500);
    const heading = await page.locator('#tabpanel-quant section[data-section="selected"] h3').innerText();
    L.check('the heading of the selected event shows the new name', /Renamed pump/.test(heading), heading);

    // a node that was a gate at the last visit and is an event now
    await select('gg');
    await sleep(500);
    await app.clickTab('details');
    await mutate('DELETE', '/nodes/only');
    await sleep(500);
    await app.clickTab('quant');
    await sleep(1500);
    const form = await page.locator('#tabpanel-quant select[data-field="model"]').count();
    L.check('a former gate that is an event now shows its form, not "Running"', form === 1, await page.locator('#tabpanel-quant section[data-section="selected"]').innerText());
  });

  // ---- the exports of the Report tab wait for an edit that is still being saved --------------------------
  await step(async () => {
    const tree = gate('root', 'Top', 'OR', [leaf('x', 'valve', 0.1), leaf('y', 'other', 0.2)], { type: 'Root' });
    await open(app, root, 'fix193_u4_report_' + label + '.json', doc('Fix193 u4 report', tree));
    await app.clickTab('report');
    await page.waitForSelector('#tabpanel-report [data-report-csv]');
    for (const kind of ['csv', 'xlsx']) {
      const newName = 'renamed ' + kind;
      let patchDone = false;
      let sawBefore = null;
      const held = await hold(page, '**/api/nodes/*', 'PATCH');
      const onResponse = (r) => { if (r.request().method() === 'PATCH' && /\/api\/nodes\//.test(r.url())) patchDone = true; };
      page.on('response', onResponse);
      const exportRoute = async (route) => { sawBefore = patchDone; return route.continue(); };
      if (kind === 'xlsx') await page.route('**/api/export/xlsx*', exportRoute);
      await page.locator('#tree-root li.fta-tree-item[data-id="x"] > .fta-tree-row').click();
      await page.keyboard.press('F2');
      await page.keyboard.press('Control+A');
      await page.keyboard.type(newName);
      setTimeout(() => held.release(), 500);
      const [download] = await Promise.all([
        page.waitForEvent('download', { timeout: 20000 }),
        page.locator('#tabpanel-report [data-report-' + kind + ']').click(),
      ]);
      if (kind === 'csv') {
        const file = path.join(root, 'fix193_u4_events_' + label + '.csv');
        await download.saveAs(file);
        const text = fs.readFileSync(file, 'utf8');
        L.check('the events CSV holds the name that was being saved', text.includes(newName), text.slice(0, 200));
      } else {
        L.check('the Excel export is requested after the edit was stored', sawBefore === true, { sawBefore });
        await page.unroute('**/api/export/xlsx*', exportRoute);
      }
      page.off('response', onResponse);
      await held.stop();
      await sleep(300);
    }
  });

  // ---- a Grid cell that is opened and left without typing keeps its stored text ---------------------------
  await step(async () => {
    const tree = gate('root', 'Top', 'OR', [
      leaf('n', 'Node N', 0.1, { trace: { tags: ['a\nb', 'c;d'] }, quant: { model: 'fixed', source: 's1\ns2' } }),
      leaf('m', 'Node M', 0.1),
    ], { type: 'Root' });
    await open(app, root, 'fix193_u4_grid_' + label + '.json', doc('Fix193 u4 grid', tree));
    await app.clickTab('grid');
    await page.waitForSelector('[data-testid="grid-table"]', { timeout: 10000 });
    const cell = (id, col) => page.locator('[data-testid="grid-cell"][data-node-id="' + id + '"][data-column="' + col + '"]');
    const dirty = async () => (await app.api('get', '/state')).dirty;
    const base = await dirty();
    for (const how of ['Enter', 'click']) {
      for (const col of ['source', 'tags']) {
        await cell('n', col).click();
        await page.keyboard.press('Enter');
        await page.waitForSelector('[data-testid="grid-input"]', { timeout: 3000 });
        if (how === 'Enter') await page.keyboard.press('Enter');
        else await cell('m', 'name').click();
        await sleep(600);
        const n = await serverNode('n');
        const stored = col === 'source' ? n.quant.source : (n.trace || {}).tags;
        const want = col === 'source' ? 's1\ns2' : ['a\nb', 'c;d'];
        L.check('the Grid ' + col + ' cell left by ' + how + ' without typing keeps its stored value', JSON.stringify(stored) === JSON.stringify(want), stored);
        L.check('the Grid ' + col + ' cell left by ' + how + ' without typing leaves the document unmodified', (await dirty()) === base, await dirty());
      }
    }
    // typing over the cell still changes it
    await cell('n', 'source').click();
    await page.keyboard.press('Enter');
    await page.waitForSelector('[data-testid="grid-input"]', { timeout: 3000 });
    await page.keyboard.type('typed');
    await page.keyboard.press('Enter');
    await sleep(600);
    const typed = await serverNode('n');
    L.check('typing over a Grid source cell still stores the typed text', typed.quant.source === 'typed', typed.quant);
  });

  // ---- the first run: no "press Run" text while it is going -------------------------------------------------
  await step(async () => {
    const tree = gate('root', 'Top', 'OR', [leaf('a', 'Alpha', 0.1), leaf('b', 'Beta', 0.2)], { type: 'Root' });
    await open(app, root, 'fix193_u4_first_' + label + '.json', doc('Fix193 u4 first', tree));
    await app.clickTab('uncertainty');
    const panel = '#tabpanel-uncertainty';
    await page.waitForSelector(panel + ' [data-role="run"]');
    L.check('before the first run the panel says to press Run', /press Run/.test(await page.locator(panel).innerText()), await page.locator(panel).innerText());
    const held = await hold(page, '**/api/analysis/uncertainty', 'POST');
    await page.locator(panel + ' [data-role="run"]').click();
    await sleep(600);
    const text = await page.locator(panel).innerText();
    L.check('the first run, while it is going, shows no "press Run" text', !/press Run/.test(text), text);
    await held.stop();
    await page.waitForSelector(panel + ' [data-stat="mean"]', { timeout: 30000 });
  });

  // ---- a mission time typed just after a unit change is taken in that unit -----------------------------------
  await step(async () => {
    const tree = gate('root', 'Top', 'OR', [leaf('a', 'Alpha', 0.1), leaf('b', 'Beta', 0.2)], { type: 'Root' });
    await open(app, root, 'fix193_u4_unit_' + label + '.json', doc('Fix193 u4 unit', tree));
    await select('a');
    await app.clickTab('quant');
    const unit = page.locator('#tabpanel-quant select[data-field="timeUnit"]');
    const mission = page.locator('#tabpanel-quant input[data-field="missionTime"]');
    await unit.waitFor({ state: 'visible', timeout: 5000 });
    const held = await hold(page, '**/api/analysis/settings', 'POST');
    await unit.selectOption('d');
    await mission.fill('100');
    await page.keyboard.press('Tab');
    await sleep(400);
    await held.stop();
    await sleep(1200);
    const settings = (await app.api('get', '/state')).analysis || {};
    L.check('a mission time typed while the unit change is still being saved is read in the chosen unit', settings.missionTime === 2400 && settings.timeUnit === 'd', settings);
  });

  // ---- a keyboard choice in a selector of the form keeps the focus there ------------------------------------
  await step(async () => {
    const tree = gate('root', 'Top', 'OR', [leaf('a', 'Alpha', 0.1), leaf('b', 'Beta', 0.2)], { type: 'Root' });
    await open(app, root, 'fix193_u4_focus_' + label + '.json', doc('Fix193 u4 focus', tree));
    await select('a');
    await app.clickTab('quant');
    const model = page.locator('#tabpanel-quant select[data-field="model"]');
    await model.waitFor({ state: 'visible', timeout: 5000 });
    await model.focus();
    await page.keyboard.press('ArrowDown');
    await sleep(1500);
    const a = await serverNode('a');
    const focus = await page.evaluate(() => { const e = document.activeElement; return e ? e.tagName + ' ' + (e.dataset.field || '') : ''; });
    L.check('an arrow key on the Model selector changes the model', a.quant && a.quant.model && a.quant.model !== 'fixed', a.quant);
    L.check('the Model selector keeps the focus after the form is rebuilt', focus === 'SELECT model', focus);
    await page.keyboard.press('ArrowDown');
    await sleep(1500);
    const b = await serverNode('a');
    L.check('a second arrow key changes the model again', b.quant && b.quant.model !== a.quant.model, [a.quant, b.quant]);
  });

  await app.context.close();
}

L.runSection('fix193_u4', run);
