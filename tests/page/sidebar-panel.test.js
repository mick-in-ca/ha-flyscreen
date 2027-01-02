'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { afterEach, test } = require('node:test');
const { JSDOM } = require('jsdom');

const sidebarPath = path.join(__dirname, '../../custom_components/flyscreen/frontend/sidebar-panel.js');
const sidebarSource = fs.readFileSync(sidebarPath, 'utf8');

let dom;

function bootSidebar() {
  if (dom) dom.window.close();
  dom = new JSDOM('<!doctype html><html><body></body></html>', {
    url: 'http://192.0.2.10:8123/flyscreen-abc',
    runScripts: 'outside-only',
  });
  dom.window.eval(sidebarSource);
  return dom.window;
}

afterEach(() => {
  if (dom) {
    dom.window.close();
    dom = null;
  }
});

test('sidebar panel uses explicit viewport height so it does not collapse inside ha-panel-custom', () => {
  const win = bootSidebar();
  const el = win.document.createElement('flyscreen-sidebar-panel');
  el.panel = { config: { entry_id: 'entry-1' } };
  win.document.body.appendChild(el);

  const style = el.shadowRoot.querySelector('style');
  assert.ok(style, 'renders shadow style');
  const hostRule = style.textContent.match(/:host\s*\{([^}]*)\}/);
  assert.ok(hostRule, 'defines :host rule');
  assert.ok(!/\bheight\s*:\s*100%\s*;/.test(hostRule[1]), ':host must not rely on height: 100%');
  assert.match(hostRule[1], /100vh/, ':host sets viewport height fallback');
  assert.match(hostRule[1], /100dvh/, ':host sets dynamic viewport height');
});

test('sidebar panel loads once across HA mount sequence and hass updates while in flight, then pushes to iframe', async () => {
  const win = bootSidebar();
  const el = win.document.createElement('flyscreen-sidebar-panel');

  const wsCalls = [];
  let resolvePanel;
  const conn = {
    subscribeEvents: async () => () => {},
  };
  const makeHass = () => ({
    connection: conn,
    callWS: (msg) => {
      wsCalls.push(msg);
      return new Promise((resolve) => {
        resolvePanel = resolve;
      });
    },
  });

  // Match HaPanelCustom._createPanel order: properties set before appendChild.
  el.panel = { config: { entry_id: 'entry-1' } };
  el.hass = makeHass();
  el.narrow = true;
  win.document.body.appendChild(el);

  // Subsequent hass ticks while the WS call is still in flight must not cancel/re-request it.
  el.hass = makeHass();
  el.hass = makeHass();

  assert.equal(wsCalls.length, 1);
  assert.deepEqual({ ...wsCalls[0] }, { type: 'flyscreen/sidebar_panel', entry_id: 'entry-1' });

  const posted = [];
  const frame = el.shadowRoot.getElementById('frame');
  Object.defineProperty(frame, 'contentWindow', {
    configurable: true,
    value: {
      postMessage: (msg, origin) => posted.push({ msg, origin }),
    },
  });

  // Resolve WS response before iframe finishes loading.
  resolvePanel({
    entry_id: 'entry-1',
    layout: { version: 2, theme: 'comic', tiles: [{ entity: 'light.sofa', type: 'light' }] },
    theme: { id: 'comic', name: 'Comic', version: 1 },
    settings: { theme: 'comic', color_mode: 'light' },
    page_version: '0.3.0',
    states: { 'light.sofa': { state: 'on' } },
    trends: {},
    custom_css: '.tile.is-alert { border-color: #d93025; }',
  });
  await new Promise((resolve) => { setTimeout(resolve, 0); });

  assert.equal(posted.length, 0, 'waits until iframe load before posting');

  frame.dispatchEvent(new win.Event('load'));
  assert.equal(posted.length, 1);
  assert.equal(posted[0].origin, 'http://192.0.2.10:8123');
  assert.equal(posted[0].msg.type, 'flyscreen-preview');
  assert.equal(posted[0].msg.interactive, true);
  assert.equal(posted[0].msg.theme.id, 'comic');
  assert.equal(posted[0].msg.custom_css, '.tile.is-alert { border-color: #d93025; }');
  assert.equal(el.shadowRoot.getElementById('menu-btn').hidden, false);
});

test('sidebar panel shows error once without retrying on every hass tick, and retries on reconnect', async () => {
  const win = bootSidebar();
  const el = win.document.createElement('flyscreen-sidebar-panel');

  const wsCalls = [];
  let shouldFail = true;
  const conn1 = { subscribeEvents: async () => () => {} };
  const conn2 = { subscribeEvents: async () => () => {} };
  const makeHass = (connection) => ({
    connection,
    callWS: async (msg) => {
      wsCalls.push(msg);
      if (shouldFail) throw new Error('Unauthorized');
      return {
        entry_id: 'entry-1',
        layout: { version: 1, theme: 'minimal', tiles: [] },
        theme: { id: 'minimal', version: 1 },
        settings: { theme: 'minimal' },
        page_version: '0.3.0',
        states: {},
      };
    },
  });

  el.panel = { config: { entry_id: 'entry-1' } };
  el.hass = makeHass(conn1);
  win.document.body.appendChild(el);
  await new Promise((resolve) => { setTimeout(resolve, 0); });

  assert.equal(wsCalls.length, 1);
  assert.equal(el.shadowRoot.getElementById('status').hidden, false);
  assert.equal(el.shadowRoot.getElementById('status').textContent, 'Unauthorized');
  assert.equal(el.shadowRoot.getElementById('frame').hidden, true);

  // Additional hass updates on the same connection do not spam WS retries.
  el.hass = makeHass(conn1);
  await new Promise((resolve) => { setTimeout(resolve, 0); });
  assert.equal(wsCalls.length, 1);

  // Reconnecting with a new HA connection retries cleanly and clears the error.
  shouldFail = false;
  el.hass = makeHass(conn2);
  await new Promise((resolve) => { setTimeout(resolve, 0); });

  assert.equal(wsCalls.length, 2);
  assert.equal(el.shadowRoot.getElementById('status').hidden, true);
  assert.equal(el.shadowRoot.getElementById('frame').hidden, false);
});

test('sidebar panel forwards page_type_states/page_type_css, subscribes to page_type_entities, and bridges flyscreen-page-type-call', async () => {
  const win = bootSidebar();
  const el = win.document.createElement('flyscreen-sidebar-panel');

  const wsCalls = [];
  let stateCallback = null;
  const conn = {
    subscribeEvents: async (cb, eventType) => {
      if (eventType === 'state_changed') stateCallback = cb;
      return () => {};
    },
  };
  const hass = {
    connection: conn,
    callWS: async (msg) => {
      wsCalls.push(msg);
      if (msg.type === 'flyscreen/sidebar_panel') {
        return {
          entry_id: 'entry-1',
          layout: {
            version: 1,
            theme: 'minimal',
            tiles: [],
            views: [{ path: 'chores', title: 'Chores', page_type: 'chores', config: {} }],
          },
          theme: { id: 'ocean', name: 'Ocean', version: 1, base: 'minimal', builtin: false },
          theme_css: 'body.theme-ocean { background: #0c1926; }',
          available_themes: [
            { id: 'comic', name: 'Comic', base: 'none', builtin: true },
            { id: 'minimal', name: 'Minimal', base: 'none', builtin: true },
            { id: 'ocean', name: 'Ocean', base: 'minimal', builtin: false },
          ],
          settings: { theme: 'ocean' },
          page_version: '0.3.0',
          states: {},
          trends: {},
          custom_css: '',
          page_type_entities: ['sensor.chores'],
          page_type_states: { 'sensor.chores': { state: '2', attributes: { points: 10 } } },
          page_type_css: '.chore { padding: 8px; }',
        };
      }
      if (msg.type === 'flyscreen/sidebar_page_type_call') {
        return { ok: true };
      }
      return {};
    },
  };

  el.panel = { config: { entry_id: 'entry-1' } };
  el.hass = hass;
  win.document.body.appendChild(el);
  await new Promise((resolve) => { setTimeout(resolve, 0); });

  const posted = [];
  const frame = el.shadowRoot.getElementById('frame');
  const fakeContentWindow = {
    postMessage: (msg, origin) => posted.push({ msg, origin }),
  };
  Object.defineProperty(frame, 'contentWindow', {
    configurable: true,
    value: fakeContentWindow,
  });

  frame.dispatchEvent(new win.Event('load'));
  assert.equal(posted.length, 1);
  assert.equal(posted[0].msg.theme_css, 'body.theme-ocean { background: #0c1926; }');
  assert.equal(posted[0].msg.available_themes.length, 3);
  assert.deepEqual(posted[0].msg.page_type_states, { 'sensor.chores': { state: '2', attributes: { points: 10 } } });
  assert.equal(posted[0].msg.page_type_css, '.chore { padding: 8px; }');

  // Page type call message from iframe forwards to flyscreen/sidebar_page_type_call and posts result back
  win.dispatchEvent(new win.MessageEvent('message', {
    origin: 'http://192.0.2.10:8123',
    source: fakeContentWindow,
    data: {
      type: 'flyscreen-page-type-call',
      payload: {
        type: 'page_type_call',
        id: 7,
        page_type: 'chores',
        domain: 'input_boolean',
        service: 'turn_on',
        data: { entity_id: 'input_boolean.chore_1' },
      },
    },
  }));
  await new Promise((resolve) => { setTimeout(resolve, 0); });

  const pageTypeWsCall = wsCalls.find((c) => c.type === 'flyscreen/sidebar_page_type_call');
  assert.deepEqual(JSON.parse(JSON.stringify(pageTypeWsCall)), {
    type: 'flyscreen/sidebar_page_type_call',
    entry_id: 'entry-1',
    page_type: 'chores',
    domain: 'input_boolean',
    service: 'turn_on',
    data: { entity_id: 'input_boolean.chore_1' },
  });
  assert.deepEqual(JSON.parse(JSON.stringify(posted[posted.length - 1])), {
    msg: { type: 'flyscreen-result', id: 7, ok: true },
    origin: 'http://192.0.2.10:8123',
  });

  // State change on subscribed page_type_entities triggers debounced panel refresh
  assert.ok(stateCallback, 'subscribed to state_changed');
  const countBefore = wsCalls.filter((c) => c.type === 'flyscreen/sidebar_panel').length;
  stateCallback({ data: { entity_id: 'sensor.chores' } });
  await new Promise((resolve) => { setTimeout(resolve, 260); });
  const countAfter = wsCalls.filter((c) => c.type === 'flyscreen/sidebar_panel').length;
  assert.equal(countAfter, countBefore + 1);
});
