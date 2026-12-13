const puppeteer = require('puppeteer');

/* Capture the dashboard for a session and open the Manifest card, so the media-format
   table and the ad-versus-content flag are visible.
 *
 *   node capture_format.js <session-file> <out.png> [--card manifest]
 */
const file = process.argv[2] || '5ec9bba5-4a4d-41e8-aa2d-bd53c56191c9.json';
const out = process.argv[3] || '/tmp/profiler_format.png';
const card = process.argv[4] || 'manifest';

(async () => {
  const browser = await puppeteer.launch({
    headless: 'new',
    args: ['--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage', '--disable-setuid-sandbox'],
  });
  const page = await browser.newPage();
  /* browser.newPage() ignores options, so the viewport is set explicitly. */
  await page.setViewport({ width: 1800, height: 1400, deviceScaleFactor: 2 });
  const url = `http://127.0.0.1:9091/exoplayer_profiler_v4.html?file=/uploads/${file}`;
  console.log('opening', url);
  await page.goto(url, { waitUntil: 'networkidle2', timeout: 45000 });
  await new Promise(r => setTimeout(r, 2500));

  /* The KPI detail view opens on hover; a real hover is unreliable in headless, so the
     mouseenter event is dispatched on the card itself. */
  const selector = `[data-kpi-type="${card}"]`;
  const found = await page.$(selector);
  if (!found) {
    console.log('card', card, 'not found; available:',
      await page.evaluate(() => [...document.querySelectorAll('[data-kpi-type]')].map(e => e.dataset.kpiType)));
    await page.screenshot({ path: out, fullPage: true });
    await browser.close();
    process.exit(1);
  }
  await found.scrollIntoView();
  await page.evaluate((sel) => {
    const el = document.querySelector(sel);
    el.dispatchEvent(new MouseEvent('mouseenter', { bubbles: false, view: window }));
    el.dispatchEvent(new MouseEvent('mouseover', { bubbles: true, view: window }));
  }, selector);
  await new Promise(r => setTimeout(r, 1200));
  console.log('opened card:', card);

  /* Bring the media-format section into view inside the popover, so the shot shows it. */
  const scrolled = await page.evaluate(() => {
    const pop = document.getElementById('kpiPop');
    if (!pop) return false;
    const heads = [...pop.querySelectorAll('.kpi-pop-subhead')];
    const head = heads.find(h => (h.textContent || '').includes('Media format'));
    if (!head) return false;
    head.scrollIntoView({ block: 'center' });
    return true;
  });
  console.log('media format section in view:', scrolled);
  await new Promise(r => setTimeout(r, 600));

  await page.screenshot({ path: out, fullPage: true });
  console.log('Screenshot saved to', out);

  /* The popover on its own, so the detail view is readable. */
  const pop = await page.$('#kpiPop');
  if (pop) {
    const popOut = out.replace(/\.png$/, '_popover.png');
    const box = await pop.boundingBox();
    console.log('popover box:', JSON.stringify(box));
    await page.screenshot({
      path: popOut,
      clip: { x: Math.max(0, box.x - 6), y: Math.max(0, box.y - 6), width: box.width + 12, height: box.height + 12 },
    });
    console.log('Popover saved to', popOut);

    /* The ad-versus-content warning sits under the table, so it gets its own shot. */
    const warned = await page.evaluate(() => {
      const pop = document.getElementById('kpiPop');
      const note = [...pop.querySelectorAll('.row')].find(r =>
        (r.textContent || '').includes('different format than the content'));
      if (!note) return false;
      note.scrollIntoView({ block: 'center' });
      return true;
    });
    if (warned) {
      await new Promise(r => setTimeout(r, 500));
      const warnOut = out.replace(/\.png$/, '_mismatch.png');
      const box2 = await pop.boundingBox();
      await page.screenshot({
        path: warnOut,
        clip: { x: Math.max(0, box2.x - 6), y: Math.max(0, box2.y - 6), width: box2.width + 12, height: box2.height + 12 },
      });
      console.log('Mismatch shot saved to', warnOut);
    } else {
      console.log('No ad-versus-content mismatch in this session');
    }
  }

  /* Report what the format table holds, so the capture can be checked without reading the image. */
  const summary = await page.evaluate(() => {
    const pop = document.getElementById('kpiPop');
    if (!pop) return '(no popover)';
    const heads = [...pop.querySelectorAll('.kpi-pop-subhead')];
    const head = heads.find(h => (h.textContent || '').includes('Media format'));
    if (!head) return '(no media format section)';
    const table = head.nextElementSibling;
    const rows = table ? [...table.querySelectorAll('tbody tr')].map(tr =>
      [...tr.querySelectorAll('td')].map(td => td.innerText.trim()).join(' | ')) : [];
    const note = [...pop.querySelectorAll('.row')].map(r => r.innerText.trim())
      .filter(t => t.includes('format') || t.includes('Format'));
    return JSON.stringify({ rows, note }, null, 2);
  });
  console.log('---- media format table ----');
  console.log(summary);
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
