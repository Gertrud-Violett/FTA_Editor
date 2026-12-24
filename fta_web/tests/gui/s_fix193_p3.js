// The FMEA import tab: the failures-per-million-hours unit, the unit warning for a quoted
// '2,500', and the note that a re-import removed a stored uncertainty centre.
//   node s_fix193_p3.js <url> <label> <root>
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

function flatten(node, out) {
  out = out || [];
  if (!node) return out;
  out.push(node);
  (node.children || []).forEach((c) => flatten(c, out));
  return out;
}

async function run(url, label, root) {
  L.setSection('fix193_p3[' + label + ']');
  const files = {
    fpmh: path.join(root, 'fix193p3_fpmh_' + label + '.csv'),
    quoted: path.join(root, 'fix193p3_quoted_' + label + '.csv'),
    reset: path.join(root, 'fix193p3_reset_' + label + '.csv'),
    picked: path.join(root, 'fix193p3_picked_' + label + '.csv'),
    scale: path.join(root, 'fix193p3_scale_' + label + '.csv'),
  };
  fs.writeFileSync(files.fpmh, 'ID,Item,Lambda (FPMH)\r\nA,Pump,5\r\nB,Valve,2\r\n');
  fs.writeFileSync(files.quoted, 'ID,Item,Lambda\r\nA,Pump,"2,500"\r\nB,Valve,"1,200"\r\n');
  fs.writeFileSync(files.reset, 'ID,Item,Lambda\r\nA,Pump,1e-6\r\n');
  fs.writeFileSync(files.picked, 'ID,Item,Lambda,Failures per million hours\r\nA,Pump,0.001,4\r\nB,Valve,0.002,2\r\n');
  fs.writeFileSync(files.scale, 'ID,Item,Lambda (10^-6/year)\r\nA,Pump,2.5\r\nB,Valve,4\r\n');

  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 }, prefs: { 'fta.advanced': '1' } });
  const { page } = app;
  await app.api('post', '/new', { force: true });
  await page.reload();
  await L.waitBoot(page);
  await app.settle(800);
  await app.clickTab('fmea');

  const load = async (file) => {
    const box = page.locator('#tabpanel-fmea .fmea-path');
    await box.fill(file);
    await box.press('Enter');
    await page.waitForSelector('#tabpanel-fmea .fmea-map', { timeout: 8000 });
    await app.settle(300);
  };
  const warning = () => page.evaluate(() => {
    const w = document.querySelector('#tabpanel-fmea .fmea-unit-warning');
    return w && !w.hidden ? w.textContent : '';
  });
  const unitSel = page.locator('#tabpanel-fmea select[aria-label="λ unit"], #tabpanel-fmea select[aria-label="λの単位"]');

  // ---- a header naming 10^-6/h: the unit is offered, chosen, and suggested in the warning
  await load(files.fpmh);
  const options = await unitSel.locator('option').evaluateAll((els) => els.map((e) => e.value));
  L.check('the unit list offers failures per million hours', options.includes('FPMH'), options);
  L.check('a header naming FPMH selects that unit', (await unitSel.inputValue()) === 'FPMH', await unitSel.inputValue());
  L.check('the right unit shows no too-high warning', !/too high/.test(await warning()), await warning());
  await unitSel.selectOption('h');
  await app.settle(150);
  let warn = await warning();
  L.check('per hour: the warning says too high and suggests the unit the header names',
    /too high/.test(warn) && /per million hours/.test(warn) && !/FIT\)?\?/.test(warn), warn);

  await app.setLanguage('ja');
  await app.settle(500);
  await load(files.fpmh);
  await unitSel.selectOption('h');
  await app.settle(150);
  warn = await warning();
  L.check('ja: the warning names the same unit in Japanese', /大きすぎる/.test(warn) && /100 万時間/.test(warn), warn);
  await app.setLanguage('en');
  await app.settle(500);
  await app.clickTab('fmea');

  // ---- a column picked by hand is judged by its own header
  await load(files.picked);
  const lambdaMap = page.locator('#tabpanel-fmea .fmea-map select[data-field="lambda"]');
  L.check('the suggested column names no unit, so the unit is not FPMH', (await unitSel.inputValue()) !== 'FPMH', await unitSel.inputValue());
  await lambdaMap.selectOption('Failures per million hours');
  await app.settle(200);
  L.check('picking the column that names per million hours selects that unit', (await unitSel.inputValue()) === 'FPMH', await unitSel.inputValue());
  await unitSel.selectOption('h');
  await app.settle(150);
  warn = await warning();
  L.check('per hour: the warning proposes per million hours and never FIT',
    /too high/.test(warn) && /per million hours/.test(warn) && !/FIT/.test(warn), warn);

  // ---- a header naming a scale no unit covers gives no unit: the user chooses
  const missing = () => page.evaluate(() => {
    const w = document.querySelector('#tabpanel-fmea .fmea-unit-missing');
    return w && !w.hidden ? w.textContent : '';
  });
  await load(files.scale);
  L.check('a scale no unit covers: no unit is selected and the dialog says to choose one',
    (await unitSel.inputValue()) === '' && /could not be read/.test(await missing()), await missing());
  await app.setLanguage('ja');
  await app.settle(500);
  await app.clickTab('fmea');
  await load(files.scale);
  L.check('ja: the same line in Japanese', /見出しから読み取れません/.test(await missing()), await missing());
  await app.setLanguage('en');
  await app.settle(500);
  await app.clickTab('fmea');

  // ---- a quoted '2,500' is 2500, and the warning judges it so
  await load(files.quoted);
  await unitSel.selectOption('y');
  await app.settle(150);
  warn = await warning();
  L.check("per year: a quoted '2,500' is read as 2500 and warned about", /too high/.test(warn) && /2500|2\.5e\+?3|2,500/i.test(warn), warn);
  await unitSel.selectOption('FIT');
  await app.settle(150);
  warn = await warning();
  L.check("FIT: a quoted '2,500' is not warned about", !/too high/.test(warn), warn);

  // ---- a re-import that replaces the value removes the stored centre and says so
  await load(files.reset);
  await unitSel.selectOption('h');
  const importButton = page.locator('#tabpanel-fmea button.fmea-primary');
  await Promise.all([page.waitForResponse((r) => r.url().includes('/api/fmea/import')), importButton.click()]);
  await app.settle(500);
  let state = await app.api('get', '/state');
  const node = flatten(state.tree).find((n) => n.fmea && n.fmea.id === 'A');
  L.check('the first import created the event', !!node, flatten(state.tree).map((n) => n.name));
  const patched = await app.api('patch', '/nodes/' + node.id, { quant: { unc: { dist: 'lognormal', ef: 3, median: 1e-6 } } });
  L.check('a centre was stored on the event', !patched.__error, patched);
  fs.writeFileSync(files.reset, 'ID,Item,Lambda\r\nA,Pump,1e-4\r\n');
  await load(files.reset);
  await unitSel.selectOption('h');
  const [res] = await Promise.all([page.waitForResponse((r) => r.url().includes('/api/fmea/import')), importButton.click()]);
  const answer = await res.json();
  await app.settle(500);
  L.check('the import names the event whose centre it removed', JSON.stringify(answer.uncertaintyReset) === JSON.stringify([node.id]), answer.uncertaintyReset);
  const note = await page.evaluate(() => {
    const e = document.querySelector('#tabpanel-fmea .fmea-result .fmea-msg.is-warn');
    return e ? e.textContent : '';
  });
  L.check('en: the result says the uncertainty centre was removed', /uncertainty centre/.test(note) && /Pump/.test(note), note);
  state = await app.api('get', '/state');
  const after = flatten(state.tree).find((n) => n.id === node.id);
  L.check('the stored centre is gone and the spread is kept', after.quant.unc.median === undefined && after.quant.unc.ef === 3, after.quant);
  await app.shot('fix193_p3_reset_' + label);

  await app.setLanguage('ja');
  await app.settle(500);
  await app.clickTab('fmea');
  fs.writeFileSync(files.reset, 'ID,Item,Lambda\r\nA,Pump,1e-5\r\n');
  await app.api('patch', '/nodes/' + node.id, { quant: { unc: { dist: 'lognormal', ef: 3, median: 1e-4 } } });
  await load(files.reset);
  await unitSel.selectOption('h');
  await Promise.all([page.waitForResponse((r) => r.url().includes('/api/fmea/import')), importButton.click()]);
  await app.settle(500);
  const noteJa = await page.evaluate(() => {
    const e = document.querySelector('#tabpanel-fmea .fmea-result .fmea-msg.is-warn');
    return e ? e.textContent : '';
  });
  L.check('ja: the result says the same in Japanese', /不確かさの中心/.test(noteJa), noteJa);

  await app.context.close();
}

L.runSection('fix193_p3', run);
