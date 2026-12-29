function cloneLayout(layout) {
  return JSON.parse(JSON.stringify(layout));
}

function cleanTileForSave(tile) {
  const out = { entity: tile.entity, type: tile.type };
  if (typeof tile.name === 'string' && tile.name.trim()) {
    out.name = tile.name.trim().slice(0, 80);
  }
  if (tile.span === 2) out.span = 2;
  if (typeof tile.unit === 'string' && tile.unit) out.unit = tile.unit.slice(0, 16);
  if (typeof tile.step === 'number') out.step = tile.step;
  return out;
}

class FlyscreenPreviewPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._hass = null;
    this._panels = [];
    this._entities = [];
    this._dashboards = [];
    this._selectedId = null;
    this._draft = null;
    this._dirty = false;
    this._mode = 'preview'; // 'preview' (unsaved edits, taps off) | 'dashboard' (saved layout, taps on)
    this._matchTablet = false;
    this._editorOpen = true;
    this._entityFilter = '';
    this._notice = '';
    this._noticeError = false;
    this._unsubStates = null;
    this._rendered = false;
    this._resizeObserver = null;
    this._iframeReady = false;
    this._refreshTimer = null;
    this._onMessage = this._handleFrameMessage.bind(this);
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (!this._rendered) {
      this._render();
      this._rendered = true;
    }
    if (first) {
      window.addEventListener('message', this._onMessage);
      this._loadAll();
      this._subscribeStates();
    }
  }

  disconnectedCallback() {
    window.removeEventListener('message', this._onMessage);
    if (this._unsubStates) {
      this._unsubStates();
      this._unsubStates = null;
    }
    if (this._refreshTimer) {
      clearTimeout(this._refreshTimer);
      this._refreshTimer = null;
    }
    if (this._resizeObserver) {
      this._resizeObserver.disconnect();
      this._resizeObserver = null;
    }
  }

  _selectedPanel() {
    return this._panels.find((p) => p.entry_id === this._selectedId) || this._panels[0] || null;
  }

  async _loadAll() {
    await Promise.all([this._loadPanels(true), this._loadEntities(), this._loadDashboards()]);
  }

  async _loadPanels(resetDraft = false) {
    try {
      const res = await this._hass.callWS({ type: 'flyscreen/panels' });
      this._panels = res.panels || [];
      if (this._panels.length && !this._panels.some((p) => p.entry_id === this._selectedId)) {
        this._selectedId = this._panels[0].entry_id;
        resetDraft = true;
      }
      if (resetDraft || !this._dirty) {
        this._resetDraftFromPanel();
      }
      this._updateUI();
      this._pushPreview();
    } catch (err) {
      const msg = this.shadowRoot.getElementById('empty');
      if (msg) msg.textContent = `Could not load Flyscreen panels: ${err.message || err}`;
    }
  }

  async _loadEntities() {
    try {
      const res = await this._hass.callWS({ type: 'flyscreen/entities' });
      this._entities = res.entities || [];
      this._renderEntityPicker();
    } catch {
      this._entities = [];
    }
  }

  async _loadDashboards() {
    try {
      const res = await this._hass.callWS({ type: 'flyscreen/dashboards' });
      this._dashboards = res.dashboards || [];
      this._renderDashboardSelect();
    } catch {
      this._dashboards = [];
    }
  }

  _resetDraftFromPanel() {
    const panel = this._selectedPanel();
    if (!panel) {
      this._draft = null;
      this._dirty = false;
      return;
    }
    this._draft = cloneLayout(panel.layout);
    this._draft.theme = panel.settings.theme || panel.layout.theme || 'minimal';
    this._dirty = false;
  }

  async _subscribeStates() {
    if (!this._hass || !this._hass.connection || this._unsubStates) return;
    this._unsubStates = await this._hass.connection.subscribeEvents((event) => {
      const panel = this._selectedPanel();
      if (!panel) return;
      const entityId = event.data.entity_id;
      const activeLayout = this._activeLayout();
      if (!activeLayout || !activeLayout.tiles.some((t) => t.entity === entityId)) return;
      if (this._refreshTimer) clearTimeout(this._refreshTimer);
      this._refreshTimer = setTimeout(() => {
        this._refreshTimer = null;
        this._loadPanels(false);
      }, 200);
    }, 'state_changed');
  }

  _activeLayout() {
    const panel = this._selectedPanel();
    if (!panel) return null;
    if (this._mode === 'dashboard') return panel.layout;
    return this._draft || panel.layout;
  }

  _mergedStates() {
    const panel = this._selectedPanel();
    const out = panel ? { ...panel.states } : {};
    const layout = this._activeLayout();
    if (!layout || !this._hass?.states) return out;
    layout.tiles.forEach((tile) => {
      if (out[tile.entity]) return;
      const st = this._hass.states[tile.entity];
      if (!st) {
        out[tile.entity] = { state: 'unavailable' };
        return;
      }
      const drawn = { state: tile.type === 'scene' && st.state !== 'unavailable' ? 'ready' : st.state };
      if (tile.type === 'light' && typeof st.attributes?.brightness === 'number') {
        drawn.brightness = Math.max(1, Math.round((st.attributes.brightness / 255) * 100));
      } else if (tile.type === 'cover' && typeof st.attributes?.current_position === 'number') {
        drawn.position = st.attributes.current_position;
      } else if (tile.type === 'climate') {
        if (typeof st.attributes?.current_temperature === 'number') {
          drawn.current_temperature = st.attributes.current_temperature;
        }
        if (typeof st.attributes?.temperature === 'number') {
          drawn.temperature = st.attributes.temperature;
        }
        if (typeof st.attributes?.min_temp === 'number') drawn.min_temp = st.attributes.min_temp;
        if (typeof st.attributes?.max_temp === 'number') drawn.max_temp = st.attributes.max_temp;
        if (Array.isArray(st.attributes?.hvac_modes)) drawn.hvac_modes = st.attributes.hvac_modes;
      } else if (tile.type === 'sensor') {
        const unit = tile.unit || st.attributes?.unit_of_measurement;
        if (unit) drawn.unit = String(unit);
      }
      out[tile.entity] = drawn;
    });
    return out;
  }

  _resolvedLayout(layout) {
    const states = this._hass?.states || {};
    return {
      ...layout,
      tiles: layout.tiles.map((tile) => {
        if (typeof tile.name === 'string' && tile.name.trim()) return tile;
        const st = states[tile.entity];
        return { ...tile, name: st?.attributes?.friendly_name || tile.entity };
      }),
    };
  }

  async _handleFrameMessage(event) {
    const frame = this.shadowRoot.getElementById('frame');
    if (event.origin !== window.location.origin) return;
    if (!frame || event.source !== frame.contentWindow) return;
    if (!event.data || event.data.type !== 'flyscreen-command') return;
    if (this._mode !== 'dashboard') return;
    const panel = this._selectedPanel();
    const cmd = event.data.payload;
    if (!panel || !cmd || cmd.type !== 'set') return;
    const wsCmd = {
      type: 'flyscreen/command',
      entry_id: panel.entry_id,
      entity: cmd.entity,
    };
    if (cmd.state !== undefined) wsCmd.state = cmd.state;
    if (cmd.action !== undefined) wsCmd.action = cmd.action;
    if (cmd.brightness_pct !== undefined) wsCmd.brightness_pct = cmd.brightness_pct;
    if (cmd.temperature !== undefined) wsCmd.temperature = cmd.temperature;
    if (cmd.hvac_mode !== undefined) wsCmd.hvac_mode = cmd.hvac_mode;
    let ok = false;
    try {
      const res = await this._hass.callWS(wsCmd);
      ok = !!res.ok;
    } catch {
      ok = false;
    }
    frame.contentWindow?.postMessage(
      { type: 'flyscreen-result', id: cmd.id, ok },
      window.location.origin,
    );
  }

  _pushPreview() {
    const panel = this._selectedPanel();
    const stage = this.shadowRoot.getElementById('stage');
    const empty = this.shadowRoot.getElementById('empty');
    const frame = this.shadowRoot.getElementById('frame');
    if (!panel) {
      if (stage) stage.hidden = true;
      if (empty) empty.hidden = false;
      return;
    }
    if (stage) stage.hidden = false;
    if (empty) empty.hidden = true;
    this._fitFrame();
    const layout = this._activeLayout();
    const themeId = this._mode === 'dashboard' ? panel.settings.theme : layout.theme;
    if (frame && frame.contentWindow && this._iframeReady) {
      frame.contentWindow.postMessage(
        {
          type: 'flyscreen-preview',
          interactive: this._mode === 'dashboard',
          layout: this._resolvedLayout(layout),
          theme: { ...panel.theme, id: themeId },
          settings: { ...panel.settings, theme: themeId },
          page_version: panel.page_version,
          states: this._mergedStates(),
        },
        window.location.origin,
      );
    }
  }

  _fitFrame() {
    const panel = this._selectedPanel();
    const wrap = this.shadowRoot.getElementById('stage');
    const box = this.shadowRoot.getElementById('frame-box');
    const frame = this.shadowRoot.getElementById('frame');
    if (!panel || !wrap || !box || !frame) return;
    if (this._mode === 'dashboard' && !this._matchTablet) {
      frame.style.width = '100%';
      frame.style.height = '100%';
      frame.style.transform = 'none';
      box.style.width = '100%';
      box.style.height = '100%';
      return;
    }
    const vw = panel.viewport?.width || 1280;
    const vh = panel.viewport?.height || 800;
    const availW = Math.max(200, wrap.clientWidth - 32);
    const availH = Math.max(200, wrap.clientHeight - 32);
    const scale = Math.min(availW / vw, availH / vh, 1);
    frame.style.width = `${vw}px`;
    frame.style.height = `${vh}px`;
    frame.style.transform = `scale(${scale})`;
    box.style.width = `${Math.round(vw * scale)}px`;
    box.style.height = `${Math.round(vh * scale)}px`;
  }

  _setNotice(text, isError = false) {
    this._notice = text;
    this._noticeError = isError;
    const el = this.shadowRoot.getElementById('notice');
    if (!el) return;
    el.textContent = text;
    el.hidden = !text;
    el.classList.toggle('is-error', isError);
  }

  _markDirty() {
    this._dirty = true;
    this._mode = 'preview';
    this._updateUI();
    this._pushPreview();
  }

  _updateUI() {
    const panel = this._selectedPanel();
    const select = this.shadowRoot.getElementById('panel-select');
    const badge = this.shadowRoot.getElementById('meta');
    const modePill = this.shadowRoot.getElementById('mode-pill');
    const dirtyPill = this.shadowRoot.getElementById('dirty-pill');
    const previewBtn = this.shadowRoot.getElementById('mode-preview');
    const dashBtn = this.shadowRoot.getElementById('mode-dashboard');
    const matchBtn = this.shadowRoot.getElementById('match-tablet');
    const editor = this.shadowRoot.getElementById('editor');
    const comicBtn = this.shadowRoot.getElementById('theme-comic');
    const minimalBtn = this.shadowRoot.getElementById('theme-minimal');
    const modeSel = this.shadowRoot.getElementById('color-mode-select');
    const seasonSel = this.shadowRoot.getElementById('season-select');
    const effectsSel = this.shadowRoot.getElementById('effects-select');
    const saveBtn = this.shadowRoot.getElementById('save-btn');
    const discardBtn = this.shadowRoot.getElementById('discard-btn');

    if (select) {
      select.innerHTML = '';
      this._panels.forEach((p) => {
        const opt = document.createElement('option');
        opt.value = p.entry_id;
        opt.textContent = p.title;
        opt.selected = p.entry_id === this._selectedId;
        select.appendChild(opt);
      });
    }
    if (panel && badge) {
      const vw = panel.viewport?.width || 1280;
      const vh = panel.viewport?.height || 800;
      const conn = panel.connected ? 'Connected' : 'Offline';
      badge.textContent = `${conn} · ${vw}×${vh} · v${panel.layout.version}`;
    }
    if (modePill) {
      modePill.textContent = this._mode === 'dashboard' ? 'Live taps' : 'Taps disabled';
      modePill.classList.toggle('is-live', this._mode === 'dashboard');
    }
    if (dirtyPill) dirtyPill.hidden = !this._dirty;
    if (previewBtn) previewBtn.classList.toggle('is-active', this._mode === 'preview');
    if (dashBtn) dashBtn.classList.toggle('is-active', this._mode === 'dashboard');
    if (matchBtn) {
      matchBtn.hidden = this._mode !== 'dashboard';
      matchBtn.classList.toggle('is-active', this._matchTablet);
    }
    if (editor) editor.hidden = !this._editorOpen || !panel;
    const activeTheme = this._draft?.theme || panel?.settings?.theme || 'minimal';
    if (comicBtn && minimalBtn) {
      comicBtn.classList.toggle('is-active', activeTheme === 'comic');
      minimalBtn.classList.toggle('is-active', activeTheme === 'minimal');
    }
    if (panel && modeSel) modeSel.value = panel.settings.color_mode || 'auto';
    if (panel && seasonSel) seasonSel.value = panel.settings.season || 'auto';
    if (panel && effectsSel) effectsSel.value = panel.settings.effects || 'on';
    if (saveBtn) saveBtn.disabled = !this._dirty || !this._draft || this._draft.tiles.length === 0;
    if (discardBtn) discardBtn.disabled = !this._dirty;
    this._renderTileList();
    this._renderEntityPicker();
  }

  _renderDashboardSelect() {
    const sel = this.shadowRoot.getElementById('dashboard-select');
    if (!sel) return;
    sel.innerHTML = '';
    if (!this._dashboards.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = 'No dashboards found';
      sel.appendChild(opt);
      return;
    }
    this._dashboards.forEach((d) => {
      const opt = document.createElement('option');
      opt.value = d.url_path === null ? '__default__' : d.url_path;
      opt.textContent = d.title;
      sel.appendChild(opt);
    });
  }

  _renderEntityPicker() {
    const sel = this.shadowRoot.getElementById('add-entity-select');
    if (!sel) return;
    const used = new Set((this._draft?.tiles || []).map((t) => t.entity));
    const needle = this._entityFilter.trim().toLowerCase();
    sel.innerHTML = '';
    const matches = this._entities.filter((e) => {
      if (used.has(e.entity_id)) return false;
      if (!needle) return true;
      return `${e.name} ${e.entity_id} ${e.area} ${e.domain}`.toLowerCase().includes(needle);
    });
    if (!matches.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = 'No matching entities';
      sel.appendChild(opt);
      return;
    }
    matches.slice(0, 200).forEach((e) => {
      const opt = document.createElement('option');
      opt.value = e.entity_id;
      const areaPrefix = e.area ? `${e.area} · ` : '';
      opt.textContent = `${areaPrefix}${e.name} (${e.domain})`;
      sel.appendChild(opt);
    });
  }

  _renderTileList() {
    const list = this.shadowRoot.getElementById('tile-list');
    if (!list) return;
    list.innerHTML = '';
    const tiles = this._draft?.tiles || [];
    if (!tiles.length) {
      const empty = document.createElement('div');
      empty.className = 'hint';
      empty.textContent = 'No tiles yet. Add an entity below, generate from areas, or import a dashboard.';
      list.appendChild(empty);
      return;
    }
    tiles.forEach((tile, idx) => {
      const row = document.createElement('div');
      row.className = 'tile-row';

      const top = document.createElement('div');
      top.className = 'tile-row-top';
      const meta = document.createElement('span');
      meta.className = 'tile-entity';
      meta.textContent = `${tile.type} · ${tile.entity}`;
      top.appendChild(meta);

      const controls = document.createElement('div');
      controls.className = 'tile-row-actions';

      const spanBtn = document.createElement('button');
      spanBtn.type = 'button';
      spanBtn.className = 'mini' + (tile.span === 2 ? ' is-active' : '');
      spanBtn.textContent = tile.span === 2 ? '2×' : '1×';
      spanBtn.title = 'Toggle wide tile';
      spanBtn.addEventListener('click', () => {
        tile.span = tile.span === 2 ? 1 : 2;
        if (tile.span === 1) delete tile.span;
        this._markDirty();
      });

      const upBtn = document.createElement('button');
      upBtn.type = 'button';
      upBtn.className = 'mini';
      upBtn.textContent = '↑';
      upBtn.disabled = idx === 0;
      upBtn.title = 'Move up';
      upBtn.addEventListener('click', () => {
        const tmp = tiles[idx - 1];
        tiles[idx - 1] = tiles[idx];
        tiles[idx] = tmp;
        this._markDirty();
      });

      const downBtn = document.createElement('button');
      downBtn.type = 'button';
      downBtn.className = 'mini';
      downBtn.textContent = '↓';
      downBtn.disabled = idx === tiles.length - 1;
      downBtn.title = 'Move down';
      downBtn.addEventListener('click', () => {
        const tmp = tiles[idx + 1];
        tiles[idx + 1] = tiles[idx];
        tiles[idx] = tmp;
        this._markDirty();
      });

      const rmBtn = document.createElement('button');
      rmBtn.type = 'button';
      rmBtn.className = 'mini danger';
      rmBtn.textContent = '×';
      rmBtn.title = 'Remove tile';
      rmBtn.addEventListener('click', () => {
        tiles.splice(idx, 1);
        this._markDirty();
      });

      controls.append(spanBtn, upBtn, downBtn, rmBtn);
      top.appendChild(controls);

      const nameInput = document.createElement('input');
      nameInput.type = 'text';
      nameInput.className = 'tile-name';
      nameInput.placeholder = this._hass?.states?.[tile.entity]?.attributes?.friendly_name || tile.entity;
      nameInput.value = tile.name || '';
      nameInput.maxLength = 80;
      nameInput.addEventListener('input', (e) => {
        const val = e.target.value;
        if (val.trim()) tile.name = val;
        else delete tile.name;
        this._dirty = true;
        this._mode = 'preview';
        const saveBtn = this.shadowRoot.getElementById('save-btn');
        const discardBtn = this.shadowRoot.getElementById('discard-btn');
        const dirtyPill = this.shadowRoot.getElementById('dirty-pill');
        if (saveBtn) saveBtn.disabled = this._draft.tiles.length === 0;
        if (discardBtn) discardBtn.disabled = false;
        if (dirtyPill) dirtyPill.hidden = false;
        this._pushPreview();
      });

      row.append(top, nameInput);
      list.appendChild(row);
    });
  }

  async _setAppearance(changes) {
    const panel = this._selectedPanel();
    if (!panel) return;
    try {
      const updated = await this._hass.callWS({
        type: 'flyscreen/set_appearance',
        entry_id: panel.entry_id,
        ...changes,
      });
      this._replacePanel(updated, false);
    } catch (err) {
      this._setNotice(err.message || 'Could not update appearance.', true);
    }
  }

  _setDraftTheme(theme) {
    if (!this._draft) return;
    this._draft.theme = theme;
    this._setNotice('');
    this._markDirty();
  }

  _addSelectedEntity() {
    const sel = this.shadowRoot.getElementById('add-entity-select');
    const entityId = sel?.value;
    if (!entityId || !this._draft) return;
    if (this._draft.tiles.some((t) => t.entity === entityId)) return;
    if (this._draft.tiles.length >= 64) {
      this._setNotice('Maximum of 64 tiles reached.', true);
      return;
    }
    const domain = entityId.split('.')[0];
    const tile = { entity: entityId, type: domain };
    if (domain === 'climate') tile.span = 2;
    this._draft.tiles.push(tile);
    this._setNotice('');
    this._markDirty();
  }

  async _generateFromAreas() {
    if (!this._draft) return;
    try {
      const res = await this._hass.callWS({
        type: 'flyscreen/generate_layout',
        theme: this._draft.theme || 'minimal',
      });
      if (!res.layout) {
        this._setNotice('No eligible entities found in Home Assistant.', true);
        return;
      }
      this._draft = cloneLayout(res.layout);
      this._setNotice(`Generated ${res.layout.tiles.length} tiles from HA areas. Review and click Save.`);
      this._markDirty();
    } catch (err) {
      this._setNotice(err.message || 'Could not generate layout.', true);
    }
  }

  async _importDashboard() {
    if (!this._draft) return;
    const sel = this.shadowRoot.getElementById('dashboard-select');
    const rawVal = sel?.value;
    if (!rawVal) {
      this._setNotice('No Lovelace dashboard selected.', true);
      return;
    }
    const urlPath = rawVal === '__default__' ? null : rawVal;
    try {
      const res = await this._hass.callWS({
        type: 'flyscreen/import_dashboard',
        url_path: urlPath,
        theme: this._draft.theme || 'minimal',
      });
      if (!res.layout) {
        this._setNotice('No supported entities found in that dashboard.', true);
        return;
      }
      this._draft = cloneLayout(res.layout);
      const parts = [`Imported ${res.imported_count} tiles`];
      if (res.skipped_entities?.length) parts.push(`${res.skipped_entities.length} unsupported entities skipped`);
      if (res.truncated_count) parts.push(`${res.truncated_count} truncated`);
      this._setNotice(`${parts.join(', ')}. Review and click Save.`);
      this._markDirty();
    } catch (err) {
      this._setNotice(err.message || 'Dashboard import failed.', true);
    }
  }

  async _saveLayout() {
    const panel = this._selectedPanel();
    if (!panel || !this._draft || !this._draft.tiles.length) return;
    const payload = {
      version: Math.min(10000, (panel.layout.version || 1) + 1),
      theme: this._draft.theme || 'minimal',
      tiles: this._draft.tiles.map(cleanTileForSave),
    };
    if (typeof this._draft.columns === 'number') payload.columns = this._draft.columns;
    try {
      const updated = await this._hass.callWS({
        type: 'flyscreen/save_layout',
        entry_id: panel.entry_id,
        layout: payload,
      });
      this._replacePanel(updated, true);
      this._setNotice(`Saved layout v${updated.layout.version} and pushed to panel.`);
    } catch (err) {
      this._setNotice(err.message || 'Could not save layout.', true);
    }
  }

  async _reloadLayout() {
    const panel = this._selectedPanel();
    if (!panel) return;
    try {
      const updated = await this._hass.callWS({
        type: 'flyscreen/reload',
        entry_id: panel.entry_id,
      });
      this._replacePanel(updated, true);
      this._setNotice(`Reloaded layout v${updated.layout.version} from disk.`);
    } catch (err) {
      this._setNotice(err.message || 'Layout reload failed.', true);
    }
  }

  _replacePanel(updated, resetDraft) {
    const idx = this._panels.findIndex((p) => p.entry_id === updated.entry_id);
    if (idx >= 0) this._panels[idx] = updated;
    if (resetDraft) this._resetDraftFromPanel();
    this._updateUI();
    this._pushPreview();
  }

  _render() {
    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: flex;
          flex-direction: column;
          height: 100vh;
          background: var(--primary-background-color, #111315);
          color: var(--primary-text-color, #f1efe8);
          font-family: var(--paper-font-body1_-_font-family, sans-serif);
        }
        [hidden] { display: none !important; }
        .bar {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          gap: 8px;
          padding: 10px 14px;
          background: var(--card-background-color, #1c1f24);
          border-bottom: 1px solid var(--divider-color, #2c313a);
        }
        .title { font-weight: 700; font-size: 15px; margin-right: 4px; }
        .pill {
          font-size: 12px;
          padding: 3px 9px;
          border-radius: 999px;
          background: rgba(245, 158, 11, 0.18);
          color: #f59e0b;
          font-weight: 600;
        }
        .pill.is-live {
          background: rgba(34, 197, 94, 0.18);
          color: #22c55e;
        }
        .pill.is-dirty {
          background: rgba(59, 130, 246, 0.2);
          color: #60a5fa;
        }
        .meta { font-size: 12px; opacity: 0.78; margin-left: auto; }
        select, button, input {
          font: inherit;
          font-size: 13px;
          padding: 6px 10px;
          border-radius: 6px;
          border: 1px solid var(--divider-color, #3a404c);
          background: var(--primary-background-color, #111315);
          color: inherit;
        }
        button { cursor: pointer; }
        button:disabled { opacity: 0.45; cursor: not-allowed; }
        button.is-active {
          background: #ffb81c;
          border-color: #ffb81c;
          color: #111315;
          font-weight: 700;
        }
        button.primary {
          background: #22c55e;
          border-color: #22c55e;
          color: #0b1910;
          font-weight: 700;
        }
        button.mini { padding: 3px 7px; font-size: 12px; }
        button.danger { color: #f87171; }
        .main {
          flex: 1 1 auto;
          display: flex;
          min-height: 0;
        }
        #editor {
          width: 340px;
          max-width: 100%;
          flex: 0 0 auto;
          display: flex;
          flex-direction: column;
          gap: 12px;
          padding: 12px;
          overflow-y: auto;
          background: var(--card-background-color, #1c1f24);
          border-right: 1px solid var(--divider-color, #2c313a);
        }
        .section {
          display: flex;
          flex-direction: column;
          gap: 8px;
          padding-bottom: 10px;
          border-bottom: 1px solid var(--divider-color, #2c313a);
        }
        .section:last-child { border-bottom: 0; }
        .label { font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; opacity: 0.72; font-weight: 700; }
        .row { display: flex; gap: 6px; align-items: center; }
        .row > select, .row > input { flex: 1 1 auto; min-width: 0; }
        #tile-list { display: flex; flex-direction: column; gap: 6px; }
        .tile-row {
          padding: 8px;
          border-radius: 8px;
          background: var(--primary-background-color, #111315);
          border: 1px solid var(--divider-color, #2c313a);
          display: flex;
          flex-direction: column;
          gap: 6px;
        }
        .tile-row-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
        .tile-entity { font-size: 11px; opacity: 0.72; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .tile-row-actions { display: flex; gap: 4px; flex: 0 0 auto; }
        .tile-name { padding: 4px 8px; font-size: 13px; }
        .hint { font-size: 12px; opacity: 0.72; line-height: 1.4; }
        .notice {
          font-size: 12px;
          padding: 8px 10px;
          border-radius: 6px;
          background: rgba(34, 197, 94, 0.14);
          color: #86efac;
        }
        .notice.is-error {
          background: rgba(239, 68, 68, 0.16);
          color: #fca5a5;
        }
        #stage {
          flex: 1 1 auto;
          display: flex;
          align-items: center;
          justify-content: center;
          overflow: hidden;
          padding: 16px;
        }
        #frame-box {
          position: relative;
          overflow: hidden;
          border-radius: 12px;
          border: 2px solid var(--divider-color, #2c313a);
          box-shadow: 0 12px 36px rgba(0, 0, 0, 0.35);
          background: #000;
        }
        iframe {
          border: 0;
          transform-origin: 0 0;
          display: block;
        }
        #empty {
          flex: 1 1 auto;
          display: flex;
          align-items: center;
          justify-content: center;
          padding: 24px;
          opacity: 0.8;
        }
        @media (max-width: 820px) {
          .main { flex-direction: column; }
          #editor { width: 100%; max-height: 46vh; border-right: 0; border-bottom: 1px solid var(--divider-color, #2c313a); }
        }
      </style>
      <div class="bar">
        <span class="title">Flyscreen</span>
        <span id="mode-pill" class="pill">Taps disabled</span>
        <span id="dirty-pill" class="pill is-dirty" hidden>Unsaved</span>
        <select id="panel-select" aria-label="Panel"></select>
        <button id="mode-preview" type="button" class="is-active">Preview</button>
        <button id="mode-dashboard" type="button">Dashboard</button>
        <button id="match-tablet" type="button" hidden>Match tablet</button>
        <button id="toggle-editor" type="button">Editor</button>
        <button id="reload-btn" type="button">Reload</button>
        <span id="meta" class="meta"></span>
      </div>
      <div id="empty" hidden>No paired Flyscreen panels yet.</div>
      <div class="main">
        <aside id="editor" hidden>
          <div id="notice" class="notice" hidden></div>
          <div class="section">
            <span class="label">Theme (live preview)</span>
            <div class="row">
              <button id="theme-comic" type="button">Comic</button>
              <button id="theme-minimal" type="button">Minimal</button>
            </div>
            <div class="row">
              <select id="color-mode-select" aria-label="Color mode">
                <option value="auto">Mode: Auto (sun)</option>
                <option value="light">Mode: Light</option>
                <option value="dark">Mode: Dark</option>
              </select>
            </div>
            <div class="row">
              <select id="season-select" aria-label="Season">
                <option value="auto">Season: Auto</option>
                <option value="off">Season: Off</option>
                <option value="xmas">Christmas</option>
                <option value="easter">Easter</option>
                <option value="halloween">Halloween</option>
              </select>
              <select id="effects-select" aria-label="Seasonal effects">
                <option value="on">Effects: On</option>
                <option value="off">Effects: Off</option>
              </select>
            </div>
          </div>
          <div class="section">
            <span class="label">Start from</span>
            <button id="generate-btn" type="button">Generate from HA areas</button>
            <div class="row">
              <select id="dashboard-select" aria-label="Dashboard to import"></select>
              <button id="import-btn" type="button">Import</button>
            </div>
          </div>
          <div class="section">
            <span class="label">Tiles</span>
            <div id="tile-list"></div>
          </div>
          <div class="section">
            <span class="label">Add entity</span>
            <input id="entity-filter" type="text" placeholder="Filter by name, area or domain">
            <div class="row">
              <select id="add-entity-select" aria-label="Entity to add"></select>
              <button id="add-entity-btn" type="button">Add</button>
            </div>
          </div>
          <div class="row">
            <button id="save-btn" type="button" class="primary" disabled>Save &amp; push</button>
            <button id="discard-btn" type="button" disabled>Discard</button>
          </div>
        </aside>
        <div id="stage" hidden>
          <div id="frame-box">
            <iframe id="frame" src="/flyscreen/?preview=1" title="Flyscreen preview"></iframe>
          </div>
        </div>
      </div>
    `;

    const frame = this.shadowRoot.getElementById('frame');
    frame.addEventListener('load', () => {
      this._iframeReady = true;
      this._pushPreview();
    });
    this.shadowRoot.getElementById('panel-select').addEventListener('change', (e) => {
      this._selectedId = e.target.value;
      this._resetDraftFromPanel();
      this._setNotice('');
      this._updateUI();
      this._pushPreview();
    });
    this.shadowRoot.getElementById('mode-preview').addEventListener('click', () => {
      this._mode = 'preview';
      this._updateUI();
      this._pushPreview();
    });
    this.shadowRoot.getElementById('mode-dashboard').addEventListener('click', () => {
      this._mode = 'dashboard';
      this._updateUI();
      this._pushPreview();
    });
    this.shadowRoot.getElementById('match-tablet').addEventListener('click', () => {
      this._matchTablet = !this._matchTablet;
      this._updateUI();
      this._fitFrame();
    });
    this.shadowRoot.getElementById('toggle-editor').addEventListener('click', () => {
      this._editorOpen = !this._editorOpen;
      this._updateUI();
      setTimeout(() => this._fitFrame(), 0);
    });
    this.shadowRoot.getElementById('theme-comic').addEventListener('click', () => this._setDraftTheme('comic'));
    this.shadowRoot.getElementById('theme-minimal').addEventListener('click', () => this._setDraftTheme('minimal'));
    this.shadowRoot.getElementById('color-mode-select').addEventListener('change', (e) => {
      this._setAppearance({ color_mode: e.target.value });
    });
    this.shadowRoot.getElementById('season-select').addEventListener('change', (e) => {
      this._setAppearance({ season: e.target.value });
    });
    this.shadowRoot.getElementById('effects-select').addEventListener('change', (e) => {
      this._setAppearance({ effects: e.target.value });
    });
    this.shadowRoot.getElementById('generate-btn').addEventListener('click', () => this._generateFromAreas());
    this.shadowRoot.getElementById('import-btn').addEventListener('click', () => this._importDashboard());
    this.shadowRoot.getElementById('entity-filter').addEventListener('input', (e) => {
      this._entityFilter = e.target.value;
      this._renderEntityPicker();
    });
    this.shadowRoot.getElementById('add-entity-btn').addEventListener('click', () => this._addSelectedEntity());
    this.shadowRoot.getElementById('save-btn').addEventListener('click', () => this._saveLayout());
    this.shadowRoot.getElementById('discard-btn').addEventListener('click', () => {
      this._resetDraftFromPanel();
      this._setNotice('Changes discarded.');
      this._updateUI();
      this._pushPreview();
    });
    this.shadowRoot.getElementById('reload-btn').addEventListener('click', () => this._reloadLayout());

    const stage = this.shadowRoot.getElementById('stage');
    if (window.ResizeObserver) {
      this._resizeObserver = new ResizeObserver(() => this._fitFrame());
      this._resizeObserver.observe(stage);
    }
  }
}

if (!customElements.get('flyscreen-preview-panel')) {
  customElements.define('flyscreen-preview-panel', FlyscreenPreviewPanel);
}
