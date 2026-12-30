// The FMEA import tab: a λ unit is read from the header or chosen, never guessed; and the
// numbers of "value outside its range" are shown with the digits that decided it.
//   node s_fix193_p3d.js <url> <label> <root>
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

async function run(url, label, root) {
  L.setSection('fix193_p3d[' + label + ']');
  const file = path.join(root, 'fix193p3d_unit_' + label + '.csv');
  fs.writeFileSync(file,
    'ID,Item,Failure rate,λ (FIT),Rate (1/h),Rate B\r\n'
    + 'A,Pump,500,120,1e-6,3\r\nB,Valve,400,80,2e-6,4\r\n');

  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 }, prefs: { 'fta.advanced': '1' } });
  const { page } = app;
  await app.api('post', '/new', { force: true });
  await page.reload();
  await L.waitBoot(page);
  await app.settle(800);
  await app.clickTab('fmea');

  const box = page.locator('#tabpanel-fmea .fmea-path');
  const load = async () => {
    await box.fill(file);
    await box.press('Enter');
    await page.waitForSelector('#tabpanel-fmea .fmea-map', { timeout: 8000 });
    await app.settle(300);
  };
  await load();

  const unitSel = page.locator('#tabpanel-fmea select[aria-label="λ unit"], #tabpanel-fmea select[aria-label="λの単位"]');
  const lambdaMap = page.locator('#tabpanel-fmea .fmea-map select[data-field="lambda"]');
  const state = () => page.evaluate(() => {
    const visible = (selector) => {
      const node = document.querySelector('#tabpanel-fmea ' + selector);
      return node && !node.hidden ? node.textContent.replace(/\s+/g, ' ').trim() : '';
    };
    const button = document.querySelector('#tabpanel-fmea .fmea-primary');
    return {
      importDisabled: Boolean(button && button.disabled),
      missing: visible('.fmea-unit-missing'),
      note: visible('.fmea-unit-note'),
      warning: visible('.fmea-unit-warning'),
      firstOption: (document.querySelector('#tabpanel-fmea select[aria-label="λ unit"], #tabpanel-fmea select[aria-label="λの単位"]') || {}).options
        ? document.querySelector('#tabpanel-fmea select[aria-label="λ unit"], #tabpanel-fmea select[aria-label="λの単位"]').options[0].textContent : '',
    };
  });
  const pick = async (column) => {
    await lambdaMap.selectOption(column);
    await app.settle(250);
  };
  const words = {
    en: { choose: 'Choose the unit', missing: /could not be read/, note: /read from the λ header/ },
    ja: { choose: '単位を選んでください', missing: /見出しから読み取れません/, note: /見出しから読み取りました/ },
  };

  for (const lang of ['en', 'ja']) {
    await app.setLanguage(lang);
    await app.settle(500);
    const w = words[lang];
    await app.clickTab('fmea');
    await load();
    await pick('Failure rate');
    let s = await state();
    L.check(lang + ': a λ header without a unit leaves the unit empty', (await unitSel.inputValue()) === '', await unitSel.inputValue());
    L.check(lang + ': the empty choice says to choose the unit', s.firstOption === w.choose, s.firstOption);
    L.check(lang + ': Import is disabled and a line says why', s.importDisabled && w.missing.test(s.missing), s);
    L.check(lang + ': the size of the values does not choose a unit', !/Did you mean|suggest/.test(s.warning), s.warning);
    await unitSel.selectOption('FIT');
    await app.settle(200);
    s = await state();
    L.check(lang + ': choosing the unit frees Import and hides the line', !s.importDisabled && s.missing === '', s);
    await pick('λ (FIT)');
    s = await state();
    L.check(lang + ': a header that names FIT preselects FIT and says so', (await unitSel.inputValue()) === 'FIT' && w.note.test(s.note) && !s.importDisabled, s);
    await pick('Rate (1/h)');
    s = await state();
    L.check(lang + ': a header that names per hour preselects h', (await unitSel.inputValue()) === 'h' && !s.importDisabled, s);
    await unitSel.selectOption('FIT');
    await app.settle(150);
    s = await state();
    L.check(lang + ': a unit chosen against the header drops the read-from-header line', s.note === '', s);
    await pick('Rate B');
    s = await state();
    L.check(lang + ': another column without a unit starts empty again and Import is disabled', (await unitSel.inputValue()) === '' && s.importDisabled, s);
    await pick('Rate (1/h)');
    L.check(lang + ': a unit chosen by hand for a column is kept when the column is picked again', (await unitSel.inputValue()) === 'FIT', await unitSel.inputValue());
    await pick('Failure rate');
    L.check(lang + ': so is the unit chosen for the first column', (await unitSel.inputValue()) === 'FIT', await unitSel.inputValue());
    await unitSel.selectOption('h');
    await app.settle(100);
  }

  // "value outside its range": the Validation tab shows the digits that decided it.
  const closeCall = path.join(root, 'fix193p3d_range_' + label + '.json');
  const leaf = (id, name, probability, extra) => Object.assign(
    { id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] }, extra || {});
  const tree = leaf('root', 'Top', 1.0, {
    type: 'Root',
    children: [leaf('a', 'Pump', 0.0030000036, { quant: { model: 'fixed', unc: { dist: 'lognormal', ef: 3, median: 0.001 } } }),
      leaf('b', 'Valve', 0.001)],
  });
  fs.writeFileSync(closeCall, JSON.stringify({ title: 'Close call', date: '2026-12-24', mode: 'FTA', tree }, null, 2));
  const opened = await app.api('post', '/file/open', { path: closeCall, force: true });
  L.check('the close-call document opened', !opened.__error, opened);
  await page.reload();
  await L.waitBoot(page);
  await app.waitDiagram(60000);
  await app.settle(800);
  const rangeText = async () => {
    await app.clickTab('validation');
    await page.waitForSelector('#tabpanel-validation li.val-item[data-code="UNC_CENTRE_OUTSIDE_RANGE"]', { timeout: 15000 });
    return page.evaluate(() => document.querySelector('#tabpanel-validation li.val-item[data-code="UNC_CENTRE_OUTSIDE_RANGE"]').textContent.replace(/\s+/g, ' ').trim());
  };
  for (const lang of ['en', 'ja']) {
    await app.setLanguage(lang);
    await app.settle(500);
    const text = await rangeText();
    const shown = text.match(/\d+\.\d+(?:e-?\d+)?|\d+e-?\d+/g) || [];
    L.check(lang + ': four numbers are shown for the range message', shown.length === 4, text);
    L.check(lang + ': the point value is not shown equal to the edge it lies outside of', shown.length === 4 && shown[0] !== shown[2] && /^0\.003000/.test(shown[0]) && Number(shown[0]) > Number(shown[2]), text);
  }
  await app.setLanguage('en');
  await app.context.close();
}

L.runSection('fix193_p3d', run);
