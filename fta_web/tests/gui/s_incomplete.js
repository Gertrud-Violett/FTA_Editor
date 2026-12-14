// The top event never shows a bare, possibly wrong number (second review of C1, 1.9.3).
//   node s_incomplete.js <url> <label> <root>
//
// The tree is the review's example: a repeated event (A is linked into a second branch)
// beside a 5-of-25 voting gate. The cut sets fail on it (too many combinations), and the
// tree walk, 1.2e-4 here, is wrong (the exact value is 1.0e-2). So there is NO top-event
// probability, and no place may show the tree walk as if it were one:
//   * the top bar says "no number" and labels the tree-walk value it shows;
//   * Node Details of the root shows a dash, not the tree walk, in every state: after the
//     answer has arrived, right after an edit while the new answer is held back
//     (/api/analysis/summary is delayed here), after a reload before the first answer, and
//     after a request that failed.
// "A bare number" is tested as: the root's value and the top bar's value are a dash.
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

function leaf(id, name, probability, extra) {
  return Object.assign({ id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] }, extra || {});
}

function documentText(title, linked) {
  const voters = [];
  for (let i = 0; i < 25; i += 1) voters.push(leaf('v' + i, 'Voter ' + i, 1e-4));
  const tree = leaf('root', 'Top', 1.0, {
    type: 'Root',
    children: [
      leaf('g1', 'Both branches', 1.0, {
        type: 'Gate', logicGate: 'AND',
        children: [
          leaf('g2', 'Either of A, B', 1.0, { type: 'Gate', logicGate: 'OR', children: [leaf('A', 'Event A', 0.01), leaf('B', 'Event B', 0.001)] }),
          leaf('g3', 'C or A', 1.0, { type: 'Gate', logicGate: 'OR', links: linked === false ? [] : [{ target_id: 'A', relation: 'OR' }], children: [leaf('C', 'Event C', 0.001)] }),
        ],
      }),
      leaf('V', 'Voting gate', 1.0, { type: 'Gate', gateType: 'KOFN', k: 5, logicGate: 'OR', children: voters }),
    ],
  });
  return JSON.stringify({ title, date: '2026-12-11', mode: 'FTA', tree }, null, 2);
}

/** The same example tree with a CCF group of two voters (equal probabilities, so the group is applied). */
function ccfExampleText(title) {
  const doc = JSON.parse(documentText(title));
  doc.fileFormatVersion = 2;
  doc.analysis = { ccfGroups: [{ id: 'g1', name: 'Voters', model: 'beta', beta: 0.1, alpha: null, testing: null, members: ['v0', 'v1'], source: 'incomplete test' }] };
  return JSON.stringify(doc, null, 2);
}

/** Root OR of 2,100 leaves and one group of two of them: more cut sets than the summary cap (CCF incomplete). */
function ccfCapText(title) {
  const kids = [];
  for (let i = 0; i < 2100; i += 1) kids.push(leaf('L' + i, 'Leaf ' + i, 1e-4));
  const tree = leaf('root', 'Capped top', 1.0, { type: 'Root', children: kids });
  return JSON.stringify({
    title, date: '2026-12-11', mode: 'FTA', fileFormatVersion: 2, tree,
    analysis: { ccfGroups: [{ id: 'g1', name: 'Cap pair', model: 'beta', beta: 0.1, alpha: null, testing: null, members: ['L0', 'L1'], source: 'incomplete test' }] },
  }, null, 1);
}

async function run(url, label, root) {
  L.setSection('incomplete[' + label + ']');
  const file = 'incomplete_' + label + '.json';
  fs.writeFileSync(path.join(root, file), documentText('Incomplete'));

  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 }, prefs: { 'fta.advanced': '1' } });
  const { page } = app;

  // /api/analysis/summary: pass or hold back for delayMs (a failing route is set up in step 5).
  let delayMs = 0;
  let releaseAll = () => {};
  const released = new Promise((resolve) => { releaseAll = resolve; });
  await page.route(/\/api\/analysis\/summary/, async (route) => {
    if (delayMs > 0) await Promise.race([released, new Promise((r) => setTimeout(r, delayMs))]);
    await route.continue().catch(() => {});
  });

  const opened = await app.api('post', '/file/open', { path: path.join(root, file), force: true });
  L.check('incomplete: the document opened', !opened.__error, opened);
  await page.reload();
  await L.waitBoot(page);
  await app.waitDiagram(60000);

  const topBar = () => page.evaluate(() => {
    const t = (s) => { const e = document.querySelector(s); return e ? e.textContent.replace(/\s+/g, ' ').trim() : null; };
    const walk = document.getElementById('headline-walk');
    return {
      value: t('#headline-value'), ccf: t('#headline-ccf'), walkHidden: walk ? walk.hidden : null,
      walkLabel: t('#headline-walk .headline__walk-label'), walkValue: t('#headline-walk .headline__walk-value'),
    };
  });
  const rootDetails = () => page.evaluate(() => {
    const meta = document.querySelector('#details-root .fta-details-meta');
    const out = meta && meta.querySelector('span:nth-of-type(2) b');
    const note = meta && meta.querySelector('.fta-details-calc-note');
    return {
      value: out ? out.textContent.trim() : null,
      note: note && !note.hidden ? note.textContent.replace(/\s+/g, ' ').trim() : '',
    };
  });
  const showRoot = async () => {
    await app.clickTab('details');
    await app.selectTreeNode('root');
  };
  const noNumber = (v) => v === '—';
  const hasDigitsOfAProbability = (v) => /\d/.test(String(v));

  // ---- 1. the answer has arrived --------------------------------------------------------------------
  await app.settle(1200);
  await showRoot();
  let bar = await topBar();
  let det = await rootDetails();
  await app.shot('incomplete_answered_' + label);
  L.check('answered: the top bar says there is no number, with no number', noNumber(bar.value) && /no number/.test(bar.ccf || ''), bar);
  L.check('answered: the top bar labels the tree-walk value as not confirmed', bar.walkHidden === false && /not confirmed/.test(bar.walkLabel || '') && hasDigitsOfAProbability(bar.walkValue), bar);
  L.check('answered: the root of Node Details shows a dash, not the tree walk', noNumber(det.value) && /no number/.test(det.note) && /not confirmed/.test(det.note) && !/updating/.test(det.note), det);

  // ---- 2. right after an edit, the new answer is on its way ------------------------------------------
  delayMs = 4000;
  await app.clickTab('details');
  await app.selectTreeNode('C');
  const field = page.locator('#details-root .fta-details-form .fta-field').filter({ has: page.locator('label', { hasText: 'Probability' }) }).first();
  const control = field.locator('input').first();
  await control.click();
  await page.keyboard.press('Control+A');
  await page.keyboard.type('0.002', { delay: 3 });
  await page.keyboard.press('Tab');
  await page.waitForTimeout(300);
  await showRoot();
  bar = await topBar();
  det = await rootDetails();
  await app.shot('incomplete_edited_' + label);
  const served = await app.api('get', '/state');
  const nodeC = JSON.stringify(served.tree).includes('"id":"C"') ? JSON.stringify(served.tree).match(/"id":"C"[^}]*?"probability":([0-9.e-]+)/) : null;
  L.check('edited: the edit reached the server (the check is not vacuous)', !!nodeC && Number(nodeC[1]) === 0.002, nodeC && nodeC[1]);
  // (The old "no number" answer is not kept any more: the page replaces it by "updating" at once.)
  L.check('edited: the root shows a dash, marked updating, while the answer is held back', noNumber(det.value) && /updating/.test(det.note) && /not confirmed/.test(det.note), det);
  // The answer on screen was for the tree before the edit and the tree now may need cut sets: the top bar says
  // updating, with no number and none of the earlier tree's labelled tree walk (it used to keep "no number").
  L.check('edited: the top bar says updating, with no number and no labelled tree walk of the earlier tree',
    noNumber(bar.value) && /updating/.test(bar.ccf || '') && bar.walkHidden === true, bar);

  // ---- 3. the answer arrives -----------------------------------------------------------------------------
  delayMs = 0;
  releaseAll();
  await app.settle(1500);
  await showRoot();
  bar = await topBar();
  det = await rootDetails();
  L.check('answer after the edit: no number in the top bar and a dash on the root, no longer updating',
    noNumber(bar.value) && /no number/.test(bar.ccf || '') && noNumber(det.value) && !/updating/.test(det.note) && /no number/.test(det.note), { bar, det });

  // ---- 4. a reload, before the first answer ------------------------------------------------------------
  let release2 = () => {};
  const held = new Promise((resolve) => { release2 = resolve; });
  await page.unroute(/\/api\/analysis\/summary/);
  await page.route(/\/api\/analysis\/summary/, async (route) => {
    await Promise.race([held, new Promise((r) => setTimeout(r, 6000))]);
    await route.continue().catch(() => {});
  });
  await page.reload();
  await L.waitBoot(page);
  await page.waitForTimeout(700); // past the debounce: the request is out and held back
  bar = await topBar();
  await showRoot();
  det = await rootDetails();
  await app.shot('incomplete_reloaded_' + label);
  L.check('reload: before the first answer the top bar says updating, with no number', noNumber(bar.value) && /updating/.test(bar.ccf || ''), bar);
  L.check('reload: before the first answer the root shows a dash, marked as not confirmed', noNumber(det.value) && /updating/.test(det.note) && /not confirmed/.test(det.note), det);
  release2();
  await app.settle(1500);
  await showRoot();
  bar = await topBar();
  det = await rootDetails();
  L.check('reload: after the answer it says no number, in the top bar and on the root', noNumber(bar.value) && /no number/.test(bar.ccf || '') && noNumber(det.value) && /no number/.test(det.note) && !/updating/.test(det.note), { bar, det });

  // ---- 5. the request fails --------------------------------------------------------------------------------
  await page.unroute(/\/api\/analysis\/summary/);
  await page.route(/\/api\/analysis\/summary/, async (route) => { await route.abort('failed').catch(() => {}); });
  await page.reload();
  await L.waitBoot(page);
  await app.settle(1500);
  bar = await topBar();
  await showRoot();
  det = await rootDetails();
  await app.shot('incomplete_unchecked_' + label);
  L.check('failed request: the top bar says it could not be checked, with no number and a labelled tree walk',
    noNumber(bar.value) && /could not be checked/.test(bar.ccf || '') && bar.walkHidden === false && /not confirmed/.test(bar.walkLabel || ''), bar);
  L.check('failed request: the root shows a dash and says it could not be checked', noNumber(det.value) && /could not be checked/.test(det.note), det);

  // ---- 6. an exact tree becomes the example tree, the new answer is held back ---------------------------
  // The review's last gap: the answer on screen is an exact tree walk (no link yet). A link to A is
  // added; the tree walk of the tree now on screen is wrong (1.2e-4 against 1.0e-2), and nothing may
  // show it as the top event while the new answer is on its way: not the top bar, not Node Details
  // of the root, and the root's row in the tree panel is marked as the tree-walk value.
  const exactFile = 'incomplete_exact_' + label + '.json';
  fs.writeFileSync(path.join(root, exactFile), documentText('Exact first', false));
  await page.unroute(/\/api\/analysis\/summary/);
  await page.route(/\/api\/analysis\/summary/, async (route) => { await route.continue().catch(() => {}); });
  const openedExact = await app.api('post', '/file/open', { path: path.join(root, exactFile), force: true });
  L.check('exact first: the document opened', !openedExact.__error, openedExact);
  await page.reload();
  await L.waitBoot(page);
  await app.waitDiagram(60000);
  await app.settle(1500);
  await showRoot();
  bar = await topBar();
  det = await rootDetails();
  const rowOf = () => page.evaluate(() => {
    const e = document.querySelector('#tree-root li.fta-tree-item[data-id="root"] > .fta-tree-row .fta-tree-prob');
    return e ? { text: e.textContent.trim(), walk: e.dataset.walk || null, title: e.title || '' } : null;
  });
  let row = await rowOf();
  L.check('exact first: the top bar shows the exact number, with no "no number" label',
    !noNumber(bar.value) && hasDigitsOfAProbability(bar.value) && !/no number|updating/.test(bar.ccf || ''), bar);
  L.check('exact first: the root of Node Details shows a number and no pending note',
    !noNumber(det.value) && hasDigitsOfAProbability(det.value) && !/updating|no number/.test(det.note), det);
  L.check('exact first: the root row of the tree panel is not marked', row && !row.walk, row);

  let release3 = () => {};
  const held3 = new Promise((resolve) => { release3 = resolve; });
  let hold3 = true;
  await page.unroute(/\/api\/analysis\/summary/);
  await page.route(/\/api\/analysis\/summary/, async (route) => {
    if (hold3) await Promise.race([held3, new Promise((r) => setTimeout(r, 8000))]);
    await route.continue().catch(() => {});
  });
  const linkedNow = await app.api('patch', '/nodes/g3', { links: [{ target_id: 'A', relation: 'OR' }] });
  L.check('exact first: the link to A was added through the API', !linkedNow.__error, linkedNow);
  await page.evaluate(() => window.ftaShell.refresh()); // the page takes the new tree; its answer is held back
  await page.waitForTimeout(300);
  await showRoot();
  bar = await topBar();
  det = await rootDetails();
  row = await rowOf();
  await app.shot('incomplete_exact_to_linked_waiting_' + label);
  L.check('link added, answer held back: the top bar has no number and says updating',
    noNumber(bar.value) && /updating/.test(bar.ccf || ''), bar);
  L.check('link added, answer held back: the root of Node Details shows a dash with the pending note',
    noNumber(det.value) && /updating/.test(det.note), det);
  L.check('link added, answer held back: the root row is marked as a tree-walk value, with the words in its tooltip',
    row && !!row.walk && /not the top-event probability/.test(row.title) && /bar at the top/.test(row.title), row);
  // no place shows the old exact number, or the wrong tree walk, as the top event
  L.check('link added, answer held back: neither the bar nor Details shows a digit as the top-event value',
    !hasDigitsOfAProbability(bar.value) && !hasDigitsOfAProbability(det.value), { bar, det });

  hold3 = false;
  release3();
  await app.settle(1500);
  await showRoot();
  bar = await topBar();
  det = await rootDetails();
  row = await rowOf();
  L.check('link added, answer arrived: no number in the bar and a dash on the root, no longer updating',
    noNumber(bar.value) && !/updating/.test(bar.ccf || '') && noNumber(det.value) && !/updating/.test(det.note), { bar, det });
  L.check('link added, answer arrived: the root row is still marked, since there is no top-event probability',
    row && !!row.walk, row);

  // ---- 7. a stale CCF "incomplete" answer, then a document with links and no CCF group -----------------
  // The review's last gap. The answer on screen says "CCF incomplete" (an applied group whose cut sets were
  // cut short). Another file is opened that has links and no group at all: the headline on screen is for the
  // earlier document, and the CCF status says nothing is applied. Nothing may show the new tree's tree walk
  // (wrong here: 1.2e-4 against 1.0e-2) as the top event while its answer is on its way.
  const hold = async () => {
    let release = () => {};
    const gate = new Promise((resolve) => { release = resolve; });
    await page.unroute(/\/api\/analysis\/summary/);
    await page.route(/\/api\/analysis\/summary/, async (route) => {
      await Promise.race([gate, new Promise((r) => setTimeout(r, 8000))]);
      await route.continue().catch(() => {});
    });
    return release;
  };
  const passThrough = async () => {
    await page.unroute(/\/api\/analysis\/summary/);
    await page.route(/\/api\/analysis\/summary/, async (route) => { await route.continue().catch(() => {}); });
  };
  const reopen = async (name, text) => {
    fs.writeFileSync(path.join(root, name), text);
    const res = await app.api('post', '/file/open', { path: path.join(root, name), force: true });
    L.check(name + ': the document opened', !res.__error, res);
  };
  const scenarios = [
    { name: 'a document with links and no group is opened', first: ['incomplete_ccfcap_' + label + '.json', ccfCapText('CCF cap first')], next: async () => {
      await reopen('incomplete_linked_' + label + '.json', documentText('Linked, no group'));
    } },
    { name: 'the only group is deleted on a tree with links', first: ['incomplete_ccfgroup_' + label + '.json', ccfExampleText('Group first')], next: async () => {
      const groups = (await app.api('get', '/ccf/groups')).groups || [];
      L.check('ccf: the group exists to delete', groups.length === 1, groups.length);
      const del = await app.api('del', '/ccf/groups/' + (groups[0] ? groups[0].id : 'g1'));
      L.check('ccf: the group was deleted through the API', !del.__error, del);
    } },
  ];
  for (const sc of scenarios) {
    await passThrough();
    await reopen(sc.first[0], sc.first[1]);
    await page.reload();
    await L.waitBoot(page);
    await app.waitDiagram(60000);
    await app.settle(2500);
    await showRoot();
    bar = await topBar();
    det = await rootDetails();
    L.check('ccf, ' + sc.name + ': before it, the answer on screen is a CCF incomplete one (no number, CCF wording)',
      noNumber(bar.value) && /CCF/.test(bar.ccf || ''), { bar, det });
    const releaseNext = await hold();
    await sc.next();
    await page.evaluate(() => window.ftaShell.refresh()); // the page takes the new document; its answer is held back
    await page.waitForTimeout(300);
    await showRoot();
    bar = await topBar();
    det = await rootDetails();
    row = await rowOf();
    await app.shot('incomplete_ccf_stale_' + (sc.name.indexOf('deleted') >= 0 ? 'deleted' : 'opened') + '_' + label);
    L.check('ccf, ' + sc.name + ', answer held back: the top bar says updating with no number, and no labelled tree walk',
      noNumber(bar.value) && /updating/.test(bar.ccf || '') && bar.walkHidden === true, bar);
    L.check('ccf, ' + sc.name + ', answer held back: the root of Node Details shows a dash, not the tree walk',
      noNumber(det.value) && !hasDigitsOfAProbability(det.value), det);
    L.check('ccf, ' + sc.name + ', answer held back: the root row is marked as a tree-walk value',
      row && !!row.walk, row);
    releaseNext();
    await app.settle(1500);
    await showRoot();
    bar = await topBar();
    det = await rootDetails();
    row = await rowOf();
    L.check('ccf, ' + sc.name + ', answer arrived: no number, no longer updating, the root row still marked',
      noNumber(bar.value) && !/updating/.test(bar.ccf || '') && noNumber(det.value) && !/updating/.test(det.note) && row && !!row.walk, { bar, det, row });
  }
  await passThrough();

  await app.context.close();
}

L.runSection('incomplete', run);
