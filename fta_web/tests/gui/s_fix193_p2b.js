// The Uncertainty tab's no-spread hint when another event fixes the result at 0, and the
// warning for a value outside the range of its stored distribution.
//   node s_fix193_p2b.js <url> <label> <root>
//
// The top event is an AND of an event a (EF 3, median 0.1, value 0.9: outside its 5 to 95 % range)
// and an event z of probability 0: the one cut set is kept, every sample is 0, and a is sampled.
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

function leaf(id, name, probability, extra) {
  return Object.assign({ id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] }, extra || {});
}

function doc() {
  const a = leaf('a', 'Pump', 0.9, { quant: { model: 'fixed', unc: { dist: 'lognormal', ef: 3, median: 0.1 } } });
  const tree = leaf('root', 'Top', 1.0, { type: 'Root', logicGate: 'AND', children: [a, leaf('z', 'Zero event', 0.0)] });
  return JSON.stringify({ title: 'Fixed at zero', date: '2026-12-24', mode: 'FTA', tree }, null, 2);
}

async function run(url, label, root) {
  L.setSection('fix193_p2b[' + label + ']');
  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 } });
  const { page } = app;
  const file = path.join(root, 'fix193p2b_' + label + '.json');
  fs.writeFileSync(file, doc());
  const opened = await app.api('post', '/file/open', { path: file, force: true });
  L.check('opened', !opened.__error, opened);
  await page.reload();
  await L.waitBoot(page);
  await app.waitDiagram(60000);
  await app.settle(1500);
  await app.setAdvanced(true);

  const read = () => page.evaluate(() => {
    const panel = document.querySelector('#tabpanel-uncertainty');
    const hint = panel.querySelector('[data-role="no-spread"]');
    return {
      text: panel.textContent.replace(/\s+/g, ' ').trim(),
      hint: hint && !hint.hidden ? hint.textContent.replace(/\s+/g, ' ').trim() : null,
    };
  });
  await app.clickTab('uncertainty');
  await page.locator('#tabpanel-uncertainty [data-role="run"]').click();
  await page.waitForSelector('#tabpanel-uncertainty [data-stat]', { timeout: 60000 });
  await app.settle(600);
  let unc = await read();
  L.check('en: the hint names another event that fixes the result', Boolean(unc.hint) && /another event fixes the result at 0 or 1/.test(unc.hint), unc);
  L.check('en: the hint does not point to warnings that are not there', Boolean(unc.hint) && !/see the warnings/.test(unc.hint), unc);
  L.check('en: the run warns that the value is outside the range', /outside the 5 to 95 % range/.test(unc.text) && /Pump/.test(unc.text), unc.text);
  await app.setLanguage('ja');
  await app.settle(600);
  unc = await read();
  L.check('ja: the hint names another event that fixes the result', Boolean(unc.hint) && /0 または 1 に固定/.test(unc.hint) && !/上の警告/.test(unc.hint), unc);
  L.check('ja: the run warns that the value is outside the range', /5〜95 % 範囲/.test(unc.text), unc.text);
  await app.setLanguage('en');
  await app.context.close();
}

L.runSection('fix193_p2b', run);
