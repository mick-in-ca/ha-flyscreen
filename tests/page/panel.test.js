'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { afterEach, beforeEach, test } = require('node:test');
const acorn = require('acorn');
const { JSDOM } = require('jsdom');

const root = path.join(__dirname, '../../custom_components/flyscreen/frontend');
const iconsSource = fs.readFileSync(path.join(root, 'icons.js'), 'utf8');
const source = fs.readFileSync(path.join(root, 'panel.js'), 'utf8');
const cssSource = fs.readFileSync(path.join(root, 'panel.css'), 'utf8');
const measureSource = fs.readFileSync(path.join(__dirname, '../../tools/measure-dashboard.js'), 'utf8');
const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8')
  .replace(/<script[^>]*><\/script>/g, '').replace(/<link.*>/, '');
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
  window.eval(iconsSource);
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

test('every shared widget class is styled plain and by both built-in themes', () => {
  ['fs-card', 'fs-title', 'fs-heading', 'fs-btn', 'fs-badge', 'fs-muted', 'fs-bar', 'fs-bar-fill'].forEach((name) => {
    assert.match(cssSource, new RegExp('^\\.' + name + ' \\{', 'm'), name + ' base');
  });
  ['fs-card', 'fs-heading', 'fs-btn', 'fs-badge', 'fs-bar', 'fs-bar-fill'].forEach((name) => {
    ['comic', 'minimal'].forEach((theme) => {
      assert.match(cssSource, new RegExp('body\\.theme-' + theme + ' \\.' + name + '[\\s,{]'), theme + ' ' + name);
    });
  });
});

test('scripts are ES5, which every Android 6 WebView can run', () => {
  acorn.parse(iconsSource, { ecmaVersion: 5 });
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
      'sensor.temp': { state: '21.5000244140625', unit: '°C' },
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

test('long sensor readings are shortened without hiding small ones', () => {
  connected({
    ...WELCOME,
    layout: { tiles: [{ entity: 'sensor.energy', type: 'sensor', name: 'Energy' }] },
    states: { 'sensor.energy': { state: '0.0040000001', unit: 'kWh' } },
  });

  assert.equal(window.document.querySelector('.tile-sensor .state').textContent, '0.004 kWh');
});

test('a cover chip shows open or closed with its icon, not words', () => {
  const spec = { entity: 'cover.study', type: 'cover', name: 'Study' };
  const { socket } = connected({
    ...WELCOME,
    layout: { tiles: [spec], views: [{ sections: [{ groups: [{ layout: 'chips', items: [spec] }] }] }] },
    states: { 'cover.study': { state: 'open', position: 100 } },
  });
  const icon = () => window.document.querySelector('.chip-icon').innerHTML;
  const open = icon();

  assert.equal(window.document.querySelector('.chip-state').textContent, '');
  socket.receive({ type: 'state', entity: 'cover.study', state: { state: 'closed', position: 0 } });
  assert.notEqual(icon(), open);
});

test('covers keep their words wherever the icon cannot show the state', () => {
  const blind = { entity: 'cover.study', type: 'cover', name: 'Study' };
  const door = { entity: 'cover.door', type: 'cover', name: 'Door', icon: 'mdi:garage' };
  const dead = { entity: 'cover.dead', type: 'cover', name: 'Dead' };
  const tile = { entity: 'cover.hall', type: 'cover', name: 'Hall' };
  connected({
    ...WELCOME,
    layout: {
      tiles: [blind, door, dead, tile],
      views: [{ sections: [{ groups: [{ layout: 'chips', items: [blind, door, dead] }, { items: [tile] }] }] }],
    },
    states: {
      'cover.study': { state: 'open' },
      'cover.door': { state: 'open' },
      'cover.dead': { state: 'unavailable' },
      'cover.hall': { state: 'open', position: 100 },
    },
  });
  const page = window.document;
  const words = (entity) => page.querySelector(`[data-entity="${entity}"] .state`).textContent;
  const raised = page.querySelector('[data-entity="cover.study"] svg').innerHTML;

  assert.equal(words('cover.door'), 'open');
  assert.equal(words('cover.dead'), 'unavailable');
  assert.equal(words('cover.hall'), 'open 100%');
  assert.equal(page.querySelector('[data-entity="cover.hall"] svg').innerHTML, raised);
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
      // View reports are covered by their own test.
      if (data.type !== 'flyscreen-view') posted.push({ data, origin });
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

test('panel.css stays within the Chrome 44 WebView baseline', () => {
  assert.doesNotMatch(cssSource, /display\s*:\s*grid\b/i);
  assert.doesNotMatch(cssSource, /(?:^|[\s;{])(?:row-|column-)?gap\s*:/i);
  assert.doesNotMatch(cssSource, /position\s*:\s*sticky\b/i);
  assert.doesNotMatch(cssSource, /\bvar\s*\(/i);
  assert.doesNotMatch(cssSource, /(?:^|[\s;{])inset\s*:/i);
});

test('renders multi-view grouped sections, switches tabs in place, and preserves active view across welcome updates', () => {
  const multiViewWelcome = {
    type: 'welcome',
    layout: {
      version: 3,
      theme: 'comic',
      tiles: [
        { entity: 'switch.alarm', type: 'switch', name: 'Alarm' },
        { entity: LIGHT, type: 'light', name: 'Sofa' },
        { entity: 'climate.room', type: 'climate', name: 'Room', span: 2 },
        { entity: 'sensor.temp', type: 'sensor', name: 'Temp' },
      ],
      views: [
        {
          path: 'home',
          title: 'Home',
          max_columns: 3,
          sections: [
            {
              title: '',
              groups: [
                {
                  heading: 'Security',
                  items: [{ entity: 'switch.alarm', type: 'switch', name: 'Alarm', span: 1 }],
                },
                {
                  heading: 'Living Room',
                  items: [
                    { entity: LIGHT, type: 'light', name: 'Sofa', span: 1 },
                    { entity: 'climate.room', type: 'climate', name: 'Room', span: 2 },
                  ],
                },
              ],
            },
          ],
        },
        {
          path: 'climate',
          title: 'Climate',
          max_columns: 8,
          sections: [
            {
              title: '',
              groups: [
                {
                  heading: 'Sensors',
                  items: [{ entity: 'sensor.temp', type: 'sensor', name: 'Temp', span: 1 }],
                },
              ],
            },
          ],
        },
      ],
    },
    theme: { id: 'comic', name: 'Comic', version: 1 },
    states: {
      'switch.alarm': { state: 'on' },
      [LIGHT]: { state: 'off' },
      'climate.room': { state: 'heat', current_temperature: 21.0, temperature: 22.0 },
      'sensor.temp': { state: '21.5000244140625', unit: '°C' },
    },
  };

  const { socket } = connected(multiViewWelcome);
  const doc = window.document;
  const pages = doc.querySelectorAll('.view-page');
  assert.equal(pages.length, 2);
  assert.ok(pages[0].classList.contains('cols-3'));
  assert.ok(pages[1].classList.contains('cols-4')); // clamped from 8 -> 4
  assert.equal(pages[0].hidden, false);
  assert.equal(pages[1].hidden, true);

  // Single section containing two headings and a wide tile slot.
  assert.equal(pages[0].querySelectorAll('.section-col').length, 1);
  const headings = Array.from(pages[0].querySelectorAll('.section-heading')).map((el) => el.textContent);
  assert.deepEqual(headings, ['Security', 'Living Room']);
  assert.equal(pages[0].querySelectorAll('.tile-slot.is-wide').length, 1);
  assert.equal(pages[0].querySelector('.tile-slot.is-wide .name').textContent, 'Room');

  // Bottom view nav shown for multi-view layout.
  const nav = doc.getElementById('view-nav');
  assert.equal(nav.hidden, false);
  assert.ok(doc.body.classList.contains('has-view-nav'));
  const navBtns = nav.querySelectorAll('.view-nav-btn');
  assert.equal(navBtns.length, 2);
  assert.equal(navBtns[0].textContent, 'Home');
  assert.equal(navBtns[1].textContent, 'Climate');
  assert.ok(navBtns[0].classList.contains('is-active'));
  assert.equal(navBtns[0].getAttribute('aria-current'), 'page');
  assert.equal(navBtns[1].getAttribute('aria-current'), null);

  // Tapping second tab switches in place without rebuilding DOM.
  const firstPageNode = pages[0];
  navBtns[1].click();
  assert.equal(doc.querySelectorAll('.view-page')[0], firstPageNode);
  assert.equal(pages[0].hidden, true);
  assert.equal(pages[1].hidden, false);
  assert.ok(!navBtns[0].classList.contains('is-active'));
  assert.ok(navBtns[1].classList.contains('is-active'));
  assert.equal(navBtns[1].getAttribute('aria-current'), 'page');

  // Subsequent welcome update preserves the selected view by path even when views reorder.
  const reorderedWelcome = {
    ...multiViewWelcome,
    layout: {
      ...multiViewWelcome.layout,
      views: [multiViewWelcome.layout.views[1], multiViewWelcome.layout.views[0]],
    },
  };
  socket.receive(reorderedWelcome);
  const updatedPages = doc.querySelectorAll('.view-page');
  const updatedBtns = doc.querySelectorAll('.view-nav-btn');
  assert.equal(updatedBtns[0].textContent, 'Climate');
  assert.ok(updatedBtns[0].classList.contains('is-active'));
  assert.equal(updatedPages[0].hidden, false);
  assert.equal(updatedPages[1].hidden, true);

  // Theme switch keeps has-view-nav class intact on body.
  socket.receive({ type: 'settings', settings: { theme: 'minimal' } });
  assert.ok(doc.body.classList.contains('theme-minimal'));
  assert.ok(doc.body.classList.contains('has-view-nav'));
});

test('single-view layout renders grouped section and hides bottom view nav', () => {
  connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [{ entity: LIGHT, type: 'light', name: 'Sofa' }],
      views: [
        {
          path: 'home',
          title: 'Home',
          sections: [
            {
              title: '',
              groups: [
                {
                  heading: 'Lights',
                  items: [null, { entity: LIGHT, type: 'light', name: 'Sofa', span: 1 }],
                },
              ],
            },
          ],
        },
      ],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: { [LIGHT]: { state: 'off' } },
  });

  const doc = window.document;
  const page = doc.querySelector('.view-page');
  assert.ok(page);
  assert.ok(page.classList.contains('cols-2')); // default when max_columns omitted
  assert.equal(page.hidden, false);
  assert.equal(doc.getElementById('view-nav').hidden, true);
  assert.ok(!doc.body.classList.contains('has-view-nav'));
});

test('duplicate entity in two views updates both DOM tiles in place on state change and disconnect', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [{ entity: LIGHT, type: 'light', name: 'Sofa' }],
      views: [
        {
          path: 'home',
          title: 'Home',
          sections: [
            {
              title: '',
              groups: [{ heading: 'Main', items: [{ entity: LIGHT, type: 'light', name: 'Sofa', span: 1 }] }],
            },
          ],
        },
        {
          path: 'lights',
          title: 'Lights',
          sections: [
            {
              title: '',
              groups: [{ heading: 'All Lights', items: [{ entity: LIGHT, type: 'light', name: 'Sofa', span: 1 }] }],
            },
          ],
        },
      ],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: { [LIGHT]: { state: 'off' } },
  });

  const bothTiles = window.document.querySelectorAll('.tile-light');
  assert.equal(bothTiles.length, 2);
  assert.equal(bothTiles[0].querySelector('.state').textContent, 'off');
  assert.equal(bothTiles[1].querySelector('.state').textContent, 'off');

  socket.receive({ type: 'state', entity: LIGHT, state: { state: 'on', brightness: 75 } });
  // Same DOM nodes updated in place.
  const afterState = window.document.querySelectorAll('.tile-light');
  assert.equal(afterState[0], bothTiles[0]);
  assert.equal(afterState[1], bothTiles[1]);
  assert.equal(bothTiles[0].querySelector('.state').textContent, '75%');
  assert.equal(bothTiles[1].querySelector('.state').textContent, '75%');
  assert.ok(bothTiles[0].classList.contains('is-on'));
  assert.ok(bothTiles[1].classList.contains('is-on'));

  socket.close();
  assert.equal(bothTiles[0].disabled, true);
  assert.equal(bothTiles[1].disabled, true);
});

test('screen_conditions hides and shows tile slots and empty sections on render and resize', () => {
  let isWideScreen = false;
  window.matchMedia = (query) => {
    if (query === '(min-width: 900px)') return { matches: isWideScreen };
    if (query === 'bad-throws') throw new Error('invalid query');
    return { matches: true };
  };

  connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [
        { entity: LIGHT, type: 'light', name: 'Sofa' },
        { entity: 'sensor.temp', type: 'sensor', name: 'Temp' },
        { entity: 'switch.desk', type: 'switch', name: 'Desk' },
      ],
      views: [
        {
          path: 'home',
          title: 'Home',
          sections: [
            {
              title: '',
              groups: [
                {
                  heading: 'Desktop Only',
                  items: [
                    {
                      entity: 'sensor.temp',
                      type: 'sensor',
                      name: 'Temp',
                      span: 1,
                      screen_conditions: [{ condition: 'screen', media_query: '(min-width: 900px)' }],
                    },
                  ],
                },
              ],
            },
            {
              title: '',
              groups: [
                {
                  heading: 'Always Shown',
                  items: [
                    { entity: LIGHT, type: 'light', name: 'Sofa', span: 1 },
                    {
                      entity: 'switch.desk',
                      type: 'switch',
                      name: 'Desk',
                      span: 1,
                      screen_conditions: [{ condition: 'screen', media_query: 'bad-throws' }],
                    },
                  ],
                },
              ],
            },
          ],
        },
      ],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: {
      [LIGHT]: { state: 'off' },
      'sensor.temp': { state: '21.5000244140625', unit: '°C' },
      'switch.desk': { state: 'on' },
    },
  });

  const sections = window.document.querySelectorAll('.section-col');
  const slots = window.document.querySelectorAll('.tile-slot');
  assert.equal(slots[0].hidden, true);
  assert.equal(sections[0].hidden, true);
  assert.equal(slots[1].hidden, false);
  // Throwing/invalid matchMedia query leaves item visible.
  assert.equal(slots[2].hidden, false);
  assert.equal(sections[1].hidden, false);

  // Resizing to wide viewport reveals the conditioned slot and its section.
  isWideScreen = true;
  window.dispatchEvent(new window.Event('resize'));
  assert.equal(slots[0].hidden, false);
  assert.equal(sections[0].hidden, false);

  // Resizing back hides them again.
  isWideScreen = false;
  window.dispatchEvent(new window.Event('resize'));
  assert.equal(slots[0].hidden, true);
  assert.equal(sections[0].hidden, true);
});

test('renders all five new domains and sends typed commands', async () => {
  const futureIso = new Date(Date.now() + 95000).toISOString();
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [
        { entity: 'input_boolean.guest', type: 'input_boolean', name: 'Guest' },
        { entity: 'binary_sensor.door', type: 'binary_sensor', name: 'Front Door' },
        { entity: 'script.goodnight', type: 'script', name: 'Goodnight' },
        { entity: 'input_number.target', type: 'input_number', name: 'Target' },
        { entity: 'timer.tea', type: 'timer', name: 'Tea' },
      ],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: {
      'input_boolean.guest': { state: 'off' },
      'binary_sensor.door': { state: 'on', device_class: 'door' },
      'script.goodnight': { state: 'ready' },
      'input_number.target': { state: '21', value: 21, min: 20, max: 22, step: 0.6, unit: '°C' },
      'timer.tea': { state: 'idle', duration: '0:05:00' },
    },
  });

  const doc = window.document;

  // input_boolean: toggles like switch
  const ibTile = doc.querySelector('.tile-input_boolean');
  assert.equal(ibTile.tagName, 'BUTTON');
  assert.ok(!ibTile.classList.contains('is-on'));
  ibTile.click();
  assert.ok(ibTile.classList.contains('is-on'));
  assert.equal(socket.last('set').entity, 'input_boolean.guest');
  assert.equal(socket.last('set').state, 'on');

  // binary_sensor: read-only div, toggles .is-on
  const bsTile = doc.querySelector('.tile-binary_sensor');
  assert.equal(bsTile.tagName, 'DIV');
  assert.ok(bsTile.classList.contains('is-on'));
  assert.equal(bsTile.querySelector('.state').textContent, 'on');
  const setCountBeforeBs = socket.sent.filter((m) => m.type === 'set').length;
  bsTile.click();
  assert.equal(socket.sent.filter((m) => m.type === 'set').length, setCountBeforeBs);
  socket.receive({ type: 'state', entity: 'binary_sensor.door', state: { state: 'off', device_class: 'door' } });
  assert.ok(!bsTile.classList.contains('is-on'));

  // script: button like scene, sends turn_on and records tap_result on ok result
  const scriptTile = doc.querySelector('.tile-script');
  assert.equal(scriptTile.tagName, 'BUTTON');
  assert.equal(scriptTile.querySelector('.state').textContent, 'Tap');
  scriptTile.click();
  assert.equal(scriptTile.querySelector('.state').textContent, 'Activated');
  assert.equal(socket.last('set').entity, 'script.goodnight');
  assert.equal(socket.last('set').action, 'turn_on');
  socket.receive({ type: 'result', id: socket.last('set').id, ok: true });
  await wait(60);
  assert.equal(socket.sent.filter((m) => m.type === 'timing' && m.kind === 'tap_result').length, 1);

  // input_number: displays value + unit, clamps +/- to [min, max], rolls back on failure
  const numTile = doc.querySelector('.tile-input_number');
  assert.equal(numTile.tagName, 'DIV');
  assert.equal(numTile.querySelector('.state').textContent, '21 °C');
  const numBtns = numTile.querySelectorAll('.ctrl');
  numBtns[1].click(); // 21 + 0.6 = 21.6
  assert.equal(socket.last('set').action, 'set_value');
  assert.equal(socket.last('set').value, 21.6);
  assert.equal(numTile.querySelector('.state').textContent, '21.6 °C');
  numBtns[1].click(); // 21.6 + 0.6 = 22.2 -> clamped to 22
  assert.equal(socket.last('set').value, 22);
  assert.equal(numTile.querySelector('.state').textContent, '22 °C');
  socket.receive({ type: 'result', id: socket.last('set').id, ok: false });
  assert.equal(numTile.querySelector('.state').textContent, '21 °C');
  numBtns[0].click(); // 21 - 0.6 = 20.4
  assert.equal(socket.last('set').value, 20.4);
  numBtns[0].click(); // 20.4 - 0.6 = 19.8 -> clamped to 20
  assert.equal(socket.last('set').value, 20);

  // timer: start from idle, countdown formatting from finishes_at (MM:SS and H:MM:SS), cancel when active
  const timerTile = doc.querySelector('.tile-timer');
  assert.equal(timerTile.tagName, 'BUTTON');
  assert.equal(timerTile.querySelector('.state').textContent, '0:05:00');
  assert.ok(!timerTile.classList.contains('is-on'));
  timerTile.click();
  assert.equal(socket.last('set').entity, 'timer.tea');
  assert.equal(socket.last('set').action, 'start');
  assert.ok(timerTile.classList.contains('is-on'));

  socket.receive({
    type: 'state',
    entity: 'timer.tea',
    state: { state: 'active', finishes_at: futureIso, duration: '0:05:00' },
  });
  const initialCountdown = timerTile.querySelector('.state').textContent;
  assert.match(initialCountdown, /^01:3[0-6]$/);
  assert.equal(timerTile.querySelector('.sub').textContent, 'Tap to cancel');

  // Verify live 1s countdown updates textContent in place on the same DOM node.
  const tileNodeBeforeTick = timerTile;
  await wait(1150);
  assert.equal(doc.querySelector('.tile-timer'), tileNodeBeforeTick);
  assert.notEqual(timerTile.querySelector('.state').textContent, initialCountdown);

  // Hour-plus timer formats as H:MM:SS.
  const longIso = new Date(Date.now() + 3665000).toISOString();
  socket.receive({
    type: 'state',
    entity: 'timer.tea',
    state: { state: 'active', finishes_at: longIso, duration: '1:05:00' },
  });
  assert.match(timerTile.querySelector('.state').textContent, /^1:01:0[0-6]$/);

  // Tapping active timer sends cancel and returns to idle.
  timerTile.click();
  assert.equal(socket.last('set').entity, 'timer.tea');
  assert.equal(socket.last('set').action, 'cancel');
  assert.ok(!timerTile.classList.contains('is-on'));

  // Paused timer displays remaining time.
  socket.receive({
    type: 'state',
    entity: 'timer.tea',
    state: { state: 'paused', remaining: '0:02:15', duration: '0:05:00' },
  });
  assert.equal(timerTile.querySelector('.state').textContent, '0:02:15');
});

test('double-tap confirm arms on first tap, executes on second tap, disarms siblings and auto-disarms', () => {
  const scheduled = [];
  const origSetTimeout = window.setTimeout;
  window.setTimeout = (fn, ms) => {
    const handle = origSetTimeout(fn, ms);
    if (ms === 4000) scheduled.push(fn);
    return handle;
  };

  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [
        { entity: 'switch.boiler', type: 'switch', name: 'Boiler', confirm: true },
        {
          entity: 'script.alarm',
          type: 'script',
          name: 'Alarm',
          tap_action: { action: 'perform-action', confirmation: true },
        },
        { entity: 'cover.garage', type: 'cover', name: 'Garage', confirm: true },
      ],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: {
      'switch.boiler': { state: 'off' },
      'script.alarm': { state: 'ready' },
      'cover.garage': { state: 'closed' },
    },
  });

  const doc = window.document;
  const boiler = doc.querySelector('.tile-switch');
  const alarm = doc.querySelector('.tile-script');
  const garage = doc.querySelector('.tile-cover');

  // First tap arms without sending any command.
  boiler.click();
  assert.ok(boiler.classList.contains('is-armed'));
  assert.equal(boiler.querySelector('.tile-confirm-badge').hidden, false);
  assert.equal(boiler.querySelector('.tile-confirm-badge').textContent, 'Tap again');
  assert.equal(socket.last('set'), undefined);

  // Arming a second tile disarms the first.
  alarm.click();
  assert.ok(!boiler.classList.contains('is-armed'));
  assert.equal(boiler.querySelector('.tile-confirm-badge').hidden, true);
  assert.ok(alarm.classList.contains('is-armed'));
  assert.equal(socket.last('set'), undefined);

  // Auto-disarm timer disarms cleanly after ARM_MS.
  assert.ok(scheduled.length >= 2);
  scheduled[scheduled.length - 1]();
  assert.ok(!alarm.classList.contains('is-armed'));
  assert.equal(socket.last('set'), undefined);

  // First tap + second tap on boiler executes command and disarms.
  boiler.click();
  assert.ok(boiler.classList.contains('is-armed'));
  boiler.click();
  assert.ok(!boiler.classList.contains('is-armed'));
  assert.equal(boiler.querySelector('.tile-confirm-badge').hidden, true);
  assert.equal(socket.last('set').entity, 'switch.boiler');
  assert.equal(socket.last('set').state, 'on');

  // Cover with confirm: true requires double-tap on Open/Close; Stop runs immediately.
  const coverBtns = garage.querySelectorAll('.ctrl');
  const setsBefore = socket.sent.filter((m) => m.type === 'set').length;
  coverBtns[0].click(); // Open first tap -> arms
  assert.ok(garage.classList.contains('is-armed'));
  assert.equal(socket.sent.filter((m) => m.type === 'set').length, setsBefore);
  coverBtns[2].click(); // Close while armed for Open -> switches arm to Close, still no send
  assert.ok(garage.classList.contains('is-armed'));
  assert.equal(socket.sent.filter((m) => m.type === 'set').length, setsBefore);
  coverBtns[2].click(); // Close second tap -> sends close_cover
  assert.ok(!garage.classList.contains('is-armed'));
  assert.equal(socket.last('set').action, 'close_cover');

  coverBtns[1].click(); // Stop runs immediately without double-tap
  assert.equal(socket.last('set').action, 'stop_cover');

  // Welcome re-render clears armed state.
  boiler.click();
  assert.ok(boiler.classList.contains('is-armed'));
  socket.receive({
    type: 'welcome',
    layout: { version: 2, theme: 'minimal', tiles: [{ entity: 'switch.boiler', type: 'switch', confirm: true }] },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: { 'switch.boiler': { state: 'on' } },
  });
  assert.ok(!doc.querySelector('.tile-switch').classList.contains('is-armed'));
});

test('brightness slider popup works for dimmable lights while preserving 1-tap toggle', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [
        { entity: 'light.dimmer', type: 'light', name: 'Dimmer' },
        { entity: 'light.relay', type: 'light', name: 'Relay' },
      ],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: {
      'light.dimmer': { state: 'off', dimmable: true },
      'light.relay': { state: 'off' },
    },
  });

  const doc = window.document;
  const lightTiles = doc.querySelectorAll('.tile-light');
  const dimmerTile = lightTiles[0];
  const relayTile = lightTiles[1];
  const dimmerBtn = dimmerTile.querySelector('.tile-dim-btn');
  const relayBtn = relayTile.querySelector('.tile-dim-btn');

  // Dimmable light shows Dim button while off; non-dimmable light hides it.
  assert.equal(dimmerBtn.hidden, false);
  assert.equal(dimmerBtn.textContent, 'Dim');
  assert.equal(relayBtn.hidden, true);

  // Main tile click still toggles immediately without opening popup.
  dimmerTile.click();
  assert.equal(socket.last('set').entity, 'light.dimmer');
  assert.equal(socket.last('set').state, 'on');
  assert.equal(doc.querySelector('.pop-bg'), null);

  socket.receive({ type: 'state', entity: 'light.dimmer', state: { state: 'on', brightness: 60, dimmable: true } });
  assert.equal(dimmerBtn.textContent, '60%');

  // Clicking brightness button opens modal appended to document.body (outside #tiles) without toggling light.
  const setCountBeforePopup = socket.sent.filter((m) => m.type === 'set').length;
  dimmerBtn.click();
  assert.equal(socket.sent.filter((m) => m.type === 'set').length, setCountBeforePopup);
  const popBg = doc.querySelector('.pop-bg');
  assert.ok(popBg);
  assert.equal(popBg.parentNode, doc.body);
  assert.equal(doc.getElementById('tiles').contains(popBg), false);
  assert.equal(popBg.querySelector('.pop-title').textContent, 'Dimmer');
  assert.equal(popBg.querySelector('.pop-value').textContent, '60%');

  // Live state and welcome updates do not close the popup.
  socket.receive({ type: 'state', entity: 'light.dimmer', state: { state: 'on', brightness: 70, dimmable: true } });
  assert.equal(doc.querySelector('.pop-bg'), popBg);
  assert.equal(popBg.querySelector('.pop-value').textContent, '70%');
  socket.receive({
    type: 'welcome',
    layout: {
      version: 2,
      theme: 'minimal',
      tiles: [
        { entity: 'light.dimmer', type: 'light', name: 'Dimmer' },
        { entity: 'light.relay', type: 'light', name: 'Relay' },
      ],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: {
      'light.dimmer': { state: 'on', brightness: 75, dimmable: true },
      'light.relay': { state: 'off' },
    },
  });
  assert.equal(doc.querySelector('.pop-bg'), popBg);
  assert.equal(popBg.querySelector('.pop-value').textContent, '75%');

  // Dragging (input) updates readout live; releasing (change) sends brightness_pct.
  const slider = popBg.querySelector('.dim-slider');
  slider.value = '85';
  slider.dispatchEvent(new window.Event('input'));
  assert.equal(popBg.querySelector('.pop-value').textContent, '85%');
  assert.equal(socket.sent.filter((m) => m.type === 'set').length, setCountBeforePopup);

  slider.dispatchEvent(new window.Event('change'));
  assert.equal(socket.last('set').entity, 'light.dimmer');
  assert.equal(socket.last('set').action, 'turn_on');
  assert.equal(socket.last('set').brightness_pct, 85);

  // Clicking Off button sends state: 'off' and closes popup.
  popBg.querySelector('.pop-off').click();
  assert.equal(socket.last('set').entity, 'light.dimmer');
  assert.equal(socket.last('set').state, 'off');
  assert.equal(doc.querySelector('.pop-bg'), null);

  // Reopen and close via backdrop click.
  doc.querySelectorAll('.tile-light')[0].querySelector('.tile-dim-btn').click();
  const popBg2 = doc.querySelector('.pop-bg');
  assert.ok(popBg2);
  popBg2.click();
  assert.equal(doc.querySelector('.pop-bg'), null);

  // Welcome update that removes the light closes its stale popup.
  doc.querySelectorAll('.tile-light')[0].querySelector('.tile-dim-btn').click();
  assert.ok(doc.querySelector('.pop-bg'));
  socket.receive({
    type: 'welcome',
    layout: { version: 3, theme: 'minimal', tiles: [{ entity: 'light.relay', type: 'light', name: 'Relay' }] },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: { 'light.relay': { state: 'off' } },
  });
  assert.equal(doc.querySelector('.pop-bg'), null);

  // Socket disconnect closes an open popup.
  socket.receive({
    type: 'welcome',
    layout: { version: 4, theme: 'minimal', tiles: [{ entity: 'light.dimmer', type: 'light', name: 'Dimmer' }] },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: { 'light.dimmer': { state: 'on', brightness: 50, dimmable: true } },
  });
  doc.querySelector('.tile-dim-btn').click();
  assert.ok(doc.querySelector('.pop-bg'));
  socket.close();
  assert.equal(doc.querySelector('.pop-bg'), null);
});

test('dimmable light with confirm: true requires double-tap before opening brightness popup', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [{ entity: 'light.porch', type: 'light', name: 'Porch', confirm: true }],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: { 'light.porch': { state: 'on', brightness: 40, dimmable: true } },
  });

  const doc = window.document;
  const tile = doc.querySelector('.tile-light');
  const dimBtn = tile.querySelector('.tile-dim-btn');
  assert.equal(dimBtn.tagName, 'SPAN');
  assert.equal(dimBtn.getAttribute('role'), 'button');

  // First click on Dim arms the tile without opening popup or sending commands.
  dimBtn.click();
  assert.ok(tile.classList.contains('is-armed'));
  assert.equal(doc.querySelector('.pop-bg'), null);
  assert.equal(socket.last('set'), undefined);

  // Clicking main tile while armed for dim switches arm to tap without toggling.
  tile.click();
  assert.ok(tile.classList.contains('is-armed'));
  assert.equal(socket.last('set'), undefined);

  // Two clicks on Dim open the popup after confirming.
  dimBtn.click();
  assert.equal(doc.querySelector('.pop-bg'), null);
  dimBtn.click();
  assert.ok(!tile.classList.contains('is-armed'));
  assert.ok(doc.querySelector('.pop-bg'));
});

test('read-only preview mode ignores double-tap confirm and brightness popup', () => {
  boot('http://192.0.2.10:8123/flyscreen/?preview=1');
  window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    data: {
      type: 'flyscreen-preview',
      interactive: false,
      layout: {
        version: 1,
        theme: 'minimal',
        tiles: [
          { entity: 'light.dimmer', type: 'light', name: 'Dimmer', confirm: true },
        ],
      },
      theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
      settings: { theme: 'minimal' },
      page_version: '0.3.0',
      states: { 'light.dimmer': { state: 'on', brightness: 50, dimmable: true } },
    },
  }));

  const doc = window.document;
  const tile = doc.querySelector('.tile-light');
  tile.click();
  assert.ok(!tile.classList.contains('is-armed'));
  tile.querySelector('.tile-dim-btn').click();
  assert.equal(doc.querySelector('.pop-bg'), null);
});

test('renders hourly_line and daily_bars inline SVG sparklines and updates in place on trends message', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'comic',
      tiles: [
        { entity: 'sensor.solar_net', type: 'sensor', name: 'Solar Net', sparkline: 'hourly_line' },
        { entity: 'sensor.temp', type: 'sensor', name: 'Temp', sparkline: 'hourly_line' },
        { entity: 'sensor.daily_kwh', type: 'sensor', name: 'Daily Energy', sparkline: 'daily_bars' },
        { entity: 'sensor.plain', type: 'sensor', name: 'Plain' },
      ],
    },
    theme: { id: 'comic', name: 'Comic', version: 1 },
    states: {
      'sensor.solar_net': { state: '-1.5', unit: 'kW' },
      'sensor.temp': { state: '21.5000244140625', unit: '°C' },
      'sensor.daily_kwh': { state: '14.2', unit: 'kWh' },
      'sensor.plain': { state: '50', unit: '%' },
    },
    trends: {
      'sensor.solar_net': { kind: 'hourly_line', values: [-2.0, 0.5, 3.0, -1.5] },
      'sensor.temp': { kind: 'hourly_line', values: [20.0, 21.0, 21.5] },
      'sensor.daily_kwh': { kind: 'daily_bars', values: [8.0, 12.5, 6.0, 14.2] },
    },
  });

  const doc = window.document;
  const sensorTiles = doc.querySelectorAll('.tile-sensor');
  assert.equal(sensorTiles.length, 4);

  // Tiles with sparkline have .has-spark and .spark-wrap; plain sensor does not.
  assert.ok(sensorTiles[0].classList.contains('has-spark'));
  assert.ok(sensorTiles[1].classList.contains('has-spark'));
  assert.ok(sensorTiles[2].classList.contains('has-spark'));
  assert.ok(!sensorTiles[3].classList.contains('has-spark'));
  assert.equal(sensorTiles[3].querySelector('.spark-wrap'), null);

  // hourly_line crossing zero renders svg.spark, area, zero-line, ink+line polylines, and HTML .spark-dot.
  const solarWrap = sensorTiles[0].querySelector('.spark-wrap');
  const solarSvg = solarWrap.querySelector('svg.spark');
  assert.ok(solarSvg);
  assert.equal(solarSvg.getAttribute('viewBox'), '0 0 100 30');
  assert.equal(solarSvg.getAttribute('preserveAspectRatio'), 'none');
  assert.ok(solarSvg.querySelector('polygon.spark-area'));
  assert.ok(solarSvg.querySelector('line.spark-zero'));
  assert.ok(solarSvg.querySelector('polyline.spark-line-ink'));
  const solarLine = solarSvg.querySelector('polyline.spark-line');
  assert.ok(solarLine);
  assert.equal(solarLine.getAttribute('vector-effect'), 'non-scaling-stroke');
  const solarDot = solarWrap.querySelector('span.spark-dot');
  assert.ok(solarDot);
  assert.equal(solarDot.style.left, '100%');

  // Positive-only hourly_line omits the zero line.
  const tempSvg = sensorTiles[1].querySelector('svg.spark');
  assert.ok(tempSvg);
  assert.equal(tempSvg.querySelector('line.spark-zero'), null);
  assert.ok(sensorTiles[1].querySelector('span.spark-dot'));

  // daily_bars renders one rect.spark-bar per day.
  const energySvg = sensorTiles[2].querySelector('svg.spark');
  assert.ok(energySvg);
  const bars = energySvg.querySelectorAll('rect.spark-bar');
  assert.equal(bars.length, 4);
  assert.ok(bars[3].classList.contains('is-last'));

  // Live trends message updates .spark-wrap in place without rebuilding the tile DOM.
  const solarTileBefore = sensorTiles[0];
  const energyTileBefore = sensorTiles[2];
  socket.receive({
    type: 'trends',
    trends: {
      'sensor.solar_net': { kind: 'hourly_line', values: [1.0, 2.0, 3.0] },
      'sensor.daily_kwh': { kind: 'daily_bars', values: [5.0, 10.0, 15.0, 20.0, 25.0, 12.0, 18.0] },
    },
  });
  const afterTiles = doc.querySelectorAll('.tile-sensor');
  assert.equal(afterTiles[0], solarTileBefore);
  assert.equal(afterTiles[2], energyTileBefore);
  // Solar no longer crosses zero -> zero-line removed.
  assert.equal(solarTileBefore.querySelector('line.spark-zero'), null);
  assert.ok(solarTileBefore.querySelector('polyline.spark-line'));
  // Daily bars updated to 7 bars in place.
  assert.equal(energyTileBefore.querySelectorAll('rect.spark-bar').length, 7);
});

test('preview mode renders forwarded trends on sparkline sensor tiles', () => {
  boot('http://192.0.2.10:8123/flyscreen/?preview=1');
  window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    data: {
      type: 'flyscreen-preview',
      interactive: false,
      layout: {
        version: 1,
        theme: 'minimal',
        tiles: [{ entity: 'sensor.grid', type: 'sensor', name: 'Grid', sparkline: 'hourly_line' }],
      },
      theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
      settings: { theme: 'minimal' },
      page_version: '0.3.0',
      states: { 'sensor.grid': { state: '500', unit: 'W' } },
      trends: { 'sensor.grid': { kind: 'hourly_line', values: [300, 420, 500] } },
    },
  }));
  const tile = window.document.querySelector('.tile-sensor.has-spark');
  assert.ok(tile);
  assert.ok(tile.querySelector('svg.spark polyline.spark-line'));
  assert.ok(tile.querySelector('.spark-dot'));
});

test('chips group renders interactive and status pills, toggles cover/switch with confirm, and handles live updates and screen_conditions', () => {
  let wide = false;
  window.matchMedia = (query) => {
    if (query === '(min-width: 900px)') return { matches: wide };
    return { matches: true };
  };

  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [
        { entity: 'cover.living_blinds', type: 'cover', name: 'Blinds', confirm: true },
        { entity: 'switch.kettle', type: 'switch', name: 'Kettle' },
        { entity: 'sensor.temp', type: 'sensor', name: 'Temp' },
        { entity: 'binary_sensor.door', type: 'binary_sensor', name: 'Door' },
        { entity: 'climate.room', type: 'climate', name: 'Room' },
        { entity: 'input_number.vol', type: 'input_number', name: 'Vol' },
      ],
      views: [
        {
          path: 'home',
          title: 'Home',
          sections: [
            {
              title: 'Main',
              groups: [
                {
                  heading: 'Quick Controls',
                  layout: 'chips',
                  items: [
                    { entity: 'cover.living_blinds', type: 'cover', name: 'Blinds', confirm: true },
                    { entity: 'switch.kettle', type: 'switch', name: 'Kettle' },
                    { entity: 'sensor.temp', type: 'sensor', name: 'Temp' },
                    {
                      entity: 'binary_sensor.door',
                      type: 'binary_sensor',
                      name: 'Door',
                      screen_conditions: [{ condition: 'screen', media_query: '(min-width: 900px)' }],
                    },
                    { entity: 'climate.room', type: 'climate', name: 'Room' },
                    { entity: 'input_number.vol', type: 'input_number', name: 'Vol' },
                  ],
                },
              ],
            },
          ],
        },
      ],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: {
      'cover.living_blinds': { state: 'open', position: 100 },
      'switch.kettle': { state: 'off' },
      'sensor.temp': { state: '21.5000244140625', unit: '°C' },
      'binary_sensor.door': { state: 'on' },
      'climate.room': { state: 'heat', temperature: 22.0 },
      'input_number.vol': { state: '40', value: 40, unit: '%' },
    },
  });

  const doc = window.document;
  const chipsWrap = doc.querySelector('.group-chips');
  assert.ok(chipsWrap);
  const chips = chipsWrap.querySelectorAll('.chip');
  assert.equal(chips.length, 6);

  // Interactive domains render as <button>, passive/status domains as <div>
  const coverChip = chips[0];
  const switchChip = chips[1];
  const sensorChip = chips[2];
  const doorChip = chips[3];
  const climateChip = chips[4];
  const numberChip = chips[5];
  assert.equal(coverChip.tagName, 'BUTTON');
  assert.equal(switchChip.tagName, 'BUTTON');
  assert.equal(sensorChip.tagName, 'DIV');
  assert.equal(doorChip.tagName, 'DIV');
  assert.equal(climateChip.tagName, 'DIV');
  assert.equal(numberChip.tagName, 'DIV');

  assert.equal(coverChip.classList.contains('is-on'), true);
  assert.equal(climateChip.querySelector('.chip-state').textContent, '22.0° heat');
  assert.equal(numberChip.querySelector('.chip-state').textContent, '40 %');
  assert.equal(doorChip.hidden, true);

  // Resizing wider shows the screen-conditioned chip
  wide = true;
  window.dispatchEvent(new window.Event('resize'));
  assert.equal(doorChip.hidden, false);

  // Cover chip with confirm: true requires double-tap; sends close_cover when open
  coverChip.click();
  assert.equal(coverChip.classList.contains('is-armed'), true);
  assert.equal(socket.sent.filter((m) => m.type === 'set').length, 0);

  coverChip.click();
  assert.equal(coverChip.classList.contains('is-armed'), false);
  let setMsgs = socket.sent.filter((m) => m.type === 'set');
  assert.equal(setMsgs.length, 1);
  assert.equal(setMsgs[0].entity, 'cover.living_blinds');
  assert.equal(setMsgs[0].action, 'close_cover');

  // Live state update flips cover chip to closed in place; next confirmed tap sends open_cover
  socket.receive({ type: 'state', entity: 'cover.living_blinds', state: { state: 'closed', position: 0 } });
  assert.equal(doc.querySelector('.chip-cover'), coverChip);
  assert.equal(coverChip.classList.contains('is-on'), false);

  coverChip.click();
  coverChip.click();
  setMsgs = socket.sent.filter((m) => m.type === 'set');
  assert.equal(setMsgs.length, 2);
  assert.equal(setMsgs[1].action, 'open_cover');

  // Switch chip reuses tap() toggle immediately
  switchChip.click();
  setMsgs = socket.sent.filter((m) => m.type === 'set');
  assert.equal(setMsgs.length, 3);
  assert.equal(setMsgs[2].entity, 'switch.kettle');
  assert.equal(setMsgs[2].state, 'on');

  // Disconnect disables interactive chips
  socket.close();
  assert.equal(coverChip.disabled, true);
  assert.equal(switchChip.disabled, true);
});

test('applies is-alert from tile or group style while honoring item default override', () => {
  connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'comic',
      tiles: [
        { entity: 'binary_sensor.leak', type: 'binary_sensor', name: 'Leak' },
        { entity: 'switch.ok', type: 'switch', name: 'OK', style: 'default' },
        { entity: 'sensor.cost', type: 'sensor', name: 'Cost', style: 'alert' },
      ],
      views: [
        {
          path: 'home',
          title: 'Home',
          sections: [
            {
              title: 'Alerts',
              groups: [
                {
                  heading: 'Critical',
                  style: 'alert',
                  items: [
                    { entity: 'binary_sensor.leak', type: 'binary_sensor', name: 'Leak' },
                    { entity: 'switch.ok', type: 'switch', name: 'OK', style: 'default' },
                  ],
                },
                {
                  heading: 'Chips',
                  layout: 'chips',
                  items: [
                    { entity: 'sensor.cost', type: 'sensor', name: 'Cost', style: 'alert' },
                  ],
                },
              ],
            },
          ],
        },
      ],
    },
    theme: { id: 'comic', name: 'Comic', version: 1 },
    states: {
      'binary_sensor.leak': { state: 'on' },
      'switch.ok': { state: 'off' },
      'sensor.cost': { state: '150', unit: '$' },
    },
  });

  const doc = window.document;
  assert.equal(doc.querySelector('[data-entity="binary_sensor.leak"]').classList.contains('is-alert'), true);
  assert.equal(doc.querySelector('[data-entity="switch.ok"]').classList.contains('is-alert'), false);
  assert.equal(doc.querySelector('[data-entity="sensor.cost"]').classList.contains('is-alert'), true);
});

test('injects custom_css into #custom-css on welcome and clears it when omitted', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [{ entity: LIGHT, type: 'light', name: 'Sofa' }],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: { [LIGHT]: { state: 'off' } },
    custom_css: '.tile.is-alert { border-width: 3px; }',
  });

  const styleEl = window.document.getElementById('custom-css');
  assert.ok(styleEl);
  assert.equal(styleEl.textContent, '.tile.is-alert { border-width: 3px; }');

  // Subsequent welcome without custom_css clears the style tag
  socket.receive({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [{ entity: LIGHT, type: 'light', name: 'Sofa' }],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: { [LIGHT]: { state: 'off' } },
  });
  assert.equal(styleEl.textContent, '');
});

test('Flyscreen.registerWidget loads script once, mounts alongside normal views, updates in place on widget_state, and unmounts before welcome rebuild', () => {
  const widgetWelcome = {
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [{ entity: LIGHT, type: 'light', name: 'Sofa' }],
      views: [
        {
          path: 'home',
          title: 'Home',
          sections: [
            {
              title: 'Main',
              groups: [{ heading: 'Lights', items: [{ entity: LIGHT, type: 'light', name: 'Sofa' }] }],
            },
          ],
        },
        {
          path: 'chores',
          title: 'Chores',
          widget: 'chore_board',
          config: { header: 'Daily Chores', columns: 2 },
        },
      ],
    },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1 },
    states: { [LIGHT]: { state: 'off' } },
    widget_states: {
      'sensor.chores': { state: '2', attributes: { points: 10 } },
    },
    widget_css: '.chore-card { padding: 8px; }',
  };

  const { socket } = connected(widgetWelcome);
  const doc = window.document;

  // widget_css injected into #widget-css via textContent
  const widgetCssEl = doc.getElementById('widget-css');
  assert.ok(widgetCssEl);
  assert.equal(widgetCssEl.textContent, '.chore-card { padding: 8px; }');

  // Bottom nav shows both Home and Chores tabs
  const navBtns = doc.querySelectorAll('.view-nav-btn');
  assert.equal(navBtns.length, 2);
  assert.equal(navBtns[0].textContent, 'Home');
  assert.equal(navBtns[1].textContent, 'Chores');

  // Script tag injected once for /flyscreen/widgets/chore_board.js
  const scriptsBefore = doc.querySelectorAll('script[src="/flyscreen/widgets/chore_board.js"]');
  assert.equal(scriptsBefore.length, 1);

  // Switch to Chores widget tab
  navBtns[1].click();
  const widgetPage = doc.querySelector('.view-page.is-widget-view[data-widget="chore_board"]');
  assert.ok(widgetPage);
  assert.equal(widgetPage.hidden, false);

  const events = [];
  let labelEl = null;
  let capturedApi = null;
  window.Flyscreen.registerWidget('chore_board', {
    mount(container, config, api) {
      capturedApi = api;
      events.push({ kind: 'mount', header: config.header, initial: api.getState('sensor.chores') });
      labelEl = doc.createElement('div');
      labelEl.className = 'chore-label';
      container.appendChild(labelEl);
    },
    update(states, config, api) {
      events.push({ kind: 'update', state: states['sensor.chores'], fromApi: api.getState('sensor.chores') });
      if (labelEl) {
        const s = states['sensor.chores'];
        labelEl.textContent = config.header + ': ' + (s ? s.state + ' (' + s.attributes.points + ')' : 'none');
      }
    },
    unmount(container) {
      events.push({ kind: 'unmount', hasChild: !!container.firstChild });
    },
  });

  assert.equal(events.length, 2);
  assert.equal(events[0].kind, 'mount');
  assert.equal(events[0].header, 'Daily Chores');
  assert.equal(events[0].initial.state, '2');
  assert.equal(events[1].kind, 'update');
  assert.equal(labelEl.textContent, 'Daily Chores: 2 (10)');
  assert.equal(capturedApi.readOnly, false);

  // Live widget_state updates mounted DOM in place without rebuilding container
  const originalLabelEl = labelEl;
  socket.receive({
    type: 'widget_state',
    entity: 'sensor.chores',
    state: { state: '3', attributes: { points: 25 } },
  });
  assert.equal(doc.querySelector('.chore-label'), originalLabelEl);
  assert.equal(labelEl.textContent, 'Daily Chores: 3 (25)');
  assert.equal(capturedApi.getState('sensor.chores').attributes.points, 25);

  // Mutating getState() output does not corrupt shared widget state
  const mutated = capturedApi.getState('sensor.chores');
  mutated.attributes.points = 9999;
  mutated.state = 'tampered';
  assert.equal(capturedApi.getState('sensor.chores').state, '3');
  assert.equal(capturedApi.getState('sensor.chores').attributes.points, 25);

  // api.call sends widget_call over WebSocket and delivers result to callback + onResult listener
  const results = [];
  const cbResults = [];
  const unsub = capturedApi.onResult((res) => results.push(res));
  const callId = capturedApi.call('input_boolean', 'turn_on', { entity_id: 'input_boolean.chore_1' }, (ok, id) => {
    cbResults.push({ ok, id });
  });
  assert.equal(typeof callId, 'number');
  const sentCall = socket.last('widget_call');
  assert.deepEqual(sentCall, {
    type: 'widget_call',
    id: callId,
    widget: 'chore_board',
    domain: 'input_boolean',
    service: 'turn_on',
    data: { entity_id: 'input_boolean.chore_1' },
  });

  socket.receive({ type: 'result', id: callId, ok: true });
  assert.deepEqual(cbResults, [{ ok: true, id: callId }]);
  assert.deepEqual(JSON.parse(JSON.stringify(results)), [{ id: callId, ok: true }]);

  // Unsubscribing stops onResult notifications
  unsub();
  const callId2 = capturedApi.call('input_boolean', 'turn_off', { entity_id: 'input_boolean.chore_1' });
  socket.receive({ type: 'result', id: callId2, ok: false });
  assert.equal(results.length, 1);

  // Subsequent welcome calls unmount cleanly before rebuilding, clears widget_css when omitted,
  // and does not load a duplicate <script> tag
  socket.receive({
    ...widgetWelcome,
    widget_css: undefined,
  });
  assert.equal(widgetCssEl.textContent, '');
  assert.equal(events.filter((e) => e.kind === 'unmount').length, 1);
  assert.equal(events.filter((e) => e.kind === 'mount').length, 2);
  assert.equal(doc.querySelectorAll('script[src="/flyscreen/widgets/chore_board.js"]').length, 1);
});

test('widget api.call is a safe no-op in read-only preview mode and bridges flyscreen-widget-call in interactive mode', () => {
  boot('http://192.0.2.10:8123/flyscreen/?preview=1');
  const posted = [];
  const fakeParent = {
    postMessage(data, origin) {
      // View reports are covered by their own test.
      if (data.type !== 'flyscreen-view') posted.push({ data, origin });
    },
  };
  Object.defineProperty(window, 'parent', { value: fakeParent, configurable: true });

  let widgetApi = null;
  let mountCount = 0;
  let unmountCount = 0;
  let lastRenderedState = '';
  let nodeRef = null;
  window.Flyscreen.registerWidget('chores', {
    mount(container, _config, api) {
      mountCount += 1;
      widgetApi = api;
      nodeRef = window.document.createElement('div');
      nodeRef.className = 'preview-chore';
      container.appendChild(nodeRef);
    },
    update(states) {
      lastRenderedState = states['sensor.chores'] ? states['sensor.chores'].state : '';
      if (nodeRef) nodeRef.textContent = lastRenderedState;
    },
    unmount() {
      unmountCount += 1;
    },
  });

  const baseMsg = {
    type: 'flyscreen-preview',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [],
      views: [{ path: 'chores', title: 'Chores', widget: 'chores', config: {} }],
    },
    theme: WELCOME.theme,
    settings: { theme: 'minimal' },
    page_version: '0.3.0',
    states: {},
    widget_states: { 'sensor.chores': { state: '1', attributes: {} } },
    widget_css: '.chore { color: #fff; }',
  };

  // 1. Read-only preview mode blocks api.call cleanly
  window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    data: { ...baseMsg, interactive: false },
  }));
  assert.ok(widgetApi);
  assert.equal(widgetApi.readOnly, true);
  assert.equal(widgetApi.getState('sensor.chores').state, '1');
  assert.equal(widgetApi.call('input_boolean', 'turn_on', { entity_id: 'input_boolean.chore_1' }), null);
  assert.equal(posted.length, 0);

  // 2. Interactive mode forwards flyscreen-widget-call to parent and delivers flyscreen-result back
  window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    data: { ...baseMsg, interactive: true },
  }));
  assert.equal(widgetApi.readOnly, false);
  const outcomes = [];
  widgetApi.onResult((res) => outcomes.push(res));
  const id = widgetApi.call('input_boolean', 'turn_on', { entity_id: 'input_boolean.chore_1' });
  assert.equal(typeof id, 'number');
  assert.equal(posted.length, 1);
  assert.equal(posted[0].origin, 'http://192.0.2.10:8123');
  assert.equal(posted[0].data.type, 'flyscreen-widget-call');
  assert.deepEqual(JSON.parse(JSON.stringify(posted[0].data.payload)), {
    type: 'widget_call',
    id,
    widget: 'chores',
    domain: 'input_boolean',
    service: 'turn_on',
    data: { entity_id: 'input_boolean.chore_1' },
  });

  window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    source: fakeParent,
    data: { type: 'flyscreen-result', id, ok: true },
  }));
  assert.deepEqual(JSON.parse(JSON.stringify(outcomes)), [{ id, ok: true }]);

  // 3. State-only flyscreen-preview refresh updates mounted widget in place without unmounting
  //    or cancelling an in-flight api.call
  const mountsBeforeRefresh = mountCount;
  const unmountsBeforeRefresh = unmountCount;
  const originalNode = nodeRef;
  const inflightId = widgetApi.call('input_boolean', 'turn_on', { entity_id: 'input_boolean.chore_1' });

  window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    data: {
      ...baseMsg,
      interactive: true,
      widget_states: { 'sensor.chores': { state: '5', attributes: { points: 50 } } },
    },
  }));
  assert.equal(mountCount, mountsBeforeRefresh);
  assert.equal(unmountCount, unmountsBeforeRefresh);
  assert.equal(window.document.querySelector('.preview-chore'), originalNode);
  assert.equal(lastRenderedState, '5');
  assert.equal(widgetApi.getState('sensor.chores').attributes.points, 50);

  // In-flight call still resolves cleanly after the in-place preview refresh
  window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    source: fakeParent,
    data: { type: 'flyscreen-result', id: inflightId, ok: true },
  }));
  assert.deepEqual(JSON.parse(JSON.stringify(outcomes)), [
    { id, ok: true },
    { id: inflightId, ok: true },
  ]);
});

test('widget load error and throwing lifecycle callbacks degrade gracefully without breaking panel.js', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [{ entity: LIGHT, type: 'light', name: 'Sofa' }],
      views: [
        { path: 'broken', title: 'Broken', widget: 'missing_script' },
        { path: 'crashy', title: 'Crashy', widget: 'crash_widget' },
      ],
    },
    theme: WELCOME.theme,
    states: { [LIGHT]: { state: 'off' } },
    widget_states: { 'sensor.x': { state: '1', attributes: {} } },
  });

  const doc = window.document;
  const missingScriptEl = doc.querySelector('script[src="/flyscreen/widgets/missing_script.js"]');
  assert.ok(missingScriptEl);
  missingScriptEl.onerror();
  const brokenStatus = doc.querySelector('[data-widget="missing_script"] .widget-status');
  assert.ok(brokenStatus);
  assert.match(brokenStatus.textContent, /Could not load widget/);

  window.Flyscreen.registerWidget('crash_widget', {
    mount() { throw new Error('mount boom'); },
    update() { throw new Error('update boom'); },
    unmount() { throw new Error('unmount boom'); },
  });

  // Live widget_state and subsequent welcome must still succeed cleanly
  socket.receive({ type: 'widget_state', entity: 'sensor.x', state: { state: '2', attributes: {} } });
  socket.receive(WELCOME);
  assert.equal(doc.querySelector('.tile .name').textContent, 'Sofa');
});

test('compiled tap_action tiles render compact buttons, send action=tap_action, and honor confirm', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'comic',
      tiles: [
        {
          entity: 'climate.living',
          type: 'climate',
          name: 'Living',
          tap_action: { action: 'perform-action', perform_action: 'script.living_heating', executable: true },
        },
        {
          entity: 'binary_sensor.upstairs_heating',
          type: 'binary_sensor',
          name: 'Upstairs',
          tap_action: {
            action: 'perform-action',
            perform_action: 'script.turn_on',
            executable: true,
            data: { entity_id: 'script.upstairs_heating_on' },
          },
        },
        {
          entity: 'climate.heat_pump',
          type: 'climate',
          name: 'All off',
          confirm: true,
          tap_action: {
            action: 'perform-action',
            perform_action: 'climate.turn_off',
            executable: true,
            confirmation: true,
            data: { entity_id: ['climate.heat_pump', 'climate.living'] },
          },
        },
      ],
    },
    theme: { id: 'comic', name: 'Comic', version: 1 },
    states: {
      'climate.living': { state: 'cool', current_temperature: 22.5 },
      'binary_sensor.upstairs_heating': { state: 'on' },
      'climate.heat_pump': { state: 'cool' },
    },
  });

  const doc = window.document;
  const living = doc.querySelector('[data-entity="climate.living"]');
  const upstairs = doc.querySelector('[data-entity="binary_sensor.upstairs_heating"]');
  const allOff = doc.querySelector('[data-entity="climate.heat_pump"]');

  // All three are compact 1-tap <button>s with no thermostat +/- controls
  assert.equal(living.tagName, 'BUTTON');
  assert.equal(living.querySelectorAll('.ctrl').length, 0);
  assert.equal(living.querySelector('.state').textContent, 'cool');
  assert.equal(living.querySelector('.sub').textContent, '22.5°');
  assert.equal(living.classList.contains('is-on'), true);

  assert.equal(upstairs.tagName, 'BUTTON');
  assert.equal(upstairs.classList.contains('is-on'), true);

  // Tapping Living sends action: 'tap_action' with no client-supplied service/target
  living.click();
  const cmd1 = socket.last('set');
  assert.deepEqual(cmd1, { type: 'set', id: cmd1.id, entity: 'climate.living', action: 'tap_action' });

  // Tapping Upstairs sends action: 'tap_action'
  upstairs.click();
  const cmd2 = socket.last('set');
  assert.deepEqual(cmd2, { type: 'set', id: cmd2.id, entity: 'binary_sensor.upstairs_heating', action: 'tap_action' });

  // All off requires double-tap confirmation
  const beforeCount = socket.sent.filter((m) => m.type === 'set').length;
  allOff.click();
  assert.equal(allOff.classList.contains('is-armed'), true);
  assert.equal(socket.sent.filter((m) => m.type === 'set').length, beforeCount);

  allOff.click();
  assert.equal(allOff.classList.contains('is-armed'), false);
  const cmd3 = socket.last('set');
  assert.deepEqual(cmd3, { type: 'set', id: cmd3.id, entity: 'climate.heat_pump', action: 'tap_action' });
});

test('camera and alarm_control_panel render read-only status states', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [
        { entity: 'camera.front_door', type: 'camera', name: 'Front door', style: 'alert' },
        { entity: 'alarm_control_panel.nvr', type: 'alarm_control_panel', name: 'NVR' },
      ],
    },
    theme: WELCOME.theme,
    states: {
      'camera.front_door': { state: 'unavailable' },
      'alarm_control_panel.nvr': { state: 'armed_away' },
    },
  });

  const doc = window.document;
  const cam = doc.querySelector('[data-entity="camera.front_door"]');
  const alarm = doc.querySelector('[data-entity="alarm_control_panel.nvr"]');

  assert.equal(cam.tagName, 'DIV');
  assert.equal(cam.classList.contains('is-alert'), true);
  assert.equal(cam.classList.contains('is-on'), false);
  assert.equal(cam.querySelector('.state').textContent, 'unavailable');

  assert.equal(alarm.tagName, 'DIV');
  assert.equal(alarm.classList.contains('is-on'), true);
  assert.equal(alarm.querySelector('.state').textContent, 'armed away');

  socket.receive({ type: 'state', entity: 'camera.front_door', state: { state: 'streaming' } });
  socket.receive({ type: 'state', entity: 'alarm_control_panel.nvr', state: { state: 'disarmed' } });
  assert.equal(cam.classList.contains('is-on'), true);
  assert.equal(alarm.classList.contains('is-on'), false);
});

test('scene and script stay tappable when unknown and only disable on unavailable', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [
        { entity: 'scene.movie_night', type: 'scene', name: 'Movie night' },
        { entity: 'script.goodnight', type: 'script', name: 'Goodnight' },
        { entity: 'scene.broken', type: 'scene', name: 'Broken' },
      ],
    },
    theme: WELCOME.theme,
    states: {
      'scene.movie_night': { state: 'unknown' },
      'script.goodnight': { state: 'unknown' },
      'scene.broken': { state: 'unavailable' },
    },
  });

  const doc = window.document;
  const movie = doc.querySelector('[data-entity="scene.movie_night"]');
  const script = doc.querySelector('[data-entity="script.goodnight"]');
  const broken = doc.querySelector('[data-entity="scene.broken"]');

  assert.equal(movie.disabled, false);
  assert.equal(movie.querySelector('.state').textContent, 'Tap');
  assert.equal(script.disabled, false);
  assert.equal(broken.disabled, true);
  assert.equal(broken.querySelector('.state').textContent, 'unavailable');

  movie.click();
  const cmd = socket.last('set');
  assert.equal(cmd.entity, 'scene.movie_night');
  assert.equal(cmd.action, 'turn_on');
});

test('bundled Lucide icons render on tiles and chips from card icon, state icon, device_class, and domain', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'comic',
      tiles: [
        { entity: 'light.sofa', type: 'light', name: 'Sofa', icon: 'mdi:outdoor-lamp' },
        { entity: 'sensor.temp', type: 'sensor', name: 'Temp' },
        { entity: 'cover.garage', type: 'cover', name: 'Garage' },
        { entity: 'switch.coffee', type: 'switch', name: 'Coffee', icon: 'lucide:coffee' },
      ],
      views: [
        {
          path: 'home',
          title: 'Home',
          sections: [
            {
              title: '',
              groups: [
                {
                  heading: 'Covers',
                  layout: 'chips',
                  items: [{ entity: 'cover.garage', type: 'cover', name: 'Garage' }],
                },
                {
                  heading: 'Main',
                  items: [
                    { entity: 'light.sofa', type: 'light', name: 'Sofa', icon: 'mdi:outdoor-lamp' },
                    { entity: 'sensor.temp', type: 'sensor', name: 'Temp' },
                    { entity: 'switch.coffee', type: 'switch', name: 'Coffee', icon: 'lucide:coffee' },
                  ],
                },
              ],
            },
          ],
        },
      ],
    },
    theme: { id: 'comic', name: 'Comic', version: 1 },
    states: {
      'light.sofa': { state: 'on' },
      'sensor.temp': { state: '21.5', unit: '°C', device_class: 'temperature' },
      'cover.garage': { state: 'closed', device_class: 'garage' },
      'switch.coffee': { state: 'off' },
    },
  });

  const doc = window.document;
  assert.ok(doc.querySelector('[data-entity="light.sofa"] .tile-icon svg.tile-lucide'), 'tile renders Lucide SVG');
  assert.ok(doc.querySelector('[data-entity="cover.garage"] .chip-icon svg.chip-lucide'), 'chip renders Lucide SVG');
  assert.equal(window.FlyscreenIcons.resolve({ type: 'light', icon: 'mdi:outdoor-lamp' }, {}), 'lamp');
  assert.equal(window.FlyscreenIcons.resolve({ type: 'switch', icon: 'lucide:coffee' }, {}), 'coffee');
  assert.equal(window.FlyscreenIcons.resolve({ type: 'sensor' }, { device_class: 'temperature' }), 'thermometer');
  assert.equal(window.FlyscreenIcons.resolve({ type: 'cover' }, { device_class: 'garage' }), 'warehouse');
  assert.equal(window.FlyscreenIcons.resolve({ type: 'input_boolean' }, { icon: 'mdi:airplane' }), 'plane');
  // Prototype keys never crash or match Object.prototype methods.
  assert.equal(window.FlyscreenIcons.resolve({ type: 'light', icon: 'lucide:constructor' }, {}), 'lightbulb');
  assert.equal(window.FlyscreenIcons.resolve({ type: 'light', icon: 'mdi:toString' }, {}), 'lightbulb');
  assert.ok(window.FlyscreenIcons.createSvg('constructor', 'lucide-icon').querySelector('path'));

  // Dynamic state icon update swaps the SVG cleanly in place.
  const tempTile = doc.querySelector('[data-entity="sensor.temp"]');
  const initialSvg = tempTile.querySelector('.tile-icon svg');
  socket.receive({ type: 'state', entity: 'sensor.temp', state: { state: '22.0', unit: '°C', icon: 'mdi:solar-power' } });
  const updatedSvg = tempTile.querySelector('.tile-icon svg');
  assert.notEqual(updatedSvg, initialSvg);
});

test('custom pluggable theme injects #theme-css, applies base+custom classes, and renders dynamic drawer buttons', () => {
  const { socket } = connected({
    type: 'welcome',
    layout: {
      version: 1,
      theme: 'ocean-breeze',
      tiles: [{ entity: 'light.sofa', type: 'light', name: 'Sofa' }],
    },
    theme: { id: 'ocean-breeze', name: 'Ocean Breeze', version: 1, base: 'comic', builtin: false },
    theme_css: 'body.theme-ocean-breeze { background: #e0f2fe; }',
    available_themes: [
      { id: 'comic', name: 'Comic', base: 'none', builtin: true },
      { id: 'minimal', name: 'Minimal', base: 'none', builtin: true },
      { id: 'ocean-breeze', name: 'Ocean Breeze', base: 'comic', builtin: false },
    ],
    settings: { theme: 'ocean-breeze', color_mode: 'light', effective_color_mode: 'light', season: 'off', effective_season: 'off', effects: 'on' },
    states: { 'light.sofa': { state: 'on' } },
  });

  const doc = window.document;
  assert.ok(doc.body.classList.contains('theme-comic'), 'inherits base theme-comic class');
  assert.ok(doc.body.classList.contains('theme-ocean-breeze'), 'applies custom theme-ocean-breeze class');
  assert.equal(doc.getElementById('theme-css').textContent, 'body.theme-ocean-breeze { background: #e0f2fe; }');

  // Drawer lists built-in + custom theme buttons dynamically.
  const customBtn = doc.getElementById('theme-ocean-breeze-btn');
  assert.ok(customBtn);
  assert.equal(customBtn.textContent, 'Ocean Breeze');
  assert.ok(customBtn.classList.contains('is-active'));

  // Switching live via settings to a built-in theme clears #theme-css and drops custom class.
  socket.receive({
    type: 'settings',
    settings: { theme: 'minimal', color_mode: 'dark', effective_color_mode: 'dark', season: 'off', effective_season: 'off', effects: 'on' },
    theme: { id: 'minimal', name: 'Minimal dark', version: 1, base: 'none', builtin: true },
    theme_css: '',
    available_themes: [
      { id: 'comic', name: 'Comic', base: 'none', builtin: true },
      { id: 'minimal', name: 'Minimal', base: 'none', builtin: true },
      { id: 'ocean-breeze', name: 'Ocean Breeze', base: 'comic', builtin: false },
    ],
  });
  assert.ok(doc.body.classList.contains('theme-minimal'));
  assert.ok(!doc.body.classList.contains('theme-ocean-breeze'));
  assert.equal(doc.getElementById('theme-css').textContent, '');

  // Switching back to a standalone custom theme (base: none) injects new CSS with only its own class.
  socket.receive({
    type: 'settings',
    settings: { theme: 'blank-slate', color_mode: 'dark', effective_color_mode: 'dark', season: 'off', effective_season: 'off', effects: 'on' },
    theme: { id: 'blank-slate', name: 'Blank Slate', version: 1, base: 'none', builtin: false },
    theme_css: 'body.theme-blank-slate { background: #000; }',
    available_themes: [
      { id: 'comic', name: 'Comic', base: 'none', builtin: true },
      { id: 'minimal', name: 'Minimal', base: 'none', builtin: true },
      { id: 'blank-slate', name: 'Blank Slate', base: 'none', builtin: false },
    ],
  });
  assert.ok(doc.body.classList.contains('theme-blank-slate'));
  assert.ok(!doc.body.classList.contains('theme-minimal'));
  assert.ok(!doc.body.classList.contains('theme-comic'));
  assert.equal(doc.getElementById('theme-css').textContent, 'body.theme-blank-slate { background: #000; }');
});

test('switching back to an edited custom theme in the drawer refetches its CSS', () => {
  let served = 'body.theme-ocean { color: red; }';
  window.XMLHttpRequest = class {
    open() {}
    send() {
      this.readyState = 4;
      this.status = 200;
      this.responseText = served;
      this.onreadystatechange();
    }
  };
  connected({
    ...WELCOME,
    available_themes: [
      { id: 'minimal', name: 'Minimal', base: 'none', builtin: true },
      { id: 'ocean', name: 'Ocean', base: 'none', builtin: false },
    ],
  });
  const doc = window.document;
  doc.getElementById('theme-ocean-btn').click();
  assert.equal(doc.getElementById('theme-css').textContent, served);
  doc.getElementById('theme-minimal-btn').click();
  served = 'body.theme-ocean { color: blue; }';
  doc.getElementById('theme-ocean-btn').click();
  assert.equal(doc.getElementById('theme-css').textContent, served);
});

test('a widget view with a character gets its class and api.character', () => {
  let seen;
  const { socket } = connected({
    type: 'welcome',
    theme: { id: 'minimal', name: 'Minimal', version: 1 },
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [],
      views: [{ path: 'kid', title: 'Kid', widget: 'probe', character: { id: 'ninja', name: 'Ninja', words: { title: 'Dojo' } } }],
    },
    states: {},
  });
  window.Flyscreen.registerWidget('probe', { mount: (container, config, api) => { seen = { container, api }; } });
  // The stubbed script tag never loads, so deliver the welcome again to mount the registered widget.
  socket.receive({
    type: 'welcome',
    theme: { id: 'minimal', name: 'Minimal', version: 1 },
    layout: {
      version: 1,
      theme: 'minimal',
      tiles: [],
      views: [{ path: 'kid', title: 'Kid', widget: 'probe', character: { id: 'ninja', name: 'Ninja', words: { title: 'Hall' } } }],
    },
    states: {},
    art: { 'widget-probe': { scene: '/w', sticker: '/s' }, 'character-ninja': { scene: '/c' } },
  });
  assert.ok(seen.container.classList.contains('character-ninja'));
  assert.equal(seen.api.art.scene, '/c');
  assert.equal(seen.api.art.sticker, '/s');
  assert.equal(seen.api.character.words.title, 'Hall');
});

test('a widget script loads from the signed address the server sends', () => {
  const url = '/flyscreen/widgets/signed_probe.js?authSig=abc';
  connected({
    type: 'welcome',
    theme: { id: 'minimal', name: 'Minimal', version: 1 },
    layout: { version: 1, theme: 'minimal', tiles: [], views: [{ path: 'kid', title: 'Kid', widget: 'signed_probe' }] },
    states: {},
    widget_urls: { signed_probe: url },
  });
  assert.ok(window.document.querySelector(`script[src="${url}"]`));
});

test('puts the panel character on every dashboard screen, with or without views', () => {
  const layout = { ...WELCOME.layout, character: 'ninja' };
  connected({ ...WELCOME, layout });
  assert.equal(window.document.getElementById('tiles').className, 'character-ninja');

  sockets[sockets.length - 1].receive({ ...WELCOME, layout: { ...layout, views: [{ path: 'a', sections: [] }] } });
  assert.ok(window.document.querySelector('.view-page.character-ninja'));
  assert.equal(window.document.getElementById('tiles').className, '');
});

test('the preview reports the view it shows and switches when the settings page asks', () => {
  boot('http://192.0.2.10:8123/flyscreen/?preview=1');
  const reported = [];
  const fakeParent = { postMessage: (data) => reported.push(data.path) };
  Object.defineProperty(window, 'parent', { value: fakeParent, configurable: true });
  const send = (data) => window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123', source: fakeParent, data,
  }));
  const views = [{ path: 'home', title: 'Home', sections: [] }, { path: 'jobs-widget', title: 'Jobs', widget: 'jobs' }];
  send({
    type: 'flyscreen-preview',
    layout: { version: 1, theme: 'minimal', tiles: [], views },
    theme: WELCOME.theme,
    settings: { theme: 'minimal' },
    states: {},
  });
  send({ type: 'flyscreen-select-view', path: 'jobs' });
  assert.deepEqual(reported, ['home', 'jobs-widget']);
});

test('a view asked for before it exists is shown when it arrives, even renamed', () => {
  boot('http://192.0.2.10:8123/flyscreen/?preview=1');
  const reported = [];
  const fakeParent = { postMessage: (data) => reported.push(data.path) };
  Object.defineProperty(window, 'parent', { value: fakeParent, configurable: true });
  const send = (data) => window.dispatchEvent(new window.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123', source: fakeParent, data,
  }));
  const preview = (views) => send({
    type: 'flyscreen-preview',
    layout: { version: 1, theme: 'minimal', tiles: [], views },
    theme: WELCOME.theme,
    settings: { theme: 'minimal' },
    states: {},
  });
  const home = { path: 'home', title: 'Home', sections: [] };
  preview([home]);
  send({ type: 'flyscreen-select-view', path: 'jobs' });
  preview([home, { path: 'jobs-widget', title: 'Jobs', widget: 'jobs' }]);
  assert.equal(reported[reported.length - 1], 'jobs-widget');
});
