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

test('preview panel Themes tab inspects built-in themes, duplicates, saves/deletes custom themes, and updates sidebar buttons', async () => {
  const win = bootPreview();
  const el = win.document.createElement('flyscreen-preview-panel');

  const themesStore = {
    comic: {
      id: 'comic',
      name: 'Comic',
      version: 1,
      base: 'none',
      builtin: true,
      description: '',
      css: 'body.theme-comic { background: #f3ede0; }',
      art_slots: [],
    },
    minimal: {
      id: 'minimal',
      name: 'Minimal dark',
      version: 1,
      base: 'none',
      builtin: true,
      description: '',
      css: 'body.theme-minimal { background: #111315; }',
      art_slots: [],
    },
  };
  let activeTheme = 'minimal';
  const wsCalls = [];

  const listSummaries = () => Object.values(themesStore).map((t) => ({
    id: t.id,
    name: t.name,
    version: t.version,
    base: t.base,
    builtin: t.builtin,
    description: t.description,
    css_bytes: t.css.length,
    art_slots: t.art_slots,
  }));

  const makePanel = () => {
    const t = themesStore[activeTheme] || themesStore.minimal;
    return {
      entry_id: 'entry-1',
      title: 'Hall panel',
      dashboard: '',
      viewport: { width: 1280, height: 800 },
      layout: { version: 1, theme: t.id, tiles: [{ entity: 'light.sofa', type: 'light', name: 'Sofa' }] },
      theme: { id: t.id, name: t.name, version: t.version, base: t.base, builtin: t.builtin },
      theme_css: t.builtin ? '' : t.css,
      available_themes: listSummaries(),
      settings: { theme: t.id, color_mode: 'dark', season: 'off', effects: 'on' },
      states: {},
      trends: {},
      sidebar: { enabled: false, title: '', icon: 'mdi:tablet-dashboard', admin_only: true },
    };
  };

  el.hass = {
    connection: { subscribeEvents: async () => () => {} },
    states: {},
    callWS: async (msg) => {
      wsCalls.push(msg);
      if (msg.type === 'flyscreen/panels') return { panels: [makePanel()] };
      if (msg.type === 'flyscreen/dashboards') return { dashboards: [] };
      if (msg.type === 'flyscreen/list_themes') return { themes: listSummaries() };
      if (msg.type === 'flyscreen/get_theme') {
        const found = themesStore[msg.theme_id];
        if (!found) {
          const err = new Error('Theme not found');
          err.code = 'theme_not_found';
          throw err;
        }
        return { ...found };
      }
      if (msg.type === 'flyscreen/save_theme') {
        themesStore[msg.theme_id] = {
          id: msg.theme_id,
          name: msg.name,
          version: 1,
          base: msg.base || 'minimal',
          builtin: false,
          description: msg.description || '',
          css: msg.css || '',
          art_slots: [],
        };
        return { saved: { ...themesStore[msg.theme_id], warnings: [] }, themes: listSummaries(), panel: makePanel(), failed_panels: [] };
      }
      if (msg.type === 'flyscreen/delete_theme') {
        delete themesStore[msg.theme_id];
        if (activeTheme === msg.theme_id) activeTheme = 'minimal';
        return { id: msg.theme_id, deleted: true, themes: listSummaries(), panel: makePanel(), failed_panels: [] };
      }
      if (msg.type === 'flyscreen/set_appearance') {
        if (msg.theme) activeTheme = msg.theme;
        return makePanel();
      }
      return {};
    },
  };
  win.document.body.appendChild(el);
  await new Promise((resolve) => { setTimeout(resolve, 10); });

  // Open Themes tab and inspect built-in comic theme (read-only + Duplicate button shown).
  el.shadowRoot.getElementById('mode-themes').click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  const listBtns = el.shadowRoot.querySelectorAll('#themes-list button');
  assert.equal(listBtns.length, 2);
  listBtns[0].click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });

  assert.equal(el.shadowRoot.getElementById('theme-id-input').readOnly, true);
  assert.equal(el.shadowRoot.getElementById('theme-save-btn').disabled, true);
  assert.equal(el.shadowRoot.getElementById('theme-delete-btn').disabled, true);
  assert.equal(el.shadowRoot.getElementById('theme-duplicate-btn').hidden, false);
  assert.match(el.shadowRoot.getElementById('theme-css-input').value, /body\.theme-comic/);

  // Duplicate built-in comic into a custom editable theme and save it.
  el.shadowRoot.getElementById('theme-duplicate-btn').click();
  assert.equal(el.shadowRoot.getElementById('theme-id-input').value, 'my-comic');
  assert.equal(el.shadowRoot.getElementById('theme-base-select').value, 'comic');
  assert.equal(el.shadowRoot.getElementById('theme-save-btn').disabled, false);

  el.shadowRoot.getElementById('theme-save-btn').click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });

  // Appearance sidebar immediately shows the new custom theme button.
  const customSidebarBtn = el.shadowRoot.getElementById('theme-my-comic');
  assert.ok(customSidebarBtn, 'sidebar renders button for newly saved custom theme');
  customSidebarBtn.click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  assert.ok(wsCalls.some((c) => c.type === 'flyscreen/set_appearance' && c.theme === 'my-comic'));

  // Revisit Themes tab picks up external CSS changes when not dirty.
  themesStore['my-comic'].css = 'body.theme-my-comic { background: #fafafa; }';
  el.shadowRoot.getElementById('mode-preview').click();
  el.shadowRoot.getElementById('mode-themes').click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  assert.equal(el.shadowRoot.getElementById('theme-css-input').value, 'body.theme-my-comic { background: #fafafa; }');

  // Delete custom theme removes it from sidebar and clears editor.
  el.shadowRoot.getElementById('theme-delete-btn').click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  assert.equal(el.shadowRoot.getElementById('theme-my-comic'), null);
  assert.equal(el.shadowRoot.getElementById('theme-id-input').value, '');
});

test('character editor lists, duplicates a built-in under a new id, and saves with rescoped css', async () => {
  const win = bootPreview();
  const sent = [];
  const ninja = {
    id: 'ninja', name: 'Ninja', builtin: true, version: 1, accent: '#2f7fd1',
    css: 'body .character-ninja .fs-title { color: red; }',
  };
  const hass = {
    callWS: async (msg) => {
      sent.push(msg);
      if (msg.type === 'flyscreen/list_packs') return { packs: [{ id: 'ninja', name: 'Ninja', builtin: true }] };
      if (msg.type === 'flyscreen/get_pack') return msg.pack_id === 'ninja' ? ninja : { ...ninja, id: msg.pack_id, builtin: false };
      return { saved: { warnings: [] } };
    },
  };
  const editor = win.document.createElement('flyscreen-pack-editor');
  win.document.body.appendChild(editor);
  await editor.open(hass, 'character');
  const byId = (id) => editor.shadowRoot.getElementById(id);
  byId('list').querySelector('button').click();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(byId('save').disabled, true);
  assert.equal(byId('delete').disabled, true);

  byId('copy').click();
  assert.equal(byId('save').disabled, false);
  byId('id').value = 'space';
  byId('name').value = 'Space';
  byId('save').click();
  await new Promise((resolve) => setImmediate(resolve));
  const save = sent.find((msg) => msg.type === 'flyscreen/save_pack');
  assert.equal(save.kind, 'character');
  assert.equal(save.pack_id, 'space');
  assert.equal(save.css, 'body .character-space .fs-title { color: red; }');
  assert.deepEqual(JSON.parse(save.data), { accent: '#2f7fd1' });
});

test('the pack editor lets a built-in occasion be overridden but not deleted', async () => {
  const win = bootPreview();
  const sent = [];
  const xmas = { id: 'xmas', name: 'Christmas', builtin: true, css: 'body.season-xmas { color: red; }', priority: 10 };
  const hass = {
    callWS: async (msg) => {
      sent.push(msg);
      if (msg.type === 'flyscreen/list_packs') return { packs: [xmas] };
      if (msg.type === 'flyscreen/get_pack') return xmas;
      return { saved: { warnings: [] } };
    },
  };
  const editor = win.document.createElement('flyscreen-pack-editor');
  win.document.body.appendChild(editor);
  await editor.open(hass, 'occasion');
  const byId = (id) => editor.shadowRoot.getElementById(id);
  byId('list').querySelector('button').click();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(byId('save').disabled, false);
  assert.equal(byId('delete').disabled, true);
  byId('save').click();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(sent.find((msg) => msg.type === 'flyscreen/save_pack').pack_id, 'xmas');
});

test('the art tab shows each slot with its prompt and removes an uploaded image', async () => {
  const win = bootPreview();
  const sent = [];
  const slot = {
    pack: 'character-ninja', slot: 'scene', owner: 'Ninja', label: 'Scene', size: '1200x300',
    prompt: 'A dojo.', transparent: true, url: '/flyscreen/art/character-ninja/scene.png?v=1',
  };
  const hass = {
    callWS: async (msg) => {
      sent.push(msg);
      return msg.type === 'flyscreen/list_art' ? { slots: [slot] } : {};
    },
  };
  const art = win.document.createElement('flyscreen-art-manager');
  win.document.body.appendChild(art);
  await art.open(hass);
  const root = art.shadowRoot;
  assert.equal(root.querySelector('p').textContent, 'A dojo. Image size 1200x300 pixels. Solid flat pure magenta (#FF00FF) background, no gradient, no shadows, no floor.');
  assert.ok(root.querySelector('img'));
  [...root.querySelectorAll('button')].find((b) => b.textContent === 'Remove image').click();
  await new Promise((resolve) => setImmediate(resolve));
  const removed = sent.find((msg) => msg.type === 'flyscreen/delete_art');
  assert.deepEqual([removed.pack, removed.slot], ['character-ninja', 'scene']);
});

test('art upload cuts the magenta backdrop out and trims to the subject', () => {
  const win = bootPreview();
  const magenta = [255, 0, 255, 255];
  const blue = [0, 0, 200, 255];
  const rim = [150, 20, 150, 255];
  const picture = (rows) => new win.Uint8ClampedArray(rows.flat().flat());
  const data = picture([
    [magenta, magenta, magenta, magenta],
    [magenta, rim, blue, magenta],
    [magenta, magenta, magenta, magenta],
  ]);

  assert.deepEqual({ ...win.cutOut(data, 4, 3) }, { x: 1, y: 1, width: 2, height: 1 });
  assert.equal(data[3], 0);
  assert.deepEqual(Array.from(data.slice(20, 24)), [20, 20, 20, 125]);
  assert.deepEqual(Array.from(data.slice(24, 28)), blue);

  const photo = picture([[blue, blue], [blue, blue]]);
  assert.equal(win.cutOut(photo, 2, 2), null);
  assert.deepEqual(Array.from(photo.slice(0, 4)), blue);
});

test('settings page saves each control as it changes and hides advanced editors behind the menu', async () => {
  const win = bootPreview();
  const el = win.document.createElement('flyscreen-preview-panel');
  const sent = [];
  const panel = {
    entry_id: 'entry-1',
    title: 'Hall panel',
    connected: true,
    dashboard: 'wall-panel',
    viewport: { width: 1280, height: 800 },
    layout: { version: 1, theme: 'minimal', tiles: [] },
    theme: { id: 'minimal' },
    available_characters: [{ id: 'ninja', name: 'Ninja' }],
    available_occasions: [{ id: 'xmas', name: 'Christmas' }],
    settings: {
      theme: 'minimal', color_mode: 'auto', season: 'auto', effects: 'on', character: 'none',
      brightness: 80, idle_timeout: 90, return_after: 60, wake_sensor: '', shortcut_package: '',
    },
    states: {},
    sidebar: { enabled: false, title: '', icon: 'mdi:tablet-dashboard', admin_only: true },
  };
  el.hass = {
    connection: { subscribeEvents: async () => () => {} },
    states: {
      'binary_sensor.hall': { state: 'off', attributes: { device_class: 'motion', friendly_name: 'Hall motion' } },
      'binary_sensor.door': { state: 'off', attributes: { device_class: 'door' } },
    },
    callWS: async (msg) => {
      sent.push(msg);
      if (msg.type === 'flyscreen/panels') return { panels: [panel] };
      if (msg.type === 'flyscreen/dashboards') return { dashboards: [{ url_path: 'wall-panel', title: 'Wall Panel' }] };
      if (msg.type.startsWith('flyscreen/list')) return { packs: [], widgets: [], themes: [] };
      return panel;
    },
  };
  win.document.body.appendChild(el);
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  const byId = (id) => el.shadowRoot.getElementById(id);
  const change = async (id, value, prop = 'value') => {
    byId(id)[prop] = value;
    byId(id).dispatchEvent(new win.Event('change'));
    await new Promise((resolve) => { setTimeout(resolve, 10); });
    return sent[sent.length - 1];
  };

  assert.equal(byId('edit-pages').getAttribute('href'), '/wall-panel?edit=1');
  assert.equal(byId('idle-select').value, '90', 'a value outside the presets stays selected');
  assert.deepEqual([...byId('wake-select').options].map((o) => o.value), ['', 'binary_sensor.hall']);

  assert.equal((await change('brightness', '35')).brightness, 35);
  assert.equal((await change('wake-select', 'binary_sensor.hall')).wake_sensor, 'binary_sensor.hall');
  assert.equal((await change('effects-toggle', false, 'checked')).effects, 'off');
  assert.equal((await change('sidebar-enabled', true, 'checked')).type, 'flyscreen/set_sidebar');
  byId('decor-ninja').click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  assert.equal(sent[sent.length - 1].character, 'ninja');

  assert.equal(byId('menu').hidden, true);
  byId('menu-btn').click();
  assert.equal(byId('menu').hidden, false);
  byId('mode-themes').click();
  assert.equal(byId('menu').hidden, true);
  assert.equal(byId('sidebar').hidden, true);
  assert.equal(byId('back-bar').hidden, false);
  byId('mode-preview').click();
  assert.equal(byId('sidebar').hidden, false);
});

test('settings page reverts a failed save, closes its menu and keeps the preview tappable', async () => {
  const win = bootPreview();
  const el = win.document.createElement('flyscreen-preview-panel');
  el.narrow = true;
  const panel = {
    entry_id: 'entry-1',
    title: 'Hall panel',
    connected: false,
    viewport: { width: 1280, height: 800 },
    layout: { version: 1, theme: 'minimal', tiles: [] },
    settings: { brightness: 80 },
    states: {},
    sidebar: { enabled: false },
  };
  el.hass = {
    connection: { subscribeEvents: async () => () => {} },
    states: {},
    callWS: async (msg) => {
      if (msg.type === 'flyscreen/panels') return { panels: [panel] };
      if (msg.type === 'flyscreen/dashboards') return { dashboards: [] };
      if (msg.type === 'flyscreen/inspect') return { diagnostics: { imported_count: 0 }, allowlist: {} };
      throw new Error('Nope');
    },
  };
  win.document.body.appendChild(el);
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  const byId = (id) => el.shadowRoot.getElementById(id);
  const posted = [];
  Object.defineProperty(byId('frame'), 'contentWindow', { value: { postMessage: (msg) => posted.push(msg) } });
  el._iframeReady = true;
  el._pushPreview();
  assert.equal(posted[0].interactive, true);

  let toggled = 0;
  el.addEventListener('hass-toggle-menu', () => { toggled += 1; });
  assert.equal(byId('ha-menu-btn').hidden, false);
  byId('ha-menu-btn').click();
  assert.equal(toggled, 1);

  byId('brightness').focus();
  byId('brightness').value = '30';
  byId('brightness').dispatchEvent(new win.Event('change'));
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  assert.equal(byId('brightness').value, '80');
  assert.equal(byId('notice').textContent, 'Nope');

  byId('menu-btn').click();
  byId('tab-device').click();
  assert.equal(byId('menu').hidden, true);
  byId('menu-btn').click();
  byId('menu').dispatchEvent(new win.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  assert.equal(byId('menu').hidden, true);

  byId('mode-inspect').click();
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  assert.doesNotMatch(byId('inspect').textContent, /Compiled tiles/);
});

test('widget pages are added, edited and removed from the This page tab', async () => {
  const win = bootPreview();
  const el = win.document.createElement('flyscreen-preview-panel');
  const sent = [];
  const widget = {
    name: 'star-chart',
    title: 'Star chart',
    services: ['input_boolean.turn_on'],
    settings: [
      { key: 'name', type: 'text', label: 'Name' },
      { key: 'items', type: 'toggles', label: 'Jobs' },
    ],
  };
  let pages = [];
  const panel = {
    entry_id: 'entry-1',
    title: 'Hall panel',
    viewport: { width: 1280, height: 800 },
    layout: { version: 1, theme: 'minimal', tiles: [] },
    settings: {},
    states: {},
    sidebar: { enabled: false },
  };
  el.hass = {
    connection: { subscribeEvents: async () => () => {} },
    states: { 'input_boolean.teeth': { state: 'off', attributes: { friendly_name: 'Teeth' } }, 'light.sofa': { state: 'off', attributes: {} } },
    callWS: async (msg) => {
      sent.push(msg);
      if (msg.type === 'flyscreen/panels') return { panels: [panel] };
      if (msg.type === 'flyscreen/dashboards') return { dashboards: [] };
      if (msg.type === 'flyscreen/widget_pages') return { widgets: [widget], pages };
      if (msg.type === 'flyscreen/save_widget_page') {
        pages = [{ path: 'jobs', title: msg.title, widget: msg.widget, config: msg.config, allow: { services: widget.services } }];
        return { path: 'jobs', panel, reloaded: true };
      }
      if (msg.type === 'flyscreen/delete_widget_page') {
        pages = [];
        return { panel, reloaded: true };
      }
      return panel;
    },
  };
  win.document.body.appendChild(el);
  const tick = () => new Promise((resolve) => { setTimeout(resolve, 10); });
  await tick();
  const byId = (id) => el.shadowRoot.getElementById(id);
  const last = (type) => sent.filter((m) => m.type === type).pop();

  assert.equal(byId('tab-page').hidden, true);
  assert.equal(byId('add-page').hidden, false);
  byId('add-page').click();
  assert.match(byId('page-grants').textContent, /input_boolean\.turn_on/);
  byId('page-add').click();
  await tick();
  assert.equal(last('flyscreen/save_widget_page').title, 'Star chart');
  assert.equal(byId('tab-page').hidden, false);
  assert.equal(byId('ws-items').querySelectorAll('input[type="checkbox"]').length, 1);

  const box = byId('ws-items').querySelector('input[type="checkbox"]');
  box.checked = true;
  box.dispatchEvent(new win.Event('change'));
  await tick();
  assert.deepEqual(JSON.parse(JSON.stringify(last('flyscreen/save_widget_page').config)), {
    name: '',
    items: [{ entity: 'input_boolean.teeth', label: 'Teeth' }],
  });

  el._showView('home');
  assert.equal(byId('tab-page').hidden, true);
  assert.equal(byId('style-tab').hidden, false);
  el._showView('jobs');
  assert.equal(byId('page-tab').hidden, false);

  byId('page-remove').click();
  assert.equal(last('flyscreen/delete_widget_page'), undefined, 'removing needs a second tap');
  byId('page-remove').click();
  await tick();
  assert.equal(last('flyscreen/delete_widget_page').path, 'jobs');
  assert.equal(byId('tab-page').hidden, true);
});

test('widget page form keeps missing values, clears colours and recovers from failures', async () => {
  const win = bootPreview();
  const el = win.document.createElement('flyscreen-preview-panel');
  const sent = [];
  const widget = {
    name: 'w',
    title: 'W',
    settings: [
      { key: 'who', type: 'character', label: 'Character' },
      { key: 'tint', type: 'color', label: 'Colour' },
    ],
  };
  const page = { path: 'jobs', title: 'Jobs', widget: 'w', config: { who: 'gone', tint: '#112233' } };
  const panel = {
    entry_id: 'entry-1',
    title: 'Hall panel',
    viewport: { width: 1280, height: 800 },
    layout: { version: 1, theme: 'minimal', tiles: [] },
    settings: {},
    states: {},
    available_characters: [],
    sidebar: { enabled: false },
  };
  let loadFails = false;
  el.hass = {
    connection: { subscribeEvents: async () => () => {} },
    states: {},
    callWS: async (msg) => {
      sent.push(msg);
      if (msg.type === 'flyscreen/panels') return { panels: [panel] };
      if (msg.type === 'flyscreen/dashboards') return { dashboards: [] };
      if (msg.type === 'flyscreen/widget_pages') {
        if (loadFails) throw new Error('bad yaml');
        return { widgets: [widget], pages: [page] };
      }
      throw new Error('Nope');
    },
  };
  win.document.body.appendChild(el);
  const tick = () => new Promise((resolve) => { setTimeout(resolve, 10); });
  await tick();
  const byId = (id) => el.shadowRoot.getElementById(id);

  el._showView('jobs-widget');
  assert.equal(byId('page-tab').hidden, false);
  assert.equal(byId('ws-who').value, 'gone');

  byId('ws-tint-clear').click();
  await tick();
  assert.deepEqual(JSON.parse(JSON.stringify(sent.filter((m) => m.type === 'flyscreen/save_widget_page')[0].config)), {
    who: 'gone',
    tint: '',
  });
  assert.equal(byId('notice').textContent, 'Nope');
  assert.equal(byId('ws-tint').value, '#112233', 'a failed save puts the stored value back');

  byId('page-remove').click();
  byId('page-remove').click();
  await tick();
  assert.equal(byId('page-remove').textContent, 'Remove this page');

  loadFails = true;
  await el._loadWidgetPages();
  assert.match(byId('pages-error').textContent, /bad yaml/);
});

test('make-your-own forms save a theme and a character and put them to use', async () => {
  const win = bootPreview();
  const el = win.document.createElement('flyscreen-preview-panel');
  const sent = [];
  const panel = {
    entry_id: 'entry-1',
    title: 'Hall panel',
    viewport: { width: 1280, height: 800 },
    layout: { version: 1, theme: 'minimal', tiles: [] },
    settings: {},
    states: {},
    available_themes: [{ id: 'sea', name: 'Sea' }],
    available_characters: [],
    sidebar: { enabled: false },
  };
  el.hass = {
    connection: { subscribeEvents: async () => () => {} },
    states: {},
    callWS: async (msg) => {
      sent.push(msg);
      if (msg.type === 'flyscreen/panels') return { panels: [panel] };
      if (msg.type === 'flyscreen/dashboards') return { dashboards: [] };
      return panel;
    },
  };
  win.document.body.appendChild(el);
  const tick = () => new Promise((resolve) => { setTimeout(resolve, 10); });
  await tick();
  const byId = (id) => el.shadowRoot.getElementById(id);
  const last = (type) => sent.filter((m) => m.type === type).pop();

  byId('make-theme').click();
  byId('make-theme-save').click();
  assert.equal(last('flyscreen/save_theme'), undefined, 'a name is required');
  byId('make-theme-name').value = 'Sea';
  byId('make-theme-accent').value = '#ffffff';
  byId('make-theme-save').click();
  await tick();
  assert.equal(last('flyscreen/save_theme').theme_id, 'sea-2', 'an existing theme is not overwritten');
  assert.match(last('flyscreen/save_theme').css, /body\.theme-sea-2\[class\] \.tile\.is-on.*color: #111111/);
  assert.equal(last('flyscreen/set_appearance').theme, 'sea-2');
  assert.equal(byId('theme-maker').firstChild, null);

  byId('make-character').click();
  byId('make-character-name').value = 'Space Cadet';
  byId('make-character-ranks').value = 'Cadet, , Captain';
  byId('make-character-save').click();
  await tick();
  const saved = last('flyscreen/save_pack');
  assert.equal(saved.pack_id, 'space-cadet');
  assert.deepEqual(JSON.parse(saved.data).ranks, ['Cadet', 'Captain']);
  assert.equal(last('flyscreen/set_appearance').character, 'space-cadet');
});

test('a character made from a widget page is saved into it and never reuses an ID', async () => {
  const win = bootPreview();
  const el = win.document.createElement('flyscreen-preview-panel');
  const sent = [];
  const widget = { name: 'w', title: 'W', settings: [{ key: 'who', type: 'character', label: 'Character' }] };
  const panel = {
    entry_id: 'entry-1',
    title: 'Hall panel',
    viewport: { width: 1280, height: 800 },
    layout: { version: 1, theme: 'minimal', tiles: [] },
    settings: {},
    states: {},
    available_characters: [],
    sidebar: { enabled: false },
  };
  el.hass = {
    connection: { subscribeEvents: async () => () => {} },
    states: {},
    callWS: async (msg) => {
      sent.push(msg);
      if (msg.type === 'flyscreen/panels') return { panels: [panel] };
      if (msg.type === 'flyscreen/dashboards') return { dashboards: [] };
      if (msg.type === 'flyscreen/widget_pages') {
        return { widgets: [widget], pages: [{ path: 'jobs', title: 'Jobs', widget: 'w', config: {} }] };
      }
      return { reloaded: true, path: 'jobs', panel };
    },
  };
  win.document.body.appendChild(el);
  const tick = () => new Promise((resolve) => { setTimeout(resolve, 10); });
  await tick();
  const byId = (id) => el.shadowRoot.getElementById(id);
  el._showView('jobs');

  for (const expected of ['cadet', 'cadet-2']) {
    byId('ws-who-own').click();
    byId('make-character-name').value = 'Cadet';
    byId('make-character-save').click();
    await tick();
    assert.equal(byId('ws-who').value, expected);
    assert.equal(sent.filter((m) => m.type === 'flyscreen/save_widget_page').pop().config.who, expected);
  }
});
