const puppeteer = require('puppeteer');

(async () => {
  const browser = await puppeteer.launch({
    headless: 'new',
    args: ['--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage', '--disable-setuid-sandbox'],
  });
  const page = await browser.newPage({ viewport: { width: 1600, height: 1200 } });
  await page.goto('http://127.0.0.1:9091/exoplayer_profiler_v4.html?file=/uploads/ea0a99b5-e04d-4a69-bf4d-e4c70786f1a9.json', { waitUntil: 'networkidle2', timeout: 30000 });
  await page.screenshot({ path: '/tmp/profiler_manifest.png', fullPage: true });
  console.log('Screenshot saved to /tmp/profiler_manifest.png');
  await browser.close();
})().catch(e => console.error(e));