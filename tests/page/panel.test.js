'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { afterEach, beforeEach, test } = require('node:test');
const acorn = require('acorn');
const { JSDOM } = require('jsdom');

const root = path.join(__dirname, '../../custom_components/flyscreen/frontend');
const source = fs.readFileSync(path.join(root, 'panel.js'), 'utf8');
const measureSource = fs.readFileSync(path.join(__dirname, '../../tools/measure-dashboard.js'), 'utf8');
const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8')
  .replace(/<script.*<\/script>/, '').replace(/<link.*>/, '');
const LIGHT = 'light.sofa';
const WELCOME = {
  type: 'welcome',
  layout: { version: 1, theme: 'minimal', tiles: [{ entity: LIGHT, type: 'light', name: 'Sofa' }] },
  theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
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

function boot(url = 'http://192.0.2.10:8123/flyscreen/') {
  if (window) window.close();
  sockets = [];
  unpaired = 0;
  window = new JSDOM(html, { url, runScripts: 'outside-only', pretendToBeVisual: true }).window;
  window.WebSocket = FakeSocket;
  // jsdom stamps events with the time since 1970, as Chrome before 49 does, but lacks this.
  window.performance.timing = { navigationStart: Date.now() - window.performance.now() };
  window.FlyscreenApp = {
    key: () => 'secret',
    unpaired: () => { unpaired += 1; },
    device: () => JSON.stringify({ info: { webview: '106' }, readings: {} }),
  };
  window.eval(source);
}

/** Opens a page that is connected and showing the provided welcome payload. */
function connected(welcome = WELCOME) {
  const socket = sockets[sockets.length - 1];
  socket.open();
  socket.receive(welcome);
  return { socket, tile: window.document.querySelector('.tile') };
}

beforeEach(() => boot());
afterEach(() => window.close());

test('scripts are ES5, which every Android 6 WebView can run', () => {
  acorn.parse(source, { ecmaVersion: 5 });
  acorn.parse(measureSource, { ecmaVersion: 5 });
});

test('says hello with the key and draws the light with drawer status', async () => {
  const { socket, tile } = connected();
  assert.equal(socket.url, 'ws://192.0.2.10:8123/api/flyscreen/ws');
  assert.deepEqual(socket.sent[0], { type: 'hello', protocol: 1, key: 'secret' });
  assert.equal(tile.querySelector('.name').textContent, 'Sofa');
  assert.equal(tile.querySelector('.state').textContent, 'off');
  assert.ok(window.document.body.classList.contains('theme-minimal'));
  assert.ok(window.document.getElementById('drawer-status').classList.contains('is-connected'));
  assert.equal(window.document.getElementById('drawer-status-text').textContent, 'Connected');
  assert.equal(window.document.getElementById('message').textContent, '');
  assert.deepEqual(socket.last('device').info, { webview: '106' });
  await wait(60);
  const load = socket.last('timing');
  assert.equal(load.kind, 'load');
  assert.equal(load.theme, 'minimal');
  assert.equal(load.layout_version, 1);
});

test('drawer opens on right-edge swipe, keeps theme in URL and closes on scrim', () => {
  connected();
  const drawer = window.document.getElementById('drawer');
  const start = new window.Event('touchstart');
  start.touches = [{ clientX: window.innerWidth - 10, clientY: 200 }];
  const move = new window.Event('touchmove');
  move.touches = [{ clientX: window.innerWidth - 80, clientY: 205 }];
  window.document.dispatchEvent(start);
  window.document.dispatchEvent(move);
  assert.ok(drawer.classList.contains('is-open'));
  window.document.getElementById('theme-comic-btn').click();
  assert.ok(window.document.body.classList.contains('theme-comic'));
  assert.equal(window.location.search, '?theme=comic');
  assert.ok(window.document.getElementById('drawer-meta').textContent.includes('comic'));
  window.document.getElementById('drawer-scrim').click();
  assert.ok(!drawer.classList.contains('is-open'));
});

test('renders all six tile types in comic theme and sends typed commands', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 2,
      theme: 'comic',
      tiles: [
        { entity: LIGHT, type: 'light', name: 'Sofa' },
        { entity: 'switch.coffee', type: 'switch', name: 'Coffee' },
        { entity: 'scene.movie', type: 'scene', name: 'Movie' },
        { entity: 'climate.room', type: 'climate', name: 'Room', step: 0.5, span: 2 },
        { entity: 'sensor.temp', type: 'sensor', name: 'Temp' },
        { entity: 'cover.blinds', type: 'cover', name: 'Blinds', span: 2 },
      ],
    },
    theme: { id: 'comic', name: 'Comic', version: 1 },
    states: {
      [LIGHT]: { state: 'off' },
      'switch.coffee': { state: 'on' },
      'scene.movie': { state: 'ready' },
      'climate.room': { state: 'heat', current_temperature: 21.0, temperature: 22.0 },
      'sensor.temp': { state: '21.5', unit: '°C' },
      'cover.blinds': { state: 'open', position: 60 },
    },
  });
  assert.ok(window.document.body.classList.contains('theme-comic'));
  assert.equal(window.document.querySelectorAll('.tile').length, 6);
  assert.equal(window.document.querySelector('.tile-sensor .state').textContent, '21.5 °C');
  assert.equal(window.document.querySelector('.tile-climate .state').textContent, '22.0°');
  assert.equal(window.document.querySelector('.tile-cover .state').textContent, 'open 60%');

  window.document.querySelector('.tile-scene').click();
  assert.equal(socket.last('set').action, 'turn_on');
  assert.equal(socket.last('set').entity, 'scene.movie');
  socket.receive({ type: 'result', id: socket.last('set').id, ok: true });

  const climateBtns = window.document.querySelectorAll('.tile-climate .ctrl');
  climateBtns[1].click();
  assert.equal(socket.last('set').action, 'set_temperature');
  assert.equal(socket.last('set').temperature, 22.5);
  // An unrelated HVAC update without the target temperature must not confirm early.
  socket.receive({ type: 'state', entity: 'climate.room', state: { state: 'heat', temperature: 22.0 } });
  assert.equal(window.document.querySelector('.tile-climate .state').textContent, '22.0°');

  const coverBtns = window.document.querySelectorAll('.tile-cover .ctrl');
  coverBtns[2].click();
  assert.equal(socket.last('set').action, 'close_cover');
});

test('climate confirms tap_result only when target temperature matches', async () => {
  const { socket } = connected({
    type: 'welcome',
    layout: { version: 1, theme: 'minimal', tiles: [{ entity: 'climate.room', type: 'climate', name: 'Room' }] },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: { 'climate.room': { state: 'heat', current_temperature: 21.0, temperature: 22.0 } },
  });
  window.document.querySelectorAll('.tile-climate .ctrl')[1].click();
  socket.receive({ type: 'state', entity: 'climate.room', state: { state: 'heat', temperature: 22.0 } });
  await wait(60);
  assert.equal(socket.sent.filter((item) => item.type === 'timing' && item.kind === 'tap_result').length, 0);
  socket.receive({ type: 'state', entity: 'climate.room', state: { state: 'heat', temperature: 22.5 } });
  await wait(60);
  assert.equal(socket.sent.filter((item) => item.type === 'timing' && item.kind === 'tap_result').length, 1);
});

test('scene records tap_result on ok result message', async () => {
  const { socket } = connected({
    type: 'welcome',
    layout: { version: 1, theme: 'minimal', tiles: [{ entity: 'scene.movie', type: 'scene', name: 'Movie' }] },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: { 'scene.movie': { state: 'ready' } },
  });
  window.document.querySelector('.tile-scene').click();
  socket.receive({ type: 'result', id: socket.last('set').id, ok: true });
  await wait(60);
  assert.equal(socket.sent.filter((item) => item.type === 'timing' && item.kind === 'tap_result').length, 1);
});

test('query param can override theme for side-by-side testing', () => {
  boot('http://192.0.2.10:8123/flyscreen/?theme=comic');
  connected();
  assert.ok(window.document.body.classList.contains('theme-comic'));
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

test('reconnects after losing Home Assistant and reports reconnect timing', async () => {
  const { socket, tile } = connected();
  socket.close();
  assert.ok(tile.disabled);
  assert.ok(window.document.getElementById('drawer-status').classList.contains('is-connecting'));
  await wait(1100);
  assert.equal(sockets.length, 2);
  sockets[1].open();
  sockets[1].receive({ type: 'error', error: 'not_ready' });
  assert.equal(unpaired, 0);
  sockets[1].receive(WELCOME);
  await wait(60);
  assert.equal(sockets[1].last('timing').kind, 'reconnect');
});

test('unpairs only when the key was revoked', async () => {
  sockets[0].open();
  sockets[0].receive({ type: 'error', error: 'unauthorized' });
  sockets[0].close();
  assert.equal(unpaired, 1);
  assert.ok(window.document.getElementById('drawer-status').classList.contains('is-error'));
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

test('handles live settings, shortcut button and wake messages from Home Assistant', () => {
  let woke = 0;
  let openedShortcut = 0;
  let receivedSettings = null;
  window.FlyscreenApp.wake = () => { woke += 1; };
  window.FlyscreenApp.openShortcut = () => { openedShortcut += 1; return true; };
  window.FlyscreenApp.settings = (raw) => { receivedSettings = JSON.parse(raw); };
  const { socket } = connected();
  const shortcutBtn = window.document.getElementById('drawer-shortcut');
  assert.equal(shortcutBtn.hidden, true);
  socket.receive({
    type: 'settings',
    settings: { theme: 'comic', brightness: 50, shortcut_package: 'com.example.music' },
  });
  assert.ok(window.document.body.classList.contains('theme-comic'));
  assert.equal(shortcutBtn.hidden, false);
  shortcutBtn.click();
  assert.equal(openedShortcut, 1);
  assert.deepEqual(receivedSettings, { theme: 'comic', brightness: 50, shortcut_package: 'com.example.music' });
  socket.receive({ type: 'wake' });
  assert.equal(woke, 1);
});

test('preview mode draws live data from parent and ignores taps', () => {
  boot('http://192.0.2.10:8123/flyscreen/?preview=1');
  assert.equal(sockets.length, 0);
  const event = new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    data: {
      type: 'flyscreen-preview',
      layout: WELCOME.layout,
      theme: WELCOME.theme,
      settings: { theme: 'comic' },
      page_version: '0.3.0',
      states: WELCOME.states,
    },
  });
  window.dispatchEvent(event);
  assert.ok(window.document.body.classList.contains('theme-comic'));
  const tile = window.document.querySelector('.tile');
  tile.click();
  assert.ok(!tile.classList.contains('is-on'));
  assert.equal(sockets.length, 0);
});

test('interactive dashboard mode forwards commands to parent and handles results', () => {
  boot('http://192.0.2.10:8123/flyscreen/?preview=1');
  const posted = [];
  const fakeParent = {
    postMessage(data, origin) {
      posted.push({ data, origin });
    },
  };
  Object.defineProperty(window, 'parent', { value: fakeParent, configurable: true });

  window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    data: {
      type: 'flyscreen-preview',
      interactive: true,
      layout: WELCOME.layout,
      theme: WELCOME.theme,
      settings: { theme: 'minimal' },
      page_version: '0.3.0',
      states: WELCOME.states,
    },
  }));
  const tile = window.document.querySelector('.tile');
  tile.click();
  assert.equal(posted.length, 1);
  assert.equal(posted[0].origin, 'http://192.0.2.10:8123');
  assert.equal(posted[0].data.type, 'flyscreen-command');
  assert.equal(posted[0].data.payload.entity, 'light.sofa');
  assert.equal(posted[0].data.payload.state, 'on');
  assert.ok(tile.classList.contains('is-on'));

  // Parent failure rolls tile back.
  window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    source: fakeParent,
    data: { type: 'flyscreen-result', id: posted[0].data.payload.id, ok: false },
  }));
  assert.ok(!tile.classList.contains('is-on'));

  // Switching back to non-interactive disables taps again.
  window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    data: {
      type: 'flyscreen-preview',
      interactive: false,
      layout: WELCOME.layout,
      theme: WELCOME.theme,
      settings: { theme: 'minimal' },
      page_version: '0.3.0',
      states: WELCOME.states,
    },
  }));
  window.document.querySelector('.tile').click();
  assert.equal(posted.length, 1);
});

test('appearance settings update color mode, season and effects classes', () => {
  boot();
  const socket = sockets[0];
  socket.open();
  socket.receive(WELCOME);
  socket.receive({
    type: 'settings',
    settings: {
      theme: 'comic',
      color_mode: 'auto',
      effective_color_mode: 'light',
      season: 'auto',
      effective_season: 'xmas',
      effects: 'off',
    },
  });
  assert.ok(window.document.body.classList.contains('theme-comic'));
  assert.ok(window.document.body.classList.contains('mode-light'));
  assert.ok(window.document.body.classList.contains('season-xmas'));
  assert.ok(window.document.body.classList.contains('effects-off'));

  // Missing effective_* leaves current resolved mode/season intact rather than flashing.
  socket.receive({
    type: 'settings',
    settings: { theme: 'minimal', color_mode: 'auto', season: 'auto' },
  });
  assert.ok(window.document.body.classList.contains('theme-minimal'));
  assert.ok(window.document.body.classList.contains('mode-light'));
  assert.ok(window.document.body.classList.contains('season-xmas'));
  assert.ok(window.document.body.classList.contains('effects-off'));
});
