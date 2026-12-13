const fs = require('fs');
const { spawn } = require('child_process');
const http = require('http');
const WebSocket = require('ws');

const CHROME = '/Users/vignesh/Library/Caches/ms-playwright/chromium-1224/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing';
const PORT = 9335;

const proc = spawn(CHROME, [
  '--headless=new', '--disable-gpu', '--no-sandbox', '--no-first-run',
  '--user-data-dir=/tmp/chrome-cdp-screenshot',
  '--remote-debugging-port=' + PORT,
  'about:blank'
], { stdio: ['ignore', 'ignore', 'ignore'] });

setTimeout(() => {
  const targetUrl = 'http://127.0.0.1:' + PORT + '/json/new?' + encodeURIComponent('http://127.0.0.1:9091/exoplayer_profiler_v4.html?file=/uploads/ea0a99b5-e04d-4a69-bf4d-e4c70786f1a9.json');
  
  const req = http.request(targetUrl, { method: 'PUT' }, (targetRes) => {
    let targetData = '';
    targetRes.on('data', chunk => targetData += chunk);
    targetRes.on('end', () => {
      const target = JSON.parse(targetData);
      const wsUrl = target.webSocketDebuggerUrl;
      
      const ws = new WebSocket(wsUrl);
      
      ws.on('open', () => {
        ws.send(JSON.stringify({ id: 1, method: 'Page.enable' }));
        ws.send(JSON.stringify({ id: 2, method: 'Runtime.enable' }));
        ws.send(JSON.stringify({ id: 3, method: 'Page.navigate', params: { url: 'http://127.0.0.1:9091/exoplayer_profiler_v4.html?file=/uploads/ea0a99b5-e04d-4a69-bf4d-e4c70786f1a9.json' } }));
      });
      
      ws.on('message', (data) => {
        const msg = JSON.parse(data);
        if (msg.method === 'Page.loadEventFired') {
          ws.send(JSON.stringify({ id: 4, method: 'Page.captureScreenshot', params: { format: 'png', captureBeyondViewport: true } }));
        }
        if (msg.id === 4 && msg.result && msg.result.data) {
          fs.writeFileSync('/tmp/profiler_manifest.png', Buffer.from(msg.result.data, 'base64'));
          console.log('Screenshot saved to /tmp/profiler_manifest.png');
          console.log('Size (base64 chars):', msg.result.data.length);
          ws.close();
          proc.kill();
        }
      });
    });
  });
  req.end();
}, 3000);