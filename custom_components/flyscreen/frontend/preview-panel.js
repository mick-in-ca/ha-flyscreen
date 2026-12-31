class FlyscreenPreviewPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._hass = null;
    this._panels = [];
    this._dashboards = [];
    this._selectedId = null;
    this._mode = 'preview'; // 'preview' | 'dashboard' | 'inspect'
    this._matchTablet = false;
    this._inspectData = null;
    this._inspectError = '';
    this._inspectLoading = false;
    this._inspectSeq = 0;
    this._recipeData = null;
    this._recipeError = '';
    this._recipeLoading = false;
    this._recipeSeq = 0;
    this._recipeNotice = '';
    this._bindInFlight = false;
    this._sidebarDirty = false;
    this._sidebarSaving = false;
    this._unsubStates = null;
    this._unsubLovelace = null;
    this._disconnected = false;
    this._rendered = false;
    this._resizeObserver = null;
    this._iframeReady = false;
    this._refreshTimer = null;
    this._dashboardsRefreshTimer = null;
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
      this._disconnected = false;
      window.addEventListener('message', this._onMessage);
      this._loadAll();
      this._subscribeStates();
      this._subscribeLovelace();
    }
  }

  disconnectedCallback() {
    this._disconnected = true;
    window.removeEventListener('message', this._onMessage);
    if (this._unsubStates) {
      this._unsubStates();
      this._unsubStates = null;
    }
    if (this._unsubLovelace) {
      this._unsubLovelace();
      this._unsubLovelace = null;
    }
    if (this._refreshTimer) {
      clearTimeout(this._refreshTimer);
      this._refreshTimer = null;
    }
    if (this._dashboardsRefreshTimer) {
      clearTimeout(this._dashboardsRefreshTimer);
      this._dashboardsRefreshTimer = null;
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
    await Promise.all([this._loadPanels(), this._loadDashboards()]);
  }

  async _loadPanels() {
    try {
      const res = await this._hass.callWS({ type: 'flyscreen/panels' });
      this._panels = res.panels || [];
      if (this._panels.length && !this._panels.some((p) => p.entry_id === this._selectedId)) {
        this._selectedId = this._panels[0].entry_id;
      }
      this._updateUI();
      this._pushPreview();
      if (this._mode === 'inspect') {
        await this._loadInspect();
      }
    } catch (err) {
      const msg = this.shadowRoot.getElementById('empty');
      if (msg) {
        msg.hidden = false;
        msg.textContent = `Could not load Flyscreen panels: ${err.message || err}`;
      }
    }
  }

  async _loadDashboards() {
    try {
      const res = await this._hass.callWS({ type: 'flyscreen/dashboards' });
      this._dashboards = res.dashboards || [];
    } catch {
      this._dashboards = [];
    }
    this._renderDashboardSelect();
  }

  async _loadInspect() {
    const panel = this._selectedPanel();
    if (!panel) {
      this._inspectData = null;
      this._inspectError = '';
      this._inspectLoading = false;
      this._renderInspect();
      return;
    }
    const seq = ++this._inspectSeq;
    const entryId = panel.entry_id;
    this._inspectLoading = true;
    this._inspectError = '';
    this._renderInspect();
    try {
      const data = await this._hass.callWS({
        type: 'flyscreen/inspect',
        entry_id: entryId,
      });
      if (seq !== this._inspectSeq || this._selectedId !== entryId) return;
      const prev = this._inspectData;
      const changed =
        prev !== null &&
        (prev.yaml !== data.yaml ||
          prev.overlay_path !== data.overlay_path ||
          prev.has_custom_css !== data.has_custom_css);
      this._inspectData = data;
      this._inspectError = '';
      if (changed) {
        this._resetRecipeExport();
      }
    } catch (err) {
      if (seq !== this._inspectSeq || this._selectedId !== entryId) return;
      this._inspectData = null;
      this._inspectError = err.message || 'Could not load inspect data.';
    } finally {
      if (seq === this._inspectSeq) {
        this._inspectLoading = false;
        this._renderInspect();
      }
    }
  }

  _scheduleRefresh() {
    if (this._refreshTimer) clearTimeout(this._refreshTimer);
    this._refreshTimer = setTimeout(() => {
      this._refreshTimer = null;
      this._loadPanels();
    }, 200);
  }

  _scheduleDashboardsRefresh() {
    if (this._disconnected) return;
    if (this._dashboardsRefreshTimer) clearTimeout(this._dashboardsRefreshTimer);
    this._dashboardsRefreshTimer = setTimeout(() => {
      this._dashboardsRefreshTimer = null;
      if (!this._disconnected) this._loadDashboards();
    }, 200);
  }

  async _subscribeStates() {
    if (!this._hass || !this._hass.connection || this._unsubStates) return;
    let unsub;
    try {
      unsub = await this._hass.connection.subscribeEvents((event) => {
        const panel = this._selectedPanel();
        if (!panel) return;
        const entityId = event.data.entity_id;
        const tiles = panel.layout?.tiles || [];
        const condEntities = Array.isArray(panel.condition_entities)
          ? panel.condition_entities
          : this._inspectData?.condition_entities || [];
        const widgetEntities = Array.isArray(panel.widget_entities)
          ? panel.widget_entities
          : this._inspectData?.widget_entities || [];
        if (
          !tiles.some((t) => t.entity === entityId) &&
          !condEntities.includes(entityId) &&
          !widgetEntities.includes(entityId)
        ) {
          return;
        }
        this._scheduleRefresh();
      }, 'state_changed');
    } catch {
      return;
    }
    if (this._disconnected) {
      unsub();
      return;
    }
    this._unsubStates = unsub;
  }

  async _subscribeLovelace() {
    if (!this._hass || !this._hass.connection || this._unsubLovelace) return;
    let unsub;
    try {
      unsub = await this._hass.connection.subscribeEvents((event) => {
        if (!event?.data || !('url_path' in event.data)) return;
        const eventPath = event.data.url_path;
        const listed = this._dashboards.find((d) => d.url_path === eventPath);
        if (!listed || listed.mode === 'auto-gen') {
          this._scheduleDashboardsRefresh();
        }
        const panel = this._selectedPanel();
        if (!panel || !panel.dashboard) return;
        const boundPath = 'dashboard_url_path' in panel
          ? panel.dashboard_url_path
          : (panel.dashboard === '__default__' ? null : panel.dashboard);
        if (eventPath !== boundPath) return;
        this._scheduleRefresh();
      }, 'lovelace_updated');
    } catch {
      return;
    }
    if (this._disconnected) {
      unsub();
      return;
    }
    this._unsubLovelace = unsub;
  }

  _mergedStates() {
    const panel = this._selectedPanel();
    const out = panel ? { ...panel.states } : {};
    const tiles = panel?.layout?.tiles || [];
    if (!tiles.length || !this._hass?.states) return out;
    const dimmableModes = new Set(['brightness', 'color_temp', 'hs', 'rgb', 'rgbw', 'rgbww', 'xy']);
    tiles.forEach((tile) => {
      if (out[tile.entity]) return;
      const st = this._hass.states[tile.entity];
      if (!st) {
        out[tile.entity] = { state: 'unavailable' };
        return;
      }
      const unavailable = st.state === 'unavailable' || st.state === 'unknown';
      const drawn = {
        state: (tile.type === 'scene' || tile.type === 'script') && !unavailable ? 'ready' : st.state,
      };
      if (tile.type === 'light') {
        if (typeof st.attributes?.brightness === 'number' && Number.isFinite(st.attributes.brightness)) {
          drawn.brightness = Math.max(1, Math.round((st.attributes.brightness / 255) * 100));
          drawn.dimmable = true;
        } else if (
          Array.isArray(st.attributes?.supported_color_modes)
          && st.attributes.supported_color_modes.some((m) => dimmableModes.has(m))
        ) {
          drawn.dimmable = true;
        }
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
      } else if (tile.type === 'binary_sensor') {
        if (typeof st.attributes?.device_class === 'string' && st.attributes.device_class.trim()) {
          drawn.device_class = st.attributes.device_class;
        }
      } else if (tile.type === 'input_number') {
        if (typeof st.attributes?.min === 'number' && Number.isFinite(st.attributes.min)) {
          drawn.min = st.attributes.min;
        }
        if (typeof st.attributes?.max === 'number' && Number.isFinite(st.attributes.max)) {
          drawn.max = st.attributes.max;
        }
        const rawStep = st.attributes?.step;
        drawn.step = typeof rawStep === 'number' && Number.isFinite(rawStep) && rawStep > 0 ? rawStep : 1.0;
        const unit = tile.unit || st.attributes?.unit_of_measurement;
        if (unit) drawn.unit = String(unit);
        const parsed = typeof st.state === 'string' && st.state.trim() !== '' ? Number(st.state) : NaN;
        if (Number.isFinite(parsed)) drawn.value = parsed;
      } else if (tile.type === 'timer') {
        if (typeof st.attributes?.finishes_at === 'string' && st.attributes.finishes_at) {
          drawn.finishes_at = st.attributes.finishes_at;
        }
        if (st.attributes?.remaining != null && String(st.attributes.remaining)) {
          drawn.remaining = String(st.attributes.remaining);
        }
        if (st.attributes?.duration != null && String(st.attributes.duration)) {
          drawn.duration = String(st.attributes.duration);
        }
      }
      out[tile.entity] = drawn;
    });
    return out;
  }

  _resolvedLayout(layout) {
    const states = this._hass?.states || {};
    const tiles = Array.isArray(layout?.tiles) ? layout.tiles : [];
    return {
      ...layout,
      tiles: tiles.map((tile) => {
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
    if (!event.data) return;
    if (this._mode !== 'dashboard') return;
    const panel = this._selectedPanel();
    if (!panel) return;

    if (event.data.type === 'flyscreen-widget-call') {
      const cmd = event.data.payload;
      if (!cmd || cmd.type !== 'widget_call') return;
      let ok = false;
      try {
        const res = await this._hass.callWS({
          type: 'flyscreen/widget_call',
          entry_id: panel.entry_id,
          widget: cmd.widget,
          domain: cmd.domain,
          service: cmd.service,
          data: cmd.data && typeof cmd.data === 'object' && !Array.isArray(cmd.data) ? cmd.data : {},
        });
        ok = !!res.ok;
      } catch {
        ok = false;
      }
      frame.contentWindow?.postMessage(
        { type: 'flyscreen-result', id: cmd.id, ok },
        window.location.origin,
      );
      return;
    }

    if (event.data.type !== 'flyscreen-command') return;
    const cmd = event.data.payload;
    if (!cmd || cmd.type !== 'set') return;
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
    if (cmd.value !== undefined) wsCmd.value = cmd.value;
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
    const inspect = this.shadowRoot.getElementById('inspect');
    const empty = this.shadowRoot.getElementById('empty');
    const frame = this.shadowRoot.getElementById('frame');
    if (!panel) {
      if (stage) stage.hidden = true;
      if (inspect) inspect.hidden = true;
      if (empty) empty.hidden = false;
      return;
    }
    if (empty) empty.hidden = true;
    const inInspect = this._mode === 'inspect';
    if (stage) stage.hidden = inInspect;
    if (inspect) inspect.hidden = !inInspect;
    if (inInspect) return;

    this._fitFrame();
    const themeId = panel.settings?.theme || panel.layout?.theme || 'minimal';
    if (frame && frame.contentWindow && this._iframeReady) {
      frame.contentWindow.postMessage(
        {
          type: 'flyscreen-preview',
          interactive: this._mode === 'dashboard',
          layout: this._resolvedLayout(panel.layout),
          theme: { ...panel.theme, id: themeId },
          settings: { ...panel.settings, theme: themeId },
          page_version: panel.page_version,
          states: this._mergedStates(),
          trends: panel.trends || {},
          custom_css: panel.custom_css || '',
          widget_states: panel.widget_states || {},
          widget_css: panel.widget_css || '',
        },
        window.location.origin,
      );
    }
  }

  _fitFrame() {
    if (this._mode === 'inspect') return;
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
    const el = this.shadowRoot.getElementById('notice');
    if (!el) return;
    el.textContent = text;
    el.hidden = !text;
    el.classList.toggle('is-error', isError);
  }

  _dashboardLabel(dashboardId) {
    if (!dashboardId) return 'Unbound (auto / file)';
    if (dashboardId === '__default__') {
      const def = this._dashboards.find((d) => d.url_path === null);
      return def?.title ? `${def.title} (default)` : 'Overview (default)';
    }
    const match = this._dashboards.find((d) => d.url_path === dashboardId);
    return match?.title ? `${match.title} (${dashboardId})` : dashboardId;
  }

  _updateUI() {
    const panel = this._selectedPanel();
    const select = this.shadowRoot.getElementById('panel-select');
    const badge = this.shadowRoot.getElementById('meta');
    const modePill = this.shadowRoot.getElementById('mode-pill');
    const previewBtn = this.shadowRoot.getElementById('mode-preview');
    const dashBtn = this.shadowRoot.getElementById('mode-dashboard');
    const inspectBtn = this.shadowRoot.getElementById('mode-inspect');
    const matchBtn = this.shadowRoot.getElementById('match-tablet');
    const sidebar = this.shadowRoot.getElementById('sidebar');
    const reloadBtn = this.shadowRoot.getElementById('reload-btn');
    const comicBtn = this.shadowRoot.getElementById('theme-comic');
    const minimalBtn = this.shadowRoot.getElementById('theme-minimal');
    const modeSel = this.shadowRoot.getElementById('color-mode-select');
    const seasonSel = this.shadowRoot.getElementById('season-select');
    const effectsSel = this.shadowRoot.getElementById('effects-select');

    if (select) {
      select.replaceChildren();
      this._panels.forEach((p) => {
        const opt = document.createElement('option');
        opt.value = p.entry_id;
        opt.textContent = p.title;
        opt.selected = p.entry_id === this._selectedId;
        select.appendChild(opt);
      });
      select.hidden = this._panels.length <= 1;
    }
    if (badge) {
      if (panel) {
        const vw = panel.viewport?.width || 1280;
        const vh = panel.viewport?.height || 800;
        const conn = panel.connected ? 'Connected' : 'Offline';
        badge.textContent = `${conn} · ${vw}×${vh} · v${panel.layout.version}`;
      } else {
        badge.textContent = '';
      }
    }
    if (modePill) {
      if (this._mode === 'dashboard') modePill.textContent = 'Live taps';
      else if (this._mode === 'inspect') modePill.textContent = 'Read-only';
      else modePill.textContent = 'Taps disabled';
      modePill.classList.toggle('is-live', this._mode === 'dashboard');
      modePill.classList.toggle('is-inspect', this._mode === 'inspect');
    }
    if (previewBtn) previewBtn.classList.toggle('is-active', this._mode === 'preview');
    if (dashBtn) dashBtn.classList.toggle('is-active', this._mode === 'dashboard');
    if (inspectBtn) inspectBtn.classList.toggle('is-active', this._mode === 'inspect');
    if (matchBtn) {
      matchBtn.hidden = this._mode !== 'dashboard';
      matchBtn.classList.toggle('is-active', this._matchTablet);
    }
    if (reloadBtn) reloadBtn.disabled = !panel;
    if (sidebar) sidebar.hidden = !panel;

    const activeTheme = panel?.settings?.theme || panel?.layout?.theme || 'minimal';
    if (comicBtn && minimalBtn) {
      comicBtn.classList.toggle('is-active', activeTheme === 'comic');
      minimalBtn.classList.toggle('is-active', activeTheme === 'minimal');
    }
    if (panel && modeSel) modeSel.value = panel.settings.color_mode || 'auto';
    if (panel && seasonSel) seasonSel.value = panel.settings.season || 'auto';
    if (panel && effectsSel) effectsSel.value = panel.settings.effects || 'on';

    this._renderSidebarControls(panel);
    this._renderDashboardSelect();
    this._renderInspect();
  }

  _renderSidebarControls(panel) {
    const enabledEl = this.shadowRoot.getElementById('sidebar-enabled');
    const adminEl = this.shadowRoot.getElementById('sidebar-admin-only');
    const titleEl = this.shadowRoot.getElementById('sidebar-title');
    const iconEl = this.shadowRoot.getElementById('sidebar-icon');
    const saveBtn = this.shadowRoot.getElementById('sidebar-save');
    const hintEl = this.shadowRoot.getElementById('sidebar-link-hint');
    if (!enabledEl || !adminEl || !titleEl || !iconEl || !saveBtn || !hintEl) return;

    const sidebar = panel?.sidebar || null;
    if (!this._sidebarDirty) {
      enabledEl.checked = Boolean(sidebar?.enabled);
      adminEl.checked = sidebar ? sidebar.admin_only !== false : true;
      titleEl.value = sidebar?.title || '';
      iconEl.value = sidebar?.icon || 'mdi:tablet-dashboard';
    }
    titleEl.placeholder = panel?.title ? `${panel.title} (optional)` : 'Title (optional)';

    const inputsDisabled = !panel || !enabledEl.checked || this._sidebarSaving;
    enabledEl.disabled = !panel || this._sidebarSaving;
    adminEl.disabled = inputsDisabled;
    titleEl.disabled = inputsDisabled;
    iconEl.disabled = inputsDisabled;
    saveBtn.disabled = !panel || this._sidebarSaving;

    hintEl.replaceChildren();
    if (sidebar?.enabled && sidebar?.url_path) {
      const path = `/${sidebar.url_path}`;
      hintEl.appendChild(document.createTextNode('Open at '));
      const link = document.createElement('a');
      link.className = 'sidebar-link';
      link.href = path;
      link.textContent = path;
      hintEl.appendChild(link);
      hintEl.hidden = false;
    } else {
      hintEl.hidden = true;
    }
  }

  _renderDashboardSelect() {
    const sel = this.shadowRoot.getElementById('dashboard-select');
    if (!sel) return;
    const panel = this._selectedPanel();
    const current = panel?.dashboard || '';
    sel.replaceChildren();

    const unbound = document.createElement('option');
    unbound.value = '';
    unbound.textContent = 'Unbound (auto / file)';
    sel.appendChild(unbound);

    const seen = new Set(['']);
    this._dashboards.forEach((d) => {
      const value = d.url_path === null ? '__default__' : d.url_path;
      const opt = document.createElement('option');
      opt.value = value;
      const baseTitle = d.url_path === null ? d.title || 'Overview (default)' : d.title || value;
      opt.textContent = d.mode === 'auto-gen' ? `${baseTitle} (auto-generated)` : baseTitle;
      sel.appendChild(opt);
      seen.add(value);
    });

    if (current && !seen.has(current)) {
      const missing = document.createElement('option');
      missing.value = current;
      missing.textContent = current === '__default__' ? 'Overview (default)' : `${current} (missing)`;
      sel.appendChild(missing);
    }

    sel.value = current;
    sel.disabled = !panel || this._bindInFlight;
  }

  _renderDiagnosticList(containerId, items) {
    const container = this.shadowRoot.getElementById(containerId);
    if (!container) return;
    container.replaceChildren();
    if (!Array.isArray(items) || !items.length) {
      const none = document.createElement('div');
      none.className = 'diag-empty';
      none.textContent = 'None';
      container.appendChild(none);
      return;
    }
    const list = document.createElement('ul');
    list.className = 'diag-list';
    items.forEach((item) => {
      const li = document.createElement('li');
      li.textContent = typeof item === 'string' ? item : JSON.stringify(item);
      list.appendChild(li);
    });
    container.appendChild(list);
  }

  _renderInspect() {
    const status = this.shadowRoot.getElementById('inspect-status');
    const content = this.shadowRoot.getElementById('inspect-content');
    const dashboardEl = this.shadowRoot.getElementById('inspect-dashboard');
    const overlayPathEl = this.shadowRoot.getElementById('inspect-overlay-path');
    const countsEl = this.shadowRoot.getElementById('inspect-counts');
    const yamlEl = this.shadowRoot.getElementById('inspect-yaml');
    if (!status || !content || !dashboardEl || !countsEl || !yamlEl) return;

    if (this._inspectLoading) {
      status.hidden = false;
      status.classList.remove('is-error');
      status.textContent = 'Loading inspect data…';
      content.hidden = true;
      return;
    }
    if (this._inspectError) {
      status.hidden = false;
      status.classList.add('is-error');
      status.textContent = this._inspectError;
      content.hidden = true;
      return;
    }
    if (!this._inspectData) {
      status.hidden = false;
      status.classList.remove('is-error');
      status.textContent = 'Select Inspect to load compiled layout YAML and diagnostics.';
      content.hidden = true;
      return;
    }

    status.hidden = true;
    content.hidden = false;

    const data = this._inspectData;
    const diag = data.diagnostics || {};
    const allowedCount = Array.isArray(data.allowed_entities) ? data.allowed_entities.length : 0;
    const conditionCount = Array.isArray(data.condition_entities) ? data.condition_entities.length : 0;

    dashboardEl.textContent = this._dashboardLabel(data.dashboard || '');
    if (overlayPathEl) {
      overlayPathEl.textContent = data.overlay_path
        ? `Overlay: ${data.overlay_path}`
        : 'Overlay: None';
    }

    countsEl.replaceChildren();
    const parts = [
      `Allowed entities: ${allowedCount}`,
      `Condition entities: ${conditionCount}`,
    ];
    if (typeof diag.imported_count === 'number') {
      parts.push(`Compiled tiles: ${diag.imported_count}`);
    }
    if (typeof diag.truncated_count === 'number' && diag.truncated_count > 0) {
      parts.push(`Truncated: ${diag.truncated_count}`);
    }
    parts.push(data.has_custom_css ? 'Custom CSS: Active' : 'Custom CSS: None');
    if (Array.isArray(data.widgets) && data.widgets.length > 0) {
      parts.push(`Widgets: ${data.widgets.length}`);
    }
    parts.forEach((text) => {
      const chip = document.createElement('span');
      chip.className = 'stat-chip';
      chip.textContent = text;
      countsEl.appendChild(chip);
    });

    this._renderDiagnosticList('inspect-warnings', diag.warnings);
    this._renderDiagnosticList('inspect-skipped-cards', diag.skipped_cards);
    this._renderDiagnosticList('inspect-skipped-entities', diag.skipped_entities);
    this._renderDiagnosticList('inspect-matched-rules', data.matched_rules);
    this._renderDiagnosticList('inspect-unmatched-rules', data.unmatched_rules);

    yamlEl.textContent = typeof data.yaml === 'string' ? data.yaml : '';
    this._renderRecipeExport();
  }

  _resetRecipeExport() {
    this._recipeSeq += 1;
    this._recipeData = null;
    this._recipeError = '';
    this._recipeLoading = false;
    this._recipeNotice = '';
    this._renderRecipeExport();
  }

  _renderRecipeExport() {
    const exportBtn = this.shadowRoot.getElementById('export-recipe-btn');
    const copyYamlBtn = this.shadowRoot.getElementById('copy-recipe-yaml-btn');
    const copyCssBtn = this.shadowRoot.getElementById('copy-recipe-css-btn');
    const statusEl = this.shadowRoot.getElementById('recipe-status');
    const yamlEl = this.shadowRoot.getElementById('recipe-yaml');
    const cssWrap = this.shadowRoot.getElementById('recipe-css-wrap');
    const cssEl = this.shadowRoot.getElementById('recipe-css');
    if (!exportBtn || !copyYamlBtn || !copyCssBtn || !statusEl || !yamlEl || !cssWrap || !cssEl) return;

    const panel = this._selectedPanel();
    exportBtn.disabled = !panel || this._recipeLoading;
    exportBtn.textContent = this._recipeLoading ? 'Exporting…' : 'Export shareable recipe';

    if (this._recipeError) {
      statusEl.hidden = false;
      statusEl.classList.add('is-error');
      statusEl.textContent = this._recipeError;
      copyYamlBtn.hidden = true;
      copyCssBtn.hidden = true;
      yamlEl.hidden = true;
      yamlEl.textContent = '';
      cssWrap.hidden = true;
      cssEl.textContent = '';
      return;
    }

    if (!this._recipeData) {
      statusEl.hidden = !this._recipeNotice;
      statusEl.classList.remove('is-error');
      statusEl.textContent = this._recipeNotice;
      copyYamlBtn.hidden = true;
      copyCssBtn.hidden = true;
      yamlEl.hidden = true;
      yamlEl.textContent = '';
      cssWrap.hidden = true;
      cssEl.textContent = '';
      return;
    }

    const recipeYaml = typeof this._recipeData.yaml === 'string' ? this._recipeData.yaml : '';
    const recipeCss = typeof this._recipeData.custom_css === 'string' ? this._recipeData.custom_css : '';
    const warnings = Array.isArray(this._recipeData.warnings) ? this._recipeData.warnings : [];

    yamlEl.textContent = recipeYaml;
    yamlEl.hidden = !recipeYaml;
    copyYamlBtn.hidden = !recipeYaml;

    cssEl.textContent = recipeCss;
    cssWrap.hidden = !recipeCss;
    copyCssBtn.hidden = !recipeCss;

    if (this._recipeNotice) {
      statusEl.hidden = false;
      statusEl.classList.remove('is-error');
      statusEl.textContent = this._recipeNotice;
    } else if (warnings.length) {
      statusEl.hidden = false;
      statusEl.classList.remove('is-error');
      statusEl.textContent = `Export warnings: ${warnings.join(' · ')}`;
    } else {
      statusEl.hidden = true;
      statusEl.textContent = '';
    }
  }

  async _exportRecipe() {
    const panel = this._selectedPanel();
    if (!panel || this._recipeLoading) return;
    const seq = ++this._recipeSeq;
    const entryId = panel.entry_id;
    this._recipeLoading = true;
    this._recipeError = '';
    this._recipeNotice = '';
    this._renderRecipeExport();
    try {
      const res = await this._hass.callWS({
        type: 'flyscreen/export_recipe',
        entry_id: entryId,
      });
      if (seq !== this._recipeSeq || this._selectedId !== entryId) return;
      this._recipeData = res;
      this._recipeError = '';
    } catch (err) {
      if (seq !== this._recipeSeq || this._selectedId !== entryId) return;
      this._recipeData = null;
      this._recipeError = err.message || 'Could not export shareable recipe.';
    } finally {
      if (seq === this._recipeSeq) {
        this._recipeLoading = false;
        this._renderRecipeExport();
      }
    }
  }

  async _copyRecipeText(text, label) {
    if (!text) return;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text);
        this._recipeNotice = `Copied ${label} to clipboard.`;
      } else {
        this._recipeNotice = `Clipboard unavailable; select and copy ${label} manually.`;
      }
    } catch {
      this._recipeNotice = `Could not copy ${label}; select and copy manually.`;
    }
    this._renderRecipeExport();
  }

  async _bindDashboard(dashboardId) {
    const panel = this._selectedPanel();
    if (!panel || this._bindInFlight) return;
    this._bindInFlight = true;
    this._renderDashboardSelect();
    try {
      const updated = await this._hass.callWS({
        type: 'flyscreen/bind_dashboard',
        entry_id: panel.entry_id,
        dashboard: dashboardId,
      });
      this._replacePanel(updated);
      this._resetRecipeExport();
      this._setNotice(
        dashboardId
          ? `Bound to ${this._dashboardLabel(dashboardId)} and pushed to panel.`
          : 'Unbound dashboard. Using auto / file layout.',
      );
      await this._loadInspect();
    } catch (err) {
      this._setNotice(err.message || 'Could not bind dashboard.', true);
    } finally {
      this._bindInFlight = false;
      this._renderDashboardSelect();
    }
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
      this._replacePanel(updated);
      if (this._mode === 'inspect') {
        await this._loadInspect();
      } else {
        this._inspectData = null;
      }
    } catch (err) {
      this._setNotice(err.message || 'Could not update appearance.', true);
    }
  }

  async _saveSidebar() {
    const panel = this._selectedPanel();
    if (!panel || this._sidebarSaving) return;
    const enabledEl = this.shadowRoot.getElementById('sidebar-enabled');
    const adminEl = this.shadowRoot.getElementById('sidebar-admin-only');
    const titleEl = this.shadowRoot.getElementById('sidebar-title');
    const iconEl = this.shadowRoot.getElementById('sidebar-icon');
    if (!enabledEl || !adminEl || !titleEl || !iconEl) return;

    this._sidebarSaving = true;
    this._renderSidebarControls(panel);
    try {
      const payload = {
        type: 'flyscreen/set_sidebar',
        entry_id: panel.entry_id,
        enabled: Boolean(enabledEl.checked),
      };
      if (enabledEl.checked) {
        payload.admin_only = Boolean(adminEl.checked);
        payload.title = titleEl.value.trim();
        payload.icon = iconEl.value.trim();
      }
      const updated = await this._hass.callWS(payload);
      this._sidebarDirty = false;
      this._replacePanel(updated);
      if (updated.sidebar?.enabled) {
        this._setNotice(`Sidebar entry active at /${updated.sidebar.url_path}.`);
      } else {
        this._setNotice('Removed panel from HA sidebar.');
      }
    } catch (err) {
      this._setNotice(err.message || 'Could not update sidebar settings.', true);
    } finally {
      this._sidebarSaving = false;
      this._renderSidebarControls(this._selectedPanel());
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
      this._replacePanel(updated);
      this._resetRecipeExport();
      this._setNotice(
        updated.dashboard
          ? `Reloaded ${this._dashboardLabel(updated.dashboard)}.`
          : `Reloaded layout v${updated.layout.version}.`,
      );
      if (this._mode === 'inspect') {
        await this._loadInspect();
      } else {
        this._inspectData = null;
      }
    } catch (err) {
      this._setNotice(err.message || 'Layout reload failed.', true);
    }
  }

  _replacePanel(updated) {
    const idx = this._panels.findIndex((p) => p.entry_id === updated.entry_id);
    if (idx >= 0) this._panels[idx] = updated;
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
        .pill.is-inspect {
          background: rgba(59, 130, 246, 0.2);
          color: #60a5fa;
        }
        .meta { font-size: 12px; opacity: 0.78; margin-left: auto; }
        select, button, input[type="text"] {
          font: inherit;
          font-size: 13px;
          padding: 6px 10px;
          border-radius: 6px;
          border: 1px solid var(--divider-color, #3a404c);
          background: var(--primary-background-color, #111315);
          color: inherit;
          box-sizing: border-box;
        }
        button { cursor: pointer; }
        button:disabled, select:disabled, input:disabled { opacity: 0.45; cursor: not-allowed; }
        .check-row {
          display: flex;
          align-items: center;
          gap: 8px;
          font-size: 13px;
          cursor: pointer;
        }
        .sidebar-link {
          color: #ffb81c;
          text-decoration: none;
        }
        .sidebar-link:hover { text-decoration: underline; }
        button.is-active {
          background: #ffb81c;
          border-color: #ffb81c;
          color: #111315;
          font-weight: 700;
        }
        .main {
          flex: 1 1 auto;
          display: flex;
          min-height: 0;
        }
        #sidebar {
          width: 290px;
          max-width: 100%;
          flex: 0 0 auto;
          display: flex;
          flex-direction: column;
          gap: 14px;
          padding: 14px;
          overflow-y: auto;
          background: var(--card-background-color, #1c1f24);
          border-right: 1px solid var(--divider-color, #2c313a);
        }
        .section {
          display: flex;
          flex-direction: column;
          gap: 8px;
          padding-bottom: 12px;
          border-bottom: 1px solid var(--divider-color, #2c313a);
        }
        .section:last-child { border-bottom: 0; }
        .label {
          font-size: 11px;
          text-transform: uppercase;
          letter-spacing: 0.06em;
          opacity: 0.72;
          font-weight: 700;
        }
        .row { display: flex; gap: 6px; align-items: center; }
        .row > select, .row > button { flex: 1 1 auto; min-width: 0; }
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
        #inspect {
          flex: 1 1 auto;
          display: flex;
          flex-direction: column;
          gap: 14px;
          padding: 18px;
          overflow-y: auto;
          min-width: 0;
        }
        #inspect-content {
          display: flex;
          flex-direction: column;
          gap: 14px;
          min-height: 0;
        }
        .inspect-card {
          background: var(--card-background-color, #1c1f24);
          border: 1px solid var(--divider-color, #2c313a);
          border-radius: 10px;
          padding: 12px 14px;
          display: flex;
          flex-direction: column;
          gap: 8px;
        }
        .inspect-title {
          font-size: 16px;
          font-weight: 700;
        }
        .stat-row {
          display: flex;
          flex-wrap: wrap;
          gap: 8px;
        }
        .stat-chip {
          font-size: 12px;
          padding: 3px 9px;
          border-radius: 999px;
          background: var(--primary-background-color, #111315);
          border: 1px solid var(--divider-color, #2c313a);
        }
        .diag-grid {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
          gap: 12px;
        }
        .diag-list {
          margin: 0;
          padding-left: 18px;
          font-size: 13px;
          line-height: 1.5;
          word-break: break-word;
        }
        .diag-empty {
          font-size: 13px;
          opacity: 0.65;
        }
        .inspect-header-row {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          gap: 8px;
          justify-content: space-between;
        }
        .inspect-actions {
          display: flex;
          flex-wrap: wrap;
          gap: 8px;
        }
        .inspect-sub {
          font-size: 12px;
          opacity: 0.78;
          word-break: break-all;
        }
        .yaml-pre {
          margin: 0;
          padding: 12px;
          max-height: 52vh;
          overflow: auto;
          border-radius: 8px;
          background: var(--primary-background-color, #111315);
          border: 1px solid var(--divider-color, #2c313a);
          font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
          font-size: 12px;
          line-height: 1.5;
          white-space: pre;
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
          #sidebar {
            width: 100%;
            max-height: 44vh;
            border-right: 0;
            border-bottom: 1px solid var(--divider-color, #2c313a);
          }
        }
      </style>
      <div class="bar">
        <span class="title">Flyscreen</span>
        <span id="mode-pill" class="pill">Taps disabled</span>
        <select id="panel-select" aria-label="Panel" hidden></select>
        <button id="mode-preview" type="button" class="is-active">Preview</button>
        <button id="mode-dashboard" type="button">Interactive</button>
        <button id="mode-inspect" type="button">Inspect</button>
        <button id="match-tablet" type="button" hidden>Match tablet</button>
        <button id="reload-btn" type="button">Reload</button>
        <span id="meta" class="meta"></span>
      </div>
      <div id="empty" hidden>No paired Flyscreen panels yet.</div>
      <div class="main">
        <aside id="sidebar" hidden>
          <div id="notice" class="notice" hidden></div>
          <div class="section">
            <span class="label">HA Dashboard</span>
            <select id="dashboard-select" aria-label="Bound Home Assistant dashboard"></select>
            <div class="hint">Edit cards in Home Assistant; changes recompile and push automatically.</div>
          </div>
          <div class="section">
            <span class="label">Appearance</span>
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
            <span class="label">HA Sidebar</span>
            <label class="check-row">
              <input id="sidebar-enabled" type="checkbox">
              <span>Show in HA sidebar</span>
            </label>
            <label class="check-row">
              <input id="sidebar-admin-only" type="checkbox">
              <span>Admin only</span>
            </label>
            <input id="sidebar-title" type="text" maxlength="40" placeholder="Title (optional)" aria-label="Sidebar title">
            <input id="sidebar-icon" type="text" maxlength="64" placeholder="mdi:tablet-dashboard" aria-label="Sidebar icon">
            <button id="sidebar-save" type="button">Apply</button>
            <div id="sidebar-link-hint" class="hint" hidden></div>
          </div>
        </aside>
        <div id="stage" hidden>
          <div id="frame-box">
            <iframe id="frame" src="/flyscreen/?preview=1" title="Flyscreen preview"></iframe>
          </div>
        </div>
        <section id="inspect" hidden>
          <div id="inspect-status" class="notice" hidden></div>
          <div id="inspect-content" hidden>
            <div class="inspect-card">
              <span class="label">Bound Dashboard</span>
              <div id="inspect-dashboard" class="inspect-title"></div>
              <div id="inspect-overlay-path" class="inspect-sub"></div>
              <div id="inspect-counts" class="stat-row"></div>
            </div>
            <div class="diag-grid">
              <div class="inspect-card">
                <span class="label">Warnings</span>
                <div id="inspect-warnings"></div>
              </div>
              <div class="inspect-card">
                <span class="label">Skipped Cards</span>
                <div id="inspect-skipped-cards"></div>
              </div>
              <div class="inspect-card">
                <span class="label">Skipped Entities</span>
                <div id="inspect-skipped-entities"></div>
              </div>
              <div class="inspect-card">
                <span class="label">Matched Overlay Rules</span>
                <div id="inspect-matched-rules"></div>
              </div>
              <div class="inspect-card">
                <span class="label">Unmatched Overlay Rules</span>
                <div id="inspect-unmatched-rules"></div>
              </div>
            </div>
            <div class="inspect-card">
              <div class="inspect-header-row">
                <span class="label">Shareable Recipe</span>
                <div class="inspect-actions">
                  <button id="export-recipe-btn" type="button">Export shareable recipe</button>
                  <button id="copy-recipe-yaml-btn" type="button" hidden>Copy YAML</button>
                  <button id="copy-recipe-css-btn" type="button" hidden>Copy CSS</button>
                </div>
              </div>
              <div id="recipe-status" class="notice" hidden></div>
              <pre id="recipe-yaml" class="yaml-pre" hidden></pre>
              <div id="recipe-css-wrap" hidden>
                <span class="label">Sanitized Custom CSS</span>
                <pre id="recipe-css" class="yaml-pre"></pre>
              </div>
            </div>
            <div class="inspect-card">
              <span class="label">Compiled Layout YAML</span>
              <pre id="inspect-yaml" class="yaml-pre"></pre>
            </div>
          </div>
        </section>
      </div>
    `;

    const frame = this.shadowRoot.getElementById('frame');
    frame.addEventListener('load', () => {
      this._iframeReady = true;
      this._pushPreview();
    });
    this.shadowRoot.getElementById('panel-select').addEventListener('change', (e) => {
      this._selectedId = e.target.value;
      this._inspectData = null;
      this._inspectError = '';
      this._resetRecipeExport();
      this._sidebarDirty = false;
      this._setNotice('');
      this._updateUI();
      this._pushPreview();
      if (this._mode === 'inspect') {
        this._loadInspect();
      }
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
    this.shadowRoot.getElementById('mode-inspect').addEventListener('click', () => {
      this._mode = 'inspect';
      this._updateUI();
      this._pushPreview();
      this._loadInspect();
    });
    this.shadowRoot.getElementById('match-tablet').addEventListener('click', () => {
      this._matchTablet = !this._matchTablet;
      this._updateUI();
      this._fitFrame();
    });
    this.shadowRoot.getElementById('dashboard-select').addEventListener('change', (e) => {
      this._bindDashboard(e.target.value);
    });
    this.shadowRoot.getElementById('theme-comic').addEventListener('click', () => {
      this._setAppearance({ theme: 'comic' });
    });
    this.shadowRoot.getElementById('theme-minimal').addEventListener('click', () => {
      this._setAppearance({ theme: 'minimal' });
    });
    this.shadowRoot.getElementById('color-mode-select').addEventListener('change', (e) => {
      this._setAppearance({ color_mode: e.target.value });
    });
    this.shadowRoot.getElementById('season-select').addEventListener('change', (e) => {
      this._setAppearance({ season: e.target.value });
    });
    this.shadowRoot.getElementById('effects-select').addEventListener('change', (e) => {
      this._setAppearance({ effects: e.target.value });
    });
    this.shadowRoot.getElementById('sidebar-enabled').addEventListener('change', () => {
      this._sidebarDirty = true;
      this._renderSidebarControls(this._selectedPanel());
    });
    this.shadowRoot.getElementById('sidebar-admin-only').addEventListener('change', () => {
      this._sidebarDirty = true;
    });
    this.shadowRoot.getElementById('sidebar-title').addEventListener('input', () => {
      this._sidebarDirty = true;
    });
    this.shadowRoot.getElementById('sidebar-icon').addEventListener('input', () => {
      this._sidebarDirty = true;
    });
    this.shadowRoot.getElementById('sidebar-save').addEventListener('click', () => {
      this._saveSidebar();
    });
    this.shadowRoot.getElementById('reload-btn').addEventListener('click', () => this._reloadLayout());
    this.shadowRoot.getElementById('export-recipe-btn').addEventListener('click', () => this._exportRecipe());
    this.shadowRoot.getElementById('copy-recipe-yaml-btn').addEventListener('click', () => {
      this._copyRecipeText(this._recipeData?.yaml || '', 'recipe YAML');
    });
    this.shadowRoot.getElementById('copy-recipe-css-btn').addEventListener('click', () => {
      this._copyRecipeText(this._recipeData?.custom_css || '', 'custom CSS');
    });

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
