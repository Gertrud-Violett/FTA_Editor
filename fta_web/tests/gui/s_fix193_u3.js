// Grid, CCF tab and Add dialog: a write keeps what was typed in the unit of the moment, refusals are shown,
// the model list does not save on an arrow key, Save waits for CCF edits, two quick clicks do not undo each other.
//   node s_fix193_u3.js <url> <label> <root>
//
// Answers are held back with page.route so the window in which a fault happens is wide.
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

const TID = (id) => `[data-testid="${id}"]`;
const CELL = (nodeId, col) => `[data-testid="grid-cell"][data-node-id="${nodeId}"][data-column="${col}"]`;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function leaf(id, name, probability, extra) {
  return Object.assign({ id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] }, extra || {});
}
function gate(id, name, logicGate, children) {
  return Object.assign(leaf(id, name, 1.0), { type: 'Gate', logicGate, children });
}

/** Seven basic events; a (fixed), r (rate, q computed), c to f for the CCF groups. */
function documentText(title, withGroups) {
  const tree = Object.assign(leaf('root', 'Top', 1.0), {
    type: 'Root',
    children: [
      leaf('a', 'Alpha', 0.1),
      leaf('b', 'Beta', 0.2),
      leaf('r', 'Rate event', 0.5, { quant: { model: 'rate', lambda: 1e-5, T: 100 } }),
      gate('g', 'Gate G', 'AND', [leaf('c', 'C one', 0.01), leaf('d', 'D two', 0.01), leaf('e', 'E three', 0.01), leaf('f', 'F four', 0.01)]),
      leaf('x', 'X five', 0.01),
      leaf('y', 'Y six', 0.01),
    ],
  });
  const out = { title, date: '2026-12-01', mode: 'FTA', fileFormatVersion: 2, tree };
  if (withGroups) {
    out.analysis = { ccfGroups: [
      { id: 'g1', name: 'Group one', model: 'beta', beta: 0.1, alpha: null, testing: null, members: ['c', 'd', 'e', 'f'], source: '' },
      { id: 'g2', name: 'Group two', model: 'beta', beta: 0.2, alpha: null, testing: null, members: ['x', 'y'], source: '' },
    ] };
  }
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

/** Hold every request that matches until release() is called; the page sees a slow server. */
async function hold(page, pattern, method) {
  let gateOpen = null;
  let waiting = Promise.resolve();
  let resolve = null;
  const arm = () => { waiting = new Promise((r) => { resolve = r; }); };
  arm();
  const seen = [];
  const handler = async (route) => {
    if (route.request().method() !== method) return route.fallback();
    seen.push(route.request().postData());
    await waiting;
    return route.continue();
  };
  await page.route(pattern, handler);
  gateOpen = () => resolve();
  return { seen, release: gateOpen, async stop() { resolve(); await page.unroute(pattern, handler); } };
}

async function run(url, label, root) {
  L.setSection('fix193_u3[' + label + ']');
  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 }, prefs: { 'fta.advanced': '1' } });
  const { page } = app;
  const serverNode = async (id) => {
    const state = await app.api('get', '/state');
    let found = null;
    const walk = (n) => { if (String(n.id) === id) found = n; (n.children || []).forEach(walk); };
    walk(state.tree);
    return found;
  };
  const groups = async () => (await app.api('get', '/ccf/groups')).groups || [];
  const openGrid = async () => {
    await app.clickTab('grid');
    await page.waitForSelector(TID('grid-table'), { timeout: 10000 });
  };
  const openCell = async (id, col) => {
    await page.locator(CELL(id, col)).click();
    await page.keyboard.press('Enter');
    await page.waitForSelector(TID('grid-input'), { timeout: 3000 });
  };
  // A block that throws is a failed check and the next block still runs.
  const step = async (fn) => {
    try { await fn(); } catch (err) { L.check('block ran without an exception', false, String(err && err.message).slice(0, 200)); }
  };
  const toastTexts = () => page.evaluate(() => Array.from(document.querySelectorAll('#toasts .toast__body')).map((t) => t.textContent));

  // ---- Grid ---------------------------------------------------------------------------------------
  const file = await open(app, root, 'fix193_u3_' + label + '.json', documentText('Fix193 u3', true));
  await openGrid();

  // a lambda typed in one unit is stored in that unit although the header unit is changed before the write starts
  await step(async () => {
    await page.locator(TID('grid-lambda-unit')).selectOption('FIT');
    await sleep(150);
    const held = await hold(page, '**/api/nodes/*', 'PATCH');
    await openCell('b', 'name');
    await page.keyboard.press('Control+A');
    await page.keyboard.type('Beta two');
    await page.keyboard.press('Enter');
    await sleep(200);
    await openCell('r', 'lambda');
    await page.keyboard.press('Control+A');
    await page.keyboard.type('100');
    await page.keyboard.press('Enter');
    await sleep(200);
    await page.locator(TID('grid-lambda-unit')).selectOption('h');
    await sleep(200);
    held.release();
    await sleep(1200);
    await held.stop();
    const r = await serverNode('r');
    const lam = r && r.quant ? r.quant.lambda : null;
    L.check('a lambda typed as 100 FIT is stored as 1e-7 per hour although the unit was changed before the write ran', Math.abs(lam - 1e-7) < 1e-12, { lam });
    await page.locator(TID('grid-lambda-unit')).selectOption('h');
  });

  // a refused edit is reported when the user has left the tab
  await step(async () => {
    const held = await hold(page, '**/api/nodes/*', 'PATCH');
    await openCell('a', 'source');
    await page.locator(TID('grid-input')).fill('s'.repeat(4001));
    await page.keyboard.press('Enter');
    await sleep(150);
    await app.clickTab('validation');
    await sleep(200);
    held.release();
    await sleep(1000);
    await held.stop();
    await openGrid();
    await sleep(300);
    const toasts = await toastTexts();
    const inCell = await page.locator(TID('grid-cell-error')).count();
    L.check('a write the server refuses after the user left the Grid tab is reported', toasts.length > 0 || inCell > 0, { toasts, inCell });
  });

  // a refused lambda is typed again in the unit now shown, so Enter on it stores what was typed first
  await step(async () => {
    await page.locator(TID('grid-lambda-unit')).selectOption('FIT');
    await sleep(150);
    let release = null;
    const gateOpen = new Promise((r) => { release = r; });
    const refuse = async (route) => {
      if (route.request().method() !== 'PATCH') return route.fallback();
      await gateOpen;
      return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: 'refused for the test' }) });
    };
    await page.route('**/api/nodes/*', refuse);
    await openCell('r', 'lambda');
    await page.keyboard.press('Control+A');
    await page.keyboard.type('77');
    await page.keyboard.press('Enter');
    await sleep(200);
    await page.locator(TID('grid-lambda-unit')).selectOption('h');
    await sleep(200);
    release();
    await sleep(800);
    await page.unroute('**/api/nodes/*', refuse);
    const again = await page.locator(TID('grid-input')).inputValue().catch(() => null);
    L.check('a refused lambda reopens with the text converted to the unit now shown', again !== null && Math.abs(Number(again) - 7.7e-8) < 1e-15, { again });
    await page.keyboard.press('Enter');
    await sleep(800);
    const r = await serverNode('r');
    L.check('Enter on the reopened lambda stores 77 FIT, not 77 per hour', Boolean(r && r.quant && Math.abs(r.quant.lambda - 7.7e-8) < 1e-15), { lambda: r && r.quant && r.quant.lambda });
    await page.locator(TID('grid-lambda-unit')).selectOption('h');
  });

  // one arrow key in the model list moves the choice; Enter saves, Escape cancels
  await step(async () => {
    await openCell('a', 'model');
    await page.keyboard.press('ArrowDown');
    await sleep(400);
    const stillOpen = await page.locator(TID('grid-input')).count();
    const midNode = await serverNode('a');
    L.check('an arrow key in the model list does not save and does not close the editor', stillOpen === 1 && !(midNode.quant && midNode.quant.model === 'rate'), { stillOpen, quant: midNode.quant });
    await page.keyboard.press('Escape');
    await sleep(300);
    const afterEsc = await serverNode('a');
    L.check('Escape after an arrow key cancels the model choice', (await page.locator(TID('grid-input')).count()) === 0 && !(afterEsc.quant && afterEsc.quant.model && afterEsc.quant.model !== 'fixed'), afterEsc.quant);
    await openCell('a', 'model');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Enter');
    await sleep(500);
    const saved = await serverNode('a');
    L.check('Enter after an arrow key saves the chosen model', Boolean(saved.quant && saved.quant.model && saved.quant.model !== 'fixed'), saved.quant);
    await openCell('b', 'model');
    await page.locator(TID('grid-input')).selectOption('rate');
    await sleep(500);
    const picked = await serverNode('b');
    L.check('a model chosen with the pointer is saved at once', Boolean(picked.quant && picked.quant.model === 'rate'), picked.quant);
    await app.api('patch', '/nodes/a', { quant: { model: 'fixed' } });
    await app.api('patch', '/nodes/b', { quant: { model: 'fixed' } });
  });

  // a pasted model decides how the q of the same row is read
  await step(async () => {
    await app.setSigFigs(1);
    await app.api('patch', '/nodes/r', { quant: { model: 'rate', lambda: 1.4e-4, T: 100 } });
    await page.evaluate(() => window.ftaShell.refresh());
    await sleep(600);
    const rate = await serverNode('r');
    const shown = await page.locator(CELL('r', 'q')).textContent();
    await page.locator(CELL('r', 'model')).click();
    await page.evaluate(async (text) => {
      const target = document.querySelector('[data-testid="grid-cell"][data-node-id="r"][data-column="model"]');
      const dt = new DataTransfer();
      dt.setData('text/plain', text);
      target.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
      await new Promise((r) => setTimeout(r, 800));
    }, 'fixed\t\t\t\t\t0.01');
    await sleep(500);
    const after = await serverNode('r');
    L.check('a row pasted with the model fixed and the q that is shown for it keeps the pasted q', after.quant.model === 'fixed' && after.probability === 0.01, { shown: shown.trim(), computed: rate.probability, p: after.probability, quant: after.quant });
    await app.setSigFigs(3);
  });

  // ---- Add dialog ---------------------------------------------------------------------------------
  await step(async () => {
    await page.reload();
    await L.waitBoot(page);
    await app.waitDiagram(60000);
    const posts = [];
    page.on('request', (req) => { if (req.method() === 'POST' && /\/api\/nodes$/.test(req.url())) posts.push(req.postData()); });
    await page.locator('.actionbar [data-action="add"]').click();
    const modal = page.locator('.fta-modal');
    await modal.waitFor({ state: 'visible', timeout: 5000 });
    await modal.locator('.fta-field input').nth(0).fill('New one');
    await modal.locator('.fta-field input').nth(2).fill('0.2');
    const search = modal.locator('input[type="search"]');
    await search.click();
    await search.type('Beta');
    await page.keyboard.press('Enter');
    await sleep(500);
    const stillThere = await modal.count();
    L.check('Enter in the link search box neither creates the node nor closes the Add dialog', stillThere === 1 && posts.length === 0, { stillThere, posts });
    await page.keyboard.press('Escape');
    await sleep(200);
  });

  // ---- CCF tab ------------------------------------------------------------------------------------
  const saved = await open(app, root, 'fix193_u3_ccf_' + label + '.json', documentText('Fix193 u3 ccf', true));
  void saved;
  const openCcf = async () => {
    await app.clickTab('ccf');
    await page.waitForSelector('#tabpanel-ccf .anl-ccf[data-tab="ccf"]', { timeout: 8000 });
    await sleep(400);
  };
  const row = (id) => page.locator('#tree-root li.fta-tree-item[data-id="' + id + '"] > .fta-tree-row');
  const members = async (gid) => ((await groups()).find((g) => g.id === gid) || {}).members;
  await openCcf();

  // choosing a group with Enter keeps the keyboard on its row
  await step(async () => {
    await page.locator('#tabpanel-ccf tr[data-id="g2"]').focus();
    await page.keyboard.press('Enter');
    await sleep(300);
    const where = await page.evaluate(() => { const a = document.activeElement; return a ? a.tagName + ' ' + (a.dataset ? a.dataset.id || '' : '') : ''; });
    L.check('after Enter on a group row the focus is on that row', where === 'TR g2', where);
  });

  // removing two members quickly removes both
  await step(async () => {
    await page.locator('#tabpanel-ccf tr[data-id="g1"]').click();
    await sleep(300);
    const held = await hold(page, '**/api/ccf/groups/*', 'PATCH');
    await page.locator('#tabpanel-ccf [data-role="members"] li[data-member="c"] [data-role="remove-member"]').click();
    await sleep(100);
    await page.locator('#tabpanel-ccf [data-role="members"] li[data-member="d"] [data-role="remove-member"]').click();
    await sleep(100);
    held.release();
    await sleep(1200);
    await held.stop();
    const left = await members('g1');
    L.check('two members removed one after the other are both gone', JSON.stringify(left) === '["e","f"]', left);
  });

  // two Add selected clicks keep both additions
  await step(async () => {
    await page.locator('#tabpanel-ccf tr[data-id="g1"]').click();
    await sleep(300);
    const held = await hold(page, '**/api/ccf/groups/*', 'PATCH');
    await row('a').click();
    await page.locator('#tabpanel-ccf [data-role="add-selected"]').click();
    await sleep(100);
    await row('b').click();
    await page.locator('#tabpanel-ccf [data-role="add-selected"]').click();
    await sleep(100);
    held.release();
    await sleep(1200);
    await held.stop();
    const now = await members('g1');
    L.check('two Add selected clicks in a row add both events', JSON.stringify(now) === '["e","f","a","b"]', now);
  });

  // a second click on Create group does not make a second group
  await step(async () => {
    await row('c').click();
    await row('d').click({ modifiers: ['Control'] });
    await sleep(200);
    await page.locator('#tabpanel-ccf [data-role="new"]').click();
    const editor = page.locator('#tabpanel-ccf [data-section="editor"]');
    await editor.locator('input[data-field="name"]').waitFor({ state: 'visible', timeout: 5000 });
    await editor.locator('input[data-field="beta"]').click();
    await page.keyboard.type('0.1');
    await sleep(200);
    const held = await hold(page, '**/api/ccf/groups', 'POST');
    const create = editor.locator('[data-role="create"]');
    await create.click();
    await sleep(120);
    await create.click({ timeout: 2000 }).catch(() => {});
    await sleep(120);
    held.release();
    await sleep(1200);
    await held.stop();
    L.check('two clicks on Create group send one request', held.seen.length === 1, held.seen.length);
    const all = await groups();
    L.check('two clicks on Create group make one group', all.length === 3, all.map((g) => g.name));
  });

  // Save waits for a CCF edit that is still on the wire
  await step(async () => {
    await page.locator('#tabpanel-ccf tr[data-id="g2"]').click();
    await sleep(300);
    const held = await hold(page, '**/api/ccf/groups/*', 'PATCH');
    const beta = page.locator('#tabpanel-ccf [data-section="editor"] input[data-field="beta"]');
    await beta.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('0.44');
    setTimeout(() => held.release(), 700);
    await page.keyboard.press('Control+S');
    await sleep(2500);
    await held.stop();
    const onDisk = JSON.parse(fs.readFileSync(saved, 'utf8'));
    const g2 = ((onDisk.analysis || {}).ccfGroups || []).find((g) => g.id === 'g2');
    L.check('Ctrl+S writes the beta that is still being sent', Boolean(g2) && g2.beta === 0.44, g2);
  });

  await app.context.close();
}

L.runSection('fix193_u3', run);
