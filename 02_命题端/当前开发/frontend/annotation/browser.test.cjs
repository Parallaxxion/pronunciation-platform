/* Real browser smoke; run by backend/test_annotation_browser.py with an isolated API. */
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
(async () => {
  const browser = await chromium.launch({ channel: process.env.ANNOTATION_BROWSER || 'msedge', headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1500, height: 1050 } });
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    await page.addInitScript(token => sessionStorage.setItem('proposition_service_token', token), process.env.TEST_TOKEN);
    await page.goto(process.env.TEST_BASE + '/annotation/');
    const idle = () => page.waitForFunction(() => !document.body.classList.contains('busy'));
    await idle();
    await page.locator('#search').fill(process.env.TEST_RECORDING);
    await page.locator('#find').click(); await idle();
    await page.locator('.task-button').first().click(); await idle();
    assert.equal(await page.locator('#audio').getAttribute('src').then(s => s.startsWith('blob:')), true);
    await page.locator('#annotator').fill('浏览器回归标注者');
    assert.equal(await page.locator('.entry.machine').evaluate(e => getComputedStyle(e).borderTopStyle), 'dashed');
    await page.locator('.entry.machine').getByRole('button', { name: '确认', exact: true }).click();
    async function add(type, position, fields = {}) {
      await page.locator('#type').selectOption(type);
      if (['insertion','filler','pause'].includes(type)) await page.locator('.boundary').nth(position).click();
      else await page.locator('.char').nth(position).click();
      for (const [id, value] of Object.entries(fields)) await page.locator('#'+id).fill(String(value));
      await page.getByRole('button', { name: '应用到本条标注', exact: true }).click();
    }
    await add('substitution', 0, { actual: 'li3' });
    await add('intonation', 3, { note: '陈述句句末上扬' });
    await add('omission', 1);
    await add('repetition', 2, { count: 3 });
    await add('insertion', 0, { actual: 'a5' });
    await add('filler', 4, { actual: '嗯' });
    await add('pause', 2, { duration: 1200 });
    assert.equal(await page.locator('#annotations .entry').count(), 8);
    await page.locator('#save-draft').click(); await idle();
    assert.match(await page.locator('#task-status').textContent(), /草稿/);
    await page.locator('#confirm').click(); await idle();
    assert.match(await page.locator('#task-status').textContent(), /已确认金标/);
    const downloadEvent = page.waitForEvent('download'); await page.locator('#export-one').click();
    const download = await downloadEvent; const file = await download.path();
    const gold = JSON.parse(fs.readFileSync(file, 'utf8'));
    assert.equal(gold.items[0].gold.annotations.length, 8);
    assert.equal(gold.items[0].status, 'confirmed');
    await page.reload(); await idle();
    // Finished task is excluded from unfinished list; direct task URL still restores saved gold.
    await page.goto(process.env.TEST_BASE + '/annotation/?task='+process.env.TEST_TASK); await idle();
    assert.equal(await page.locator('#annotations .entry').count(), 8);
    await page.locator('#next-task').click(); await idle();
    assert.notEqual(await page.locator('#recording-title').textContent(), process.env.TEST_RECORDING);
    const out = process.env.TEST_SCREENSHOTS;
    if (out) {
      fs.mkdirSync(out, { recursive: true });
      await page.goto(process.env.TEST_BASE + '/annotation/?task='+process.env.TEST_TASK); await idle();
      await page.screenshot({ path: path.join(out, 'workbench-desktop.png'), fullPage: true });
      await page.setViewportSize({ width: 390, height: 844 });
      assert.equal(await page.locator('h1').count(), 1);
      await page.screenshot({ path: path.join(out, 'workbench-mobile.png') });
      await page.locator('#confirm').scrollIntoViewIfNeeded();
      await page.screenshot({ path: path.join(out, 'workbench-mobile-editor.png') });
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }
    assert.deepEqual(errors, []);
    console.log('PASS real-browser: audio, dashed prelabels, eight types, draft, gold, export, reload, next, mobile layout');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
