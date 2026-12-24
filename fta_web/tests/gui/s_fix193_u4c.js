// CCF group Name and Source fields that hold a line break are left unchanged when the user only clicks in and out,
// a typed value is still saved, and the mission-time field follows a unit change that is still being saved.
//   node s_fix193_u4c.js <url> <label> <root>
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function leaf(id, name, probability) {
  return { id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] };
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
}

async function run(url, label, root) {
  L.setSection('fix193_u4c[' + label + ']');
  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 }, prefs: { 'fta.advanced': '1' } });
  const { page } = app;
  const step = async (fn) => {
    try { await fn(); } catch (err) { L.check('block ran without an exception', false, String(err && err.message).slice(0, 300)); }
  };
  const NAME = 'Pump\ngroup';
  const SOURCE = 'report A\npage 12';
  const group = async () => (((await app.api('get', '/ccf/groups')).groups) || [])[0];

  await step(async () => {
    const tree = leaf('root', 'Top', 1.0);
    tree.type = 'Root';
    tree.children = [leaf('p1', 'Pump 1', 1e-2), leaf('p2', 'Pump 2', 1e-2)];
    await open(app, root, 'fix193_u4c_ccf_' + label + '.json', doc('Fix193 u4c', tree, {
      ccfGroups: [{ id: 'g1', name: NAME, model: 'beta', beta: 0.1, alpha: null, testing: null, members: ['p1', 'p2'], source: SOURCE }],
    }));
    await app.clickTab('ccf');
    await page.waitForSelector('#tabpanel-ccf .anl-ccf[data-tab="ccf"]', { timeout: 8000 });
    const dirty = async () => (await app.api('get', '/state')).dirty;
    const base = await dirty();
    for (const field of ['name', 'source']) {
      for (const how of ['Tab', 'click elsewhere']) {
        await page.locator('#tabpanel-ccf [data-role="groups"] tbody tr[data-id="g1"]').click();
        const input = page.locator('#tabpanel-ccf [data-section="editor"] input[data-field="' + field + '"]');
        await input.waitFor({ state: 'visible', timeout: 5000 });
        await input.click();
        if (how === 'Tab') await page.keyboard.press('Tab');
        else await page.locator('#tabpanel-ccf').click({ position: { x: 5, y: 5 } });
        await sleep(700);
        const g = await group();
        const want = field === 'name' ? NAME : SOURCE;
        L.check('the CCF ' + field + ' field left by ' + how + ' without typing keeps its line break', g && g[field] === want, g && g[field]);
        L.check('the CCF ' + field + ' field left by ' + how + ' without typing leaves the document unmodified', (await dirty()) === base, await dirty());
      }
    }
    const input = page.locator('#tabpanel-ccf [data-section="editor"] input[data-field="source"]');
    await input.fill('typed source');
    await page.keyboard.press('Tab');
    await sleep(900);
    const g = await group();
    L.check('a typed CCF source is still saved', g && g.source === 'typed source', g && g.source);
  });

  await step(async () => {
    const tree = leaf('root', 'Top', 1.0);
    tree.type = 'Root';
    tree.children = [leaf('a', 'Alpha', 0.1)];
    await open(app, root, 'fix193_u4c_unit_' + label + '.json', doc('Fix193 u4c unit', tree, { missionTime: 8760, timeUnit: 'h' }));
    await app.clickTab('quant');
    const unit = page.locator('#tabpanel-quant select[data-field="timeUnit"]');
    const mission = page.locator('#tabpanel-quant input[data-field="missionTime"]');
    await unit.waitFor({ state: 'visible', timeout: 5000 });
    const route = async (r) => {
      if (r.request().method() === 'POST') await sleep(800);
      await r.continue();
    };
    await page.route('**/api/analysis/**', route);
    await unit.selectOption('d');
    await mission.click();
    await sleep(1800);
    await page.keyboard.press('Tab');
    await sleep(2500);
    await page.unroute('**/api/analysis/**', route);
    const shown = await mission.inputValue();
    L.check('the mission-time field shows the number in the chosen unit', shown === '365', shown);
  });

  // Scenarios for a unit change whose answer arrives while the mission-time field has the focus.
  const unitCase = async (label2, how, tail, expectShown, expectHours, wait = 1500) => {
    await step(async () => {
      const tree = leaf('root', 'Top', 1.0);
      tree.type = 'Root';
      tree.children = [leaf('a', 'Alpha', 0.1)];
      await open(app, root, 'fix193_u4c_unit2_' + label + '.json', doc('Fix193 u4c unit2', tree, { missionTime: 8760, timeUnit: 'h' }));
      await app.clickTab('quant');
      const unit = page.locator('#tabpanel-quant select[data-field="timeUnit"]');
      const mission = page.locator('#tabpanel-quant input[data-field="missionTime"]');
      await unit.waitFor({ state: 'visible', timeout: 5000 });
      const route = async (r) => {
        if (r.request().method() === 'POST') await sleep(700);
        await r.continue();
      };
      await page.route('**/api/analysis/**', route);
      if (how === 'mouse') {
        await unit.selectOption('d');
        await mission.click();
      } else {
        await unit.focus();
        await page.keyboard.press('ArrowDown');
        await page.keyboard.press('Shift+Tab');
      }
      await sleep(wait);
      await tail(page, mission);
      await sleep(2200);
      await page.unroute('**/api/analysis/**', route);
      const shown = await mission.inputValue();
      const settings = (await app.api('get', '/state')).analysis || {};
      L.check(label2 + ': field', shown === expectShown, shown);
      L.check(label2 + ': stored hours', settings.missionTime === expectHours, settings);
    });
  };
  const typeThenTab = (text) => async (pg) => { await pg.keyboard.type(text); await pg.keyboard.press('Tab'); };
  await unitCase('a number typed into the mission-time field after a late unit answer (mouse) replaces the shown number', 'mouse', typeThenTab('100'), '100', 2400);
  await unitCase('a number typed into the mission-time field after a late unit answer (keyboard) replaces the shown number', 'keys', typeThenTab('100'), '100', 2400);
  await unitCase('Escape in the mission-time field after a late unit answer restores the number of the new unit', 'mouse',
    async (pg) => { await pg.keyboard.type('87'); await sleep(1000); await pg.keyboard.press('Escape'); await pg.keyboard.press('Tab'); }, '365', 8760, 100);
  await unitCase('a number typed partly before and partly after a late unit answer is read in the new unit', 'mouse',
    async (pg) => { await pg.keyboard.type('87'); await sleep(1000); await pg.keyboard.type('60'); await pg.keyboard.press('Tab'); }, '8760', 210240, 100);

  await app.context.close();
}

L.runSection('fix193_u4c', run);
