// The vote count box: letters that are no number ("2e") are an entry that is refused with its message,
// also on a gate that has no stored count, and they do not follow the selection to the next gate.
//   node s_fix193_p4b.js <url> <label> <root>
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

function leaf(id, name, probability, extra) {
  return Object.assign({ id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] }, extra || {});
}
function gate(id, name, children, extra) {
  return Object.assign(leaf(id, name, 1.0, extra), { type: 'Gate', logicGate: 'OR', children });
}

/** Two vote gates with no stored count and one whose count is hand-written text. */
function docText(title) {
  const kids = (p) => [leaf(p + '1', p + ' one', 0.01), leaf(p + '2', p + ' two', 0.01), leaf(p + '3', p + ' three', 0.01)];
  const tree = Object.assign(leaf('root', 'Top', 1.0), {
    type: 'Root',
    children: [
      gate('nok', 'NoK', kids('n'), { gateType: 'KOFN' }),
      gate('nok2', 'NoK2', kids('m'), { gateType: 'KOFN' }),
      gate('txt', 'Text k', kids('t'), { gateType: 'KOFN', k: 'two' }),
    ],
  });
  return JSON.stringify({ title, date: '2026-12-01', mode: 'FTA', tree }, null, 2);
}

async function run(url, label, root) {
  L.setSection('fix193_p4b[' + label + ']');
  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 }, prefs: { 'fta.advanced': '1' } });
  const { page } = app;
  const file = path.join(root, 'fix193_p4b_' + label + '.json');
  fs.writeFileSync(file, docText('Fix193 p4b'));
  const opened = await app.api('post', '/file/open', { path: file, force: true });
  if (opened.__error) throw new Error('open failed: ' + JSON.stringify(opened));
  await page.reload();
  await L.waitBoot(page);
  await app.waitDiagram(60000);

  const kBox = page.locator('#details-root .fta-details-extras input[type="number"]');
  const read = () => kBox.evaluate((e) => {
    const err = document.getElementById(e.id + '-error');
    return { value: e.value, bad: e.validity.badInput, invalid: e.getAttribute('aria-invalid') || '', error: err && !err.hidden ? err.textContent : '' };
  });
  const pick = async (id) => {
    for (let attempt = 0; ; attempt += 1) {
      try { await app.selectTreeNode(id); return; } catch (err) {
        if (attempt >= 4) throw err;
        await page.waitForTimeout(300);
      }
    }
  };
  const type = async (text) => {
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    await kBox.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type(text, { delay: 5 });
  };

  await pick('nok');
  await type('2e');
  const typed = await read();
  L.check('the letters are typed into the box', typed.bad === true, typed);
  await page.keyboard.press('Tab');
  await page.waitForTimeout(300);
  const refused = await read();
  L.check('on a gate without a count the entry is refused with the count message',
    refused.invalid === 'true' && /whole number/i.test(refused.error), refused);

  await pick('nok2');
  await page.waitForTimeout(300);
  const next = await read();
  L.check('the next gate without a count shows an empty box and no error',
    next.value === '' && next.bad === false && next.error === '', next);

  await pick('txt');
  await type('2e');
  await page.keyboard.press('Tab');
  await page.waitForTimeout(300);
  const text = await read();
  L.check('on a gate whose count is text the entry is refused with the count message',
    text.invalid === 'true' && /whole number/i.test(text.error), text);

  await app.context.close();
}

L.runSection('fix193_p4b', run);
