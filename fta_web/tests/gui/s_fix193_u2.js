// Details, tree and diagram panels: typed text is kept, drags end, exports are current, and texts follow the language.
//   node s_fix193_u2.js <url> <label> <root>
//
// Several answers are held back with page.route so the window in which a fault happens is wide.
// A second browser tab is stood in for by an API call (the server's document changes) followed by
// the window focus event that makes a tab look for a newer document.
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

function leaf(id, name, probability, extra) {
  return Object.assign({ id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] }, extra || {});
}
function gate(id, name, logicGate, children, extra) {
  return Object.assign(leaf(id, name, 1.0, extra), { type: 'Gate', logicGate, children });
}

/** Alpha has Windows line ends in its notes; Rep repeats Alpha (the top event is then the MCUB). */
function mainDocument(title) {
  const tree = Object.assign(leaf('root', 'Top', 1.0), {
    type: 'Root',
    children: [
      leaf('a', 'Alpha', 0.1, { notes: 'line1\r\nline2' }),
      leaf('b', 'Beta', 0.2),
      gate('g', 'Gate G', 'AND', [leaf('g1', 'G one', 0.3), leaf('g2', 'G two', 0.4)]),
      gate('k', 'Vote', 'OR', [leaf('k1', 'K one', 0.01), leaf('k2', 'K two', 0.01), leaf('k3', 'K three', 0.01)],
        { gateType: 'KOFN', k: 2 }),
      gate('r', 'Rep', 'OR', [leaf('r1', 'R one', 0.01)], { links: [{ target_id: 'a', relation: 'OR' }] }),
    ],
  });
  return JSON.stringify({ title, date: '2026-12-01', mode: 'FTA', tree }, null, 2);
}

/** Two CCF groups: one applied (equal members), one not applied (members differ). */
function ccfDocument(title) {
  const tree = Object.assign(leaf('root', 'Loss of cooling', 1.0), {
    type: 'Root',
    children: [
      gate('P', 'Pumps fail', 'AND', [leaf('A', 'Pump A', 1e-2), leaf('B', 'Pump B', 1e-2)]),
      gate('V', 'Valves fail', 'AND', [leaf('C', 'Valve C', 1e-3), leaf('D', 'Valve D', 2e-3)]),
    ],
  });
  return JSON.stringify({
    title, date: '2026-12-01', mode: 'FTA', fileFormatVersion: 2, tree,
    analysis: {
      ccfGroups: [
        { id: 'g1', name: 'Pumps', model: 'beta', beta: 0.1, alpha: null, testing: null, members: ['A', 'B'], source: 'test' },
        { id: 'g2', name: 'Valves', model: 'beta', beta: 0.2, alpha: null, testing: null, members: ['C', 'D'], source: 'test' },
      ],
    },
  }, null, 2);
}

/** Alpha, Beta, a gate, a vote gate of four and Beta's notes with Windows line ends; optionally a CCF group of Alpha and Beta. */
function wayDocument(title, ccf, wide) {
  const kids = [];
  for (let i = 1; i <= 5; i += 1) kids.push(leaf('k' + i, 'K ' + i, 0.01));
  const tree = Object.assign(leaf('root', 'Top', 1.0), {
    type: 'Root',
    children: [
      leaf('a', 'Alpha', ccf ? 0.01 : 0.1),
      leaf('b', 'Beta', ccf ? 0.01 : 0.2, { notes: 'x\r\ny' }),
      gate('g', 'Gate G', 'OR', [leaf('g1', 'G one', 0.3), leaf('g2', 'G two', 0.4)]),
      gate('k', 'Vote', 'OR', kids, { gateType: 'KOFN', k: 2 }),
    ],
  });
  if (wide) {
    // A gate with ten children, and a vote gate whose k is hand-written text that is no number.
    const many = [];
    for (let i = 1; i <= 10; i += 1) many.push(leaf('w' + i, 'W ' + i, 0.01));
    tree.children.push(gate('w', 'Wide', 'OR', many));
    tree.children.push(gate('odd', 'Odd vote', 'OR', [leaf('o1', 'O one', 0.01), leaf('o2', 'O two', 0.01)], { gateType: 'KOFN', k: 'x' }));
  }
  const doc = { title, date: '2026-12-01', mode: 'FTA', tree };
  if (ccf) {
    doc.fileFormatVersion = 2;
    doc.analysis = { ccfGroups: [{ id: 'g1', name: 'Pair', model: 'beta', beta: 0.1, alpha: null, testing: null, members: ['a', 'b'], source: 'test' }] };
  }
  return JSON.stringify(doc, null, 2);
}

/**
 * What a box holds and shows while a save is on its way: every answer is held back with page.route so
 * the window in which the box is read, redrawn or left is wide.
 */
async function savesOnTheirWay(app, root, label, ctx) {
  const { page } = app;
  const { control, pick, serverNode, toasts, patches } = ctx;
  const kBox = page.locator('#details-root .fta-details-extras input[type="number"]');
  const gateSelect = page.locator('#details-root .fta-details-form select').first();
  const kindSelect = page.locator('#details-root .fta-details-extras select').nth(1);
  const banner = page.locator('#details-root .fta-details-banner');
  const state = (loc) => loc.evaluate((e) => {
    const err = document.getElementById(e.id + '-error');
    return { value: e.value, dirty: e.dataset.dirty || '', invalid: e.getAttribute('aria-invalid') || '', error: err && !err.hidden ? err.textContent : '' };
  });
  const setText = async (loc, text) => { await loc.focus(); await page.keyboard.press('Control+A'); await page.keyboard.type(text, { delay: 5 }); };
  const tab = async (ms) => { await page.keyboard.press('Tab'); await page.waitForTimeout(ms); };
  const clearToasts = () => page.evaluate(() => document.getElementById('toasts').replaceChildren());
  const touch = () => page.evaluate(async () => (await import('/static/js/store.js')).store.touch());
  const formDirty = () => page.evaluate(() => document.querySelector('#details-root .fta-details-form').dataset.dirty || '');
  const asksBeforeLeaving = () => page.evaluate(() => { const e = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(e); return e.defaultPrevented; });

  let hold = 0;
  let refuse = 0;
  let refuseField = 'probability';
  const answers = async (route) => {
    if (route.request().method() !== 'PATCH') { await route.fallback(); return; }
    const refused = refuse > 0;
    if (refused) refuse -= 1;
    if (hold > 0) await new Promise((r) => setTimeout(r, hold));
    if (refused && refuseField === '') {
      await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ ok: false, error: { code: 'INTERNAL', message: 'Failed on the test server' } }) }).catch(() => {});
      return;
    }
    if (refused) {
      await route.fulfill({
        status: 400, contentType: 'application/json',
        body: JSON.stringify({ ok: false, error: { code: 'INVALID_FIELD', message: 'Refused by the test server', detail: { field: refuseField } } }),
      }).catch(() => {});
      return;
    }
    await route.continue().catch(() => {});
  };
  await page.route('**/api/nodes/**', answers);

  let count = 0;
  const fresh = async (ccf, wide) => {
    hold = 0; refuse = 0; refuseField = 'probability';
    count += 1;
    await open(app, root, 'fix193_u2_way' + count + '_' + label + '.json', wayDocument('Fix193 way ' + count, ccf, wide));
  };
  const leave = async (target) => {
    hold = 0;
    await clearToasts();
    await pick(target);
    await page.waitForTimeout(700);
    return toasts();
  };

  // The old value typed again, and the box left, before the first answer is in: both saves are sent, the last one wins.
  const again = [
    { what: 'probability', node: 'a', loc: () => control('Probability'), first: '0.35', old: '0.1', read: (n) => n.probability, expect: 0.1 },
    { what: 'name', node: 'a', loc: () => control('Name'), first: 'Gamma', old: 'Alpha', read: (n) => n.name, expect: 'Alpha' },
    { what: 'type', node: 'a', loc: () => control('Type'), first: 'Other', old: 'Event', read: (n) => n.type, expect: 'Event' },
    { what: 'vote count', node: 'k', loc: () => kBox, first: '3', old: '2', read: (n) => n.k, expect: 2 },
  ];
  for (const c of again) {
    await fresh();
    await pick(c.node);
    await c.loc().waitFor({ state: 'visible', timeout: 5000 });
    hold = 1200;
    const mark = patches.length;
    await setText(c.loc(), c.first);
    await tab(100);
    await setText(c.loc(), c.old);
    await tab(100);
    await page.waitForTimeout(3600);
    const stored = await serverNode(c.node);
    const shown = await state(c.loc());
    L.check(c.what + ' typed as A, B, A and left before the answer: A is stored', c.read(stored) === c.expect, { stored: c.read(stored), sent: patches.slice(mark) });
    L.check(c.what + ' as A, B, A: both changes were sent and the box shows A, clean', patches.length - mark === 2 && shown.value === String(c.old) && !shown.dirty, { sent: patches.length - mark, shown });
  }
  {
    await fresh();
    await pick('a');
    await setText(control('Notes'), 'one');
    await tab(800);
    hold = 1200;
    const mark = patches.length;
    await setText(control('Notes'), 'two');
    await tab(100);
    await setText(control('Notes'), 'one');
    await tab(100);
    await page.waitForTimeout(3600);
    const stored = await serverNode('a');
    L.check('notes typed as A, B, A and left before the answer: A is stored and both were sent', stored.notes === 'one' && patches.length - mark === 2, { notes: stored.notes, sent: patches.slice(mark) });
  }
  {
    await fresh();
    await pick('a');
    hold = 1200;
    const mark = patches.length;
    await setText(control('Probability'), '0.35');
    await tab(100);
    await setText(control('Probability'), '0.1');
    await pick('b');
    await page.waitForTimeout(3600);
    const stored = await serverNode('a');
    L.check('probability A, B, A left by a click on another row: A is stored', stored.probability === 0.1 && patches.length - mark === 2, { p: stored.probability, sent: patches.slice(mark) });
  }
  {
    await fresh();
    await pick('g');
    hold = 1000;
    const mark = patches.length;
    await gateSelect.selectOption('AND');
    await page.waitForTimeout(50);
    await gateSelect.selectOption('OR');
    await page.waitForTimeout(3200);
    const stored = await serverNode('g');
    L.check('gate OR, AND, OR before the answer: OR is stored and both were sent', stored.logicGate === 'OR' && patches.length - mark === 2 && (await gateSelect.inputValue()) === 'OR', { gate: stored.logicGate, sent: patches.slice(mark) });
  }

  // A second save is queued behind the first: the old value typed again and kept in focus past both answers.
  for (const c of [
    { what: 'vote count', node: 'k', loc: () => kBox, first: '3', old: '2', read: (n) => n.k, expect: 2 },
    { what: 'probability', node: 'a', loc: () => control('Probability'), first: '0.3', old: '0.1', read: (n) => n.probability, expect: 0.1 },
  ]) {
    await fresh();
    await pick(c.node);
    await c.loc().waitFor({ state: 'visible', timeout: 5000 });
    hold = 1000;
    await setText(c.loc(), c.first);
    await tab(50);
    await setText(control('Name'), 'Renamed');
    await tab(50);
    await setText(c.loc(), c.old);
    await page.waitForTimeout(3200);
    const shown = await state(c.loc());
    L.check(c.what + ' typed again behind a queued save stays in the box, not saved yet', shown.value === c.old && shown.dirty === 'true', shown);
    await leave('b');
    const stored = await serverNode(c.node);
    L.check(c.what + ' typed again behind a queued save is stored on leaving', c.read(stored) === c.expect, { stored: c.read(stored) });
  }

  // A redraw (the headline and CCF answers of an earlier edit) lands while the caret is back in the box of a save on its way.
  {
    await fresh(true);
    await pick('a');
    await setText(control('Type'), 'Ta');
    await tab(150);
    hold = 1500;
    await setText(control('Probability'), '0.02');
    await tab(30);
    await control('Probability').click();
    await page.keyboard.press('End');
    const seen = [];
    for (let i = 0; i < 12; i += 1) { seen.push(await control('Probability').inputValue()); await page.waitForTimeout(100); }
    await page.keyboard.type('5');
    await page.waitForTimeout(2500);
    const shown = await control('Probability').inputValue();
    hold = 0;
    await pick('root');
    await page.waitForTimeout(700);
    L.check('in a CCF document the box of a save on its way keeps its number through the headline answer', seen.every((v) => v === '0.02'), seen);
    L.check('and the digit typed after it makes 0.025, shown and stored', shown === '0.025' && (await serverNode('a')).probability === 0.025, { shown, stored: (await serverNode('a')).probability });

    await pick('k');
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    await setText(control('Type'), 'Tk');
    await tab(150);
    hold = 1500;
    await setText(kBox, '1');
    await tab(30);
    await kBox.click();
    await page.keyboard.press('End');
    const kSeen = [];
    for (let i = 0; i < 12; i += 1) { kSeen.push(await kBox.inputValue()); await page.waitForTimeout(100); }
    await page.waitForTimeout(1500);
    hold = 0;
    await pick('root');
    await page.waitForTimeout(700);
    L.check('the vote count box of a save on its way does not flip back to the old count', kSeen.every((v) => v === '1'), kSeen);
    L.check('and the new count is stored', (await serverNode('k')).k === 1, (await serverNode('k')).k);

    await pick('root');
    const nameBox = control('Name');
    const slowSummary = async (route) => { await new Promise((r) => setTimeout(r, 700)); await route.continue().catch(() => {}); };
    await page.route('**/api/analysis/summary**', slowSummary);
    await setText(control('Type'), 'Topx');
    await tab(300);
    hold = 2500;
    await setText(nameBox, 'Topmost');
    await tab(50);
    await nameBox.focus();
    await page.keyboard.press('End');
    const early = await nameBox.inputValue();
    await page.waitForTimeout(1700);
    const mid = await nameBox.inputValue();
    await page.keyboard.press('End');
    await page.keyboard.type('Z');
    await page.waitForTimeout(2500);
    hold = 0;
    await pick('a');
    await page.waitForTimeout(700);
    await page.unroute('**/api/analysis/summary**', slowSummary);
    L.check('the top event\'s name keeps the new text while the headline answer redraws', early === 'Topmost' && mid === 'Topmost', { early, mid });
    L.check('and a letter typed on is added to the new text, not the old one', (await serverNode('root')).name === 'TopmostZ', (await serverNode('root')).name);
  }

  // Back on the node before the answer, and Escape while a save is on its way.
  {
    await fresh();
    await pick('a');
    hold = 2500;
    await setText(control('Probability'), '0.35');
    await tab(30);
    await pick('b');
    await pick('a');
    await control('Probability').focus();
    await page.keyboard.press('End');
    const back = await state(control('Probability'));
    await page.keyboard.type('5');
    await page.waitForTimeout(3600);
    const typedOn = await state(control('Probability'));
    hold = 0;
    await pick('b');
    await page.waitForTimeout(700);
    L.check('back on the node before the answer the box shows the number that was sent', back.value === '0.35', back);
    L.check('typing on extends it, and leaving stores the whole of it', typedOn.value === '0.355' && (await serverNode('a')).probability === 0.355, { typedOn, stored: (await serverNode('a')).probability });

    await fresh();
    await pick('a');
    hold = 1500;
    await setText(control('Probability'), '0.35');
    await tab(30);
    await control('Probability').focus();
    await page.keyboard.press('End');
    await page.keyboard.type('5');
    await page.keyboard.press('Escape');
    const escaped = await state(control('Probability'));
    await page.waitForTimeout(2500);
    const after = await state(control('Probability'));
    hold = 0;
    await pick('b');
    await page.waitForTimeout(700);
    L.check('Escape while a save is on its way shows the number that was sent', escaped.value === '0.35' && !escaped.dirty && after.value === '0.35', { escaped, after });
    L.check('and that number is stored', (await serverNode('a')).probability === 0.35, (await serverNode('a')).probability);
  }

  // An entry that is refused while the earlier save is still on its way stays, with its message, and is reported on leaving.
  for (const c of [
    { what: 'probability', node: 'a', loc: () => control('Probability'), first: '0.3', bad: '5', read: (n) => n.probability, expect: 0.3 },
    { what: 'vote count', node: 'k', loc: () => kBox, first: '3', bad: '9', read: (n) => n.k, expect: 3 },
  ]) {
    await fresh();
    await pick(c.node);
    await c.loc().waitFor({ state: 'visible', timeout: 5000 });
    hold = 1000;
    await setText(c.loc(), c.first);
    await tab(50);
    await setText(c.loc(), c.bad);
    await tab(50);
    await clearToasts();
    await page.waitForTimeout(2200);
    const shown = await state(c.loc());
    const said = await toasts();
    L.check('a refused ' + c.what + ' typed while a save is on its way stays with its message', shown.value === c.bad && shown.invalid === 'true' && shown.dirty === 'true' && shown.error !== '', shown);
    L.check('and nothing is said about it before the box is left', !said.some((m) => /not saved/i.test(m)), said);
    const left = await leave('b');
    L.check('leaving says that the entry was not saved', left.some((m) => /not saved/i.test(m) && m.includes(c.bad)), left);
    L.check('and the number that was sent is stored', c.read(await serverNode(c.node)) === c.expect, c.read(await serverNode(c.node)));
  }

  // The server refuses a save: the typed text and the message stay, also after another field is saved; leaving the box again retries.
  {
    await fresh();
    await pick('a');
    hold = 500;
    refuse = 1;
    await setText(control('Probability'), '0.35');
    await tab(50);
    await page.waitForTimeout(1500);
    const first = await state(control('Probability'));
    L.check('a save the server refuses leaves the typed text and a message beside it', first.value === '0.35' && first.invalid === 'true' && first.dirty === 'true' && first.error !== '', first);
    hold = 0;
    await setText(control('Name'), 'Alpha two');
    await tab(900);
    const second = await state(control('Probability'));
    L.check('and another field being saved does not replace it', second.value === '0.35' && second.dirty === 'true', second);
    L.check('the stored number is still the old one', (await serverNode('a')).probability === 0.1, (await serverNode('a')).probability);
    await control('Probability').focus();
    await tab(900);
    const retried = await state(control('Probability'));
    L.check('leaving the box again sends it again, and it is stored without a message', (await serverNode('a')).probability === 0.35 && retried.value === '0.35' && !retried.dirty && retried.invalid !== 'true', { retried, stored: (await serverNode('a')).probability });
  }

  // A save that fails on the server leaves the typed text where it is, also after another field is saved.
  {
    await fresh();
    await pick('a');
    hold = 300;
    refuse = 1;
    refuseField = '';
    await setText(control('Probability'), '0.35');
    await tab(50);
    await page.waitForTimeout(1200);
    hold = 0;
    await setText(control('Name'), 'Alpha three');
    await tab(900);
    const kept = await state(control('Probability'));
    L.check('a save that failed on the server leaves the typed text after another field is saved', kept.value === '0.35' && kept.dirty === 'true' && (await serverNode('a')).probability === 0.1, { kept, stored: (await serverNode('a')).probability });
    refuseField = 'probability';
  }

  // The first save of a box is refused while a second one of the same box waits behind it; the second is accepted.
  {
    await fresh();
    await pick('a');
    hold = 700;
    refuse = 1;
    await setText(control('Probability'), '0.3');
    await tab(30);
    await setText(control('Probability'), '0.4');
    await tab(30);
    await page.waitForTimeout(950);
    const during = await state(control('Probability'));
    await page.waitForTimeout(1800);
    const after = await state(control('Probability'));
    L.check('a refusal with a newer save of the same box waiting leaves no message beside the box', during.value === '0.4' && during.invalid !== 'true' && during.error === '', during);
    L.check('and the newer save is stored with nothing left over', (await serverNode('a')).probability === 0.4 && after.value === '0.4' && !after.dirty && after.error === '', { after, stored: (await serverNode('a')).probability });
  }

  // The first save is accepted and the second is refused: Escape then shows the stored number.
  {
    await fresh();
    await pick('a');
    hold = 600;
    await setText(control('Probability'), '0.31');
    await tab(800);
    refuse = 1;
    await setText(control('Probability'), '0.4');
    await tab(1800);
    const refused = await state(control('Probability'));
    await control('Probability').focus();
    await page.keyboard.press('Escape');
    const back = await state(control('Probability'));
    L.check('a refused second save keeps the text, and Escape shows the stored number without a message', refused.value === '0.4' && refused.invalid === 'true' && back.value === '0.31' && back.error === '' && !back.dirty, { refused, back });
  }

  // A save refused for one node while another is shown reports itself, and puts nothing on the form that is shown.
  {
    await fresh();
    await pick('a');
    hold = 1000;
    refuse = 1;
    await setText(control('Probability'), '0.35');
    await tab(30);
    await clearToasts();
    await pick('b');
    await page.waitForTimeout(2000);
    const shownB = await state(control('Probability'));
    const said = await toasts();
    L.check('a refusal for another node leaves no message and no banner on the node that is shown', shownB.value === '0.2' && shownB.error === '' && shownB.invalid !== 'true' && !shownB.dirty && (await banner.isHidden()), { shownB, banner: await banner.textContent() });
    L.check('and a message names the entry and the node it was for', said.some((m) => /not saved/i.test(m) && m.includes('0.35') && m.includes('Alpha')), said);
  }

  // The page asks before it is left while the first save is on its way.
  {
    await fresh();
    await pick('a');
    L.check('a clean document does not ask before it is left', (await asksBeforeLeaving()) === false);
    hold = 1500;
    await setText(control('Probability'), '0.35');
    await tab(50);
    const during = await asksBeforeLeaving();
    await pick('b');
    const switched = await asksBeforeLeaving();
    await page.waitForTimeout(2600);
    hold = 0;
    L.check('the page asks before it is left while the first save is on its way', during === true && switched === true, { during, switched });
    L.check('the form is not marked unsaved once the answer is in', (await formDirty()) === '', await formDirty());
    await page.locator('#tree-root li.fta-tree-item[data-id="b"] > .fta-tree-row').focus();
    await page.keyboard.press('Control+s');
    for (let i = 0; i < 60; i += 1) {
      if (await page.evaluate(async () => !(await import('/static/js/store.js')).store.state.dirty)) break;
      await page.waitForTimeout(250);
    }
    L.check('and does not ask once the file is saved', (await asksBeforeLeaving()) === false);
  }

  // A redraw while the choice of an event kind or a gate is on its way keeps the choice.
  {
    await fresh();
    await pick('a');
    hold = 1200;
    await kindSelect.selectOption('house');
    await page.waitForTimeout(100);
    await touch();
    const kindNow = await kindSelect.inputValue();
    await page.waitForTimeout(2200);
    L.check('the event kind just chosen is still shown after a redraw, and stored', kindNow === 'house' && (await kindSelect.inputValue()) === 'house' && (await serverNode('a')).eventKind === 'house', { kindNow, stored: (await serverNode('a')).eventKind });
    hold = 1200;
    await pick('g');
    await gateSelect.selectOption('AND');
    await page.waitForTimeout(100);
    await touch();
    const gateNow = await gateSelect.inputValue();
    await page.waitForTimeout(2200);
    L.check('the gate just chosen is still shown after a redraw, and stored', gateNow === 'AND' && (await serverNode('g')).logicGate === 'AND', { gateNow, stored: (await serverNode('g')).logicGate });
  }

  // A choice the server refuses goes back to what is stored, for the event kind and for the gate.
  {
    await fresh();
    await pick('a');
    hold = 300;
    refuse = 1;
    refuseField = 'eventKind';
    await kindSelect.selectOption('house');
    await page.waitForTimeout(1500);
    L.check('a refused event kind goes back to the stored kind', (await kindSelect.inputValue()) === 'basic' && (await serverNode('a')).eventKind !== 'house', await kindSelect.inputValue());
    await pick('g');
    refuse = 1;
    refuseField = 'logicGate';
    await gateSelect.selectOption('AND');
    await page.waitForTimeout(1500);
    L.check('a refused gate goes back to the stored gate, and can be chosen again', (await gateSelect.inputValue()) === 'OR' && (await serverNode('g')).logicGate === 'OR', await gateSelect.inputValue());
    hold = 0;
    await gateSelect.selectOption('AND');
    await page.waitForTimeout(1200);
    L.check('and the second choice is stored', (await serverNode('g')).logicGate === 'AND', (await serverNode('g')).logicGate);
    refuseField = 'probability';
  }

  // Notes with Windows line ends: a letter typed, a redraw, the letter taken back: the box is clean and nothing is sent.
  {
    await fresh();
    await pick('b');
    const notes = control('Notes');
    await notes.focus();
    await page.keyboard.press('Control+End');
    const mark = patches.length;
    await page.keyboard.type('z');
    await touch();
    await page.keyboard.press('Backspace');
    const shown = await state(notes);
    await pick('a');
    await page.waitForTimeout(700);
    L.check('notes with Windows line ends: a letter typed and taken back leaves a clean box, and nothing is sent', !shown.dirty && patches.length === mark, { shown, sent: patches.slice(mark) });
  }

  // What is said about a dropped vote count is judged for the gate the count was typed for, not for the node
  // that is selected next: a count that passed the rules and failed to save was dropped, a count the rules
  // refused is not a valid value.
  {
    await fresh(false, true);
    await pick('k');
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    hold = 300;
    refuse = 1;
    refuseField = '';
    await setText(kBox, '3');
    await tab(30);
    await clearToasts();
    await pick('a');
    await page.waitForTimeout(1500);
    let said = await toasts();
    L.check('a valid vote count whose save failed, then a leaf is selected: reported as dropped', said.some((m) => m.includes('"3" was dropped')) && !said.some((m) => m.includes('not a valid value')), said);

    await pick('k');
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    refuse = 1;
    await setText(kBox, '4');
    await tab(1200);
    const failed = await state(kBox);
    await clearToasts();
    await pick('a');
    await page.waitForTimeout(700);
    said = await toasts();
    L.check('a valid vote count whose save failed while shown keeps its message, and leaving reports it as dropped', failed.value === '4' && failed.invalid === 'true' && said.some((m) => m.includes('"4" was dropped')) && !said.some((m) => m.includes('not a valid value')), { failed, said });

    hold = 0;
    await pick('k');
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    await setText(kBox, '9');
    await tab(100);
    await clearToasts();
    await pick('w');
    await page.waitForTimeout(700);
    said = await toasts();
    L.check('a vote count the rules refused, then a gate with enough children is selected: reported as not a valid value', said.some((m) => m.includes('"9" is not a valid value')) && !said.some((m) => m.includes('was dropped')), said);
  }

  // A vote count in a file that is no number leaves its box empty and clean: looking at the node reports nothing.
  {
    await fresh(false, true);
    await pick('odd');
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    await kBox.click();
    await page.keyboard.press('Tab');
    await page.waitForTimeout(200);
    const shown = await state(kBox);
    const markedForm = await formDirty();
    await clearToasts();
    const mark = patches.length;
    await pick('a');
    await page.waitForTimeout(700);
    const said = await toasts();
    L.check('a vote count that is no number: the empty box is clean and the form is not marked', !shown.dirty && markedForm === '' && (await asksBeforeLeaving()) === false, { shown, markedForm });
    L.check('and leaving the node reports nothing and sends nothing', said.length === 0 && patches.length === mark, { said, sent: patches.slice(mark) });
  }

  await page.unroute('**/api/nodes/**', answers);
}

async function open(app, root, file, text) {
  fs.writeFileSync(path.join(root, file), text);
  const opened = await app.api('post', '/file/open', { path: path.join(root, file), force: true });
  if (opened.__error) throw new Error('open failed: ' + JSON.stringify(opened));
  await app.page.reload();
  await L.waitBoot(app.page);
  await app.waitDiagram(60000);
}

async function run(url, label, root) {
  L.setSection('fix193_u2[' + label + ']');
  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 }, prefs: { 'fta.advanced': '1' } });
  const { page } = app;
  const control = (labelText) => page.locator('#details-root .fta-details-form .fta-field')
    .filter({ has: page.locator('label', { hasText: labelText }) }).first().locator('input,textarea').first();
  const serverNode = async (id) => {
    const state = await app.api('get', '/state');
    let found = null;
    const walk = (n) => { if (String(n.id) === id) found = n; (n.children || []).forEach(walk); };
    walk(state.tree);
    return found;
  };
  const storeNode = (id) => page.evaluate(async (i) => (await import('/static/js/store.js')).store.findNode(i), id);
  const toasts = () => page.evaluate(() => Array.from(document.querySelectorAll('#toasts .toast__body')).map((t) => t.textContent));
  // The tree is redrawn by late answers; a row picked while that happens is picked again.
  const pick = async (id) => {
    for (let attempt = 0; ; attempt += 1) {
      try { await app.selectTreeNode(id); return; } catch (err) {
        if (attempt >= 4) throw err;
        await page.waitForTimeout(300);
      }
    }
  };
  const patches = [];
  page.on('request', (req) => { if (req.method() === 'PATCH' && /\/api\/nodes\//.test(req.url())) patches.push({ url: req.url(), body: req.postData() }); });
  const sinceFocus = () => page.evaluate(() => window.dispatchEvent(new Event('focus')));

  // ---- the main document ------------------------------------------------------------------------------
  await open(app, root, 'fix193_u2_' + label + '.json', mainDocument('Fix193 u2'));

  // Another tab changes a number while this tab's caret rests, untouched, in the same box.
  {
    await pick('a');
    await control('Probability').click();
    await app.api('patch', '/nodes/a', { probability: 0.0005 });
    await sinceFocus();
    await page.waitForFunction(async () => (await import('/static/js/store.js')).store.findNode('a').probability === 0.0005, null, { timeout: 15000 });
    await page.waitForTimeout(200);
    const shown = await control('Probability').inputValue();
    L.check('an untouched box in focus shows the number another tab saved', Number(shown) === 0.0005, shown);
    const mark = patches.length;
    await pick('b');
    await page.waitForTimeout(500);
    const kept = await serverNode('a');
    L.check('leaving the untouched box sends nothing and the server keeps the newer number', patches.length === mark && kept.probability === 0.0005, { sent: patches.slice(mark), p: kept.probability });
    await app.api('patch', '/nodes/a', { probability: 0.1 });
    await sinceFocus();
    await page.waitForFunction(async () => (await import('/static/js/store.js')).store.findNode('a').probability === 0.1, null, { timeout: 15000 });
  }
  {
    await pick('b');
    await control('Name').click();
    await app.api('patch', '/nodes/b', { name: 'Beta renamed elsewhere' });
    await sinceFocus();
    await page.waitForFunction(async () => (await import('/static/js/store.js')).store.findNode('b').name === 'Beta renamed elsewhere', null, { timeout: 15000 });
    await page.waitForTimeout(200);
    const mark = patches.length;
    await pick('a');
    await page.waitForTimeout(500);
    const kept = await serverNode('b');
    L.check('the same for the name field', patches.length === mark && kept.name === 'Beta renamed elsewhere', { sent: patches.slice(mark), name: kept.name });
    await app.api('patch', '/nodes/b', { name: 'Beta' });
    await sinceFocus();
    await page.waitForFunction(async () => (await import('/static/js/store.js')).store.findNode('b').name === 'Beta', null, { timeout: 15000 });
  }

  // The vote count box too: another tab changes k while this tab's caret rests, untouched, in it.
  {
    await pick('k');
    const kBox = page.locator('#details-root .fta-details-extras input[type="number"]');
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    await kBox.click();
    await app.api('patch', '/nodes/k', { k: 3 });
    await sinceFocus();
    await page.waitForFunction(async () => (await import('/static/js/store.js')).store.findNode('k').k === 3, null, { timeout: 15000 });
    await page.waitForTimeout(200);
    const shown = await kBox.inputValue();
    L.check('an untouched vote count box in focus shows the count another tab saved', shown === '3', shown);
    const mark = patches.length;
    await pick('a');
    await page.waitForTimeout(500);
    const kept = await serverNode('k');
    L.check('leaving the untouched vote count box sends nothing and the server keeps the newer count', patches.length === mark && kept.k === 3, { sent: patches.slice(mark), k: kept.k });
    await app.api('patch', '/nodes/k', { k: 2 });
    await sinceFocus();
    await page.waitForFunction(async () => (await import('/static/js/store.js')).store.findNode('k').k === 2, null, { timeout: 15000 });
  }

  // CRLF notes, click in and out, nothing typed.
  {
    await pick('a');
    const before = await app.api('get', '/state');
    const mark = patches.length;
    await control('Notes').click();
    await pick('b');
    await page.waitForTimeout(500);
    const after = await app.api('get', '/state');
    const note = (await serverNode('a')).notes;
    L.check('clicking into and out of Notes with Windows line ends sends nothing', patches.length === mark, patches.slice(mark));
    L.check('the stored notes and the revision are untouched', note === 'line1\r\nline2' && after.revision === before.revision, { note, rev: [before.revision, after.revision] });
  }

  // the answer to a commit arrives while the user types on in the same box.
  {
    await pick('b');
    let hold = 0;
    await page.route('**/api/nodes/**', async (route) => {
      if (route.request().method() === 'PATCH' && hold > 0) await new Promise((r) => setTimeout(r, hold));
      await route.continue().catch(() => {});
    });
    await control('Notes').click();
    await page.keyboard.type('first part', { delay: 5 });
    hold = 900;
    await control('Name').click(); // commits the notes; the answer is held back
    await control('Notes').click();
    await page.keyboard.press('Control+End');
    await page.keyboard.type(' second part', { delay: 20 });
    await page.waitForTimeout(1600);
    const text = await control('Notes').inputValue();
    L.check('what was typed while the answer was on its way is still in the box', text === 'first part second part', text);
    const dirty = await control('Notes').getAttribute('data-dirty');
    L.check('and it is marked as not saved yet', dirty === 'true', dirty);
    hold = 0;
    await pick('a');
    await page.waitForTimeout(500);
    const saved = (await serverNode('b')).notes;
    L.check('leaving the box saves all of it', saved === 'first part second part', saved);
    await page.unroute('**/api/nodes/**');
  }

  // a refused k is reported when another row is clicked.
  {
    await pick('k');
    const k = page.locator('#details-root .fta-details-extras input[type="number"]');
    await k.waitFor({ state: 'visible', timeout: 5000 });
    await k.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('7', { delay: 5 });
    await page.evaluate(() => document.getElementById('toasts').replaceChildren());
    await pick('a');
    await page.waitForTimeout(400);
    const said = await toasts();
    L.check('a refused k says it was not saved when another row is clicked', said.some((m) => /not saved/i.test(m) && m.includes('7')), said);
    const stored = await serverNode('k');
    L.check('and the stored k is unchanged', stored.k === 2, stored.k);
  }

  // the note beside the top event's number follows a language switch.
  {
    await pick('root');
    await page.waitForFunction(() => /MCUB/.test((document.querySelector('.fta-details-calc-note') || {}).textContent || ''), null, { timeout: 20000 });
    await app.setLanguage('ja');
    await page.waitForTimeout(400);
    const ja = await page.locator('.fta-details-calc-note').textContent();
    const jaTitle = await page.locator('.fta-details-calc-note').getAttribute('title');
    L.check('the note beside the top event is in Japanese after the switch', /ツリー計算値/.test(ja) && /最小カット上限/.test(jaTitle || ''), { ja, jaTitle });
    await app.setLanguage('en');
    await page.waitForTimeout(400);
    const en = await page.locator('.fta-details-calc-note').textContent();
    L.check('and in English again after the switch back', /tree walk/.test(en), en);
  }

  // A refused entry survives a language switch: the text stays, its message is translated, and
  // leaving the box still says it was not saved.
  {
    await app.setLanguage('en');
    await pick('a');
    await control('Probability').click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('5', { delay: 5 });
    await page.keyboard.press('Tab');
    await page.waitForTimeout(200);
    const errorOf = () => page.locator('#details-root .fta-details-form .fta-field-error:not([hidden])').first().textContent();
    const english = await errorOf();
    await app.setLanguage('ja');
    await page.waitForTimeout(400);
    const probBox = page.locator('#details-root .fta-details-form input[aria-invalid="true"]').first();
    const probText = await probBox.inputValue();
    const probError = await errorOf();
    L.check('a refused probability stays in its box after a language switch', probText === '5', probText);
    L.check('and its message is in Japanese, not the old language', /[\u3040-\u30ff\u4e00-\u9fff]/.test(probError) && probError !== english, { english, probError });
    await page.evaluate(() => document.getElementById('toasts').replaceChildren());
    await pick('b');
    await page.waitForTimeout(400);
    let said = await toasts();
    L.check('leaving the box says in Japanese that the entry was not saved', said.some((m) => /保存されませんでした/.test(m) && m.includes('5')), said);

    await pick('k');
    const kBox = page.locator('#details-root .fta-details-extras input[type="number"]');
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    await kBox.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('9', { delay: 5 });
    await page.keyboard.press('Tab');
    await page.waitForTimeout(200);
    await app.setLanguage('en');
    await page.waitForTimeout(400);
    const kText = await kBox.inputValue();
    const kError = await page.locator('#details-root .fta-details-extras .fta-field-error').first().textContent();
    L.check('a refused vote count stays in its box after a language switch', kText === '9', kText);
    L.check('and its message is in English after the switch', /whole number from 1 to 3/.test(kError), kError);
    await page.evaluate(() => document.getElementById('toasts').replaceChildren());
    await pick('a');
    await page.waitForTimeout(400);
    said = await toasts();
    L.check('leaving the vote count box says it was not saved', said.some((m) => /not saved/i.test(m) && m.includes('9')), said);
    const stored = await serverNode('k');
    L.check('and the stored vote count is unchanged', stored.k === 2, stored.k);
  }

  // a redraw lands while a name is being typed (the new-row tint ends 2.5 s after an Add).
  {
    await pick('root');
    const id = await app.addViaDialog({ name: 'Fresh', probability: 0.01 });
    await pick(id);
    await page.locator('#tree-root li.fta-tree-item[data-id="' + id + '"] > .fta-tree-row').focus();
    await page.keyboard.press('F2');
    const full = 'Pump A fails to start on demand';
    const mark = patches.length;
    for (const ch of full) { await page.keyboard.type(ch, { delay: 0 }); await page.waitForTimeout(110); }
    const open = await page.locator('#tree-root .fta-tree-rename').count();
    L.check('the rename box is still open after a redraw landed while typing', open === 1, open);
    await page.keyboard.press('Enter');
    await page.waitForTimeout(500);
    const node = await serverNode(id);
    L.check('the whole name was typed into the box and stored with one change', node.name === full && patches.length === mark + 1, { name: node.name, sent: patches.length - mark });
  }

  // a drag cancelled after a branch sprang open must end; a file dropped later is not a move.
  {
    await page.evaluate(async () => {
      const mod = await import('/static/js/store.js');
      void mod; // the branch is collapsed by its toggle below
    });
    const toggle = page.locator('#tree-root li.fta-tree-item[data-id="g"] > .fta-tree-row .fta-tree-twisty').first();
    if (await toggle.count()) await toggle.click();
    else await page.locator('#tree-root li.fta-tree-item[data-id="g"] > .fta-tree-row').dblclick();
    await page.waitForTimeout(300);
    const collapsed = (await page.locator('#tree-root li.fta-tree-item[data-id="g"]').getAttribute('aria-expanded')) === 'false';
    L.check('the branch is collapsed for the drag', collapsed);
    const src = await page.locator('#tree-root li.fta-tree-item[data-id="a"] > .fta-tree-row').boundingBox();
    const dst = await page.locator('#tree-root li.fta-tree-item[data-id="g"] > .fta-tree-row').boundingBox();
    await page.mouse.move(src.x + 40, src.y + src.height / 2);
    await page.mouse.down();
    await page.mouse.move(dst.x + 40, dst.y + dst.height / 2 - 6, { steps: 6 });
    await page.mouse.move(dst.x + 42, dst.y + dst.height / 2, { steps: 4 });
    await page.waitForTimeout(1100); // the branch opens under the pointer
    const opened = (await page.locator('#tree-root li.fta-tree-item[data-id="g"]').getAttribute('aria-expanded')) === 'true';
    await page.mouse.move(800, 900, { steps: 8 });
    await page.mouse.up();
    await page.waitForTimeout(300);
    const state = await page.evaluate(() => ({
      dragging: document.querySelector('#tree-root').classList.contains('is-dragging') || !!document.querySelector('#tree-root .is-dragging'),
      dimmed: document.querySelectorAll('#tree-root .is-drag-source').length,
    }));
    L.check('the branch really opened during the drag (the check is not vacuous)', opened);
    L.check('releasing outside the tree ends the drag', !state.dragging && state.dimmed === 0, state);
  }

  // ---- the CCF document -------------------------------------------------------------------------------
  await open(app, root, 'fix193_u2_ccf_' + label + '.json', ccfDocument('Fix193 u2 ccf'));
  await app.setLanguage('en');

  // the common-cause block follows a language switch.
  {
    await pick('A');
    await page.waitForFunction(() => document.querySelector('.fta-details-ccf [data-ccf="qt"]'), null, { timeout: 20000 });
    await app.setLanguage('ja');
    await page.waitForTimeout(400);
    const ja = await page.locator('.fta-details-ccf').textContent();
    L.check('the common-cause block of a member is Japanese after the switch', /CCF グループ/.test(ja) && /全故障確率/.test(ja) && !/Q_t \(total\)/.test(ja), ja);
    await app.setLanguage('en');
    await page.waitForTimeout(400);
    const en = await page.locator('.fta-details-ccf').textContent();
    L.check('and English after the switch back', /CCF group/.test(en) && /Q_t \(total\)/.test(en), en);
    await pick('C');
    await page.waitForFunction(() => document.querySelector('.fta-details-ccf [data-ccf="status"]'), null, { timeout: 20000 });
    await app.setLanguage('ja');
    await page.waitForTimeout(400);
    const off = await page.locator('.fta-details-ccf [data-ccf="status"]').first().textContent();
    L.check('the reason a group is not applied is Japanese after the switch', !/differs from/.test(off), off);
    await app.setLanguage('en');
  }

  // a CCF answer redraws the tree while a name is being typed.
  {
    await pick('A');
    await control('Probability').click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('0.02', { delay: 5 });
    await page.keyboard.press('Enter'); // the focus goes to the tree row; the CCF and headline answers redraw it
    await page.keyboard.press('F2');
    const full = 'Pump A renamed in full';
    for (const ch of full) { await page.keyboard.type(ch, { delay: 0 }); await page.waitForTimeout(90); }
    await page.keyboard.press('Enter');
    await page.waitForTimeout(500);
    const node = await serverNode('A');
    L.check('a rename typed while the CCF answers redraw the tree is stored whole', node.name === full, node.name);
  }


  // ---- the diagram ------------------------------------------------------------------------------------
  await open(app, root, 'fix193_u2_' + label + '.json', mainDocument('Fix193 u2 diagram'));
  await page.evaluate(() => localStorage.removeItem('fta.diagram.settings'));
  await page.reload();
  await L.waitBoot(page);
  await app.waitDiagram(60000);
  const toolbarButton = (key) => page.locator('#diagram-root button.diagram__btn[data-i18n-title="' + key + '"]');
  const download = async (action) => {
    const [dl] = await Promise.all([page.waitForEvent('download', { timeout: 20000 }), action()]);
    const file = path.join(root, 'fix193_u2_dl_' + Date.now() + '_' + dl.suggestedFilename());
    await dl.saveAs(file);
    return file;
  };

  // the toolbar's SVG and PNG buttons take the edit the click itself commits.
  for (const [kind, key] of [['SVG', 'diagram.exportSvg'], ['PNG', 'diagram.exportPng']]) {
    await app.clickTab('details');
    await pick('b');
    const box = control('Probability');
    await box.click();
    await page.keyboard.press('Control+A');
    const value = kind === 'SVG' ? '0.777' : '0.666';
    await page.keyboard.type(value, { delay: 3 });
    await page.route(/\/api\/dot\?/, async (route) => {
      await new Promise((r) => setTimeout(r, 300));
      await route.continue().catch(() => {});
    });
    await page.evaluate(() => {
      window.__pictures = [];
      if (!window.__wrapped) {
        window.__wrapped = true;
        const original = URL.createObjectURL.bind(URL);
        URL.createObjectURL = (blob) => {
          if (blob && /^image\/svg/.test(blob.type || '')) blob.text().then((text) => window.__pictures.push(text));
          return original(blob);
        };
      }
    });
    const file = await download(() => toolbarButton(key).click());
    await page.waitForTimeout(300);
    const served = await serverNode('b');
    let words = '';
    if (kind === 'SVG') words = fs.readFileSync(file, 'utf8');
    else words = (await page.evaluate(() => window.__pictures.slice(-1)[0] || ''));
    L.check('the server holds ' + value + ' (' + kind + ')', Number(served.probability) === Number(value), served.probability);
    L.check('the ' + kind + ' file is of the tree with the edit just made', words.includes(value), words.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').slice(0, 300));
    await page.unroute(/\/api\/dot\?/);
  }

  // a saved setting without a dragged popover opens it in the default place.
  {
    await page.evaluate(() => localStorage.setItem('fta.diagram.settings', JSON.stringify({ fontChoice: '', scale: 4, popoverLeft: null, popoverTop: null, style: 'compact', rankdir: 'LR' })));
    await page.reload();
    await L.waitBoot(page);
    await app.waitDiagram(60000);
    await page.locator('#diagram-root [data-role="diagram-settings"]').click();
    const pos = await page.evaluate(() => { const r = document.querySelector('.diagram__popover').getBoundingClientRect(); return { left: r.left, top: r.top }; });
    L.check('the settings popover does not open in the top left corner', pos.left > 100 && pos.top > 100, pos);
    await page.keyboard.press('Escape');

    // An entry that already holds the corner (0, 0) cannot come from a drag, which keeps the
    // popover at least 8 px from every edge: it is read as "not moved yet".
    await page.evaluate(() => localStorage.setItem('fta.diagram.settings', JSON.stringify({ fontChoice: '', scale: 4, popoverLeft: 0, popoverTop: 0, style: 'compact', rankdir: 'LR' })));
    await page.reload();
    await L.waitBoot(page);
    await app.waitDiagram(60000);
    await page.locator('#diagram-root [data-role="diagram-settings"]').click();
    const corner = await page.evaluate(() => { const r = document.querySelector('.diagram__popover').getBoundingClientRect(); return { left: r.left, top: r.top }; });
    L.check('a saved corner position opens the popover in the default place too', corner.left > 100 && corner.top > 100, corner);
    // A drag towards the corner stops 8 px short of it, and that is what is saved.
    const head = await page.locator('.diagram__popoverHead').first().boundingBox();
    await page.mouse.move(head.x + 20, head.y + head.height / 2);
    await page.mouse.down();
    await page.mouse.move(2, 2, { steps: 8 });
    await page.mouse.up();
    const saved = await page.evaluate(() => JSON.parse(localStorage.getItem('fta.diagram.settings')));
    L.check('a dragged popover is saved no closer than 8 px to the edge', saved.popoverLeft >= 8 && saved.popoverTop >= 8, saved);
    await page.keyboard.press('Escape');
  }

  // a press released just outside the stage ends the pan.
  {
    const stage = page.locator('#diagram-root .diagram__stage');
    const rect = await stage.boundingBox();
    const transform = () => page.evaluate(() => (document.querySelector('#diagram-root .diagram__canvas') || {}).style.transform || '');
    await page.mouse.move(rect.x + rect.width / 2, rect.y + 1);
    const before = await transform();
    await page.mouse.move(rect.x + rect.width / 2, rect.y + 1);
    await page.mouse.down();
    await page.mouse.move(rect.x + rect.width / 2, rect.y - 3, { steps: 3 });
    await page.mouse.up();
    const released = await transform();
    await page.mouse.move(rect.x + rect.width / 2 + 60, rect.y + 90, { steps: 6 });
    await page.mouse.move(rect.x + rect.width / 2 + 120, rect.y + 150, { steps: 6 });
    const after = await transform();
    L.check('the diagram does not follow the mouse after a press released outside the stage', after === released, { before, released, after });
  }

  // The vote count box: typing that goes on while the answer is held back stays, and is saved on leaving.
  {
    const kids = [];
    for (let i = 1; i <= 12; i += 1) kids.push(leaf('v' + i, 'Voter ' + i, 0.01));
    const tree = Object.assign(leaf('root', 'Vote top', 1.0), {
      type: 'Root',
      children: [gate('vg', 'Vote of twelve', 'OR', kids, { gateType: 'KOFN', k: 3 }), leaf('x', 'Other', 0.1)],
    });
    await open(app, root, 'fix193_u2_vote_' + label + '.json', JSON.stringify({ title: 'Vote', date: '2026-12-01', mode: 'FTA', tree }));
    await pick('vg');
    const kBox = page.locator('#details-root .fta-details-extras input[type="number"]');
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    let hold = 0;
    await page.route('**/api/nodes/**', async (route) => {
      if (route.request().method() === 'PATCH' && hold > 0) await new Promise((r) => setTimeout(r, hold));
      await route.continue().catch(() => {});
    });
    await kBox.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('1', { delay: 5 });
    hold = 800;
    await page.keyboard.press('Tab'); // commits k=1; the answer is held back
    await kBox.click();
    await page.keyboard.press('End');
    await page.keyboard.type('2', { delay: 20 });
    await page.waitForTimeout(1500);
    const shown = await kBox.inputValue();
    const dirty = await kBox.getAttribute('data-dirty');
    L.check('a vote count typed while the answer was on its way is still in the box', shown === '12', shown);
    L.check('and it is marked as not saved yet', dirty === 'true', dirty);
    hold = 0;
    await pick('x');
    await page.waitForTimeout(600);
    const stored = await serverNode('vg');
    L.check('leaving the vote count box saves all of it', stored.k === 12, stored.k);
    await page.unroute('**/api/nodes/**');
  }

  // A refused entry is kept by every redraw that is not a change of node, and still reported on leaving.
  {
    await open(app, root, 'fix193_u2_refused_' + label + '.json', mainDocument('Fix193 refused'));
    const kBox = page.locator('#details-root .fta-details-extras input[type="number"]');
    const undoButton = page.locator('button[title^="Undo"]').first();
    const refuseProbability = async () => {
      await pick('a');
      await control('Probability').click();
      await page.keyboard.press('Control+A');
      await page.keyboard.type('5', { delay: 5 });
      await page.keyboard.press('Tab');
      await page.waitForTimeout(200);
    };
    const saveName = async (text) => {
      await control('Name').click();
      await page.keyboard.press('Control+A');
      await page.keyboard.type(text, { delay: 5 });
      await page.keyboard.press('Tab');
      await page.waitForTimeout(600);
    };
    const leave = async (target) => {
      await page.evaluate(() => document.getElementById('toasts').replaceChildren());
      await pick(target);
      await page.waitForTimeout(400);
      return toasts();
    };

    await refuseProbability();
    await saveName('Alpha two');
    let box = control('Probability');
    L.check('a refused probability stays in its box after the name was saved', (await box.inputValue()) === '5' && (await box.getAttribute('aria-invalid')) === 'true', await box.inputValue());
    let said = await leave('b');
    L.check('and leaving it says it was not saved', said.some((m) => /not saved/i.test(m) && m.includes('5')), said);

    await refuseProbability();
    await undoButton.click();
    await page.waitForTimeout(700);
    box = control('Probability');
    const afterUndo = { value: await box.inputValue(), invalid: await box.getAttribute('aria-invalid'), dirty: await box.getAttribute('data-dirty') };
    L.check('after Undo a refused probability is either kept with its error or refilled without one',
      (afterUndo.value === '5' && afterUndo.invalid === 'true' && afterUndo.dirty === 'true') || (afterUndo.value !== '5' && afterUndo.invalid !== 'true'), afterUndo);
    await pick('b');
    await page.waitForTimeout(300);

    await pick('k');
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    await kBox.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('9', { delay: 5 });
    await page.keyboard.press('Tab');
    await page.waitForTimeout(200);
    await saveName('Vote two');
    L.check('a refused vote count stays in its box after the name was saved', (await kBox.inputValue()) === '9' && (await kBox.getAttribute('aria-invalid')) === 'true', await kBox.inputValue());
    said = await leave('a');
    L.check('and leaving it says it was not saved', said.some((m) => /not saved/i.test(m) && m.includes('9')), said);
    L.check('the stored vote count is unchanged', (await serverNode('k')).k === 2, (await serverNode('k')).k);
  }

  // The old number typed again while the answer for another number is on its way is still a change.
  {
    const kids = [];
    for (let i = 1; i <= 15; i += 1) kids.push(leaf('w' + i, 'Voter ' + i, 0.01));
    const tree = Object.assign(leaf('root', 'Vote top', 1.0), {
      type: 'Root',
      children: [gate('wg', 'Vote of fifteen', 'OR', kids, { gateType: 'KOFN', k: 7 }), leaf('x', 'Other', 0.1), leaf('p', 'Plain', 0.1)],
    });
    await open(app, root, 'fix193_u2_again_' + label + '.json', JSON.stringify({ title: 'Again', date: '2026-12-01', mode: 'FTA', tree }));
    let hold = 0;
    await page.route('**/api/nodes/**', async (route) => {
      if (route.request().method() === 'PATCH' && hold > 0) await new Promise((r) => setTimeout(r, hold));
      await route.continue().catch(() => {});
    });
    const kBox = page.locator('#details-root .fta-details-extras input[type="number"]');
    await pick('wg');
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    await kBox.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('1', { delay: 5 });
    hold = 800;
    await page.keyboard.press('Tab');
    await kBox.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('7', { delay: 20 });
    await page.waitForTimeout(1500);
    let dirty = await kBox.getAttribute('data-dirty');
    L.check('the old vote count typed again while the answer was on its way stays in the box', (await kBox.inputValue()) === '7', await kBox.inputValue());
    L.check('and is marked as not saved yet', dirty === 'true', dirty);
    hold = 0;
    await pick('x');
    await page.waitForTimeout(600);
    L.check('leaving the box saves the old vote count again', (await serverNode('wg')).k === 7, (await serverNode('wg')).k);

    const prob = control('Probability');
    await pick('p');
    await prob.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('0.3', { delay: 5 });
    hold = 800;
    await page.keyboard.press('Tab');
    await prob.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type('0.1', { delay: 20 });
    await page.waitForTimeout(1500);
    dirty = await prob.getAttribute('data-dirty');
    L.check('the old probability typed again while the answer was on its way stays in the box', (await prob.inputValue()) === '0.1', await prob.inputValue());
    L.check('and is marked as not saved yet', dirty === 'true', dirty);
    hold = 0;
    await pick('x');
    await page.waitForTimeout(600);
    L.check('leaving the box saves the old probability again', (await serverNode('p')).probability === 0.1, (await serverNode('p')).probability);
    await page.unroute('**/api/nodes/**');
  }

  // After Undo changes the stored vote count, a refused count is dropped and reported (a probability is treated the
  // same); typing a count then is saved like any other.
  // A refused count that is carried over a gate change leaves no error beside the stored count.
  {
    await open(app, root, 'fix193_u2_undok_' + label + '.json', mainDocument('Fix193 undo k'));
    const kBox = page.locator('#details-root .fta-details-extras input[type="number"]');
    const undoButton = page.locator('button[title^="Undo"]').first();
    const typeK = async (text) => {
      await kBox.click();
      await page.keyboard.press('Control+A');
      await page.keyboard.type(text, { delay: 5 });
      await page.keyboard.press('Tab');
      await page.waitForTimeout(600);
    };
    await pick('k');
    await kBox.waitFor({ state: 'visible', timeout: 5000 });
    await typeK('3');
    L.check('a vote count of 3 is saved first', (await serverNode('k')).k === 3, (await serverNode('k')).k);
    await typeK('9');
    await page.evaluate(() => document.getElementById('toasts').replaceChildren());
    await undoButton.click();
    await page.waitForTimeout(700);
    L.check('Undo takes the count back to 2', (await serverNode('k')).k === 2, (await serverNode('k')).k);
    const afterUndo = await toasts();
    L.check('a refused vote count is reported as dropped when Undo changes the stored count', afterUndo.some((m) => /not saved/i.test(m) && m.includes('9')) && (await kBox.inputValue()) === '2', { afterUndo, shown: await kBox.inputValue() });
    const mark = patches.length;
    await typeK('3');
    L.check('typing 3 after Undo is saved', (await serverNode('k')).k === 3, { k: (await serverNode('k')).k, sent: patches.slice(mark) });

    await typeK('9');
    const select = page.locator('#details-root .fta-details-form select').first();
    await page.evaluate(() => document.getElementById('toasts').replaceChildren());
    await select.selectOption('AND');
    await page.waitForTimeout(700);
    const said = await toasts();
    L.check('a refused vote count dropped by a gate change is reported', said.some((m) => /not saved/i.test(m) && m.includes('9')), said);
    await select.selectOption('KOFN');
    await page.waitForTimeout(700);
    const shownK = { value: await kBox.inputValue(), invalid: await kBox.getAttribute('aria-invalid'), dirty: await kBox.getAttribute('data-dirty'),
      error: await page.locator('#details-root .fta-details-extras .fta-field-error').first().isVisible() };
    L.check('and no error is left beside the vote count after the gate is changed back', shownK.invalid !== 'true' && !shownK.dirty && !shownK.error, shownK);
  }

  // A refused entry belongs to its document and to the stored value: another document, or a number that is
  // now stored or derived, replaces it, and the entry that was dropped is reported.
  {
    await open(app, root, 'fix193_u2_doc_' + label + '.json', mainDocument('Fix193 first'));
    const refuse = async (id, text) => {
      await pick(id);
      await control('Probability').click();
      await page.keyboard.press('Control+A');
      await page.keyboard.type(text, { delay: 5 });
      await page.keyboard.press('Tab');
      await page.waitForTimeout(200);
    };
    const probState = async () => {
      const box = control('Probability');
      return { value: await box.inputValue(), invalid: await box.getAttribute('aria-invalid'), dirty: await box.getAttribute('data-dirty'), readOnly: await box.evaluate((e) => e.readOnly) };
    };
    const fromPanel = (id, body) => page.evaluate(async ([i, b]) => {
      const { api } = await import('/static/js/api.js');
      const { store } = await import('/static/js/store.js');
      store.applyMutation(await api.patch('/nodes/' + i, b));
    }, [id, body]);
    const clearToasts = () => page.evaluate(() => document.getElementById('toasts').replaceChildren());

    await refuse('root', '5');
    await clearToasts();
    await page.locator('.actionbar [data-action="new"]').click();
    await page.waitForTimeout(500);
    await L.discardIfAsked(page);
    await page.waitForTimeout(800);
    let st = await probState();
    let said = await toasts();
    L.check('after New the top event shows its own probability, without the refused entry', st.value === String((await serverNode('root')).probability) && st.invalid !== 'true' && !st.dirty, st);
    L.check('and New says that the entry was not saved', said.some((m) => /not saved/i.test(m) && m.includes('5')), said);

    await open(app, root, 'fix193_u2_doc2_' + label + '.json', mainDocument('Fix193 second'));
    await refuse('root', '5');
    await clearToasts();
    const otherFile = 'fix193_u2_other_' + label + '.json';
    fs.writeFileSync(path.join(root, otherFile), mainDocument('Fix193 other'));
    await page.locator('.actionbar [data-action="load"]').click();
    await page.locator('.fta-filedialog').waitFor({ state: 'visible' });
    await page.waitForTimeout(400);
    await page.locator('.fta-filedialog .fdlg-row', { hasText: otherFile }).dblclick();
    await page.waitForFunction(async () => (await import('/static/js/store.js')).store.state.metadata.title === 'Fix193 other', null, { timeout: 15000 });
    await page.waitForTimeout(600);
    st = await probState();
    said = await toasts();
    L.check('after another document is opened the top event shows its own probability', st.value === String((await serverNode('root')).probability) && st.invalid !== 'true' && !st.dirty, st);
    L.check('and the dropped entry is reported', said.some((m) => /not saved/i.test(m) && m.includes('5')), said);

    await refuse('a', '5');
    await clearToasts();
    await fromPanel('a', { probability: 0.05 });
    await page.waitForTimeout(400);
    st = await probState();
    said = await toasts();
    L.check('a probability set elsewhere replaces the refused entry', st.value === '0.05' && st.invalid !== 'true' && !st.dirty, st);
    L.check('and the dropped entry is reported', said.some((m) => /not saved/i.test(m) && m.includes('5')), said);

    await refuse('a', '5');
    await fromPanel('a', { quant: { model: 'rate', lambda: 1e-6 } });
    await page.waitForTimeout(400);
    st = await probState();
    const derived = (await serverNode('a')).probability;
    L.check('a derived probability replaces the refused entry and has no error', st.readOnly && st.value !== '5' && st.invalid !== 'true' && !st.dirty && Number(st.value) > 0 && Number(st.value) < 0.05, { st, derived });
  }

  await savesOnTheirWay(app, root, label, { control, pick, serverNode, toasts, patches });

  // a very tall diagram still gives a PNG (at a lower scale).
  {
    const kids = [];
    for (let gi = 0; gi < 70; gi += 1) {
      const events = [];
      for (let ei = 0; ei < 10; ei += 1) events.push(leaf('e' + gi + '_' + ei, 'Event ' + gi + '.' + ei, 0.001));
      kids.push(gate('G' + gi, 'Gate ' + gi, 'AND', events));
    }
    const tree = Object.assign(leaf('root', 'Tall top', 1.0), { type: 'Root', children: kids });
    await open(app, root, 'fix193_u2_tall_' + label + '.json', JSON.stringify({ title: 'Tall', date: '2026-12-01', mode: 'FTA', tree }));
    await page.evaluate(() => localStorage.removeItem('fta.diagram.settings'));
    await page.reload();
    await L.waitBoot(page);
    await app.waitDiagram(180000);
    const vb = await page.evaluate(() => { const svg = document.querySelector('#diagram-root .diagram__canvas svg'); return svg && svg.viewBox.baseVal.height; });
    L.check('the drawing is tall enough that a canvas of twice the size is past 65,535 px', vb > 32768, vb);
    let file = null;
    try {
      file = await Promise.race([
        (async () => {
          const [dl] = await Promise.all([page.waitForEvent('download', { timeout: 120000 }), toolbarButton('diagram.exportPng').click()]);
          const out = path.join(root, 'fix193_u2_tall.png');
          await dl.saveAs(out);
          return out;
        })(),
      ]);
    } catch (_e) { file = null; }
    const said = await page.evaluate(() => (document.querySelector('#diagram-root .diagram__status') || {}).textContent || '');
    L.check('the PNG of a tall diagram is made', file !== null && fs.statSync(file).size > 1000, said);
  }

  await app.context.close();

  // the font that is detected is one the browser has (the canvas says which; fonts.check says yes to all).
  {
    const second = await L.openApp(url, { viewport: { width: 1600, height: 1000 } });
    await second.page.addInitScript(() => {
      // A computer where only "Yu Gothic" exists: every other name draws as the generic family.
      const measure = CanvasRenderingContext2D.prototype.measureText;
      CanvasRenderingContext2D.prototype.measureText = function (text) {
        const font = this.font;
        const match = /^(\S+) "?([^",]+)"?, (monospace|serif)$/.exec(font);
        if (!match) return measure.call(this, text);
        this.font = match[1] + ' ' + match[3];
        const width = measure.call(this, text).width;
        this.font = font;
        return { width: width + (match[2] === 'Yu Gothic' ? 5 : 0) };
      };
    });
    await second.page.evaluate(() => localStorage.removeItem('fta.diagram.settings'));
    await second.page.reload();
    await L.waitBoot(second.page);
    await second.page.locator('#diagram-root [data-role="diagram-settings"]').click();
    const note = await second.page.locator('.diagram__fontnote').textContent();
    L.check('only Yu Gothic is reported as installed, and that is the detected font', /Yu Gothic$/.test(note.trim()) && !/Meiryo|Yu Gothic UI/.test(note), note);
    await second.context.close();
  }
}

L.runSection('fix193_u2', run);
