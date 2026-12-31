'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { afterEach, test } = require('node:test');
const { JSDOM } = require('jsdom');

const previewPath = path.join(__dirname, '../../custom_components/flyscreen/frontend/preview-panel.js');
const previewSource = fs.readFileSync(previewPath, 'utf8');

let dom;

function bootPreview() {
  if (dom) dom.window.close();
  dom = new JSDOM('<!doctype html><html><body></body></html>', {
    url: 'http://192.0.2.10:8123/flyscreen',
    runScripts: 'outside-only',
  });
  dom.window.eval(previewSource);
  return dom.window;
}

afterEach(() => {
  if (dom) {
    dom.window.close();
    dom = null;
  }
});

test('preview panel reloads open widget on tab revisit, clears deleted widget, and fills snippet from manifest', async () => {
  const win = bootPreview();
  const el = win.document.createElement('flyscreen-preview-panel');

  let widgetState = {
    exists: true,
    css: '.box { color: #fff; }',
    manifest: '{"entities":["sensor.living_room_temperature","sensor.living_room_temperature"],"services":["light.toggle"]}',
  };

  const conn = { subscribeEvents: async () => () => {} };
  el.hass = {
    connection: conn,
    states: {
      'scene.movie_night': { state: 'unknown', attributes: { friendly_name: 'Movie night' } },
      'scene.broken': { state: 'unavailable', attributes: { friendly_name: 'Broken' } },
    },
    callWS: async (msg) => {
      if (msg.type === 'flyscreen/panels') {
        return {
          panels: [
            {
              entry_id: 'entry-1',
              title: 'Hall panel',
              dashboard: '',
              viewport: { width: 1280, height: 800 },
              layout: {
                version: 1,
                theme: 'minimal',
                tiles: [
                  { entity: 'scene.movie_night', type: 'scene', name: 'Movie night' },
                  { entity: 'scene.broken', type: 'scene', name: 'Broken' },
                ],
              },
              theme: { id: 'minimal', name: 'Minimal', version: 1 },
              settings: { theme: 'minimal', color_mode: 'dark', season: 'off', effects: 'on' },
              states: {},
              trends: {},
              sidebar: { enabled: false, title: '', icon: 'mdi:tablet-dashboard', admin_only: true },
            },
          ],
        };
      }
      if (msg.type === 'flyscreen/dashboards') return { dashboards: [] };
      if (msg.type === 'flyscreen/list_widgets') {
        return {
          widgets: widgetState.exists
            ? [{ name: 'room-summary', js_bytes: 120, has_css: Boolean(widgetState.css), has_manifest: true }]
            : [],
        };
      }
      if (msg.type === 'flyscreen/get_widget') {
        return {
          name: 'room-summary',
          js: "window.Flyscreen.registerWidget('room-summary', {});",
          css: widgetState.css,
          manifest: widgetState.manifest,
        };
      }
      return {};
    },
  };
  win.document.body.appendChild(el);
  await new Promise((resolve) => { setTimeout(resolve, 10); });

  // _mergedStates treats unknown scene as ready, and unavailable scene as unavailable.
  const merged = el._mergedStates();
  assert.deepEqual({ ...merged['scene.movie_night'] }, { state: 'ready' });
  assert.deepEqual({ ...merged['scene.broken'] }, { state: 'unavailable' });

  // Open Widgets tab and select room-summary.
  el.shadowRoot.getElementById('mode-widgets').click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  el.shadowRoot.querySelector('#widgets-list button').click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });

  const cssInput = el.shadowRoot.getElementById('widget-css-input');
  const manifestInput = el.shadowRoot.getElementById('widget-manifest-input');
  const snippet = el.shadowRoot.getElementById('widget-snippet');
  assert.equal(cssInput.value, '.box { color: #fff; }');
  assert.equal(snippet.textContent.match(/sensor\.living_room_temperature/g)?.length, 1);
  assert.match(snippet.textContent, /- light\.toggle/);

  // Simulate external ha-mcp edit removing CSS and updating manifest, then revisit Widgets tab.
  widgetState.css = '';
  widgetState.manifest = '{"entities":["sensor.living_room_humidity"],"services":[]}';
  el.shadowRoot.getElementById('mode-preview').click();
  el.shadowRoot.getElementById('mode-widgets').click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });

  assert.equal(cssInput.value, '', 'reopening Widgets tab reloads cleared CSS from disk');
  assert.match(snippet.textContent, /- sensor\.living_room_humidity/);
  assert.match(snippet.textContent, /services: \[\]/);

  // Local unsaved edits are preserved when revisiting the tab.
  cssInput.value = '.draft { color: #0f0; }';
  cssInput.dispatchEvent(new win.Event('input'));
  el.shadowRoot.getElementById('mode-preview').click();
  el.shadowRoot.getElementById('mode-widgets').click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  assert.equal(cssInput.value, '.draft { color: #0f0; }');

  // Clearing manifest textarea immediately updates snippet back to [].
  manifestInput.value = '';
  manifestInput.dispatchEvent(new win.Event('input'));
  assert.match(snippet.textContent, /entities: \[\]/);

  // External deletion clears open non-dirty widget on tab revisit.
  el._widgetDirty = false;
  widgetState.exists = false;
  el.shadowRoot.getElementById('mode-widgets').click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  assert.equal(el.shadowRoot.getElementById('widget-name-input').value, '');
  assert.equal(cssInput.value, '');

  // Delete-race: if get_widget returns widget_not_found for the selected widget, form clears too.
  el._widgetSelected = 'room-summary';
  el.shadowRoot.getElementById('widget-name-input').value = 'room-summary';
  cssInput.value = '.stale {}';
  const origCallWS = el._hass.callWS;
  el._hass.callWS = async (msg) => {
    if (msg.type === 'flyscreen/get_widget') {
      const err = new Error('Widget not found');
      err.code = 'widget_not_found';
      throw err;
    }
    return origCallWS(msg);
  };
  await el._selectWidget('room-summary');
  assert.equal(el._widgetSelected, '');
  assert.equal(cssInput.value, '');
});
