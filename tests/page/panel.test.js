'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { afterEach, beforeEach, test } = require('node:test');
const acorn = require('acorn');
const { JSDOM } = require('jsdom');

const root = path.join(__dirname, '../../custom_components/flyscreen/frontend');
const source = fs.readFileSync(path.join(root, 'panel.js'), 'utf8');
const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8')
  .replace(/<script.*<\/script>/, '').replace(/<link.*>/, '');
const LIGHT = 'light.sofa';
const WELCOME = {
  type: 'welcome',
  layout: { version: 1, tiles: [{ entity: LIGHT, type: 'light', name: 'Sofa' }] },
  states: { [LIGHT]: { state: 'off' } },
};

let window;
let sockets;
let unpaired;

/** Stands in for the browser's WebSocket so a test can play Home Assistant. */
class FakeSocket {
  constructor(url) { this.url = url; this.readyState = 0; this.sent = []; sockets.push(this); }
  send(text) { this.sent.push(JSON.parse(text)); }
  close() { this.readyState = 3; if (this.onclose) this.onclose(); }
  open() { this.readyState = 1; this.onopen(); }
  receive(data) { this.onmessage({ data: JSON.stringify(data) }); }
  last(type) { return this.sent.filter((item) => item.type === type).pop(); }
}

/** Resolves after ms, for the page's own timers. */
const wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

/** Opens a page that is connected and showing one light. */
function connected() {
  const socket = sockets[sockets.length - 1];
  socket.open();
  socket.receive(WELCOME);
  return { socket, tile: window.document.querySelector('.tile') };
}

beforeEach(() => {
  sockets = [];
  unpaired = 0;
  window = new JSDOM(html, { url: 'http://192.0.2.10:8123/flyscreen/', runScripts: 'outside-only', pretendToBeVisual: true }).window;
  window.WebSocket = FakeSocket;
  // jsdom stamps events with the time since 1970, as Chrome before 49 does, but lacks this.
  window.performance.timing = { navigationStart: Date.now() - window.performance.now() };
  window.FlyscreenApp = {
    key: () => 'secret',
    unpaired: () => { unpaired += 1; },
    device: () => JSON.stringify({ info: { webview: '44' }, readings: {} }),
  };
  window.eval(source);
});

afterEach(() => window.close());

test('script is ES5, which every Android 6 WebView can run', () => {
  acorn.parse(source, { ecmaVersion: 5 });
});

test('says hello with the key and draws the light', async () => {
  const { socket, tile } = connected();
  assert.equal(socket.url, 'ws://192.0.2.10:8123/api/flyscreen/ws');
  assert.deepEqual(socket.sent[0], { type: 'hello', protocol: 1, key: 'secret' });
  assert.equal(tile.querySelector('.name').textContent, 'Sofa');
  assert.equal(tile.querySelector('.state').textContent, 'off');
  assert.equal(window.document.getElementById('message').textContent, '');
  assert.deepEqual(socket.last('device').info, { webview: '44' });
  await wait(60);
  assert.equal(socket.last('timing').kind, 'load');
});

test('a tap shows at once, then reports both timings', async () => {
  const { socket, tile } = connected();
  tile.dispatchEvent(new window.Event('touchstart'));
  assert.ok(tile.classList.contains('is-down'));
  tile.dispatchEvent(new window.Event('touchend'));
  tile.dispatchEvent(new window.Event('mousedown'));
  tile.click();
  assert.ok(tile.classList.contains('is-on'));
  const set = socket.last('set');
  assert.deepEqual([set.entity, set.state], [LIGHT, 'on']);
  socket.receive({ type: 'state', entity: LIGHT, state: { state: 'on', brightness: 60 } });
  assert.equal(tile.querySelector('.state').textContent, '60%');
  await wait(60);
  const kinds = socket.sent.filter((item) => item.type === 'timing').map((item) => item.kind);
  assert.deepEqual(kinds.sort(), ['load', 'tap_feedback', 'tap_result']);
});

test('a failed tap goes back to the real state', () => {
  const { socket, tile } = connected();
  tile.click();
  socket.receive({ type: 'result', id: socket.last('set').id, ok: false });
  assert.ok(!tile.classList.contains('is-on'));
});

test('an unavailable light cannot be tapped', () => {
  const { socket, tile } = connected();
  socket.receive({ type: 'state', entity: LIGHT, state: { state: 'unavailable' } });
  tile.click();
  assert.equal(socket.last('set'), undefined);
});

test('reconnects after losing Home Assistant, without unpairing', async () => {
  const { socket, tile } = connected();
  socket.close();
  assert.ok(tile.disabled);
  await wait(1100);
  assert.equal(sockets.length, 2);
  sockets[1].open();
  sockets[1].receive({ type: 'error', error: 'not_ready' });
  assert.equal(unpaired, 0);
});

test('unpairs only when the key was revoked', async () => {
  sockets[0].open();
  sockets[0].receive({ type: 'error', error: 'unauthorized' });
  sockets[0].close();
  assert.equal(unpaired, 1);
  await wait(1100);
  assert.equal(sockets.length, 1);
});

test('a tap that fails after disconnecting leaves the tile disabled', () => {
  const { socket, tile } = connected();
  tile.click();
  const id = socket.last('set').id;
  socket.close();
  assert.ok(tile.disabled);
  socket.receive({ type: 'result', id, ok: false });
  assert.ok(tile.disabled);
  assert.ok(!tile.classList.contains('is-on'));
});

test('a tap that could not be sent does not distort the next timing', async () => {
  const { socket, tile } = connected();
  socket.readyState = 2;
  tile.dispatchEvent(new window.Event('mousedown'));
  tile.click();
  await wait(60);
  socket.readyState = 1;
  tile.dispatchEvent(new window.Event('mousedown'));
  await wait(60);
  assert.equal(socket.last('timing').kind, 'tap_feedback');
});
