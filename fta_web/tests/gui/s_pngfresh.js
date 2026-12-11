// A picture of the diagram is of the CURRENT tree (M4 of the external review).
//   node s_pngfresh.js <url> <label> <root>
//
// Type a probability in Details and, without pressing Enter, click "Render image"
// (or "Generate" on the Report tab). The edit is committed by the click itself and
// its redraw is still on its way; the picture used to be taken at once and showed
// the old value. /api/dot is held back for 700 ms here so that the window is wide
// and the old behaviour cannot pass by luck. The SVG each picture is rasterised
// from is recorded (URL.createObjectURL) and its words are compared with the
// words that changed on the screen. Last, the redraw is held back past the time
// limit: no picture, and an error message instead of a stale one.
'use strict';
const fs = require('fs');
const path = require('path');
const L = require('./lib');

function leaf(id, name, probability) {
  return { id, name, type: 'Event', probability, logicGate: 'OR', notes: '', links: [], children: [] };
}

function documentText(title) {
  const tree = Object.assign(leaf('root', 'Loss of cooling', 1.0), {
    type: 'Root',
    children: [leaf('root_0', 'Pump A', 0.1), leaf('root_1', 'Pump B', 0.2), leaf('root_2', 'Valve sticks', 0.05)],
  });
  return JSON.stringify({ title, date: '2026-12-11', mode: 'FTA', tree }, null, 2);
}

async function run(url, label, root) {
  L.setSection('pngfresh[' + label + ']');
  const file = 'pngfresh_' + label + '.json';
  fs.writeFileSync(path.join(root, file), documentText('PngFresh'));

  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 }, prefs: { 'fta.advanced': '1' } });
  const { page } = app;
  const opened = await app.api('post', '/file/open', { path: path.join(root, file), force: true });
  L.check('pngfresh: the document opened', !opened.__error, opened);
  await page.reload();
  await L.waitBoot(page);
  await app.waitDiagram(60000);

  // The standard symbols are drawn in the browser, so Render image rasterises the preview.
  await page.locator('#diagram-root [data-role="diagram-settings"]').click();
  await page.locator('.diagram__popover select:has(option[value="symbols"])').selectOption('symbols');
  await page.keyboard.press('Escape');
  await app.waitDiagram();
  L.check('pngfresh: the diagram style is the standard symbols',
    (await page.locator('.diagram__popover select:has(option[value="symbols"])').inputValue()) === 'symbols');

  // Record the SVG every picture is made from (words only).
  await page.evaluate(() => {
    window.__pictures = [];
    const original = URL.createObjectURL.bind(URL);
    URL.createObjectURL = (blob) => {
      if (blob && /^image\/svg/.test(blob.type || '')) {
        blob.text().then((text) => {
          const doc = new DOMParser().parseFromString(text, 'image/svg+xml');
          window.__pictures.push((doc.documentElement.textContent || '').split(/\s+/).filter(Boolean));
        });
      }
      return original(blob);
    };
  });

  // /api/dot is slow on demand; `release` lets a held request go at the end.
  let delayMs = 0;
  let releaseAll = () => {};
  const released = new Promise((resolve) => { releaseAll = resolve; });
  await page.route(/\/api\/dot\?/, async (route) => {
    if (delayMs > 0) await Promise.race([released, new Promise((r) => setTimeout(r, delayMs))]);
    await route.continue().catch(() => {});
  });

  const screenWords = () => page.evaluate(() => (document.querySelector('#diagram-root .diagram__canvas svg').textContent || '').split(/\s+/).filter(Boolean));
  const pictures = () => page.evaluate(() => window.__pictures.slice());
  const toasts = () => page.evaluate(() => Array.from(document.querySelectorAll('#toasts .toast__body')).map((t) => t.textContent));
  const clearToasts = () => page.evaluate(() => document.getElementById('toasts').replaceChildren());
  const download = async (action) => {
    const [dl] = await Promise.all([page.waitForEvent('download', { timeout: 20000 }), action()]);
    return dl;
  };
  const diff = (a, b) => a.filter((w) => !b.includes(w));
  const setUp = async (nodeId, value) => {
    // Type the new value into the Details field and leave it focused: no Enter, no Tab.
    await app.clickTab('details');
    await app.selectTreeNode(nodeId);
    const field = page.locator('#details-root .fta-details-form .fta-field').filter({ has: page.locator('label', { hasText: 'Probability' }) }).first();
    const control = field.locator('input').first();
    await control.click();
    await page.keyboard.press('Control+A');
    await page.keyboard.type(String(value), { delay: 3 });
    return control;
  };

  // ---- Render image -----------------------------------------------------------------------------------
  const before = await screenWords();
  await app.clickTab('details');
  await setUp('root_0', '0.0437');
  delayMs = 700;
  await clearToasts();
  const sentinel = (await pictures()).length;
  const dl = await download(() => page.locator('.actionbar [data-action="render"]').click());
  const after = await screenWords();
  const shot = await pictures();
  const changed = diff(after, before);
  const gone = diff(before, after);
  L.check('render: the edit changed the diagram on the screen (the check is not vacuous)', changed.length > 0 && gone.length > 0, { changed, gone });
  const served = await app.api('get', '/state');
  const pumpA = (served.tree.children || []).find((n) => n.id === 'root_0');
  L.check('render: the server holds the typed probability', pumpA && Number(pumpA.probability) === 0.0437, pumpA && pumpA.probability);
  const mine = shot.slice(sentinel).pop() || [];
  L.check('render: a picture was made and it shows the new value, not the old one',
    !!dl && changed.every((w) => mine.includes(w)) && gone.every((w) => !mine.includes(w)), { changed, gone, picture: mine.slice(0, 40) });

  // ---- Report -----------------------------------------------------------------------------------------
  await app.clickTab('report');
  await page.locator('#tabpanel-report [data-report-generate]').waitFor({ state: 'visible' });
  const docxOk = await page.locator('#tabpanel-report [data-report-generate]').isEnabled();
  const sent = [];
  await page.route('**/api/report/docx', async (route) => {
    sent.push(route.request().postDataJSON());
    await route.fulfill({ status: 200, contentType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', headers: { 'Content-Disposition': 'attachment; filename="pngfresh_report.docx"' }, body: 'PK-not-a-real-report' });
  });
  if (docxOk) {
    const beforeReport = await screenWords();
    delayMs = 0;
    await setUp('root_1', '0.0291');
    delayMs = 700;
    const seen = (await pictures()).length;
    // The click on the Report tab blurs the field (that commits it) and the redraw starts; Generate follows at once.
    await page.locator('#tab-report').click();
    await page.locator('#tabpanel-report [data-report-generate]').waitFor({ state: 'visible' });
    await download(() => page.locator('#tabpanel-report [data-report-generate]').click());
    const afterReport = await screenWords();
    const reportChanged = diff(afterReport, beforeReport);
    const reportGone = diff(beforeReport, afterReport);
    const report = (await pictures()).slice(seen).pop() || [];
    L.check('report: the edit changed the diagram on the screen (the check is not vacuous)', reportChanged.length > 0 && reportGone.length > 0, { reportChanged, reportGone });
    L.check('report: the request carries a picture of the new tree',
      sent.length === 1 && typeof sent[0].diagramPng === 'string' && sent[0].diagramPng.length > 100
        && reportChanged.every((w) => report.includes(w)) && reportGone.every((w) => !report.includes(w)),
      { sent: sent.length, hasPng: sent[0] && typeof sent[0].diagramPng, reportChanged, reportGone, picture: report.slice(0, 40) });
  } else {
    L.info('report: Word export is not installed here, the request was not checked');
  }

  // ---- the redraw cannot be finished in time: no stale picture ------------------------------------------
  const waitToast = async (pattern, limitMs) => {
    const t0 = Date.now();
    for (;;) {
      if ((await toasts()).some((t) => pattern.test(t))) return true;
      if (Date.now() - t0 > limitMs) return false;
      await page.waitForTimeout(250);
    }
  };
  await app.clickTab('details');
  await setUp('root_2', '0.0123');
  delayMs = 60000;
  await clearToasts();
  const count = (await pictures()).length;
  let downloaded = false;
  const onDownload = () => { downloaded = true; };
  page.on('download', onDownload);
  await page.locator('.actionbar [data-action="render"]').click();
  const warned = await waitToast(/still being redrawn/, 25000);
  page.off('download', onDownload);
  L.check('render: when the diagram cannot be brought up to date in time, there is an error message', warned, await toasts());
  L.check('render: and no picture was saved or made from the old diagram', !downloaded && (await pictures()).length === count, { downloaded, made: (await pictures()).length - count });

  // The redraw is still held: Generate cannot get a picture of the screen either, the server draws its
  // own, and the user is told so (in the report, not silently).
  if (docxOk) {
    await clearToasts();
    const requests = sent.length;
    await app.clickTab('report');
    await page.locator('#tabpanel-report [data-report-generate]').waitFor({ state: 'visible' });
    await page.locator('#tabpanel-report [data-report-generate]').click();
    const told = await waitToast(/drawn by the server/, 25000);
    L.check('report: when no current picture can be made, the user is told the server drew the diagram', told, await toasts());
    await page.waitForFunction(() => !document.querySelector('#tabpanel-report [data-report-generate]').disabled, null, { timeout: 20000 }).catch(() => {});
    L.check('report: and the request goes without a picture of the old diagram',
      sent.length === requests + 1 && !sent[sent.length - 1].diagramPng, { sent: sent.length - requests, hasPng: typeof (sent[sent.length - 1] || {}).diagramPng });
  }

  delayMs = 0;
  releaseAll();
  await app.context.close();
}

L.runSection('pngfresh', run);
