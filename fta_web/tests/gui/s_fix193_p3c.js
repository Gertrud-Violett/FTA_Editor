// The FMEA import tab: the unit follows a λ column picked by hand; it is read from the
// column's header or left to the user.
//   node s_fix193_p3c.js <url> <label> <root>
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

async function run(url, label, root) {
  L.setSection('fix193_p3c[' + label + ']');
  const file = path.join(root, 'fix193p3c_pick_' + label + '.csv');
  fs.writeFileSync(file,
    'ID,Item,λ (FIT),Rate B,Count rate,Rate (10^-6/day)\r\n'
    + 'A,Pump,120,1e-6,500,2.5\r\nB,Valve,80,2e-6,400,4\r\n');

  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 }, prefs: { 'fta.advanced': '1' } });
  const { page } = app;
  await app.api('post', '/new', { force: true });
  await page.reload();
  await L.waitBoot(page);
  await app.settle(800);
  await app.clickTab('fmea');

  const box = page.locator('#tabpanel-fmea .fmea-path');
  await box.fill(file);
  await box.press('Enter');
  await page.waitForSelector('#tabpanel-fmea .fmea-map', { timeout: 8000 });
  await app.settle(300);
  const warning = () => page.evaluate(() => {
    const w = document.querySelector('#tabpanel-fmea .fmea-unit-warning');
    return w && !w.hidden ? w.textContent : '';
  });
  const unitSel = page.locator('#tabpanel-fmea select[aria-label="λ unit"], #tabpanel-fmea select[aria-label="λの単位"]');
  const lambdaMap = page.locator('#tabpanel-fmea .fmea-map select[data-field="lambda"]');
  const pick = async (column) => {
    await lambdaMap.selectOption(column);
    await app.settle(250);
  };

  await pick('λ (FIT)');
  L.check('the column that names FIT selects FIT', (await unitSel.inputValue()) === 'FIT', await unitSel.inputValue());
  await pick('Rate B');
  L.check('a hand-picked column that names no unit leaves the unit empty, whatever its values',
    (await unitSel.inputValue()) === '', await unitSel.inputValue());
  let warn = await warning();
  L.check('no unit chosen: no value warning', !/too high|Did you mean/.test(warn), warn);
  await pick('Count rate');
  L.check('a picked column of large values gets no unit from their size',
    (await unitSel.inputValue()) === '', await unitSel.inputValue());
  await unitSel.selectOption('h');
  await app.settle(150);
  warn = await warning();
  L.check('the value check runs again for the picked column', /too high/.test(warn), warn);
  await pick('Rate (10^-6/day)');
  warn = await warning();
  L.check('a picked column with a unit no choice covers has no unit selected',
    (await unitSel.inputValue()) === '', await unitSel.inputValue());
  await pick('λ (FIT)');
  L.check('picking the FIT column again selects FIT', (await unitSel.inputValue()) === 'FIT', await unitSel.inputValue());

  await app.context.close();
}

L.runSection('fix193_p3c', run);
