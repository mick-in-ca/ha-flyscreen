class FlyscreenPreviewPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._hass = null;
    this._panels = [];
    this._selectedId = null;
    this._unsubStates = null;
    this._rendered = false;
    this._resizeObserver = null;
    this._iframeReady = false;
    this._refreshTimer = null;
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (!this._rendered) {
      this._render();
      this._rendered = true;
    }
    if (first) {
      this._loadPanels();
      this._subscribeStates();
    }
  }

  disconnectedCallback() {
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

  async _loadPanels() {
    try {
      const res = await this._hass.callWS({ type: 'flyscreen/panels' });
      this._panels = res.panels || [];
      if (this._panels.length && !this._panels.some((p) => p.entry_id === this._selectedId)) {
        this._selectedId = this._panels[0].entry_id;
      }
      this._updateControls();
      this._pushPreview();
    } catch (err) {
      const msg = this.shadowRoot.getElementById('empty');
      if (msg) msg.textContent = `Could not load Flyscreen panels: ${err.message || err}`;
    }
  }

  async _subscribeStates() {
    if (!this._hass || !this._hass.connection || this._unsubStates) return;
    this._unsubStates = await this._hass.connection.subscribeEvents((event) => {
      const panel = this._selectedPanel();
      if (!panel) return;
      const entityId = event.data.entity_id;
      if (!panel.layout.tiles.some((t) => t.entity === entityId)) return;
      if (this._refreshTimer) clearTimeout(this._refreshTimer);
      this._refreshTimer = setTimeout(() => {
        this._refreshTimer = null;
        this._loadPanels();
      }, 200);
    }, 'state_changed');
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
    if (frame && frame.contentWindow && this._iframeReady) {
      frame.contentWindow.postMessage(
        {
          type: 'flyscreen-preview',
          layout: panel.layout,
          theme: panel.theme,
          settings: panel.settings,
          page_version: panel.page_version,
          states: panel.states,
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

  _updateControls() {
    const panel = this._selectedPanel();
    const select = this.shadowRoot.getElementById('panel-select');
    const badge = this.shadowRoot.getElementById('meta');
    const comicBtn = this.shadowRoot.getElementById('theme-comic');
    const minimalBtn = this.shadowRoot.getElementById('theme-minimal');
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
      badge.textContent = `${conn} · ${vw}×${vh} · layout v${panel.layout.version}`;
    }
    if (panel && comicBtn && minimalBtn) {
      comicBtn.classList.toggle('is-active', panel.settings.theme === 'comic');
      minimalBtn.classList.toggle('is-active', panel.settings.theme === 'minimal');
    }
  }

  async _setTheme(theme) {
    const panel = this._selectedPanel();
    if (!panel) return;
    const updated = await this._hass.callWS({
      type: 'flyscreen/set_theme',
      entry_id: panel.entry_id,
      theme,
    });
    this._replacePanel(updated);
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
    } catch (err) {
      const badge = this.shadowRoot.getElementById('meta');
      if (badge) badge.textContent = err.message || 'Layout reload failed';
    }
  }

  _replacePanel(updated) {
    const idx = this._panels.findIndex((p) => p.entry_id === updated.entry_id);
    if (idx >= 0) this._panels[idx] = updated;
    this._updateControls();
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
          gap: 10px;
          padding: 12px 16px;
          background: var(--card-background-color, #1c1f24);
          border-bottom: 1px solid var(--divider-color, #2c313a);
        }
        .title { font-weight: 700; font-size: 16px; margin-right: 6px; }
        .pill {
          font-size: 12px;
          padding: 4px 10px;
          border-radius: 999px;
          background: rgba(245, 158, 11, 0.18);
          color: #f59e0b;
          font-weight: 600;
        }
        .meta { font-size: 13px; opacity: 0.78; margin-left: auto; }
        select, button {
          font: inherit;
          font-size: 13px;
          padding: 6px 12px;
          border-radius: 6px;
          border: 1px solid var(--divider-color, #3a404c);
          background: var(--primary-background-color, #111315);
          color: inherit;
          cursor: pointer;
        }
        button.is-active {
          background: #ffb81c;
          border-color: #ffb81c;
          color: #111315;
          font-weight: 700;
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
      </style>
      <div class="bar">
        <span class="title">Flyscreen Preview</span>
        <span class="pill">Taps disabled</span>
        <select id="panel-select" aria-label="Panel"></select>
        <button id="theme-comic" type="button">Comic</button>
        <button id="theme-minimal" type="button">Minimal</button>
        <button id="reload-btn" type="button">Reload layout</button>
        <span id="meta" class="meta"></span>
      </div>
      <div id="empty" hidden>No paired Flyscreen panels yet.</div>
      <div id="stage" hidden>
        <div id="frame-box">
          <iframe id="frame" src="/flyscreen/?preview=1" title="Flyscreen preview"></iframe>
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
      this._updateControls();
      this._pushPreview();
    });
    this.shadowRoot.getElementById('theme-comic').addEventListener('click', () => this._setTheme('comic'));
    this.shadowRoot.getElementById('theme-minimal').addEventListener('click', () => this._setTheme('minimal'));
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
