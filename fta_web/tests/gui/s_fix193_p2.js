// The Uncertainty tab counts the events that have no uncertainty distribution the way the
// server's "apply to all" does: a distribution called none (any case or spacing) is no
// distribution.
//   node s_fix193_p2.js <url> <label> <root>
//
// The document has four basic events: one without a quant.unc, one with dist "none", one with
// dist " None " and one with a lognormal. The tooltip of the "apply to all" button names 3.
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

function leaf(id, name, probability, extra) {
  return Object.assign({ id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] }, extra || {});
}

function doc() {
  const unc = (dist) => ({ quant: { model: 'fixed', unc: { dist, ef: 3 } } });
  const tree = leaf('root', 'Top', 1.0, {
    type: 'Root',
    children: [
      leaf('E1', 'No distribution', 0.01),
      leaf('E2', 'Called none', 0.01, unc('none')),
      leaf('E3', 'Called None with spaces', 0.01, unc(' None ')),
      leaf('E4', 'Lognormal', 0.01, unc('lognormal')),
    ],
  });
  return JSON.stringify({ title: 'Uncertainty none', date: '2026-12-24', mode: 'FTA', tree }, null, 2);
}

async function run(url, label, root) {
  L.setSection('fix193_p2[' + label + ']');
  const file = path.join(root, 'fix193p2_none_' + label + '.json');
  fs.writeFileSync(file, doc());
  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 } });
  const { page } = app;

  const opened = await app.api('post', '/file/open', { path: file, force: true });
  L.check('opened the document', !opened.__error, opened);
  await page.reload();
  await L.waitBoot(page);
  await app.waitDiagram(60000);
  await app.settle(1000);
  await app.setAdvanced(true);
  await app.clickTab('uncertainty');
  await app.settle(800);

  const hint = () => page.evaluate(() => {
    const e = document.querySelector('#tabpanel-uncertainty [data-role="apply-all"]');
    return e ? e.getAttribute('title') || '' : null;
  });
  let title = await hint();
  L.check('en: the button counts the events without a distribution, a distribution called none included',
    /\b3 event\(s\) have none/.test(title || ''), title);
  await app.setLanguage('ja');
  await app.settle(600);
  title = await hint();
  L.check('ja: the button counts the same events', /未設定の事象は 3 件/.test(title || ''), title);

  await page.locator('#tabpanel-uncertainty [data-role="apply-all"]').click();
  await app.settle(1200);
  const state = await app.api('get', '/state');
  const names = [];
  const walk = (node) => {
    if (!node) return;
    const unc = node.quant && node.quant.unc;
    if (!unc || !String(unc.dist || '').trim() || String(unc.dist).trim().toLowerCase() === 'none') {
      if (!(node.children || []).length && node.id !== 'root') names.push(node.name);
    }
    (node.children || []).forEach(walk);
  };
  walk(state.tree);
  L.check('the apply gave a distribution to every event the button counted', names.length === 0, names);
  title = await hint();
  L.check('ja: the button then counts none', /未設定の事象は 0 件/.test(title || ''), title);

  await app.context.close();
}

L.runSection('fix193_p2', run);
