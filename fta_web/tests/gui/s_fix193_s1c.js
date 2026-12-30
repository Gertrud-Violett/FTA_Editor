// The Uncertainty and Importance tabs decide "no cut set left" from the number of cut sets kept,
// and say no "values cover only the sets kept" when none is kept.
//   node s_fix193_s1c.js <url> <label> <root>
//
// Case zero: an OR of a five-event AND (repeated event) and an event z of probability 0, order
//   limit 4, cutoff 0: z is a kept cut set of probability 0, so the run has a value. The five
//   events of the AND have an uncertainty but are in no kept cut set, so every sample is equal.
// Case none: an AND of seven events with the default order limit 6: no cut set is left.
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

function leaf(id, name, probability, extra) {
  return Object.assign({ id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] }, extra || {});
}

function docZero() {
  const quant = { unc: { dist: 'lognormal', ef: 3 } };
  const kids = [1, 2, 3, 4].map((i) => leaf('F' + i, 'Event ' + i, 0.5, { quant }));
  kids.push(leaf('F5', 'Event 5', 0.5, { quant, links: [{ target_id: 'F1', relation: 'AND' }] }));
  const tree = leaf('root', 'Top', 1.0, {
    type: 'Root',
    children: [leaf('big', 'Big', 1.0, { type: 'Gate', logicGate: 'AND', children: kids }), leaf('z', 'Zero event', 0.0)],
  });
  return JSON.stringify({ title: 'Zero kept', date: '2026-12-24', mode: 'FTA', tree, analysis: { cutsets: { maxOrder: 4, cutoff: 0 } } }, null, 2);
}

function docNone() {
  const kids = [];
  for (let i = 1; i <= 6; i += 1) kids.push(leaf('E' + i, 'Event ' + i, 0.5));
  kids.push(leaf('G', 'Seventh', 1.0, {
    type: 'Gate', logicGate: 'AND', links: [{ target_id: 'E1', relation: 'AND' }], children: [leaf('E7', 'Event 7', 0.5)],
  }));
  const tree = leaf('root', 'Top', 1.0, { type: 'Root', logicGate: 'AND', children: kids });
  return JSON.stringify({ title: 'None left', date: '2026-12-24', mode: 'FTA', tree }, null, 2);
}

async function run(url, label, root) {
  L.setSection('fix193_s1c[' + label + ']');
  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 } });
  const { page } = app;
  const open = async (name, text) => {
    const file = path.join(root, 'fix193s1c_' + name + '_' + label + '.json');
    fs.writeFileSync(file, text);
    const opened = await app.api('post', '/file/open', { path: file, force: true });
    L.check('opened ' + name, !opened.__error, opened);
    await page.reload();
    await L.waitBoot(page);
    await app.waitDiagram(60000);
    await app.settle(1500);
    await app.setAdvanced(true);
  };
  const panelText = (id) => page.evaluate((sel) => {
    const panel = document.querySelector(sel);
    const stat = (key) => { const e = panel.querySelector('[data-stat="' + key + '"]'); return e ? e.textContent.replace(/\s+/g, ' ').trim() : null; };
    const hint = panel.querySelector('[data-role="no-spread"]');
    return {
      text: panel.textContent.replace(/\s+/g, ' ').trim(), none: stat('none'), mean: stat('mean'),
      hint: hint && !hint.hidden ? hint.textContent.replace(/\s+/g, ' ').trim() : null,
    };
  }, '#tabpanel-' + id);
  const runUnc = async () => {
    await app.clickTab('uncertainty');
    await page.locator('#tabpanel-uncertainty [data-role="run"]').click();
    await page.waitForSelector('#tabpanel-uncertainty [data-stat]', { timeout: 60000 });
    await app.settle(600);
    return panelText('uncertainty');
  };

  await open('zero', docZero());
  let unc = await runUnc();
  L.check('zero: Uncertainty has statistics, not the no-value text', unc.none === null && unc.mean !== null && !/Every cut set was left out/.test(unc.text), unc);
  L.check('zero: the no-spread hint does not claim that no event has an uncertainty', Boolean(unc.hint) && !/no event the top event depends on has an uncertainty/.test(unc.hint) && /uncertain/i.test(unc.text), unc);
  await app.setLanguage('ja');
  await app.settle(600);
  unc = await panelText('uncertainty');
  L.check('zero ja: Uncertainty has statistics, not the no-value text', unc.none === null && !/すべてのカットセットが除外/.test(unc.text), unc);
  L.check('zero ja: the no-spread hint does not claim that no event has an uncertainty', Boolean(unc.hint) && !/不確かさが設定されていません/.test(unc.hint), unc);
  await app.setLanguage('en');

  await open('none', docNone());
  unc = await runUnc();
  L.check('none: Uncertainty says n/a (incomplete)', /n\/a \(incomplete\)/.test(unc.none || ''), unc);
  L.check('none: Uncertainty has no "cover only the sets kept" warning', !/cover only the sets kept/.test(unc.text), unc.text);
  await app.clickTab('importance');
  await app.settle(800);
  const imp = await panelText('importance');
  L.check('none: Importance has no "cover only the sets kept" warning', !/cover only the sets kept/.test(imp.text), imp.text);
  await app.setLanguage('ja');
  await app.settle(600);
  unc = await panelText('uncertainty');
  L.check('none ja: Uncertainty has no warning that values cover only the sets kept', !/残ったセットのみ/.test(unc.text), unc.text);

  await app.context.close();
}

L.runSection('fix193_s1c', run);
