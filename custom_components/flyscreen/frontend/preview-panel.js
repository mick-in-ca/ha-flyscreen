class FlyscreenPreviewPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._hass = null;
    this._panels = [];
    this._dashboards = [];
    this._selectedId = null;
    this._mode = 'preview'; // 'preview' is the settings page; any other value is one advanced editor
    this._menuOpen = false;
    this._narrow = false;
    this._pageTypes = [];
    this._editingPage = null; // null, or { path } of the page in the form ('' for a new one)
    this._inspectData = null;
    this._inspectError = '';
    this._inspectLoading = false;
    this._inspectSeq = 0;
    this._overlaySource = null;
    this._overlayLoadedFor = '';
    this._overlayDirty = false;
    this._overlaySaving = false;
    this._overlayStatus = '';
    this._overlayStatusError = false;
    this._overlaySeq = 0;
    this._importRecipeOpen = false;
    this._pageTypesList = [];
    this._pageTypesLoaded = false;
    this._pageTypeSelected = '';
    this._pageTypeDirty = false;
    this._pageTypeSaving = false;
    this._pageTypeStatus = '';
    this._pageTypeStatusError = false;
    this._pageTypeSeq = 0;
    this._themesList = [];
    this._themesLoaded = false;
    this._themeSelected = '';
    this._themeSelectedBuiltin = false;
    this._themeDirty = false;
    this._themeSaving = false;
    this._themeStatus = '';
    this._themeStatusError = false;
    this._themeSeq = 0;
    this._recipeData = null;
    this._recipeError = '';
    this._recipeLoading = false;
    this._recipeSeq = 0;
    this._recipeNotice = '';
    this._bindInFlight = false;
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

  /** @param {boolean} value Whether Home Assistant has hidden its own menu, so the page must offer one. */
  set narrow(value) {
    this._narrow = Boolean(value);
    const button = this.shadowRoot.getElementById('ha-menu-btn');
    if (button) button.hidden = !this._narrow;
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
        const pageTypeEntities = Array.isArray(panel.page_type_entities)
          ? panel.page_type_entities
          : this._inspectData?.page_type_entities || [];
        if (
          !tiles.some((t) => t.entity === entityId) &&
          !condEntities.includes(entityId) &&
          !pageTypeEntities.includes(entityId)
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
      const unavailable = tile.type === 'scene' || tile.type === 'script'
        ? st.state === 'unavailable'
        : (st.state === 'unavailable' || st.state === 'unknown');
      const drawn = {
        state: (tile.type === 'scene' || tile.type === 'script') && !unavailable ? 'ready' : st.state,
      };
      if (typeof st.attributes?.icon === 'string' && st.attributes.icon.trim()) {
        drawn.icon = st.attributes.icon.trim();
      }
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
      } else if (tile.type === 'cover') {
        if (typeof st.attributes?.current_position === 'number') {
          drawn.position = st.attributes.current_position;
        }
        if (typeof st.attributes?.device_class === 'string' && st.attributes.device_class.trim()) {
          drawn.device_class = st.attributes.device_class;
        }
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
        if (typeof st.attributes?.device_class === 'string' && st.attributes.device_class.trim()) {
          drawn.device_class = st.attributes.device_class;
        }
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
    if (this._mode !== 'preview') return;
    const panel = this._selectedPanel();
    if (!panel) return;

    if (event.data.type === 'flyscreen-page-type-call') {
      const cmd = event.data.payload;
      if (!cmd || cmd.type !== 'page_type_call') return;
      let ok = false;
      try {
        const res = await this._hass.callWS({
          type: 'flyscreen/page_type_call',
          entry_id: panel.entry_id,
          page_type: cmd.page_type,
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
    const overlayPane = this.shadowRoot.getElementById('overlay-pane');
    const themesPane = this.shadowRoot.getElementById('themes-pane');
    const pageTypesPane = this.shadowRoot.getElementById('page-types-pane');
    const empty = this.shadowRoot.getElementById('empty');
    const frame = this.shadowRoot.getElementById('frame');
    if (!panel) {
      if (stage) stage.hidden = true;
      if (inspect) inspect.hidden = true;
      if (overlayPane) overlayPane.hidden = true;
      if (themesPane) themesPane.hidden = true;
      if (pageTypesPane) pageTypesPane.hidden = true;
      this._showPackPanes('');
      if (empty) empty.hidden = false;
      return;
    }
    if (empty) empty.hidden = true;
    const inStage = this._mode === 'preview';
    if (stage) stage.hidden = !inStage;
    const previewCol = this.shadowRoot.getElementById('preview-col');
    if (previewCol) previewCol.hidden = !inStage;
    if (inspect) inspect.hidden = this._mode !== 'inspect';
    if (overlayPane) overlayPane.hidden = this._mode !== 'overlay';
    if (themesPane) themesPane.hidden = this._mode !== 'themes';
    if (pageTypesPane) pageTypesPane.hidden = this._mode !== 'page_types';
    this._showPackPanes(this._mode);
    if (!inStage) return;

    this._fitFrame();
    const themeId = panel.settings?.theme || panel.layout?.theme || 'minimal';
    if (frame && frame.contentWindow && this._iframeReady) {
      frame.contentWindow.postMessage(
        {
          type: 'flyscreen-preview',
          interactive: true,
          layout: this._resolvedLayout(panel.layout),
          theme: { ...panel.theme, id: themeId },
          theme_css: panel.theme_css || '',
          season_css: panel.season_css || '',
          art: panel.art || {},
          available_themes: Array.isArray(panel.available_themes) ? panel.available_themes : [],
          settings: { ...panel.settings, theme: themeId },
          page_version: panel.page_version,
          states: this._mergedStates(),
          trends: panel.trends || {},
          custom_css: panel.custom_css || '',
          page_type_states: panel.page_type_states || {},
          page_type_css: panel.page_type_css || '',
          page_type_urls: panel.page_type_urls || {},
        },
        window.location.origin,
      );
    }
  }

  _fitFrame() {
    if (this._mode !== 'preview') return;
    const panel = this._selectedPanel();
    const wrap = this.shadowRoot.getElementById('stage');
    const box = this.shadowRoot.getElementById('frame-box');
    const frame = this.shadowRoot.getElementById('frame');
    if (!panel || !wrap || !box || !frame) return;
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
    if (!dashboardId) return 'your rooms';
    if (dashboardId === '__default__') {
      const def = this._dashboards.find((d) => d.url_path === null);
      return def?.title ? `${def.title} (default)` : 'Overview (default)';
    }
    const match = this._dashboards.find((d) => d.url_path === dashboardId);
    return match?.title ? `${match.title} (${dashboardId})` : dashboardId;
  }

  /** Redraws everything that depends on the selected tablet or the open editor. */
  _updateUI() {
    const panel = this._selectedPanel();
    const byId = (id) => this.shadowRoot.getElementById(id);
    const select = byId('panel-select');
    if (select) {
      select.replaceChildren();
      this._panels.forEach((p) => {
        const opt = document.createElement('option');
        opt.value = p.entry_id;
        opt.textContent = p.title;
        opt.selected = p.entry_id === this._selectedId;
        select.appendChild(opt);
      });
      select.disabled = this._panels.length <= 1;
    }
    const badge = byId('meta');
    if (badge) {
      badge.hidden = !panel;
      badge.textContent = panel?.connected ? 'Online' : 'Offline';
      badge.classList.toggle('is-online', Boolean(panel?.connected));
    }
    const advanced = this._mode !== 'preview';
    byId('back-bar').hidden = !advanced;
    byId('back-title').textContent = ADVANCED_TITLES[this._mode] || '';
    byId('menu').hidden = !this._menuOpen;
    byId('menu-btn').setAttribute('aria-expanded', String(this._menuOpen));
    byId('sidebar').hidden = !panel || advanced;
    byId('side-main').hidden = Boolean(this._editingPage);
    byId('page-form').hidden = !this._editingPage;
    this._renderDashboardSelect();
    this._renderPageList(panel);
    this._renderSettings(panel);
    this._renderOverlayEditor();
    this._renderThemesEditor();
    this._renderPageTypesEditor();
    this._renderInspect();
  }

  /**
   * Lists the tablet's pages: added ones open the form here, dashboard tabs open Home Assistant.
   * @param {Object|null} panel Selected panel summary.
   */
  _renderPageList(panel) {
    if (!panel) return;
    const list = this.shadowRoot.getElementById('page-list');
    const dashboard = this.shadowRoot.getElementById('edit-pages');
    const added = panel.added_pages || [];
    list.replaceChildren(...(panel.layout?.views || []).map((view) => {
      const row = document.createElement('li');
      const name = document.createElement('span');
      name.textContent = view.title || view.path;
      row.appendChild(name);
      const mine = added.find((page) => page.path === view.path || `${page.path}-page_type` === view.path);
      let control = null;
      if (mine) {
        control = document.createElement('button');
        control.type = 'button';
        control.className = 'link';
        control.addEventListener('click', () => this._openPageForm(mine));
      } else if (!view.page_type && panel.dashboard) {
        control = document.createElement('a');
        control.href = dashboard.getAttribute('href');
      }
      if (control) {
        control.textContent = 'Edit';
        control.setAttribute('aria-label', `Edit ${name.textContent}`);
        row.appendChild(control);
      }
      return row;
    }));
    const device = this.shadowRoot.getElementById('device-link');
    device.hidden = !panel.device_id;
    if (panel.device_id) device.href = `/config/devices/device/${panel.device_id}`;
  }

  /**
   * Fills a select and chooses the current value, adding it when the list lacks it.
   * @param {string} id Element ID of the select.
   * @param {Array<[string, string]>} options Value and label pairs.
   * @param {string} current Value to select.
   */
  _renderOptions(id, options, current) {
    const sel = this.shadowRoot.getElementById(id);
    if (this.shadowRoot.activeElement === sel) return;
    const all = options.some(([value]) => value === current) ? options : [...options, [current, current]];
    sel.replaceChildren(...all.map(([value, label]) => {
      const opt = document.createElement('option');
      opt.value = value;
      opt.textContent = label;
      return opt;
    }));
    sel.value = current;
  }

  /** @param {Object|null} panel Selected panel summary, whose look and menu entry are shown. */
  _renderSettings(panel) {
    if (!panel) return;
    const settings = panel.settings || {};
    const themes = panel.available_themes?.length
      ? panel.available_themes
      : [{ id: 'comic', name: 'Comic' }, { id: 'minimal', name: 'Minimal' }];
    this._renderOptions('theme-select', themes.map((t) => [t.id, t.name || t.id]), settings.theme || panel.layout?.theme || 'minimal');
    this._renderOptions('color-select', [['auto', 'Follow the sun'], ['light', 'Light'], ['dark', 'Dark']], settings.color_mode || 'auto');
    this._renderOptions(
      'season-select',
      [['auto', 'By date'], ...(panel.available_occasions || []).map((o) => [o.id, o.name]), ['off', 'Off']],
      settings.season || 'auto',
    );
    this._renderOptions(
      'decor-select',
      [['none', 'None'], ...(panel.available_characters || []).map((c) => [c.id, c.name])],
      settings.character || 'none',
    );
    this.shadowRoot.getElementById('effects-toggle').checked = settings.effects !== 'off';
    const menu = panel.sidebar || {};
    this.shadowRoot.getElementById('menu-enabled').checked = Boolean(menu.enabled);
    this.shadowRoot.getElementById('menu-admin').checked = menu.admin_only !== false;
    ['title', 'icon'].forEach((key) => {
      const input = this.shadowRoot.getElementById(`menu-${key}`);
      if (this.shadowRoot.activeElement !== input) input.value = menu[key] || '';
    });
  }

  /**
   * Saves the Home Assistant menu entry for the selected tablet.
   * @param {Object} changes Fields accepted by flyscreen/set_sidebar.
   */
  async _setSidebar(changes) {
    const panel = this._selectedPanel();
    if (!panel) return;
    try {
      this._replacePanel(await this._hass.callWS({ type: 'flyscreen/set_sidebar', entry_id: panel.entry_id, ...changes }));
      this._setNotice('');
    } catch (err) {
      this._saveFailed(err, 'Could not change the menu entry.');
    }
  }

  /**
   * Shows the add or edit form in place of the settings.
   * @param {Object|null} page Added page to change, or null for a new one.
   */
  async _openPageForm(page) {
    try {
      this._pageTypes = (await this._hass.callWS({ type: 'flyscreen/page_types' })).page_types || [];
    } catch (err) {
      this._setNotice(err.message || 'Could not list the kinds of page.', true);
      return;
    }
    this._editingPage = { path: page?.path || '' };
    this._buildPageForm(page, page?.page_type || this._pageTypes[0]?.name);
    this._updateUI();
  }

  _closePageForm() {
    this._editingPage = null;
    this._updateUI();
  }

  /**
   * Draws the form a page type's manifest declares. Nothing is saved until Save is pressed.
   * @param {Object|null} page Page being changed, or null for a new one.
   * @param {string} typeName Page type whose settings to show.
   */
  _buildPageForm(page, typeName) {
    const form = this.shadowRoot.getElementById('page-form');
    const el = (tag, props = {}, ...children) => {
      const node = Object.assign(document.createElement(tag), props);
      node.append(...children);
      return node;
    };
    const field = (label, control) => el('label', { className: 'field' }, el('span', { className: 'label' }, label), control);
    const kind = this._pageTypes.find((t) => t.name === typeName) || { name: typeName, title: typeName, settings: [], services: [] };
    const title = el('input', { type: 'text', id: 'page-title', maxLength: 80, value: page?.title || '', placeholder: kind.title });
    const back = el('button', { type: 'button', id: 'page-back', className: 'link' }, '\u2190 Back');
    back.addEventListener('click', () => this._closePageForm());
    form.replaceChildren(back, el('span', { className: 'label' }, page ? 'Edit page' : 'Add page'));

    if (!page) {
      const picker = el('select', { id: 'page-type' }, ...this._pageTypes.map((t) => el('option', { value: t.name }, t.title)));
      picker.value = kind.name;
      picker.addEventListener('change', () => this._buildPageForm(null, picker.value));
      form.append(field('What kind?', picker));
    }
    if (kind.description) form.append(el('span', { className: 'hint' }, kind.description));
    form.append(field('Name', title));

    const readers = kind.settings.map((setting) => {
      const current = page?.config?.[setting.key];
      const id = `ws-${setting.key}`;
      if (setting.type === 'toggles') {
        const { node, read } = this._toggleList(id, current, kind.services, el);
        form.append(el('div', { className: 'field' }, el('span', { className: 'label' }, setting.label), node));
        return [setting.key, read];
      }
      if (setting.type === 'select' || setting.type === 'character') {
        const options = setting.type === 'select'
          ? setting.options
          : (this._selectedPanel().available_characters || []).map((c) => ({ value: c.id, label: c.name }));
        // A value that is no longer offered stays selectable, so saving another field does not wipe it.
        const all = !current || options.some((o) => o.value === current)
          ? options
          : [...options, { value: current, label: `${current} (missing)` }];
        const input = el('select', { id }, el('option', { value: '' }, 'Default'),
          ...all.map((o) => el('option', { value: o.value }, o.label)));
        input.value = current || '';
        form.append(field(setting.label, input));
        return [setting.key, () => input.value];
      }
      if (setting.type === 'color') {
        // A colour input cannot be empty, so "not set" is tracked beside it.
        const input = el('input', { type: 'color', id, value: current || '#888888' });
        let chosen = Boolean(current);
        input.addEventListener('input', () => { chosen = true; });
        const clear = el('button', { type: 'button', id: `${id}-clear`, className: 'link' }, 'Use the default colour');
        clear.addEventListener('click', () => {
          chosen = false;
          input.value = '#888888';
        });
        form.append(field(setting.label, input), clear);
        return [setting.key, () => (chosen ? input.value : '')];
      }
      const input = el('input', { type: 'text', id, maxLength: 120, value: current || '' });
      form.append(field(setting.label, input));
      return [setting.key, () => input.value.trim()];
    });

    const services = page ? page.allow?.services : kind.services;
    if (services?.length) {
      form.append(el('span', { className: 'hint' }, `Taps on this page may run: ${services.join(', ')}.`));
    }
    const save = el('button', { type: 'submit', id: 'page-save', className: 'is-active' }, page ? 'Save' : 'Add page');
    form.append(save);
    form.onsubmit = (event) => {
      event.preventDefault();
      save.disabled = true;
      this._changePage('save_page', {
        ...(page ? { path: page.path } : {}),
        page_type: kind.name,
        title: title.value.trim() || page?.title || kind.title,
        config: Object.fromEntries(readers.map(([key, read]) => [key, read()])),
      }).then(() => { save.disabled = false; });
    };
    if (page) {
      const remove = el('button', { type: 'button', id: 'page-remove', className: 'danger' }, 'Remove this page');
      remove.addEventListener('click', () => {
        if (remove.dataset.armed) this._changePage('delete_page', { path: page.path });
        else {
          remove.dataset.armed = '1';
          remove.textContent = 'Tap again to remove';
        }
      });
      form.append(remove);
    }
  }

  /**
   * Builds the checklist for a toggles setting.
   * @param {string} id Element ID of the list.
   * @param {Array<{entity: string, label: string}>} current Items already chosen.
   * @param {string[]} services Services the page calls, which decide what can be picked.
   * @param {Function} el Element builder.
   * @returns {{node: HTMLElement, read: Function}} The list and a reader for the chosen items.
   */
  _toggleList(id, current, services, el) {
    const states = this._hass?.states || {};
    const chosen = new Map((Array.isArray(current) ? current : []).map((i) => [i.entity, i.label]));
    let domains = [...new Set(services.map((s) => s.split('.')[0]))];
    if (!domains.length || domains.includes('homeassistant')) domains = ['input_boolean', 'switch', 'light'];
    const ids = [...chosen.keys(), ...Object.keys(states)
      .filter((eid) => domains.includes(eid.split('.')[0]) && !chosen.has(eid)).sort()];
    const rows = ids.map((eid) => {
      const name = states[eid]?.attributes?.friendly_name || eid;
      const box = el('input', { type: 'checkbox', checked: chosen.has(eid) });
      box.setAttribute('aria-label', name);
      const label = el('input', { type: 'text', maxLength: 120, value: chosen.get(eid) ?? name });
      label.setAttribute('aria-label', `Label for ${name}`);
      return { eid, box, label, node: el('div', { className: 'toggle-row' }, box, label) };
    });
    const node = el('div', { id, className: 'toggle-list' }, ...rows.map((r) => r.node));
    if (!rows.length) {
      node.append(el('span', { className: 'hint' }, `No ${domains.join(' or ')} entities yet. Make a Toggle helper in Home Assistant first.`));
    }
    return {
      node,
      read: () => rows.filter((r) => r.box.checked).map((r) => ({ entity: r.eid, label: r.label.value.trim() })),
    };
  }

  /**
   * Saves or removes an added page, then returns to the settings.
   * @param {string} command 'save_page' or 'delete_page'.
   * @param {Object} fields Fields of that command.
   */
  async _changePage(command, fields) {
    const panel = this._selectedPanel();
    try {
      const res = await this._hass.callWS({ type: `flyscreen/${command}`, entry_id: panel.entry_id, ...fields });
      this._setNotice('');
      this._editingPage = null;
      this._replacePanel(res.panel);
    } catch (err) {
      // The form stays as typed, so the problem can be put right.
      this._setNotice(err.message || 'Could not save that page.', true);
    }
  }

  /**
   * Opens or closes a "Make your own" form under the control it belongs to.
   * @param {HTMLElement} host Container the form is drawn in.
   * @param {string} kind 'theme' or 'character'.
   * @param {Function} use Called with the new ID and name to put it into use.
   */
  _toggleMaker(host, kind, use) {
    if (host.firstChild) {
      host.replaceChildren();
      return;
    }
    const inputs = {};
    MAKERS[kind].fields.forEach((field) => {
      const label = Object.assign(document.createElement('label'), { className: 'field' });
      const input = document.createElement(field.options ? 'select' : 'input');
      (field.options || []).forEach(([value, text]) => input.append(new Option(text, value)));
      if (!field.options) input.type = field.type || 'text';
      input.id = `make-${kind}-${field.key}`;
      input.value = field.value;
      inputs[field.key] = input;
      label.append(Object.assign(document.createElement('span'), { className: 'hint', textContent: field.label }), input);
      host.append(label);
    });
    const create = Object.assign(document.createElement('button'), {
      type: 'button', id: `make-${kind}-save`, textContent: `Create ${kind}`,
    });
    create.addEventListener('click', async () => {
      const values = Object.fromEntries(Object.entries(inputs).map(([key, input]) => [key, input.value.trim()]));
      if (!values.name) {
        this._setNotice('Give it a name first.', true);
        inputs.name.focus();
        return;
      }
      create.disabled = true;
      try {
        const id = await this._createPack(kind, values);
        // Not every use of a new pack refreshes the tablet summary, and a stale list would reuse the ID.
        const panel = this._selectedPanel();
        const list = kind === 'theme' ? 'available_themes' : 'available_characters';
        panel[list] = [...(panel[list] || []), { id, name: values.name }];
        host.replaceChildren();
        await use(id, values.name);
      } catch (err) {
        create.disabled = false;
        this._setNotice(err.message || `Could not create the ${kind}.`, true);
      }
    });
    const full = Object.assign(document.createElement('button'), {
      type: 'button', className: 'link', textContent: 'More control: open the editor',
    });
    full.addEventListener('click', () => this._openMode(kind === 'theme' ? 'themes' : 'character'));
    host.append(create, full);
    inputs.name.focus();
  }

  /**
   * Saves a theme or character built from the short form.
   * @param {string} kind 'theme' or 'character'.
   * @param {Object<string, string>} v Form values by field key.
   * @returns {Promise<string>} The new ID.
   */
  async _createPack(kind, v) {
    const panel = this._selectedPanel();
    const known = kind === 'theme' ? panel.available_themes : panel.available_characters;
    const id = freeId(v.name, (known || []).map((item) => item.id));
    if (kind === 'theme') {
      // [class] outranks the base theme's light-mode rules without needing !important.
      const at = `body.theme-${id}[class]`;
      await this._hass.callWS({
        type: 'flyscreen/save_theme',
        theme_id: id,
        name: v.name,
        base: v.base,
        css: [
          `${at} { background: ${v.background}; color: ${v.text}; }`,
          `${at} .tile, ${at} .chip, ${at} .fs-card, ${at} .fs-btn, ${at} .view-nav-btn, ${at} .pop-btn, ${at} .pop-close, `
            + `${at} .drawer-btn { background: ${v.card}; color: ${v.text}; }`,
          `${at} .tile .state { color: ${v.text}; }`,
          `${at} .section, ${at} .view-nav, ${at} .pop, ${at} .drawer { background: ${v.background}; color: ${v.text}; }`,
          `${at} .tile-icon { background: transparent; color: inherit; }`,
          `${at} .tile.is-on, ${at} .chip.is-on, ${at} .fs-btn.is-on, ${at} .view-nav-btn.is-active { background: ${v.accent}; `
            + `border-color: ${v.accent}; color: ${readableOn(v.accent)}; }`,
          `${at} .tile.is-on .state { color: ${readableOn(v.accent)}; }`,
        ].join('\n'),
      });
      return id;
    }
    const list = (text) => text.split(',').map((item) => item.trim()).filter(Boolean);
    const at = `body .character-${id}`;
    await this._hass.callWS({
      type: 'flyscreen/save_pack',
      kind: 'character',
      pack_id: id,
      name: v.name,
      css: [
        `${at} .fs-title, ${at} .section-heading { color: ${v.accent}; }`,
        `${at} .tile.is-on { border-color: ${v.accent}; }`,
        `${at} .fs-bar-fill { background: ${v.accent}; }`,
      ].join('\n'),
      data: JSON.stringify({
        accent: v.accent,
        words: { title: v.title, empty: v.empty },
        ranks: list(v.ranks),
        celebrations: list(v.cheers),
      }),
    });
    return id;
  }

  /**
   * Reports a failed save and puts the page back to what is actually stored.
   * @param {Error} err Rejection from the failed command.
   * @param {string} fallback Message to show when the rejection has none.
   */
  _saveFailed(err, fallback) {
    // Focused controls are left alone by redraws, which would keep the unsaved value on screen.
    this.shadowRoot.activeElement?.blur();
    this._updateUI();
    this._setNotice(err.message || fallback, true);
  }

  _closeMenu() {
    this._menuOpen = false;
    this._updateUI();
  }

  /**
   * Opens the settings page or one advanced editor, loading what that editor shows.
   * @param {string} mode 'preview' or a key of ADVANCED_TITLES.
   */
  _openMode(mode) {
    this._mode = mode;
    this._menuOpen = false;
    this._setNotice('');
    this._updateUI();
    this._pushPreview();
    if (mode === 'overlay') this._loadOverlaySource(false);
    else if (mode === 'themes') this._loadThemesList();
    else if (mode === 'page_types') this._loadPageTypesList();
    else if (mode === 'art') this.shadowRoot.getElementById('art-manager').open(this._hass);
    else if (PACK_KINDS[mode]) this.shadowRoot.getElementById(`${mode}-editor`).open(this._hass, mode);
    else if (mode === 'inspect') return this._loadInspect();
    return Promise.resolve();
  }

  _showPackPanes(mode) {
    [...Object.keys(PACK_KINDS), 'art'].forEach((kind) => {
      const pane = this.shadowRoot.getElementById(`${kind}-pane`);
      const button = this.shadowRoot.getElementById(`mode-${kind}`);
      if (pane) pane.hidden = mode !== kind;
      if (button) button.classList.toggle('is-active', mode === kind);
    });
  }

  _setOverlayStatus(text, isError = false) {
    this._overlayStatus = text;
    this._overlayStatusError = isError;
    const el = this.shadowRoot.getElementById('overlay-status');
    if (!el) return;
    el.textContent = text;
    el.hidden = !text;
    el.classList.toggle('is-error', isError);
  }

  async _loadOverlaySource(force = false) {
    const panel = this._selectedPanel();
    if (!panel) return;
    if (!force && this._overlayLoadedFor === panel.entry_id && this._overlayDirty) return;
    const seq = ++this._overlaySeq;
    const entryId = panel.entry_id;
    try {
      const source = await this._hass.callWS({
        type: 'flyscreen/get_overlay',
        entry_id: entryId,
      });
      if (this._disconnected || seq !== this._overlaySeq || this._selectedId !== entryId) return;
      this._overlaySource = source;
      this._overlayLoadedFor = entryId;
      this._overlayDirty = false;
      const yamlEl = this.shadowRoot.getElementById('overlay-yaml-input');
      const cssEl = this.shadowRoot.getElementById('overlay-css-input');
      if (yamlEl) yamlEl.value = source.overlay_yaml || '';
      if (cssEl) cssEl.value = source.custom_css || '';
      this._renderOverlayEditor();
    } catch (err) {
      if (this._disconnected || seq !== this._overlaySeq) return;
      this._setOverlayStatus(err.message || 'Could not load overlay source.', true);
    }
  }

  _renderOverlayEditor() {
    const pathEl = this.shadowRoot.getElementById('overlay-path-hint');
    const saveBtn = this.shadowRoot.getElementById('overlay-save-btn');
    const clearBtn = this.shadowRoot.getElementById('overlay-clear-btn');
    const importBox = this.shadowRoot.getElementById('import-recipe-box');
    const statusEl = this.shadowRoot.getElementById('overlay-status');
    if (pathEl) {
      const src = this._overlaySource;
      if (src?.path) {
        pathEl.textContent = src.is_shared_fallback
          ? `Inheriting shared fallback: ${src.path} (saving writes this panel's own overlay file)`
          : `Active file: ${src.path}`;
      } else {
        pathEl.textContent = 'No overlay file saved yet. Saving creates /config/flyscreen/<panel>.yaml automatically.';
      }
    }
    if (saveBtn) saveBtn.disabled = this._overlaySaving || !this._selectedPanel();
    if (clearBtn) clearBtn.disabled = this._overlaySaving || !this._selectedPanel();
    if (importBox) importBox.hidden = !this._importRecipeOpen;
    if (statusEl) {
      statusEl.textContent = this._overlayStatus;
      statusEl.hidden = !this._overlayStatus;
      statusEl.classList.toggle('is-error', this._overlayStatusError);
    }
  }

  _fillStarterOverlay() {
    const yamlEl = this.shadowRoot.getElementById('overlay-yaml-input');
    if (!yamlEl) return;
    yamlEl.value = [
      'version: 1',
      '# theme: comic',
      'defaults:',
      '  confirm_style: double_tap',
      'sections:',
      '  "Blinds":',
      '    layout: chips',
      '  "Needs attention":',
      '    style: alert',
      '  "Energy":',
      '    sparkline: hourly_line',
      '# entities:',
      '#   sensor.energy_cost_this_month:',
      '#     sparkline: daily_bars',
      '',
    ].join('\n');
    this._overlayDirty = true;
    this._setOverlayStatus('Starter template loaded. Edit headings/entities and click Save & Apply.');
  }

  async _importRecipeIntoEditor() {
    const recipeEl = this.shadowRoot.getElementById('import-recipe-yaml');
    const cssEl = this.shadowRoot.getElementById('import-recipe-css');
    const yamlInput = this.shadowRoot.getElementById('overlay-yaml-input');
    const cssInput = this.shadowRoot.getElementById('overlay-css-input');
    if (!recipeEl || !yamlInput || !cssInput) return;
    try {
      const res = await this._hass.callWS({
        type: 'flyscreen/import_recipe',
        recipe_yaml: recipeEl.value,
        custom_css: cssEl ? cssEl.value : '',
      });
      yamlInput.value = res.overlay_yaml || '';
      cssInput.value = res.custom_css || '';
      this._overlayDirty = true;
      this._importRecipeOpen = false;
      this._renderOverlayEditor();
      this._setOverlayStatus('Recipe validated and loaded into editor. Replace placeholders, then click Save & Apply.');
    } catch (err) {
      this._setOverlayStatus(err.message || 'Could not import recipe.', true);
    }
  }

  async _saveOverlay({ clear = false } = {}) {
    const panel = this._selectedPanel();
    const yamlEl = this.shadowRoot.getElementById('overlay-yaml-input');
    const cssEl = this.shadowRoot.getElementById('overlay-css-input');
    if (!panel || !yamlEl || !cssEl || this._overlaySaving) return;
    this._overlaySaving = true;
    this._renderOverlayEditor();
    try {
      const res = await this._hass.callWS({
        type: 'flyscreen/save_overlay',
        entry_id: panel.entry_id,
        overlay_yaml: clear ? '' : yamlEl.value,
        custom_css: clear ? '' : cssEl.value,
      });
      this._overlaySource = res.source;
      this._overlayLoadedFor = panel.entry_id;
      this._overlayDirty = false;
      yamlEl.value = res.source?.overlay_yaml || '';
      cssEl.value = res.source?.custom_css || '';
      this._inspectData = res.inspect || null;
      this._resetRecipeExport();
      if (res.panel) this._replacePanel(res.panel);
      if (res.reloaded === false) {
        this._setOverlayStatus(
          clear
            ? 'Overlay cleared on disk, but live reload did not complete — check Inspect.'
            : 'Overlay saved on disk, but live reload did not complete — check Inspect.',
          true,
        );
      } else if (clear) {
        this._setOverlayStatus('Overlay cleared and panel reloaded.');
      } else {
        const matched = res.inspect?.matched_rules?.length || 0;
        const unmatched = res.inspect?.unmatched_rules?.length || 0;
        const warns = res.inspect?.diagnostics?.warnings?.length || 0;
        const parts = [`Saved & pushed live (${matched} matched`];
        if (unmatched) parts.push(`${unmatched} unmatched`);
        if (warns) parts.push(`${warns} warnings`);
        this._setOverlayStatus(`${parts.join(', ')}).`);
      }
    } catch (err) {
      this._setOverlayStatus(err.message || 'Could not save overlay.', true);
    } finally {
      this._overlaySaving = false;
      this._renderOverlayEditor();
    }
  }

  _setPageTypeStatus(text, isError = false) {
    this._pageTypeStatus = text;
    this._pageTypeStatusError = isError;
    const el = this.shadowRoot.getElementById('page-type-status');
    if (!el) return;
    el.textContent = text;
    el.hidden = !text;
    el.classList.toggle('is-error', isError);
  }

  _clearPageTypeForm() {
    this._pageTypeSelected = '';
    this._pageTypeDirty = false;
    const nameEl = this.shadowRoot.getElementById('page-type-name-input');
    const jsEl = this.shadowRoot.getElementById('page-type-js-input');
    const cssEl = this.shadowRoot.getElementById('page-type-css-input');
    const manifestEl = this.shadowRoot.getElementById('page-type-manifest-input');
    if (nameEl) nameEl.value = '';
    if (jsEl) jsEl.value = '';
    if (cssEl) cssEl.value = '';
    if (manifestEl) manifestEl.value = '';
  }

  async _loadPageTypesList() {
    const seq = ++this._pageTypeSeq;
    try {
      const res = await this._hass.callWS({ type: 'flyscreen/list_page_types' });
      if (this._disconnected || seq !== this._pageTypeSeq) return;
      this._pageTypesList = Array.isArray(res.page_types) ? res.page_types : [];
      this._pageTypesLoaded = true;
      if (this._pageTypeSelected && !this._pageTypeDirty) {
        const stillExists = this._pageTypesList.some((w) => w.name === this._pageTypeSelected);
        if (stillExists) {
          this._renderPageTypesEditor();
          await this._selectPageType(this._pageTypeSelected);
          return;
        }
        this._clearPageTypeForm();
      }
      this._renderPageTypesEditor();
    } catch (err) {
      if (this._disconnected || seq !== this._pageTypeSeq) return;
      this._setPageTypeStatus(err.message || 'Could not list page types.', true);
    }
  }

  async _selectPageType(name) {
    const seq = ++this._pageTypeSeq;
    try {
      const src = await this._hass.callWS({ type: 'flyscreen/get_page_type', name });
      if (this._disconnected || seq !== this._pageTypeSeq) return;
      this._pageTypeSelected = src.name;
      this._pageTypeDirty = false;
      const nameEl = this.shadowRoot.getElementById('page-type-name-input');
      const jsEl = this.shadowRoot.getElementById('page-type-js-input');
      const cssEl = this.shadowRoot.getElementById('page-type-css-input');
      const manifestEl = this.shadowRoot.getElementById('page-type-manifest-input');
      if (nameEl) nameEl.value = src.name || '';
      if (jsEl) jsEl.value = src.js || '';
      if (cssEl) cssEl.value = src.css || '';
      if (manifestEl) manifestEl.value = src.manifest || '';
      this._setPageTypeStatus('');
      this._renderPageTypesEditor();
    } catch (err) {
      if (this._disconnected || seq !== this._pageTypeSeq) return;
      if (err?.code === 'page_type_not_found' && this._pageTypeSelected === name) {
        this._clearPageTypeForm();
        this._renderPageTypesEditor();
      }
      this._setPageTypeStatus(err.message || 'Could not load page type.', true);
    }
  }

  _newPageTypeForm() {
    this._pageTypeSelected = '';
    this._pageTypeDirty = false;
    const nameEl = this.shadowRoot.getElementById('page-type-name-input');
    const jsEl = this.shadowRoot.getElementById('page-type-js-input');
    const cssEl = this.shadowRoot.getElementById('page-type-css-input');
    const manifestEl = this.shadowRoot.getElementById('page-type-manifest-input');
    if (nameEl) nameEl.value = '';
    if (jsEl) {
      jsEl.value = [
        '(function () {',
        "  'use strict';",
        "  window.Flyscreen.registerPageType('my-page', {",
        '    mount: function (container, config, api) {',
        "      var el = document.createElement('div');",
        "      el.className = 'my-page-type-box fs-card';",
        "      el.textContent = (config && config.title) || 'Hello from page type';",
        '      container.appendChild(el);',
        '    },',
        '    update: function (states, config, api) {}',
        '  });',
        '})();',
        '',
      ].join('\n');
    }
    if (cssEl) cssEl.value = '';
    if (manifestEl) manifestEl.value = '';
    this._setPageTypeStatus('Enter a lowercase page type slug (e.g. my-page) and click Save page type.');
    this._renderPageTypesEditor();
  }

  _pageTypeAllowFromManifest(slug) {
    const manifestEl = this.shadowRoot.getElementById('page-type-manifest-input');
    let parsed = null;
    if (manifestEl) {
      const rawText = manifestEl.value.trim();
      if (rawText) {
        try {
          const candidate = JSON.parse(rawText);
          if (candidate && typeof candidate === 'object' && !Array.isArray(candidate)) {
            parsed = candidate;
          }
        } catch {
          parsed = null;
        }
      }
    } else if (slug) {
      const listed = this._pageTypesList.find((w) => w.name === slug);
      if (listed && listed.manifest && typeof listed.manifest === 'object') {
        parsed = listed.manifest;
      }
    }
    const cleanList = (val) => (
      Array.isArray(val)
        ? Array.from(
          new Set(
            val
              .filter((item) => typeof item === 'string' && /^[a-z0-9_]+\.[a-z0-9_]+$/i.test(item.trim()))
              .map((item) => item.trim()),
          ),
        )
        : []
    );
    return {
      entities: cleanList(parsed?.entities),
      services: cleanList(parsed?.services),
    };
  }

  _pageTypeSnippetText(name) {
    const slug = (name || 'my-page').trim() || 'my-page';
    const allow = this._pageTypeAllowFromManifest(slug);
    const lines = [
      'custom_pages:',
      `  - path: ${slug}`,
      `    title: ${slug}`,
      `    page_type: ${slug}`,
      '    config: {}',
      '    allow:',
    ];
    if (allow.entities.length) {
      lines.push('      entities:');
      allow.entities.forEach((eid) => lines.push(`        - ${eid}`));
    } else {
      lines.push('      entities: []');
    }
    if (allow.services.length) {
      lines.push('      services:');
      allow.services.forEach((svc) => lines.push(`        - ${svc}`));
    } else {
      lines.push('      services: []');
    }
    return lines.join('\n');
  }

  _updatePageTypeSnippet() {
    const nameEl = this.shadowRoot.getElementById('page-type-name-input');
    const snippetEl = this.shadowRoot.getElementById('page-type-snippet');
    if (snippetEl) snippetEl.textContent = this._pageTypeSnippetText(nameEl?.value || this._pageTypeSelected);
  }

  _renderPageTypesEditor() {
    const listEl = this.shadowRoot.getElementById('page-types-list');
    const saveBtn = this.shadowRoot.getElementById('page-type-save-btn');
    const delBtn = this.shadowRoot.getElementById('page-type-delete-btn');
    const nameEl = this.shadowRoot.getElementById('page-type-name-input');
    const snippetEl = this.shadowRoot.getElementById('page-type-snippet');
    const statusEl = this.shadowRoot.getElementById('page-type-status');

    if (listEl) {
      listEl.replaceChildren();
      if (!this._pageTypesList.length) {
        const empty = document.createElement('div');
        empty.className = 'diag-empty';
        empty.textContent = 'No page types installed yet.';
        listEl.appendChild(empty);
      } else {
        this._pageTypesList.forEach((w) => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = w.name === this._pageTypeSelected ? 'is-active' : '';
          const badges = [`${Math.max(1, Math.round(w.js_bytes / 1024))} KB`];
          if (w.has_css) badges.push('CSS');
          if (w.has_manifest) badges.push('Manifest');
          btn.textContent = `${w.name} (${badges.join(' · ')})`;
          btn.addEventListener('click', () => this._selectPageType(w.name));
          listEl.appendChild(btn);
        });
      }
    }
    if (saveBtn) saveBtn.disabled = this._pageTypeSaving;
    if (delBtn) delBtn.disabled = this._pageTypeSaving || !this._pageTypeSelected;
    if (snippetEl) snippetEl.textContent = this._pageTypeSnippetText(nameEl?.value || this._pageTypeSelected);
    if (statusEl) {
      statusEl.textContent = this._pageTypeStatus;
      statusEl.hidden = !this._pageTypeStatus;
      statusEl.classList.toggle('is-error', this._pageTypeStatusError);
    }
  }

  async _savePageType() {
    const nameEl = this.shadowRoot.getElementById('page-type-name-input');
    const jsEl = this.shadowRoot.getElementById('page-type-js-input');
    const cssEl = this.shadowRoot.getElementById('page-type-css-input');
    const manifestEl = this.shadowRoot.getElementById('page-type-manifest-input');
    if (!nameEl || !jsEl || !cssEl || !manifestEl || this._pageTypeSaving) return;
    const name = nameEl.value.trim();
    const panel = this._selectedPanel();
    this._pageTypeSaving = true;
    this._renderPageTypesEditor();
    try {
      const payload = {
        type: 'flyscreen/save_page_type',
        name,
        js: jsEl.value,
        css: cssEl.value,
        manifest: manifestEl.value,
      };
      if (panel) payload.entry_id = panel.entry_id;
      const res = await this._hass.callWS(payload);
      this._pageTypesList = Array.isArray(res.page_types) ? res.page_types : [];
      this._pageTypeSelected = res.saved?.name || name;
      this._pageTypeDirty = false;
      if (res.panel) this._replacePanel(res.panel);
      const warns = Array.isArray(res.saved?.warnings) ? res.saved.warnings : [];
      const failed = Array.isArray(res.failed_panels) ? res.failed_panels : [];
      if (failed.length || warns.length) {
        const notes = [];
        if (failed.length) notes.push(`${failed.length} panel(s) failed to reload`);
        if (warns.length) notes.push(warns.join(' '));
        this._setPageTypeStatus(`Saved page type '${this._pageTypeSelected}' with warnings: ${notes.join('; ')}`, true);
      } else {
        this._setPageTypeStatus(`Saved page type '${this._pageTypeSelected}' and reloaded panels.`);
      }
    } catch (err) {
      this._setPageTypeStatus(err.message || 'Could not save page type.', true);
    } finally {
      this._pageTypeSaving = false;
      this._renderPageTypesEditor();
    }
  }

  async _deletePageType() {
    const name = this._pageTypeSelected;
    if (!name || this._pageTypeSaving) return;
    const panel = this._selectedPanel();
    this._pageTypeSaving = true;
    this._renderPageTypesEditor();
    try {
      const payload = { type: 'flyscreen/delete_page_type', name };
      if (panel) payload.entry_id = panel.entry_id;
      const res = await this._hass.callWS(payload);
      this._pageTypesList = Array.isArray(res.page_types) ? res.page_types : [];
      this._pageTypeSelected = '';
      this._pageTypeDirty = false;
      const nameEl = this.shadowRoot.getElementById('page-type-name-input');
      const jsEl = this.shadowRoot.getElementById('page-type-js-input');
      const cssEl = this.shadowRoot.getElementById('page-type-css-input');
      const manifestEl = this.shadowRoot.getElementById('page-type-manifest-input');
      if (nameEl) nameEl.value = '';
      if (jsEl) jsEl.value = '';
      if (cssEl) cssEl.value = '';
      if (manifestEl) manifestEl.value = '';
      if (res.panel) this._replacePanel(res.panel);
      const failed = Array.isArray(res.failed_panels) ? res.failed_panels : [];
      if (failed.length) {
        this._setPageTypeStatus(
          `Deleted page type '${name}', but ${failed.length} panel(s) failed to reload.`,
          true,
        );
      } else {
        this._setPageTypeStatus(`Deleted page type '${name}' and reloaded panels.`);
      }
    } catch (err) {
      this._setPageTypeStatus(err.message || 'Could not delete page type.', true);
    } finally {
      this._pageTypeSaving = false;
      this._renderPageTypesEditor();
    }
  }

  _setThemeStatus(text, isError = false) {
    this._themeStatus = text;
    this._themeStatusError = isError;
    const el = this.shadowRoot.getElementById('theme-status');
    if (!el) return;
    el.textContent = text;
    el.hidden = !text;
    el.classList.toggle('is-error', isError);
  }

  _clearThemeForm() {
    this._themeSelected = '';
    this._themeSelectedBuiltin = false;
    this._themeDirty = false;
    const idEl = this.shadowRoot.getElementById('theme-id-input');
    const nameEl = this.shadowRoot.getElementById('theme-name-input');
    const baseEl = this.shadowRoot.getElementById('theme-base-select');
    const descEl = this.shadowRoot.getElementById('theme-desc-input');
    const cssEl = this.shadowRoot.getElementById('theme-css-input');
    const artEl = this.shadowRoot.getElementById('theme-art-slots-input');
    if (idEl) idEl.value = '';
    if (nameEl) nameEl.value = '';
    if (baseEl) baseEl.value = 'minimal';
    if (descEl) descEl.value = '';
    if (cssEl) cssEl.value = '';
    if (artEl) artEl.value = '';
  }

  async _loadThemesList() {
    const seq = ++this._themeSeq;
    try {
      const res = await this._hass.callWS({ type: 'flyscreen/list_themes' });
      if (this._disconnected || seq !== this._themeSeq) return;
      this._themesList = Array.isArray(res.themes) ? res.themes : [];
      this._themesLoaded = true;
      if (this._themeSelected && !this._themeDirty) {
        const stillExists = this._themesList.some((t) => t.id === this._themeSelected);
        if (stillExists) {
          this._renderThemesEditor();
          await this._selectTheme(this._themeSelected);
          return;
        }
        this._clearThemeForm();
      }
      this._renderThemesEditor();
    } catch (err) {
      if (this._disconnected || seq !== this._themeSeq) return;
      this._setThemeStatus(err.message || 'Could not list themes.', true);
    }
  }

  async _selectTheme(themeId) {
    const seq = ++this._themeSeq;
    try {
      const src = await this._hass.callWS({ type: 'flyscreen/get_theme', theme_id: themeId });
      if (this._disconnected || seq !== this._themeSeq) return;
      this._themeSelected = src.id;
      this._themeSelectedBuiltin = !!src.builtin;
      this._themeDirty = false;
      const idEl = this.shadowRoot.getElementById('theme-id-input');
      const nameEl = this.shadowRoot.getElementById('theme-name-input');
      const baseEl = this.shadowRoot.getElementById('theme-base-select');
      const descEl = this.shadowRoot.getElementById('theme-desc-input');
      const cssEl = this.shadowRoot.getElementById('theme-css-input');
      const artEl = this.shadowRoot.getElementById('theme-art-slots-input');
      if (idEl) idEl.value = src.id || '';
      if (nameEl) nameEl.value = src.name || '';
      if (baseEl) baseEl.value = src.base || 'none';
      if (descEl) descEl.value = src.description || '';
      if (cssEl) cssEl.value = src.css || '';
      if (artEl) {
        artEl.value = Array.isArray(src.art_slots) && src.art_slots.length
          ? JSON.stringify(src.art_slots, null, 2)
          : '';
      }
      if (src.builtin) {
        this._setThemeStatus(
          `Viewing built-in '${src.id}' theme (read-only). Click "Duplicate to customize" to build your own variant.`,
        );
      } else {
        this._setThemeStatus('');
      }
      this._renderThemesEditor();
    } catch (err) {
      if (this._disconnected || seq !== this._themeSeq) return;
      if (err?.code === 'theme_not_found' && this._themeSelected === themeId) {
        this._clearThemeForm();
        this._renderThemesEditor();
      }
      this._setThemeStatus(err.message || 'Could not load theme.', true);
    }
  }

  _newThemeForm({ duplicateFrom = '' } = {}) {
    const baseTheme = duplicateFrom === 'comic' || duplicateFrom === 'minimal' ? duplicateFrom : 'minimal';
    const suggestedId = duplicateFrom ? `my-${duplicateFrom}` : '';
    const suggestedName = duplicateFrom
      ? `My ${duplicateFrom.charAt(0).toUpperCase()}${duplicateFrom.slice(1)}`
      : '';
    this._themeSelected = '';
    this._themeSelectedBuiltin = false;
    this._themeDirty = true;
    const idEl = this.shadowRoot.getElementById('theme-id-input');
    const nameEl = this.shadowRoot.getElementById('theme-name-input');
    const baseEl = this.shadowRoot.getElementById('theme-base-select');
    const descEl = this.shadowRoot.getElementById('theme-desc-input');
    const cssEl = this.shadowRoot.getElementById('theme-css-input');
    const artEl = this.shadowRoot.getElementById('theme-art-slots-input');
    if (idEl) idEl.value = suggestedId;
    if (nameEl) nameEl.value = suggestedName;
    if (baseEl) baseEl.value = baseTheme;
    if (descEl) descEl.value = duplicateFrom ? `Customized from ${duplicateFrom}` : '';
    const slugHint = suggestedId || 'my-theme';
    if (cssEl) {
      cssEl.value = [
        `/* Inherits from '${baseTheme}' base theme. Override selectors using body.theme-${slugHint}. */`,
        `body.theme-${slugHint} {`,
        '  /* background: #141923; */',
        '}',
        `body.theme-${slugHint} .tile.is-on {`,
        '  /* background: #38bdf8; border-color: #0284c7; */',
        '}',
        '',
      ].join('\n');
    }
    if (artEl) artEl.value = '';
    this._setThemeStatus(
      duplicateFrom
        ? `Duplicated from '${duplicateFrom}' (base: ${baseTheme}). Pick a theme ID, edit CSS, and click Save theme.`
        : 'Enter a lowercase theme ID and display name, add Chrome 44 CSS, and click Save theme.',
    );
    this._renderThemesEditor();
  }

  _renderThemesEditor() {
    const listEl = this.shadowRoot.getElementById('themes-list');
    const dupBtn = this.shadowRoot.getElementById('theme-duplicate-btn');
    const applyBtn = this.shadowRoot.getElementById('theme-apply-btn');
    const saveBtn = this.shadowRoot.getElementById('theme-save-btn');
    const delBtn = this.shadowRoot.getElementById('theme-delete-btn');
    const idEl = this.shadowRoot.getElementById('theme-id-input');
    const nameEl = this.shadowRoot.getElementById('theme-name-input');
    const baseEl = this.shadowRoot.getElementById('theme-base-select');
    const descEl = this.shadowRoot.getElementById('theme-desc-input');
    const cssEl = this.shadowRoot.getElementById('theme-css-input');
    const artEl = this.shadowRoot.getElementById('theme-art-slots-input');
    const statusEl = this.shadowRoot.getElementById('theme-status');

    if (listEl) {
      listEl.replaceChildren();
      if (!this._themesList.length) {
        const empty = document.createElement('div');
        empty.className = 'diag-empty';
        empty.textContent = 'No themes loaded yet.';
        listEl.appendChild(empty);
      } else {
        this._themesList.forEach((t) => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = t.id === this._themeSelected ? 'is-active' : '';
          const badges = [];
          if (t.builtin) badges.push('Built-in');
          else if (t.base && t.base !== 'none') badges.push(`base: ${t.base}`);
          if (t.css_bytes > 0) badges.push(`${Math.max(1, Math.round(t.css_bytes / 1024))} KB`);
          if (Array.isArray(t.art_slots) && t.art_slots.length) {
            badges.push(`${t.art_slots.length} art`);
          }
          btn.textContent = badges.length ? `${t.name} (${badges.join(' · ')})` : t.name;
          btn.addEventListener('click', () => this._selectTheme(t.id));
          listEl.appendChild(btn);
        });
      }
    }

    const readOnly = this._themeSelectedBuiltin;
    if (idEl) idEl.readOnly = readOnly;
    if (nameEl) nameEl.readOnly = readOnly;
    if (baseEl) baseEl.disabled = readOnly || this._themeSaving;
    if (descEl) descEl.readOnly = readOnly;
    if (cssEl) cssEl.readOnly = readOnly;
    if (artEl) artEl.readOnly = readOnly;
    if (dupBtn) dupBtn.hidden = !readOnly;
    if (applyBtn) applyBtn.disabled = this._themeSaving || !this._themeSelected || !this._selectedPanel();
    if (saveBtn) saveBtn.disabled = this._themeSaving || readOnly;
    if (delBtn) delBtn.disabled = this._themeSaving || !this._themeSelected || readOnly;
    if (statusEl) {
      statusEl.textContent = this._themeStatus;
      statusEl.hidden = !this._themeStatus;
      statusEl.classList.toggle('is-error', this._themeStatusError);
    }
  }

  async _saveTheme() {
    if (this._themeSelectedBuiltin || this._themeSaving) return;
    const idEl = this.shadowRoot.getElementById('theme-id-input');
    const nameEl = this.shadowRoot.getElementById('theme-name-input');
    const baseEl = this.shadowRoot.getElementById('theme-base-select');
    const descEl = this.shadowRoot.getElementById('theme-desc-input');
    const cssEl = this.shadowRoot.getElementById('theme-css-input');
    const artEl = this.shadowRoot.getElementById('theme-art-slots-input');
    if (!idEl || !nameEl || !baseEl || !cssEl) return;
    const themeId = idEl.value.trim();
    const panel = this._selectedPanel();
    this._themeSaving = true;
    this._renderThemesEditor();
    try {
      const payload = {
        type: 'flyscreen/save_theme',
        theme_id: themeId,
        name: nameEl.value.trim(),
        base: baseEl.value || 'minimal',
        css: cssEl.value,
      };
      if (descEl && descEl.value.trim()) payload.description = descEl.value.trim();
      if (artEl && artEl.value.trim()) payload.art_slots = artEl.value;
      if (panel) payload.entry_id = panel.entry_id;
      const res = await this._hass.callWS(payload);
      this._themesList = Array.isArray(res.themes) ? res.themes : [];
      this._themeSelected = res.saved?.id || themeId;
      this._themeSelectedBuiltin = false;
      this._themeDirty = false;
      if (res.panel) this._replacePanel(res.panel);
      const warns = Array.isArray(res.saved?.warnings) ? res.saved.warnings : [];
      const failed = Array.isArray(res.failed_panels) ? res.failed_panels : [];
      if (failed.length || warns.length) {
        const notes = [];
        if (failed.length) notes.push(`${failed.length} panel(s) failed to reload`);
        if (warns.length) notes.push(warns.join(' '));
        this._setThemeStatus(`Saved theme '${this._themeSelected}' with warnings: ${notes.join('; ')}`, true);
      } else {
        this._setThemeStatus(`Saved theme '${this._themeSelected}' and pushed live to panels.`);
      }
    } catch (err) {
      this._setThemeStatus(err.message || 'Could not save theme.', true);
    } finally {
      this._themeSaving = false;
      this._renderThemesEditor();
    }
  }

  async _deleteTheme() {
    const themeId = this._themeSelected;
    if (!themeId || this._themeSelectedBuiltin || this._themeSaving) return;
    const panel = this._selectedPanel();
    this._themeSaving = true;
    this._renderThemesEditor();
    try {
      const payload = { type: 'flyscreen/delete_theme', theme_id: themeId };
      if (panel) payload.entry_id = panel.entry_id;
      const res = await this._hass.callWS(payload);
      this._themesList = Array.isArray(res.themes) ? res.themes : [];
      this._clearThemeForm();
      if (res.panel) this._replacePanel(res.panel);
      const failed = Array.isArray(res.failed_panels) ? res.failed_panels : [];
      if (failed.length) {
        this._setThemeStatus(
          `Deleted theme '${themeId}', but ${failed.length} panel(s) failed to reload.`,
          true,
        );
      } else {
        this._setThemeStatus(`Deleted theme '${themeId}' and reloaded panels.`);
      }
    } catch (err) {
      this._setThemeStatus(err.message || 'Could not delete theme.', true);
    } finally {
      this._themeSaving = false;
      this._renderThemesEditor();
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
    unbound.textContent = 'Your rooms (no dashboard)';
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

    const edit = this.shadowRoot.getElementById('edit-pages');
    if (edit) {
      edit.hidden = !current;
      edit.setAttribute('href', `/${current === '__default__' ? 'lovelace' : current}?edit=1`);
    }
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
    if (data.dashboard && typeof diag.imported_count === 'number') {
      parts.push(`Compiled tiles: ${diag.imported_count}`);
    }
    if (typeof diag.truncated_count === 'number' && diag.truncated_count > 0) {
      parts.push(`Truncated: ${diag.truncated_count}`);
    }
    parts.push(data.has_custom_css ? 'Custom CSS: Active' : 'Custom CSS: None');
    if (Array.isArray(data.page_types) && data.page_types.length > 0) {
      parts.push(`PageTypes: ${data.page_types.length}`);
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
          ? `Now showing ${this._dashboardLabel(dashboardId)}.`
          : 'Now showing your rooms.',
      );
      await this._loadInspect();
    } catch (err) {
      this._saveFailed(err, 'Could not bind dashboard.');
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
      this._saveFailed(err, 'Could not update appearance.');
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
          gap: 12px;
          padding: 10px 16px;
          position: relative;
        }
        #panel-select {
          border: 0;
          background: transparent;
          font-size: 22px;
          font-weight: 700;
          min-height: 44px;
          padding: 0 20px 0 0;
        }
        #panel-select:disabled { opacity: 1; cursor: default; }
        .meta {
          font-size: 13px;
          padding: 4px 12px;
          border-radius: 999px;
          background: var(--secondary-background-color, #2c313a);
        }
        .meta.is-online { background: rgba(34, 197, 94, 0.18); }
        .spacer { flex: 1 1 auto; }
        select, button, input[type="text"] {
          font: inherit;
          font-size: 14px;
          min-height: 40px;
          padding: 6px 12px;
          border-radius: 12px;
          border: 1px solid var(--divider-color, #3a404c);
          background: var(--card-background-color, #1c1f24);
          color: inherit;
          box-sizing: border-box;
        }
        button { cursor: pointer; }
        button:disabled, select:disabled, input:disabled { opacity: 0.45; cursor: not-allowed; }
        button.is-active, .choice[aria-pressed="true"] {
          border-color: var(--primary-color, #03a9f4);
          box-shadow: inset 0 0 0 1px var(--primary-color, #03a9f4);
          font-weight: 700;
        }
        button.link, a {
          border: 0;
          background: none;
          padding: 0;
          min-height: 40px;
          display: inline-flex;
          align-items: center;
          align-self: flex-start;
          color: var(--primary-color, #03a9f4);
          font-weight: 600;
          text-decoration: none;
        }
        #menu {
          position: absolute;
          right: 16px;
          top: 58px;
          z-index: 20;
          display: flex;
          flex-direction: column;
          min-width: 240px;
          max-height: 70vh;
          overflow-y: auto;
          padding: 8px;
          border-radius: 16px;
          background: var(--card-background-color, #1c1f24);
          border: 1px solid var(--divider-color, #2c313a);
          box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
        }
        #menu button { border: 0; background: none; text-align: left; }
        #back-bar { display: flex; align-items: center; gap: 12px; padding: 0 16px 8px; font-weight: 700; }
        .main {
          flex: 1 1 auto;
          display: flex;
          min-height: 0;
        }
        #preview-col {
          flex: 1 1 auto;
          display: flex;
          flex-direction: column;
          min-width: 0;
          min-height: 0;
        }
        .caption { padding: 0 16px 14px; text-align: center; }
        #page-list { list-style: none; margin: 0; padding: 0; }
        #page-list li { display: flex; align-items: center; justify-content: space-between; gap: 12px; border-bottom: 1px solid var(--divider-color, #2c313a); }
        #page-list li { min-height: 44px; }
        nav button.link { text-align: left; }
        #sidebar {
          order: 2;
          width: 340px;
          max-width: 100%;
          flex: 0 0 auto;
          display: flex;
          flex-direction: column;
          gap: 18px;
          margin: 0 16px 16px 0;
          padding: 18px;
          overflow-y: auto;
          box-sizing: border-box;
          border-radius: 20px;
          background: var(--card-background-color, #1c1f24);
          border: 1px solid var(--divider-color, #2c313a);
        }
        .field { display: flex; flex-direction: column; gap: 8px; }
        .row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
        .row select, .row input[type="text"] { width: 55%; }
        #side-main { display: flex; flex-direction: column; gap: 22px; }
        summary { cursor: pointer; min-height: 40px; font-weight: 700; font-size: 14px; }
        .toggle-list { max-height: 240px; overflow-y: auto; }
        .toggle-row { display: flex; align-items: center; gap: 10px; }
        .toggle-row input[type="text"] { flex: 1 1 auto; min-width: 0; }
        input[type="color"] { width: 56px; height: 36px; padding: 2px; }
        .label { font-size: 14px; font-weight: 700; }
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
          min-height: 260px;
          padding: 0 16px 12px;
        }
        #frame-box {
          position: relative;
          overflow: hidden;
          flex: none;
          border-radius: 6px;
          /* A shadow, not a border: a border would crop the scaled tablet screen. */
          box-shadow: 0 0 0 12px #1d2233, 0 18px 40px 12px rgba(0, 0, 0, 0.3);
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
        .editor-pane {
          flex: 1 1 auto;
          display: flex;
          flex-direction: column;
          gap: 14px;
          padding: 18px;
          overflow-y: auto;
          min-width: 0;
        }
        .code-input {
          width: 100%;
          min-height: 220px;
          padding: 10px 12px;
          border-radius: 8px;
          border: 1px solid var(--divider-color, #3a404c);
          background: var(--primary-background-color, #111315);
          color: inherit;
          font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
          font-size: 12px;
          line-height: 1.5;
          resize: vertical;
          box-sizing: border-box;
        }
        .code-input.is-short { min-height: 110px; }
        .chip-row {
          display: flex;
          flex-wrap: wrap;
          gap: 8px;
        }
        button.danger {
          border-color: rgba(239, 68, 68, 0.5);
          color: #fca5a5;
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
          :host { height: auto; min-height: 100vh; }
          .main { flex-direction: column; }
          #stage { flex: 0 0 auto; height: 62vw; min-height: 220px; }
          #sidebar { width: auto; margin: 0 12px 16px; overflow: visible; }
        }
      </style>
      <div class="bar">
        <button id="ha-menu-btn" type="button" aria-label="Open Home Assistant menu" hidden>\u2630</button>
        <select id="panel-select" aria-label="Tablet"></select>
        <span id="meta" class="meta" hidden></span>
        <span class="spacer"></span>
        <button id="menu-btn" type="button" aria-label="More options" aria-haspopup="true" aria-expanded="false">\u22ef</button>
        <div id="menu" hidden>
          <button id="share-btn" type="button">Share this setup</button>
          <span class="hint">For tinkerers</span>
          <button id="mode-overlay" type="button">Edit YAML and CSS</button>
          <button id="mode-page_types" type="button">Custom page types</button>
          <button id="mode-themes" type="button">Edit themes</button>
          <button id="mode-character" type="button">Edit characters</button>
          <button id="mode-occasion" type="button">Edit holidays</button>
          <button id="mode-art" type="button">Your pictures</button>
        </div>
      </div>
      <div id="notice" class="notice" role="status" hidden></div>
      <div id="back-bar" hidden>
        <button id="mode-preview" type="button">\u2190 Back</button>
        <span id="back-title"></span>
      </div>
      <div id="empty" hidden>No paired Flyscreen panels yet.</div>
      <div class="main">
        <aside id="sidebar" hidden>
          <div id="side-main">
            <section class="field" aria-label="Pages">
              <span class="label">Pages</span>
              <label class="field"><span class="hint">Dashboard tabs come from</span><select id="dashboard-select"></select></label>
              <a id="edit-pages" href="/lovelace" hidden>Edit dashboard tabs in Home Assistant</a>
              <ul id="page-list" aria-label="Pages on the tablet"></ul>
              <button id="add-page" type="button">+ Add page</button>
            </section>
            <section class="field" aria-label="Look">
              <span class="label">Look</span>
              <label class="row"><span>Theme</span><select id="theme-select"></select></label>
              <button id="theme-own" type="button" class="link">+ Make your own theme</button>
              <div id="theme-maker" class="field"></div>
              <label class="row"><span>Light or dark</span><select id="color-select"></select></label>
              <label class="row"><span>Holiday decorations</span><select id="season-select"></select></label>
              <label class="row"><span>Decoration</span><select id="decor-select"></select></label>
              <button id="character-own" type="button" class="link">+ Make your own decoration</button>
              <div id="character-maker" class="field"></div>
              <label class="row"><span>Animations</span><input id="effects-toggle" type="checkbox"></label>
            </section>
            <details>
              <summary>Home Assistant menu entry</summary>
              <div class="field">
                <label class="row"><span>Show in the left menu</span><input id="menu-enabled" type="checkbox"></label>
                <label class="row"><span>Admins only</span><input id="menu-admin" type="checkbox"></label>
                <label class="row"><span>Name</span><input id="menu-title" type="text" maxlength="40"></label>
                <label class="row"><span>Icon</span><input id="menu-icon" type="text" maxlength="64"></label>
              </div>
            </details>
            <nav class="field" aria-label="More">
              <a id="device-link" hidden>Screen and sleep settings</a>
              <button id="mode-inspect" type="button" class="link">Troubleshooting</button>
            </nav>
          </div>
          <form id="page-form" class="field" hidden></form>
        </aside>
        <div id="preview-col" hidden>
          <div id="stage" hidden>
            <div id="frame-box">
              <iframe id="frame" src="/flyscreen/?preview=1" title="Flyscreen preview"></iframe>
            </div>
          </div>
          <span class="hint caption">This is what the tablet shows. Taps here control your real devices.</span>
        </div>
        <section id="overlay-pane" class="editor-pane" hidden>
          <div class="inspect-card">
            <div class="inspect-header-row">
              <div>
                <span class="label">Overlay YAML &amp; Custom CSS</span>
                <div id="overlay-path-hint" class="inspect-sub"></div>
              </div>
              <div class="inspect-actions">
                <button id="overlay-starter-btn" type="button">Starter template</button>
                <button id="overlay-import-toggle-btn" type="button">Import recipe</button>
                <button id="overlay-clear-btn" type="button" class="danger">Clear</button>
                <button id="overlay-save-btn" type="button" class="is-active">Save &amp; Apply</button>
              </div>
            </div>
            <div id="overlay-status" class="notice" hidden></div>
            <div id="import-recipe-box" class="inspect-card" hidden>
              <span class="label">Paste shareable recipe YAML (optional CSS below)</span>
              <textarea id="import-recipe-yaml" class="code-input is-short" spellcheck="false" placeholder="Paste exported recipe YAML here..."></textarea>
              <textarea id="import-recipe-css" class="code-input is-short" spellcheck="false" placeholder="Optional sanitized custom CSS..."></textarea>
              <div class="inspect-actions">
                <button id="import-recipe-apply-btn" type="button" class="is-active">Load into editor</button>
                <button id="import-recipe-cancel-btn" type="button">Cancel</button>
              </div>
            </div>
            <span class="label">Overlay YAML</span>
            <textarea id="overlay-yaml-input" class="code-input" spellcheck="false" aria-label="Overlay YAML" placeholder="version: 1"></textarea>
            <span class="label">Custom CSS (optional, Chrome 44 local-only)</span>
            <textarea id="overlay-css-input" class="code-input is-short" spellcheck="false" aria-label="Custom CSS" placeholder="/* Optional custom CSS; automatically linked when saved */"></textarea>
          </div>
        </section>
        <section id="themes-pane" class="editor-pane" hidden>
          <div class="inspect-card">
            <div class="inspect-header-row">
              <span class="label">Themes (built-in &amp; /config/flyscreen/themes/)</span>
              <div class="inspect-actions">
                <button id="theme-new-btn" type="button">+ New theme</button>
                <button id="theme-duplicate-btn" type="button" hidden>Duplicate to customize</button>
                <button id="theme-apply-btn" type="button" disabled>Apply to panel</button>
                <button id="theme-delete-btn" type="button" class="danger" disabled>Delete</button>
                <button id="theme-save-btn" type="button" class="is-active">Save theme</button>
              </div>
            </div>
            <div id="theme-status" class="notice" hidden></div>
            <div id="themes-list" class="chip-row"></div>
          </div>
          <div class="inspect-card">
            <div class="row">
              <input id="theme-id-input" type="text" maxlength="64" placeholder="Theme ID (e.g. ocean-breeze)" aria-label="Theme ID">
              <input id="theme-name-input" type="text" maxlength="40" placeholder="Display Name (e.g. Ocean Breeze)" aria-label="Theme name">
              <select id="theme-base-select" aria-label="Base theme">
                <option value="minimal">Base: Minimal</option>
                <option value="comic">Base: Comic</option>
                <option value="none">Base: None (from scratch)</option>
              </select>
            </div>
            <input id="theme-desc-input" type="text" maxlength="256" placeholder="Short description (optional)" aria-label="Theme description">
            <span class="label">Theme CSS (Chrome 44 local-only, target body.theme-&lt;id&gt;)</span>
            <textarea id="theme-css-input" class="code-input" spellcheck="false" aria-label="Theme CSS"></textarea>
            <span class="label">Art Slots JSON (optional prompt declarations for Art packs)</span>
            <textarea id="theme-art-slots-input" class="code-input is-short" spellcheck="false" aria-label="Theme art slots JSON" placeholder='[{"id": "corner-badge", "label": "Corner badge", "prompt": "Flat vector badge...", "size": "256x256"}]'></textarea>
          </div>
        </section>
        <section id="occasion-pane" class="editor-pane" hidden>
          <flyscreen-pack-editor id="occasion-editor"></flyscreen-pack-editor>
        </section>
        <section id="art-pane" class="editor-pane" hidden>
          <flyscreen-art-manager id="art-manager"></flyscreen-art-manager>
        </section>
        <section id="character-pane" class="editor-pane" hidden>
          <flyscreen-pack-editor id="character-editor"></flyscreen-pack-editor>
        </section>
        <section id="page-types-pane" class="editor-pane" hidden>
          <div class="inspect-card">
            <div class="inspect-header-row">
              <span class="label">Installed Drop-in PageTypes (/config/flyscreen/page_types/)</span>
              <div class="inspect-actions">
                <button id="page-type-new-btn" type="button">+ New page_type</button>
                <button id="page-type-delete-btn" type="button" class="danger" disabled>Delete</button>
                <button id="page-type-save-btn" type="button" class="is-active">Save page_type</button>
              </div>
            </div>
            <div id="page-type-status" class="notice" hidden></div>
            <div id="page-types-list" class="chip-row"></div>
          </div>
          <div class="inspect-card">
            <span class="label">PageType Slug</span>
            <input id="page-type-name-input" type="text" maxlength="64" placeholder="e.g. taskmate-kid" aria-label="PageType name">
            <span class="label">JavaScript (Chrome 44 ES5)</span>
            <textarea id="page-type-js-input" class="code-input" spellcheck="false" aria-label="PageType JavaScript"></textarea>
            <span class="label">CSS (optional, Chrome 44 local-only)</span>
            <textarea id="page-type-css-input" class="code-input is-short" spellcheck="false" aria-label="PageType CSS"></textarea>
            <span class="label">Manifest JSON (optional, narrows allowlist only)</span>
            <textarea id="page-type-manifest-input" class="code-input is-short" spellcheck="false" aria-label="PageType manifest JSON" placeholder='{"services": []}'></textarea>
          </div>
          <div class="inspect-card">
            <div class="inspect-header-row">
              <span class="label">Overlay custom_pages snippet</span>
              <button id="page-type-copy-snippet-btn" type="button">Copy snippet</button>
            </div>
            <pre id="page-type-snippet" class="yaml-pre"></pre>
          </div>
        </section>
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
      this._editingPage = null;
      ['theme-maker', 'character-maker'].forEach((id) => this.shadowRoot.getElementById(id).replaceChildren());
      this._inspectData = null;
      this._inspectError = '';
      this._overlaySource = null;
      this._overlayLoadedFor = '';
      this._overlayDirty = false;
      this._setOverlayStatus('');
      this._resetRecipeExport();
      this._setNotice('');
      this._updateUI();
      this._pushPreview();
      if (this._mode === 'inspect') {
        this._loadInspect();
      } else if (this._mode === 'overlay') {
        this._loadOverlaySource(true);
      }
    });
    const on = (id, type, handler) => this.shadowRoot.getElementById(id).addEventListener(type, handler);
    on('mode-preview', 'click', () => this._openMode('preview'));
    on('add-page', 'click', () => this._openPageForm(null));
    on('theme-select', 'change', (e) => this._setAppearance({ theme: e.target.value }));
    on('color-select', 'change', (e) => this._setAppearance({ color_mode: e.target.value }));
    on('season-select', 'change', (e) => this._setAppearance({ season: e.target.value }));
    on('decor-select', 'change', (e) => this._setAppearance({ character: e.target.value }));
    on('effects-toggle', 'change', (e) => this._setAppearance({ effects: e.target.checked ? 'on' : 'off' }));
    on('theme-own', 'click', () => this._toggleMaker(
      this.shadowRoot.getElementById('theme-maker'), 'theme', (id) => this._setAppearance({ theme: id })));
    on('character-own', 'click', () => this._toggleMaker(
      this.shadowRoot.getElementById('character-maker'), 'character', (id) => this._setAppearance({ character: id })));
    on('menu-enabled', 'change', (e) => this._setSidebar({ enabled: e.target.checked }));
    on('menu-admin', 'change', (e) => this._setSidebar({ admin_only: e.target.checked }));
    on('menu-title', 'change', (e) => this._setSidebar({ title: e.target.value }));
    on('menu-icon', 'change', (e) => this._setSidebar({ icon: e.target.value.trim() }));
    Object.keys(ADVANCED_TITLES).forEach((mode) => on(`mode-${mode}`, 'click', () => this._openMode(mode)));
    on('share-btn', 'click', async () => {
      await this._openMode('inspect');
      await this._exportRecipe();
    });
    on('menu-btn', 'click', () => {
      this._menuOpen = !this._menuOpen;
      this._updateUI();
    });
    on('ha-menu-btn', 'click', () => {
      this.dispatchEvent(new CustomEvent('hass-toggle-menu', { bubbles: true, composed: true }));
    });
    this.shadowRoot.getElementById('ha-menu-btn').hidden = !this._narrow;
    this.shadowRoot.addEventListener('click', (e) => {
      if (this._menuOpen && !e.target.closest('#menu, #menu-btn')) this._closeMenu();
    });
    this.shadowRoot.addEventListener('keydown', (e) => {
      if (this._menuOpen && e.key === 'Escape') {
        this._closeMenu();
        this.shadowRoot.getElementById('menu-btn').focus();
      }
    });

    this.shadowRoot.getElementById('overlay-yaml-input').addEventListener('input', () => {
      this._overlayDirty = true;
    });
    this.shadowRoot.getElementById('overlay-css-input').addEventListener('input', () => {
      this._overlayDirty = true;
    });
    this.shadowRoot.getElementById('overlay-starter-btn').addEventListener('click', () => this._fillStarterOverlay());
    this.shadowRoot.getElementById('overlay-import-toggle-btn').addEventListener('click', () => {
      this._importRecipeOpen = !this._importRecipeOpen;
      this._renderOverlayEditor();
    });
    this.shadowRoot.getElementById('import-recipe-apply-btn').addEventListener('click', () => {
      this._importRecipeIntoEditor();
    });
    this.shadowRoot.getElementById('import-recipe-cancel-btn').addEventListener('click', () => {
      this._importRecipeOpen = false;
      this._renderOverlayEditor();
    });
    this.shadowRoot.getElementById('overlay-save-btn').addEventListener('click', () => this._saveOverlay());
    this.shadowRoot.getElementById('overlay-clear-btn').addEventListener('click', () => this._saveOverlay({ clear: true }));
    this.shadowRoot.getElementById('theme-new-btn').addEventListener('click', () => this._newThemeForm());
    this.shadowRoot.getElementById('theme-duplicate-btn').addEventListener('click', () => {
      this._newThemeForm({ duplicateFrom: this._themeSelected });
    });
    this.shadowRoot.getElementById('theme-apply-btn').addEventListener('click', () => {
      if (this._themeSelected) {
        this._setAppearance({ theme: this._themeSelected });
      }
    });
    this.shadowRoot.getElementById('theme-save-btn').addEventListener('click', () => this._saveTheme());
    this.shadowRoot.getElementById('theme-delete-btn').addEventListener('click', () => this._deleteTheme());
    this.shadowRoot.getElementById('theme-id-input').addEventListener('input', () => {
      this._themeDirty = true;
    });
    this.shadowRoot.getElementById('theme-name-input').addEventListener('input', () => {
      this._themeDirty = true;
    });
    this.shadowRoot.getElementById('theme-base-select').addEventListener('change', () => {
      this._themeDirty = true;
    });
    this.shadowRoot.getElementById('theme-desc-input').addEventListener('input', () => {
      this._themeDirty = true;
    });
    this.shadowRoot.getElementById('theme-css-input').addEventListener('input', () => {
      this._themeDirty = true;
    });
    this.shadowRoot.getElementById('theme-art-slots-input').addEventListener('input', () => {
      this._themeDirty = true;
    });
    this.shadowRoot.getElementById('page-type-new-btn').addEventListener('click', () => this._newPageTypeForm());
    this.shadowRoot.getElementById('page-type-save-btn').addEventListener('click', () => this._savePageType());
    this.shadowRoot.getElementById('page-type-delete-btn').addEventListener('click', () => this._deletePageType());
    this.shadowRoot.getElementById('page-type-name-input').addEventListener('input', () => {
      this._pageTypeDirty = true;
      this._updatePageTypeSnippet();
    });
    this.shadowRoot.getElementById('page-type-js-input').addEventListener('input', () => {
      this._pageTypeDirty = true;
    });
    this.shadowRoot.getElementById('page-type-css-input').addEventListener('input', () => {
      this._pageTypeDirty = true;
    });
    this.shadowRoot.getElementById('page-type-manifest-input').addEventListener('input', () => {
      this._pageTypeDirty = true;
      this._updatePageTypeSnippet();
    });
    this.shadowRoot.getElementById('page-type-copy-snippet-btn').addEventListener('click', () => {
      const nameEl = this.shadowRoot.getElementById('page-type-name-input');
      this._copyRecipeText(this._pageTypeSnippetText(nameEl?.value || this._pageTypeSelected), 'page_type YAML snippet');
    });
    this.shadowRoot.getElementById('dashboard-select').addEventListener('change', (e) => {
      this._bindDashboard(e.target.value);
    });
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

/* Advanced editors; each has a button with ID mode-<key>. */
const ADVANCED_TITLES = {
  overlay: 'YAML and CSS',
  page_types: 'Custom page types',
  themes: 'Themes',
  character: 'Characters',
  occasion: 'Holidays',
  art: 'Your pictures',
  inspect: 'Troubleshooting',
};

/* The short forms behind "Make your own"; the full editors remain for anything finer. */
const MAKERS = {
  theme: {
    fields: [
      { key: 'name', label: 'Name', value: '' },
      { key: 'base', label: 'Start from', value: 'minimal', options: [['minimal', 'Minimal'], ['comic', 'Comic']] },
      { key: 'background', label: 'Background', type: 'color', value: '#101522' },
      { key: 'card', label: 'Buttons', type: 'color', value: '#1d2436' },
      { key: 'text', label: 'Text', type: 'color', value: '#f4f1ea' },
      { key: 'accent', label: 'Switched on', type: 'color', value: '#ffb81c' },
    ],
  },
  character: {
    fields: [
      { key: 'name', label: 'Name', value: '' },
      { key: 'accent', label: 'Colour', type: 'color', value: '#2f7fd1' },
      { key: 'title', label: 'Heading ({name} is the child\'s name)', value: "{name}'s corner" },
      { key: 'empty', label: 'When everything is done', value: 'All done!' },
      { key: 'ranks', label: 'Ranks, lowest first, separated by commas', value: 'Beginner, Helper, Expert' },
      { key: 'cheers', label: 'Cheers, separated by commas', value: 'Well done!, Great job!' },
    ],
  },
};

/** Picks black or white, whichever reads better on a #rrggbb colour. */
function readableOn(hex) {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  return r * 299 + g * 587 + b * 114 > 128000 ? '#111111' : '#ffffff';
}

/**
 * Makes a pack ID from a display name, numbered if it is already taken.
 * @param {string} name Name the user typed.
 * @param {string[]} taken IDs in use.
 * @returns {string} A lowercase slug.
 */
function freeId(name, taken) {
  const stem = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 56) || 'custom';
  let id = stem;
  for (let n = 2; taken.includes(id) || id === 'none'; n += 1) id = `${stem}-${n}`;
  return id;
}

const PACK_KINDS = {
  occasion: {
    plural: 'occasions',
    title: 'Occasions',
    cssScope: 'season-',
    overridable: true, // saving a built-in's ID replaces it until deleted
    example: {
      priority: 50,
      schedule: [
        { type: 'date', start: '03-14' },
        { type: 'entity', entity_id: 'input_boolean.party_mode', state: 'on' },
      ],
    },
  },
  character: {
    plural: 'characters',
    title: 'Characters',
    cssScope: 'character-',
    example: {
      accent: '#2f7fd1',
      words: { title: "{name}'s corner", tasks: 'Jobs', empty: 'All done!' },
      ranks: ['Beginner', 'Expert'],
      celebrations: ['Well done!'],
    },
  },
};

/** Lists, edits, duplicates and deletes one kind of pack through the flyscreen/*_pack commands. */
class FlyscreenPackEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._packs = [];
    this._selected = '';
    this._builtin = false;
    this._locked = false;
    this._copiedFrom = '';
    this._seq = 0;
  }

  /** Show this kind's packs, fetching a fresh list. */
  async open(hass, kind) {
    this._hass = hass;
    if (this._kind !== kind) {
      this._kind = kind;
      this._render();
      this._fill({ id: '', name: '' });
    }
    await this._loadList();
  }

  _el(id) {
    return this.shadowRoot.getElementById(id);
  }

  _render() {
    const info = PACK_KINDS[this._kind];
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        .card { background: var(--card-background-color, #fff); border-radius: 8px; padding: 12px; margin-bottom: 12px; }
        .row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; align-items: center; }
        input { flex: 1 1 180px; padding: 6px 8px; font: inherit; }
        textarea { width: 100%; box-sizing: border-box; min-height: 180px; margin-bottom: 8px; font: 13px monospace; }
        button { padding: 6px 12px; font: inherit; cursor: pointer; }
        button.is-active { font-weight: 700; }
        .label { font-weight: 600; display: block; margin-bottom: 4px; }
        #status.is-error { color: var(--error-color, #b00020); }
      </style>
      <div class="card">
        <span class="label">${info.title} (built-in &amp; /config/flyscreen/${info.plural}/)</span>
        <div class="row">
          <button id="new" type="button">+ New</button>
          <button id="copy" type="button">Duplicate to customize</button>
          <button id="delete" type="button">Delete</button>
          <button id="save" type="button">Save</button>
        </div>
        <div id="status" role="status"></div>
        <div id="list" class="row"></div>
      </div>
      <div class="card">
        <div class="row">
          <input id="id" type="text" maxlength="64" placeholder="ID (lowercase, e.g. my-${this._kind})" aria-label="ID">
          <input id="name" type="text" maxlength="40" placeholder="Display name" aria-label="Name">
        </div>
        <div class="row">
          <input id="description" type="text" maxlength="256" placeholder="Short description (optional)" aria-label="Description">
        </div>
        <span class="label">Settings (JSON)</span>
        <textarea id="data" spellcheck="false" aria-label="Settings JSON"></textarea>
        <span class="label">CSS (Chrome 44, local only, target ${this._kind === 'occasion' ? 'body.season-&lt;id&gt;' : 'body .character-&lt;id&gt;'})</span>
        <textarea id="css" spellcheck="false" aria-label="CSS"></textarea>
      </div>`;
    this._el('new').addEventListener('click', () => {
      this._seq += 1;
      this._selected = '';
      this._builtin = false;
      this._locked = false;
      this._copiedFrom = '';
      this._fill({ id: '', name: '', ...info.example });
      this._say('');
    });
    this._el('copy').addEventListener('click', () => {
      this._copiedFrom = this._selected;
      this._selected = '';
      this._builtin = false;
      this._locked = false;
      this._el('id').value = '';
      this._el('name').value = `${this._el('name').value} copy`.slice(0, 40);
      this._say('Choose a new ID, then save.');
      this._sync();
    });
    this._el('delete').addEventListener('click', () => this._delete());
    this._el('save').addEventListener('click', () => this._save());
  }

  _say(text, isError = false) {
    const status = this._el('status');
    status.textContent = text;
    status.classList.toggle('is-error', isError);
  }

  _fill(pack) {
    const data = { ...pack };
    ['id', 'name', 'description', 'css', 'version', 'builtin'].forEach((key) => delete data[key]);
    this._el('id').value = pack.id || '';
    this._el('name').value = pack.name || '';
    this._el('description').value = pack.description || '';
    this._el('data').value = Object.keys(data).length ? JSON.stringify(data, null, 2) : '';
    this._el('css').value = pack.css || '';
    this._sync();
  }

  _sync() {
    ['id', 'name', 'description', 'data', 'css'].forEach((id) => {
      this._el(id).readOnly = this._locked;
    });
    this._el('copy').hidden = !this._selected;
    this._el('delete').disabled = !this._selected || this._builtin;
    this._el('save').disabled = this._locked;
    this._el('list').replaceChildren(
      ...this._packs.map((pack) => {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.textContent = pack.builtin ? `${pack.name} (built-in)` : pack.name;
        chip.classList.toggle('is-active', pack.id === this._selected);
        chip.addEventListener('click', () => this._select(pack.id));
        return chip;
      }),
    );
  }

  async _call(action, extra) {
    return this._hass.callWS({ type: `flyscreen/${action}`, kind: this._kind, ...extra });
  }

  async _loadList() {
    try {
      const res = await this._call('list_packs');
      this._packs = Array.isArray(res.packs) ? res.packs : [];
      this._sync();
    } catch (err) {
      this._say(err.message || 'Could not load the list.', true);
    }
  }

  async _select(packId) {
    this._seq += 1;
    const seq = this._seq;
    try {
      const pack = await this._call('get_pack', { pack_id: packId });
      if (seq !== this._seq) return;
      this._selected = pack.id;
      this._builtin = !!pack.builtin;
      this._locked = this._builtin && !PACK_KINDS[this._kind].overridable;
      this._copiedFrom = '';
      this._fill(pack);
      let note = '';
      if (this._locked) note = 'Built-in (read-only). Duplicate it to make your own.';
      else if (this._builtin) note = 'Built-in. Saving overrides it; delete your override to restore it.';
      this._say(note);
    } catch (err) {
      this._say(err.message || 'Could not load it.', true);
    }
  }

  async _save() {
    const packId = this._el('id').value.trim();
    const name = this._el('name').value.trim();
    if (!packId || !name) {
      this._say('ID and name are required.', true);
      return;
    }
    let css = this._el('css').value;
    if (this._copiedFrom) {
      const scope = PACK_KINDS[this._kind].cssScope;
      css = css.replace(new RegExp(`${scope}${this._copiedFrom}(?![a-z0-9_-])`, 'g'), () => `${scope}${packId}`);
    }
    try {
      const res = await this._call('save_pack', {
        pack_id: packId,
        name,
        description: this._el('description').value,
        data: this._el('data').value,
        css,
      });
      await this._loadList();
      await this._select(packId);
      const warnings = res.saved?.warnings || [];
      this._say(warnings.length ? `Saved with warnings: ${warnings.join('; ')}` : 'Saved.');
    } catch (err) {
      this._say(err.message || 'Could not save.', true);
    }
  }

  async _delete() {
    const packId = this._selected;
    if (!packId || this._builtin || !window.confirm(`Delete ${packId}?`)) return;
    try {
      await this._call('delete_pack', { pack_id: packId });
      this._selected = '';
      this._builtin = false;
      this._fill({ id: '', name: '' });
      await this._loadList();
      this._say('Deleted.');
    } catch (err) {
      this._say(err.message || 'Could not delete.', true);
    }
  }
}

/** The full prompt to paste into an image generator for one art slot. */
function artPrompt(slot) {
  const parts = [slot.style_prefix, slot.prompt];
  if (slot.size) parts.push(`Image size ${slot.size} pixels.`);
  if (slot.transparent) {
    // Image generators rarely produce real transparency, so ask for a colour the upload can remove.
    parts.push('Solid flat pure magenta (#FF00FF) background, no gradient, no shadows, no floor.');
  }
  return parts.filter(Boolean).join(' ');
}

/** Whether the RGBA pixel at byte offset i is the magenta backdrop art prompts ask for. */
function isBackdrop(data, i) {
  return data[i] > 180 && data[i + 2] > 180 && Math.min(data[i], data[i + 2]) - data[i + 1] > 150;
}

/**
 * Cut a subject out of its backdrop, in place. A picture counts as a cut-out when at least three
 * corners are magenta (made transparent here) or already transparent.
 *
 * @param {Uint8ClampedArray} data RGBA pixels.
 * @param {number} width Pixels per row.
 * @param {number} height Rows.
 * @returns {?{x: number, y: number, width: number, height: number}} Bounds of what is left, or
 *   null when the picture is not a cut-out (data is then unchanged).
 */
function cutOut(data, width, height) {
  const corners = [0, width - 1, width * (height - 1), width * height - 1].map((pixel) => pixel * 4);
  const magenta = corners.filter((i) => isBackdrop(data, i)).length >= 3;
  if (!magenta && corners.filter((i) => data[i + 3] === 0).length < 3) return null;

  if (magenta) {
    const rim = new Uint8Array(width * height);
    let edge = [];
    for (let i = 0; i < data.length; i += 4) {
      if (!isBackdrop(data, i)) continue;
      data[i + 3] = 0;
      rim[i / 4] = 1;
      edge.push(i / 4);
    }
    // Soft edges blend outline and backdrop over a few pixels; clean only that far in.
    for (let depth = 0; depth < 3; depth++) {
      const next = [];
      for (const pixel of edge) {
        const x = pixel % width;
        for (const near of [x > 0 ? pixel - 1 : -1, x < width - 1 ? pixel + 1 : -1, pixel - width, pixel + width]) {
          if (near < 0 || near >= rim.length || rim[near]) continue;
          const i = near * 4;
          const spill = Math.min(data[i], data[i + 2]) - data[i + 1];
          if (spill <= 20) continue;
          data[i] -= spill;
          data[i + 2] -= spill;
          data[i + 3] = Math.max(0, data[i + 3] - spill);
          rim[near] = 1;
          next.push(near);
        }
      }
      edge = next;
    }
  }

  let [left, top, right, bottom] = [width, height, -1, -1];
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      if (data[(y * width + x) * 4 + 3] < 8) continue;
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = y;
    }
  }
  return right < 0 ? null : { x: left, y: top, width: right - left + 1, height: bottom - top + 1 };
}

/**
 * Prepare an image file for its slot and return a data URL. Cut-outs are trimmed and fitted inside
 * the slot's size, so nothing is cropped; other pictures fill the size and lose the overflow.
 */
async function resizeArt(file, slot) {
  const image = await createImageBitmap(file);
  const [width, height] = slot.size ? slot.size.split('x').map(Number) : [image.width, image.height];
  const canvas = document.createElement('canvas');
  if (slot.transparent) {
    canvas.width = image.width;
    canvas.height = image.height;
    const context = canvas.getContext('2d');
    context.drawImage(image, 0, 0);
    const pixels = context.getImageData(0, 0, image.width, image.height);
    const box = cutOut(pixels.data, image.width, image.height);
    if (box) {
      context.putImageData(pixels, 0, 0);
      const fit = Math.min(1, width / box.width, height / box.height);
      const out = document.createElement('canvas');
      out.width = Math.max(1, Math.round(box.width * fit));
      out.height = Math.max(1, Math.round(box.height * fit));
      out.getContext('2d').drawImage(canvas, box.x, box.y, box.width, box.height, 0, 0, out.width, out.height);
      // Browsers that cannot write WebP return PNG, which the server accepts too.
      return out.toDataURL('image/webp', 0.9);
    }
  }
  canvas.width = width;
  canvas.height = height;
  const scale = Math.max(width / image.width, height / image.height);
  const w = image.width * scale;
  const h = image.height * scale;
  canvas.getContext('2d').drawImage(image, (width - w) / 2, (height - h) / 2, w, h);
  return slot.transparent ? canvas.toDataURL('image/png') : canvas.toDataURL('image/jpeg', 0.85);
}

/** Lists every declared art slot: copy its prompt, upload an image made elsewhere, or remove it. */
class FlyscreenArtManager extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._slots = [];
  }

  /** Show the slots, fetching a fresh list. */
  async open(hass) {
    this._hass = hass;
    if (!this.shadowRoot.firstChild) {
      this.shadowRoot.innerHTML = `
        <style>
          :host { display: block; }
          .card { background: var(--card-background-color, #fff); border-radius: 8px; padding: 12px; margin-bottom: 12px; }
          .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
          img { max-width: 100%; max-height: 120px; display: block; margin: 8px 0; }
          button { padding: 6px 12px; font: inherit; cursor: pointer; }
          #status.is-error { color: var(--error-color, #b00020); }
        </style>
        <div class="card">
          <div class="row"><button id="copy-all" type="button">Copy all prompts</button></div>
          <div id="status" role="status"></div>
        </div>
        <div id="slots"></div>`;
      this.shadowRoot.getElementById('copy-all').addEventListener('click', () =>
        this._copy(this._slots.map((slot) => `${slot.owner}, ${slot.label}:\n${artPrompt(slot)}`).join('\n\n')),
      );
    }
    await this._load();
  }

  _say(text, isError = false) {
    const status = this.shadowRoot.getElementById('status');
    status.textContent = text;
    status.classList.toggle('is-error', isError);
  }

  async _copy(text) {
    try {
      await navigator.clipboard.writeText(text);
      this._say('Copied.');
    } catch {
      // Clipboard access needs HTTPS, which many local Home Assistant installs do not have.
      window.prompt('Copy the prompt', text);
    }
  }

  async _load() {
    try {
      const res = await this._hass.callWS({ type: 'flyscreen/list_art' });
      this._slots = Array.isArray(res.slots) ? res.slots : [];
      this.shadowRoot.getElementById('slots').replaceChildren(...this._slots.map((slot) => this._card(slot)));
    } catch (err) {
      this._say(err.message || 'Could not load the art slots.', true);
    }
  }

  /** Build one slot's card: prompt, copy, upload and, when filled, preview and remove. */
  _card(slot) {
    const card = document.createElement('div');
    card.className = 'card';
    const title = document.createElement('strong');
    title.textContent = `${slot.owner}: ${slot.label}${slot.size ? ` (${slot.size})` : ''}`;
    const prompt = document.createElement('p');
    prompt.textContent = artPrompt(slot);
    const row = document.createElement('div');
    row.className = 'row';
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.textContent = 'Copy prompt';
    copy.addEventListener('click', () => this._copy(artPrompt(slot)));
    const upload = document.createElement('input');
    upload.type = 'file';
    upload.accept = 'image/png,image/jpeg,image/webp';
    upload.setAttribute('aria-label', `Upload ${slot.label} for ${slot.owner}`);
    upload.addEventListener('change', () => upload.files[0] && this._upload(slot, upload.files[0]));
    row.append(copy, upload);
    card.append(title, prompt, row);
    if (slot.url) {
      const image = document.createElement('img');
      image.src = slot.url;
      image.alt = `${slot.label} for ${slot.owner}`;
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = 'Remove image';
      remove.addEventListener('click', () => this._change('delete_art', slot, {}, 'Removed.'));
      row.append(remove);
      card.append(image);
    }
    return card;
  }

  /** Resize the chosen file for its slot and save it. */
  async _upload(slot, file) {
    try {
      await this._change('save_art', slot, { data: await resizeArt(file, slot) }, 'Saved.');
    } catch (err) {
      this._say(err.message || 'Could not read that image.', true);
    }
  }

  /** Run one save or delete command for a slot, then refresh and report. */
  async _change(action, slot, extra, done) {
    try {
      await this._hass.callWS({ type: `flyscreen/${action}`, pack: slot.pack, slot: slot.slot, ...extra });
      await this._load();
      this._say(done);
    } catch (err) {
      this._say(err.message || 'Could not change the image.', true);
    }
  }
}

if (!customElements.get('flyscreen-art-manager')) {
  customElements.define('flyscreen-art-manager', FlyscreenArtManager);
}

if (!customElements.get('flyscreen-pack-editor')) {
  customElements.define('flyscreen-pack-editor', FlyscreenPackEditor);
}

if (!customElements.get('flyscreen-preview-panel')) {
  customElements.define('flyscreen-preview-panel', FlyscreenPreviewPanel);
}
