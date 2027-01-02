class FlyscreenSidebarPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._hass = null;
    this._panel = null;
    this._narrow = false;
    this._entryId = '';
    this._loadedEntryId = '';
    this._loadingEntryId = '';
    this._data = null;
    this._rendered = false;
    this._disconnected = false;
    this._listening = false;
    this._iframeReady = false;
    this._loadSeq = 0;
    this._refreshTimer = null;
    this._unsubStates = null;
    this._unsubLovelace = null;
    this._subConnection = null;
    this._onMessage = this._handleFrameMessage.bind(this);
  }

  get hass() {
    return this._hass;
  }

  set hass(hass) {
    const prevConn = this._hass?.connection || null;
    this._hass = hass;
    this._ensureRendered();
    if (this._disconnected) return;
    if (!this._listening) {
      this._startListening();
    }
    const nextConn = hass?.connection || null;
    if (nextConn && nextConn !== prevConn) {
      this._teardownSubscriptions();
      this._subConnection = nextConn;
      this._subscribeStates(nextConn);
      this._subscribeLovelace(nextConn);
      if (prevConn) {
        this._loadedEntryId = '';
        this._loadingEntryId = '';
      }
    }
    this._ensureLoaded();
  }

  get narrow() {
    return this._narrow;
  }

  set narrow(narrow) {
    this._narrow = Boolean(narrow);
    this._ensureRendered();
    this._updateMenuButton();
  }

  get panel() {
    return this._panel;
  }

  set panel(panel) {
    this._panel = panel;
    const nextEntryId = typeof panel?.config?.entry_id === 'string' ? panel.config.entry_id : '';
    const changed = nextEntryId !== this._entryId;
    this._entryId = nextEntryId;
    this._ensureRendered();
    if (changed) {
      this._data = null;
      this._loadedEntryId = '';
      this._loadingEntryId = '';
      if (this._hass && !this._disconnected) {
        this._loadPanel();
      }
    }
  }

  connectedCallback() {
    this._disconnected = false;
    this._ensureRendered();
    this._updateMenuButton();
    if (!this._listening) {
      this._startListening();
    }
    const conn = this._hass?.connection || null;
    if (conn && (!this._unsubStates || !this._unsubLovelace || this._subConnection !== conn)) {
      this._teardownSubscriptions();
      this._subConnection = conn;
      this._subscribeStates(conn);
      this._subscribeLovelace(conn);
    }
    this._ensureLoaded();
  }

  disconnectedCallback() {
    this._disconnected = true;
    this._listening = false;
    this._loadedEntryId = '';
    this._loadingEntryId = '';
    this._iframeReady = false;
    window.removeEventListener('message', this._onMessage);
    this._teardownSubscriptions();
    if (this._refreshTimer) {
      clearTimeout(this._refreshTimer);
      this._refreshTimer = null;
    }
  }

  _ensureLoaded() {
    if (
      this._hass &&
      this._entryId &&
      this._loadedEntryId !== this._entryId &&
      this._loadingEntryId !== this._entryId
    ) {
      this._loadPanel();
    }
  }

  _startListening() {
    this._listening = true;
    window.addEventListener('message', this._onMessage);
  }

  _teardownSubscriptions() {
    if (this._unsubStates) {
      this._unsubStates();
      this._unsubStates = null;
    }
    if (this._unsubLovelace) {
      this._unsubLovelace();
      this._unsubLovelace = null;
    }
    this._subConnection = null;
  }

  _ensureRendered() {
    if (this._rendered) return;
    this._rendered = true;

    const style = document.createElement('style');
    style.textContent = `
      :host {
        display: block;
        position: relative;
        width: 100%;
        height: calc(100vh - var(--safe-area-inset-top, 0px) - var(--safe-area-inset-bottom, 0px));
        height: calc(100dvh - var(--safe-area-inset-top, 0px) - var(--safe-area-inset-bottom, 0px));
        overflow: hidden;
        background: var(--primary-background-color, #111315);
        color: var(--primary-text-color, #f1efe8);
        font-family: var(--paper-font-body1_-_font-family, sans-serif);
      }
      [hidden] { display: none !important; }
      #frame {
        position: absolute;
        inset: 0;
        width: 100%;
        height: 100%;
        border: 0;
        display: block;
      }
      #menu-btn {
        position: absolute;
        top: calc(10px + env(safe-area-inset-top, 0px));
        left: calc(10px + env(safe-area-inset-left, 0px));
        z-index: 10;
        width: 40px;
        height: 40px;
        padding: 0;
        border-radius: 999px;
        border: 1px solid rgba(255, 255, 255, 0.22);
        background: rgba(17, 19, 21, 0.62);
        color: #ffffff;
        font-size: 20px;
        line-height: 1;
        display: flex;
        align-items: center;
        justify-content: center;
        cursor: pointer;
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.32);
      }
      #menu-btn:focus-visible {
        outline: 2px solid #ffb81c;
        outline-offset: 2px;
      }
      #status {
        position: absolute;
        inset: 0;
        display: flex;
        align-items: center;
        justify-content: center;
        padding: 24px;
        text-align: center;
        font-size: 15px;
        opacity: 0.88;
      }
    `;

    const menuBtn = document.createElement('button');
    menuBtn.id = 'menu-btn';
    menuBtn.type = 'button';
    menuBtn.setAttribute('aria-label', 'Open Home Assistant menu');
    menuBtn.textContent = '\u2630';
    menuBtn.hidden = !this._narrow;
    menuBtn.addEventListener('click', () => {
      this.dispatchEvent(
        new CustomEvent('hass-toggle-menu', {
          bubbles: true,
          composed: true,
        }),
      );
    });

    const status = document.createElement('div');
    status.id = 'status';
    status.hidden = true;

    const frame = document.createElement('iframe');
    frame.id = 'frame';
    frame.src = '/flyscreen/?preview=1';
    frame.title = 'Flyscreen dashboard';
    frame.addEventListener('load', () => {
      this._iframeReady = true;
      this._pushPanel();
    });

    this.shadowRoot.replaceChildren(style, menuBtn, status, frame);
  }

  _updateMenuButton() {
    const menuBtn = this.shadowRoot.getElementById('menu-btn');
    if (menuBtn) menuBtn.hidden = !this._narrow;
  }

  _showError(text) {
    const status = this.shadowRoot.getElementById('status');
    const frame = this.shadowRoot.getElementById('frame');
    if (frame) frame.hidden = true;
    if (status) {
      status.textContent = text;
      status.hidden = false;
    }
  }

  _clearError() {
    const status = this.shadowRoot.getElementById('status');
    const frame = this.shadowRoot.getElementById('frame');
    if (status) {
      status.textContent = '';
      status.hidden = true;
    }
    if (frame) frame.hidden = false;
  }

  async _loadPanel() {
    if (!this._hass) return;
    const entryId = this._entryId;
    if (!entryId) {
      this._showError('Flyscreen panel is not configured.');
      return;
    }
    const seq = ++this._loadSeq;
    this._loadingEntryId = entryId;
    try {
      const res = await this._hass.callWS({
        type: 'flyscreen/sidebar_panel',
        entry_id: entryId,
      });
      if (this._disconnected || seq !== this._loadSeq || entryId !== this._entryId) return;
      this._loadedEntryId = entryId;
      this._loadingEntryId = '';
      this._data = res;
      this._clearError();
      this._pushPanel();
    } catch (err) {
      if (this._disconnected || seq !== this._loadSeq || entryId !== this._entryId) return;
      this._loadedEntryId = entryId;
      this._loadingEntryId = '';
      this._data = null;
      const msg = err && typeof err.message === 'string' && err.message ? err.message : 'This Flyscreen panel is unavailable.';
      this._showError(msg);
    }
  }

  _scheduleRefresh() {
    if (this._disconnected) return;
    if (this._refreshTimer) clearTimeout(this._refreshTimer);
    this._refreshTimer = setTimeout(() => {
      this._refreshTimer = null;
      this._loadPanel();
    }, 200);
  }

  async _subscribeStates(conn) {
    if (!conn || this._unsubStates) return;
    let unsub;
    try {
      unsub = await conn.subscribeEvents((event) => {
        if (!this._data) return;
        const entityId = event?.data?.entity_id;
        if (!entityId) return;
        const tiles = this._data.layout?.tiles || [];
        const condEntities = Array.isArray(this._data.condition_entities)
          ? this._data.condition_entities
          : [];
        const pageTypeEntities = Array.isArray(this._data.page_type_entities)
          ? this._data.page_type_entities
          : [];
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
    if (this._disconnected || this._subConnection !== conn) {
      unsub();
      return;
    }
    this._unsubStates = unsub;
  }

  async _subscribeLovelace(conn) {
    if (!conn || this._unsubLovelace) return;
    let unsub;
    try {
      unsub = await conn.subscribeEvents((event) => {
        if (!this._data || !this._data.dashboard) return;
        if (!event?.data || !('url_path' in event.data)) return;
        const boundPath = 'dashboard_url_path' in this._data
          ? this._data.dashboard_url_path
          : (this._data.dashboard === '__default__' ? null : this._data.dashboard);
        if (event.data.url_path !== boundPath) return;
        this._scheduleRefresh();
      }, 'lovelace_updated');
    } catch {
      return;
    }
    if (this._disconnected || this._subConnection !== conn) {
      unsub();
      return;
    }
    this._unsubLovelace = unsub;
  }

  _pushPanel() {
    const frame = this.shadowRoot.getElementById('frame');
    if (!frame || !frame.contentWindow || !this._iframeReady || !this._data) return;
    const data = this._data;
    const themeId = data.settings?.theme || data.layout?.theme || 'minimal';
    frame.contentWindow.postMessage(
      {
        type: 'flyscreen-preview',
        interactive: true,
        layout: data.layout,
        theme: { ...data.theme, id: themeId },
        theme_css: data.theme_css || '',
        season_css: data.season_css || '',
        art: data.art || {},
        available_themes: Array.isArray(data.available_themes) ? data.available_themes : [],
        settings: { ...data.settings, theme: themeId },
        page_version: data.page_version,
        states: data.states || {},
        trends: data.trends || {},
        custom_css: data.custom_css || '',
        page_type_states: data.page_type_states || {},
        page_type_css: data.page_type_css || '',
        page_type_urls: data.page_type_urls || {},
      },
      window.location.origin,
    );
  }

  async _handleFrameMessage(event) {
    const frame = this.shadowRoot.getElementById('frame');
    if (event.origin !== window.location.origin) return;
    if (!frame || event.source !== frame.contentWindow) return;
    if (!event.data || !this._hass || !this._entryId) return;

    if (event.data.type === 'flyscreen-page-type-call') {
      const cmd = event.data.payload;
      if (!cmd || cmd.type !== 'page_type_call') return;
      let ok = false;
      try {
        const res = await this._hass.callWS({
          type: 'flyscreen/sidebar_page_type_call',
          entry_id: this._entryId,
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
      type: 'flyscreen/sidebar_command',
      entry_id: this._entryId,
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
}

if (!customElements.get('flyscreen-sidebar-panel')) {
  customElements.define('flyscreen-sidebar-panel', FlyscreenSidebarPanel);
}
