// The AI assistant's page code: the update card names what changed in each node, Dismiss tells the
// server, a reply cut off at the output limit says so, and the Azure example address is refused.
//   node s_fix193_p4.js <url> <label> <root>
//
// No AI provider is ever called: every /api/ai/* request the page makes here is answered by this script.
'use strict';
const L = require('./lib');

async function run(url, label, root) {
  L.setSection('fix193_p4[' + label + ']');
  const app = await L.openApp(url, { viewport: { width: 1600, height: 1000 } });
  const { page } = app;
  const chat = page.locator('#ai-root');
  const calls = { update: [], dismiss: [], credentials: [] };
  let chatAnswer = null;

  await page.route('**/api/state', async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    body.aiConfigured = true;
    body.capabilities.aiConfigured = true;
    await route.fulfill({ response: res, json: body });
  });
  const summary = {
    added: [],
    changed: [{ id: 'root_0', name: 'Pump A', fields: ['notes', 'probability'] }, { id: 'root_1', name: 'Pump B', fields: ['links'] }],
    removed: [],
  };
  await page.route('**/api/ai/update', async (route) => {
    calls.update.push(route.request().postDataJSON());
    await route.fulfill({ json: { ok: true, preview: true, updateId: 'gui-p4', reply: 'Here is my version.', mergedFields: 0, updateSummary: summary } });
  });
  await page.route('**/api/ai/update/discard', async (route) => { await route.fulfill({ json: { ok: true, discarded: true } }); });
  await page.route('**/api/ai/chat', async (route) => { await chatAnswer(route); });
  await page.route('**/api/ai/changes/dismiss', async (route) => {
    calls.dismiss.push(route.request().postDataJSON());
    await route.fulfill({ json: { ok: true, dismissed: 1 } });
  });
  await page.route('**/api/ai/credentials', async (route) => {
    if (route.request().method() === 'POST') { calls.credentials.push(route.request().postDataJSON()); await route.fulfill({ json: { ok: true } }); return; }
    await route.continue();
  });
  await page.reload();
  await L.waitBoot(page);
  await app.waitDiagram();

  // ---- the update card names what changed in each node -------------------------------------------
  const prompt = page.locator('.fta-modal[data-kind="choice"]');
  await page.locator('#ai-root button', { hasText: 'Update FTA' }).click();
  await prompt.waitFor({ state: 'visible' });
  await prompt.locator('[data-role="ask"]').click();
  const card = chat.locator('.chat-update').last();
  await card.waitFor({ state: 'visible' });
  const fieldLines = await card.locator('.chat-update__fields').allTextContents();
  L.check('update card: each changed node says which of its fields changed',
    JSON.stringify(fieldLines) === JSON.stringify(['Pump A: notes, probability', 'Pump B: links']), fieldLines);
  await app.shot('p4_update_fields_' + label);
  await card.locator('[data-role="discard-update"]').click();
  await page.waitForTimeout(300);

  // ---- a reply cut off at the output limit says so ------------------------------------------------
  const input = chat.locator('.chat__input');
  chatAnswer = (route) => route.fulfill({ json: { ok: true, reply: 'First part of the answer', changes: [], replyTruncated: true } });
  await input.fill('Explain the tree');
  await chat.locator('.chat__send').click();
  const notice = chat.locator('.chat-msg', { hasText: 'cut off' });
  await notice.first().waitFor({ state: 'visible' });
  L.check('chat: a reply that ended at the output limit is followed by a notice', (await notice.count()) === 1, await notice.allTextContents());

  // ---- Dismiss tells the server -------------------------------------------------------------------
  const changes = [{ index: 4, changeType: 'edit', targetId: 'root_1', description: 'Raise it', data: { probability: 0.5 } }];
  chatAnswer = (route) => route.fulfill({ json: { ok: true, reply: 'One suggestion.', changes } });
  await input.fill('Suggest something');
  await chat.locator('.chat__send').click();
  const changesCard = chat.locator('.chat-changes').last();
  await changesCard.waitFor({ state: 'visible' });
  await changesCard.locator('button.btn', { hasText: 'Dismiss' }).click();
  await page.waitForTimeout(300);
  L.check('dismiss: the server is told which suggestions were declined', JSON.stringify(calls.dismiss) === '[{"indices":[4]}]', calls.dismiss);

  // ---- the Azure example address is not saved -----------------------------------------------------
  await page.locator('#btn-ai-settings').click();
  const dialog = page.locator('.fta-modal');
  await dialog.locator('.aiset-form').waitFor({ state: 'visible' });
  await dialog.locator('.aiset-key__input').fill('placeholder-test-key');
  await dialog.locator('.aiset-model__input').fill('gpt-test');
  await dialog.locator('summary.aiset-advanced__summary').click();
  await dialog.locator('.aiset-endpoint__input').fill('https://YOUR-RESOURCE.openai.azure.com/openai/v1');
  await dialog.locator('.btn--primary').click();
  await page.waitForTimeout(400);
  const status = await dialog.locator('.aiset-status').textContent();
  L.check('settings: the example Azure address is refused with a message and nothing is sent',
    calls.credentials.length === 0 && /YOUR-RESOURCE|example|own/i.test(status), { status, posts: calls.credentials.length });
  await page.keyboard.press('Escape');

  await app.context.close();
}

L.runSection('fix193_p4', run);
