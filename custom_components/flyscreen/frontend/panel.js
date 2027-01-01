(function () {
  'use strict';

  var PROTOCOL = 1;
  var RETRY_MIN_MS = 1000;
  var RETRY_MAX_MS = 30000;
  var SILENCE_MS = 5000;
  var CONFIRM_MS = 5000;
  var ARM_MS = 4000;
  var METRICS_MS = 60000;
  var SLOW_FRAME_MS = 50;
  var MAX_FRAME_GAP_MS = 2000;
  var BUILTIN_THEMES = { comic: true, minimal: true };
  var THEME_ID_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
  var ALLOWED_MODES = { light: true, dark: true };
  var ALLOWED_EFFECTS = { on: true, off: true };
  var ALLOWED_SPARKLINES = { hourly_line: true, daily_bars: true };
  var WIDGET_NAME_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
  var WIDGET_CALL_TIMEOUT_MS = 10000;
  var SVG_NS = 'http://www.w3.org/2000/svg';

  var app = window.FlyscreenApp;
  var themeCssEl = document.getElementById('theme-css');
  var customCssEl = document.getElementById('custom-css');
  var widgetCssEl = document.getElementById('widget-css');
  var list = document.getElementById('tiles');
  var characterClass = '';
  var message = document.getElementById('message');
  var viewNav = document.getElementById('view-nav');
  var drawer = document.getElementById('drawer');
  var drawerScrim = document.getElementById('drawer-scrim');
  var drawerClose = document.getElementById('drawer-close');
  var drawerStatus = document.getElementById('drawer-status');
  var drawerStatusText = document.getElementById('drawer-status-text');
  var drawerReload = document.getElementById('drawer-reload');
  var drawerShortcut = document.getElementById('drawer-shortcut');
  var drawerMeta = document.getElementById('drawer-meta');
  var drawerThemes = document.getElementById('drawer-themes');
  var pullIndicator = document.getElementById('pull-indicator');
  var tiles = {};
  var pending = {};
  var widgetRegistry = {};
  var widgetScripts = {};
  var widgetStates = {};
  var mountedWidgets = [];
  var pendingWidgetCalls = {};
  var armed = null;
  var activePopup = null;
  var timerInterval = null;
  var viewPages = [];
  var viewNavButtons = [];
  var viewSpecs = [];
  var trackedSections = [];
  var activeViewIndex = 0;
  var activeViewPath = '';
  var reportedViewPath = '';
  var hasViewNav = false;
  var socket = null;
  var retry = RETRY_MIN_MS;
  var lastId = 0;
  var loaded = false;
  var stopped = false;
  var disconnectedAt = 0;
  var activeTheme = 'minimal';
  var activeThemeBase = 'none';
  var availableThemes = [
    { id: 'comic', name: 'Comic', base: 'none', builtin: true },
    { id: 'minimal', name: 'Minimal', base: 'none', builtin: true }
  ];
  var themeCssCache = {};
  var themeFetchSeq = 0;
  var activeColorMode = 'dark';
  var activeSeason = 'off';
  var artMap = {};
  var widgetUrls = {};
  var activeEffects = 'on';
  var activeLayoutVersion = 1;
  var activePageVersion = '';
  var drawerOpen = false;
  var themeOverride = null;
  var previewMode = /[?&]preview=1(?:&|$)/.test(location.search);
  var previewInteractive = false;
  var previewRendered = false;
  var lastLayoutSignature = '';
  var slowFrames = 0;
  var lastFrameTime = 0;
  var frameWatchUntil = 0;
  var frameWatching = false;
  var metricsTimer = null;
  var viewportTimer = null;

  function hasOwn(obj, key) {
    return !!(obj && Object.prototype.hasOwnProperty.call(obj, key));
  }

  function isValidThemeId(id) {
    return typeof id === 'string' && THEME_ID_RE.test(id);
  }

  function findThemeMeta(themeId) {
    for (var i = 0; i < availableThemes.length; i += 1) {
      if (availableThemes[i].id === themeId) return availableThemes[i];
    }
    return null;
  }

  /**
   * Reads an optional ?theme=<slug> override for side-by-side comparison.
   * @returns {string|null}
   */
  function queryTheme() {
    var match = /[?&]theme=([a-z0-9][a-z0-9_-]{0,63})(?:&|$)/.exec(location.search);
    return match && isValidThemeId(match[1]) ? match[1] : null;
  }

  /**
   * Updates the drawer footer with versions and the tablet's real viewport size.
   */
  function updateMeta() {
    if (!drawerMeta) return;
    var parts = [];
    if (activePageVersion) parts.push('v' + activePageVersion);
    parts.push('layout v' + activeLayoutVersion);
    parts.push(activeTheme);
    parts.push(window.innerWidth + '\u00d7' + window.innerHeight);
    drawerMeta.textContent = parts.join(' \u00b7 ');
  }

  function syncBodyClass() {
    var basePrefix = (
      (activeThemeBase === 'comic' || activeThemeBase === 'minimal') &&
      activeThemeBase !== activeTheme
    ) ? ('theme-' + activeThemeBase + ' ') : '';
    document.body.className =
      basePrefix +
      'theme-' + activeTheme +
      ' mode-' + activeColorMode +
      ' season-' + activeSeason +
      ' effects-' + activeEffects +
      (hasViewNav ? ' has-view-nav' : '');
  }

  function setThemeCss(css) {
    if (!themeCssEl && document.head) {
      themeCssEl = document.createElement('style');
      themeCssEl.id = 'theme-css';
      if (customCssEl && customCssEl.parentNode === document.head) {
        document.head.insertBefore(themeCssEl, customCssEl);
      } else {
        document.head.appendChild(themeCssEl);
      }
    }
    if (themeCssEl) {
      themeCssEl.textContent = (typeof css === 'string') ? css : '';
    }
  }

  function fetchCustomThemeCss(themeId) {
    if (!isValidThemeId(themeId) || BUILTIN_THEMES[themeId] || typeof XMLHttpRequest === 'undefined') {
      return;
    }
    var seq = ++themeFetchSeq;
    var meta = findThemeMeta(themeId);
    var xhr = new XMLHttpRequest();
    xhr.open('GET', (meta && meta.url) || '/flyscreen/themes/' + encodeURIComponent(themeId) + '.css', true);
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) return;
      if (seq !== themeFetchSeq || activeTheme !== themeId) return;
      if (xhr.status >= 200 && xhr.status < 300) {
        var text = typeof xhr.responseText === 'string' ? xhr.responseText : '';
        themeCssCache[themeId] = text;
        setThemeCss(text);
      }
    };
    try {
      xhr.send(null);
    } catch (err) {
      void err;
    }
  }

  function syncDrawerThemeButtons() {
    if (!drawerThemes) return;
    var buttons = drawerThemes.querySelectorAll('.drawer-theme-btn');
    for (var i = 0; i < buttons.length; i += 1) {
      var btn = buttons[i];
      var tid = btn.getAttribute('data-theme-id');
      if (!tid) {
        if (btn.id === 'theme-comic-btn') tid = 'comic';
        else if (btn.id === 'theme-minimal-btn') tid = 'minimal';
      }
      btn.classList.toggle('is-active', tid === activeTheme);
    }
  }

  function renderDrawerThemes() {
    if (!drawerThemes) return;
    drawerThemes.innerHTML = '';
    for (var i = 0; i < availableThemes.length; i += 1) {
      (function (item) {
        var btn = document.createElement('button');
        btn.id = 'theme-' + item.id + '-btn';
        btn.className = 'drawer-btn drawer-theme-btn' + (item.id === activeTheme ? ' is-active' : '');
        btn.type = 'button';
        btn.setAttribute('data-theme-id', item.id);
        btn.textContent = item.name || item.id;
        btn.addEventListener('click', function () {
          themeOverride = item.id;
          rememberTheme(item.id);
          applyTheme(item.id, item);
        });
        drawerThemes.appendChild(btn);
      })(availableThemes[i]);
    }
  }

  function updateAvailableThemes(themesList) {
    if (!Array.isArray(themesList) || !themesList.length) return;
    var next = [];
    var seen = {};
    for (var i = 0; i < themesList.length; i += 1) {
      var item = themesList[i];
      if (!item || !isValidThemeId(item.id) || hasOwn(seen, item.id)) continue;
      seen[item.id] = true;
      next.push({
        id: item.id,
        name: typeof item.name === 'string' && item.name ? item.name : item.id,
        base: (item.base === 'comic' || item.base === 'minimal') ? item.base : 'none',
        builtin: !!item.builtin,
        url: typeof item.url === 'string' ? item.url : ''
      });
    }
    if (next.length) {
      availableThemes = next;
      renderDrawerThemes();
    }
  }

  /**
   * @param {string} themeId
   * @param {Object=} themeObj
   * @param {string=} themeCss
   */
  function applyTheme(themeId, themeObj, themeCss) {
    var fallbackId = isValidThemeId(themeId) ? themeId : 'minimal';
    var chosen = themeOverride || queryTheme() || fallbackId;
    var meta = (themeObj && themeObj.id === chosen) ? themeObj : findThemeMeta(chosen);
    activeTheme = chosen;
    activeThemeBase = (meta && (meta.base === 'comic' || meta.base === 'minimal')) ? meta.base : 'none';
    if (typeof themeCss === 'string' && chosen === fallbackId) {
      if (BUILTIN_THEMES[chosen]) {
        setThemeCss('');
      } else {
        themeCssCache[chosen] = themeCss;
        setThemeCss(themeCss);
      }
    } else if (BUILTIN_THEMES[chosen]) {
      setThemeCss('');
    } else if (hasOwn(themeCssCache, chosen)) {
      setThemeCss(themeCssCache[chosen]);
      // The theme may have been edited since it was cached.
      fetchCustomThemeCss(chosen);
    } else {
      setThemeCss('');
      fetchCustomThemeCss(chosen);
    }
    syncBodyClass();
    syncDrawerThemeButtons();
    updateMeta();
  }

  /** @param {Object} data A payload whose season_css, when present, replaces the occasion styles. */
  function applySeasonCss(data) {
    var el = document.getElementById('season-css');
    if (el && typeof data.season_css === 'string') el.textContent = data.season_css;
  }

  /**
   * @param {Object} settings
   */
  function applyAppearance(settings) {
    if (!settings) return;
    if (settings.effective_color_mode && ALLOWED_MODES[settings.effective_color_mode]) {
      activeColorMode = settings.effective_color_mode;
    } else if (settings.color_mode && ALLOWED_MODES[settings.color_mode]) {
      activeColorMode = settings.color_mode;
    }
    var season = settings.effective_season || settings.season;
    if (isValidThemeId(season) && season !== 'auto') {
      activeSeason = season;
    }
    if (settings.effects && ALLOWED_EFFECTS[settings.effects]) {
      activeEffects = settings.effects;
    }
    syncBodyClass();
  }

  /**
   * @param {string} status connecting, connected or error.
   */
  function setStatus(status) {
    if (drawerStatus) drawerStatus.className = 'drawer-status is-' + status;
    if (drawerStatusText) {
      if (status === 'connected') drawerStatusText.textContent = 'Connected';
      else if (status === 'error') drawerStatusText.textContent = 'Error';
      else drawerStatusText.textContent = 'Reconnecting\u2026';
    }
  }

  /**
   * @param {boolean} open
   */
  function setDrawerOpen(open) {
    drawerOpen = !!open;
    if (drawer) {
      drawer.classList.toggle('is-open', drawerOpen);
      drawer.setAttribute('aria-hidden', String(!drawerOpen));
    }
    if (drawerScrim) {
      drawerScrim.classList.toggle('is-open', drawerOpen);
      drawerScrim.setAttribute('aria-hidden', String(!drawerOpen));
    }
    if (drawerOpen) updateMeta();
  }

  /**
   * Remembers the chosen theme in the URL query string so pull-to-reload preserves it
   * without needing WebView DOM storage enabled.
   * @param {string} themeId
   */
  function rememberTheme(themeId) {
    if (!window.history || !window.history.replaceState) return;
    window.history.replaceState(null, '', location.pathname + '?theme=' + themeId);
  }

  function updateShortcut(pkg) {
    if (!drawerShortcut) return;
    var hasPkg = !previewMode && !!pkg && app && !!app.openShortcut;
    drawerShortcut.hidden = !hasPkg;
  }

  /**
   * Wires drawer buttons, right-edge swipe, and pull-down-to-reload touch gestures.
   */
  function setupGestures() {
    if (drawerClose) drawerClose.addEventListener('click', function () { setDrawerOpen(false); });
    if (drawerScrim) drawerScrim.addEventListener('click', function () { setDrawerOpen(false); });
    if (drawerReload) drawerReload.addEventListener('click', function () { location.reload(); });
    if (drawerShortcut) {
      drawerShortcut.addEventListener('click', function () {
        if (app && app.openShortcut) {
          setDrawerOpen(false);
          app.openShortcut();
        }
      });
    }
    renderDrawerThemes();
    window.addEventListener('resize', function () {
      updateMeta();
      scheduleViewportReport();
      updateScreenConditions();
    });

    var startX = 0;
    var startY = 0;
    var tracking = false;
    var pullReady = false;
    var edgeSwipe = false;

    function hidePull() {
      pullReady = false;
      if (!pullIndicator) return;
      pullIndicator.classList.remove('is-visible');
      pullIndicator.style.transform = 'translateY(-60px)';
    }

    document.addEventListener('touchstart', function (event) {
      if (activePopup) return;
      if (event.touches.length !== 1) return;
      var touch = event.touches[0];
      startX = touch.clientX;
      startY = touch.clientY;
      tracking = true;
      pullReady = false;
      edgeSwipe = !drawerOpen && startX >= window.innerWidth - 40;
    });

    document.addEventListener('touchmove', function (event) {
      if (activePopup) return;
      if (!tracking || event.touches.length !== 1) return;
      var touch = event.touches[0];
      var dx = touch.clientX - startX;
      var dy = touch.clientY - startY;

      if (edgeSwipe && dx < -40 && Math.abs(dx) > Math.abs(dy)) {
        tracking = false;
        setDrawerOpen(true);
        return;
      }
      if (drawerOpen && dx > 45 && Math.abs(dx) > Math.abs(dy)) {
        tracking = false;
        setDrawerOpen(false);
        return;
      }
      if (!drawerOpen && window.scrollY <= 0 && dy > 20 && dy > Math.abs(dx)) {
        if (pullIndicator) {
          var offset = Math.min(dy * 0.6 - 50, 24);
          pullIndicator.classList.add('is-visible');
          pullIndicator.style.transform = 'translateY(' + Math.round(offset) + 'px)';
          pullReady = dy >= 90;
          pullIndicator.textContent = pullReady ? 'Release to reload' : 'Pull to reload';
        }
      }
    });

    document.addEventListener('touchend', function () {
      if (pullReady) {
        hidePull();
        location.reload();
      } else {
        hidePull();
      }
      tracking = false;
      edgeSwipe = false;
    });

    document.addEventListener('touchcancel', function () {
      hidePull();
      tracking = false;
      edgeSwipe = false;
    });
  }

  /**
   * @param {string} text Shown below the tiles; empty hides it.
   */
  function say(text) {
    if (message.textContent !== text) message.textContent = text;
  }

  /**
   * @param {Object} data Dropped when there is no connection.
   * @returns {boolean} Whether it was sent.
   */
  function send(data) {
    if (previewMode && previewInteractive) {
      if (!window.parent || window.parent === window) return false;
      if (data.type === 'set') {
        window.parent.postMessage({ type: 'flyscreen-command', payload: data }, location.origin);
        return true;
      }
      if (data.type === 'widget_call') {
        window.parent.postMessage({ type: 'flyscreen-widget-call', payload: data }, location.origin);
        return true;
      }
      return false;
    }
    if (!socket || socket.readyState !== 1) return false;
    socket.send(JSON.stringify(data));
    return true;
  }

  /**
   * Reports a timing once the changes made so far are on screen.
   * @param {string} kind load, tap_feedback, tap_result or reconnect.
   * @param {number} start In ms since the page was opened.
   */
  function timeUntilPainted(kind, start) {
    requestAnimationFrame(function () {
      setTimeout(function () {
        send({
          type: 'timing',
          kind: kind,
          ms: Math.max(0, performance.now() - start),
          theme: activeTheme,
          layout_version: activeLayoutVersion
        });
      }, 0);
    });
  }

  /**
   * @param {Event} event
   * @returns {number} When it happened, in ms since the page was opened.
   */
  function eventTime(event) {
    var now = performance.now();
    var time = event.timeStamp;
    // Chrome before 49 counts from 1970.
    if (time > 1e12) time -= performance.timing.navigationStart;
    return time > 0 && time <= now && now - time < 5000 ? time : now;
  }

  /**
   * @returns {boolean}
   */
  function isOnline() {
    if (previewMode) return true;
    return !!socket && socket.readyState === 1;
  }

  /**
   * Updates tile controls disabled state based on connection and entity availability.
   * @param {Object} tile
   * @param {boolean} available
   */
  function setTileEnabled(tile, available) {
    var enabled = isOnline() && available;
    if (tile.node.tagName === 'BUTTON') tile.node.disabled = !enabled;
    for (var i = 0; i < tile.controls.length; i += 1) {
      if (tile.controls[i].tagName === 'BUTTON') {
        tile.controls[i].disabled = !enabled;
      } else {
        if (enabled) {
          tile.controls[i].classList.remove('is-disabled');
        } else {
          tile.controls[i].classList.add('is-disabled');
        }
        tile.controls[i].setAttribute('aria-disabled', String(!enabled));
      }
    }
  }

  /**
   * @param {Object} state
   * @returns {number|null}
   */
  function numericValue(state) {
    if (!state) return null;
    if (typeof state.value === 'number' && !isNaN(state.value) && isFinite(state.value)) {
      return state.value;
    }
    if (typeof state.state === 'number' && !isNaN(state.state) && isFinite(state.state)) {
      return state.state;
    }
    if (typeof state.state === 'string' && state.state.replace(/^\s+|\s+$/g, '') !== '') {
      var parsed = Number(state.state);
      if (!isNaN(parsed) && isFinite(parsed)) return parsed;
    }
    return null;
  }

  /**
   * @param {number} n
   * @returns {string}
   */
  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  /**
   * Formats remaining milliseconds as MM:SS or H:MM:SS.
   * @param {number} msRemaining
   * @returns {string}
   */
  function formatCountdown(msRemaining) {
    var total = Math.max(0, Math.ceil(msRemaining / 1000));
    var hours = Math.floor(total / 3600);
    var mins = Math.floor((total % 3600) / 60);
    var secs = total % 60;
    if (hours > 0) {
      return hours + ':' + pad2(mins) + ':' + pad2(secs);
    }
    return pad2(mins) + ':' + pad2(secs);
  }

  /**
   * @param {*} finishesAt
   * @returns {number}
   */
  function parseFinishesAt(finishesAt) {
    if (typeof finishesAt !== 'string' || !finishesAt) return NaN;
    return Date.parse(finishesAt);
  }

  function stopTimerInterval() {
    if (timerInterval !== null) {
      clearInterval(timerInterval);
      timerInterval = null;
    }
  }

  function hasActiveTimer() {
    var keys = Object.keys(tiles);
    for (var i = 0; i < keys.length; i += 1) {
      var entries = tiles[keys[i]];
      for (var j = 0; j < entries.length; j += 1) {
        var t = entries[j];
        if (t.spec.type === 'timer' && t.raw && t.raw.state === 'active' && !isNaN(parseFinishesAt(t.raw.finishes_at))) {
          return true;
        }
      }
    }
    return false;
  }

  function tickTimers() {
    if (!isOnline()) {
      stopTimerInterval();
      return;
    }
    var now = Date.now();
    var anyActive = false;
    var keys = Object.keys(tiles);
    for (var i = 0; i < keys.length; i += 1) {
      var entries = tiles[keys[i]];
      for (var j = 0; j < entries.length; j += 1) {
        var t = entries[j];
        if (t.spec.type !== 'timer' || !t.raw || t.raw.state !== 'active') continue;
        var endMs = parseFinishesAt(t.raw.finishes_at);
        if (isNaN(endMs)) continue;
        anyActive = true;
        var text = formatCountdown(endMs - now);
        if (t.state.textContent !== text) t.state.textContent = text;
      }
    }
    if (!anyActive) stopTimerInterval();
  }

  function syncTimerInterval() {
    if (isOnline() && hasActiveTimer()) {
      if (timerInterval === null) {
        timerInterval = setInterval(tickTimers, 1000);
      }
    } else {
      stopTimerInterval();
    }
  }

  /**
   * @param {Object} spec
   * @returns {boolean}
   */
  function needsConfirm(spec) {
    return !!(spec && (spec.confirm === true || (spec.tap_action && spec.tap_action.confirmation === true)));
  }

  function disarm() {
    if (!armed) return;
    clearTimeout(armed.timer);
    armed.tile.node.classList.remove('is-armed');
    if (armed.tile.confirmBadge) armed.tile.confirmBadge.hidden = true;
    armed = null;
  }

  /**
   * @param {Object} tile
   * @param {string} key
   */
  function armTile(tile, key) {
    disarm();
    tile.node.classList.add('is-armed');
    if (tile.confirmBadge) {
      tile.confirmBadge.textContent = 'Tap again';
      tile.confirmBadge.hidden = false;
    }
    armed = {
      tile: tile,
      key: key,
      timer: setTimeout(disarm, ARM_MS)
    };
  }

  /**
   * Runs fn immediately unless the tile requires double-tap safety confirmation.
   * @param {Object} tile
   * @param {string} key
   * @param {Function} fn
   */
  function confirmOrRun(tile, key, fn) {
    if (previewMode && !previewInteractive) {
      tile.touched = 0;
      return;
    }
    if (!isOnline()) {
      tile.touched = 0;
      return;
    }
    if (!needsConfirm(tile.spec)) {
      disarm();
      fn();
      return;
    }
    if (armed && armed.tile === tile && armed.key === key) {
      disarm();
      fn();
      return;
    }
    tile.touched = 0;
    armTile(tile, key);
  }

  function closePopup() {
    if (!activePopup) return;
    if (activePopup.bg && activePopup.bg.parentNode) {
      activePopup.bg.parentNode.removeChild(activePopup.bg);
    }
    activePopup = null;
  }

  /**
   * Updates an open brightness popup in place when HA pushes a state change.
   * @param {string} entity
   * @param {Object} state
   */
  function syncPopupState(entity, state) {
    if (!activePopup || activePopup.entity !== entity || activePopup.dragging) return;
    var raw = state ? state.state : 'unavailable';
    var unavailable = raw === 'unavailable' || raw === 'unknown';
    activePopup.slider.disabled = unavailable || !isOnline();
    activePopup.offBtn.disabled = unavailable || !isOnline();
    if (unavailable) {
      activePopup.valueEl.textContent = raw;
      return;
    }
    var isOn = raw === 'on';
    if (isOn && typeof state.brightness === 'number') {
      activePopup.valueEl.textContent = state.brightness + '%';
      activePopup.slider.value = String(state.brightness);
    } else if (isOn) {
      activePopup.valueEl.textContent = 'On';
    } else {
      activePopup.valueEl.textContent = 'Off';
    }
  }

  /**
   * Opens a modal brightness slider popup appended to document.body outside #tiles.
   * @param {Object} tile
   */
  function openDimPopup(tile) {
    if (previewMode && !previewInteractive) return;
    if (!isOnline()) return;
    if (!tile || !tile.raw || tile.raw.state === 'unavailable' || tile.raw.state === 'unknown') return;

    closePopup();
    var entity = tile.spec.entity;
    var bg = document.createElement('div');
    bg.className = 'pop-bg';

    var pop = document.createElement('div');
    pop.className = 'pop';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-modal', 'true');

    var head = document.createElement('div');
    head.className = 'pop-head';
    var title = document.createElement('span');
    title.className = 'pop-title';
    title.textContent = tile.spec.name || entity;
    var closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'pop-close';
    closeBtn.setAttribute('aria-label', 'Close');
    closeBtn.textContent = '\u00d7';

    var valueEl = document.createElement('div');
    valueEl.className = 'pop-value';
    var hasBright = typeof tile.raw.brightness === 'number';
    var initPct = hasBright ? Math.max(1, Math.min(100, Math.round(tile.raw.brightness))) : 50;
    valueEl.textContent = tile.on ? (hasBright ? initPct + '%' : 'On') : 'Off';

    var slider = document.createElement('input');
    slider.type = 'range';
    slider.className = 'dim-slider';
    slider.min = '1';
    slider.max = '100';
    slider.value = String(initPct);

    var actions = document.createElement('div');
    actions.className = 'pop-actions';
    var offBtn = document.createElement('button');
    offBtn.type = 'button';
    offBtn.className = 'pop-btn pop-off';
    offBtn.textContent = 'Off';

    head.appendChild(title);
    head.appendChild(closeBtn);
    actions.appendChild(offBtn);
    pop.appendChild(head);
    pop.appendChild(valueEl);
    pop.appendChild(slider);
    pop.appendChild(actions);
    bg.appendChild(pop);

    activePopup = {
      bg: bg,
      entity: entity,
      valueEl: valueEl,
      slider: slider,
      offBtn: offBtn,
      dragging: false
    };

    bg.addEventListener('click', function (event) {
      if (event.target === bg) closePopup();
    });
    closeBtn.addEventListener('click', function () {
      closePopup();
    });
    slider.addEventListener('touchstart', function () {
      if (activePopup) activePopup.dragging = true;
    });
    slider.addEventListener('mousedown', function () {
      if (activePopup) activePopup.dragging = true;
    });
    slider.addEventListener('touchend', function () {
      if (activePopup) activePopup.dragging = false;
    });
    slider.addEventListener('mouseup', function () {
      if (activePopup) activePopup.dragging = false;
    });
    slider.addEventListener('touchcancel', function () {
      if (activePopup) activePopup.dragging = false;
    });
    slider.addEventListener('input', function () {
      valueEl.textContent = slider.value + '%';
    });
    slider.addEventListener('change', function () {
      if (activePopup) activePopup.dragging = false;
      var pct = parseInt(slider.value, 10);
      if (isNaN(pct)) return;
      if (pct < 1) pct = 1;
      if (pct > 100) pct = 100;
      valueEl.textContent = pct + '%';
      sendCommand(
        entity,
        { action: 'turn_on', brightness_pct: pct },
        { state: 'on', brightness: pct, dimmable: true },
        { state: 'on', brightness: pct },
        performance.now()
      );
    });
    offBtn.addEventListener('click', function () {
      sendCommand(
        entity,
        { state: 'off' },
        { state: 'off', dimmable: true },
        { state: 'off' },
        performance.now()
      );
      closePopup();
    });

    document.body.appendChild(bg);
  }

  /**
   * @param {Object} spec
   * @returns {boolean}
   */
  function hasCompiledTapAction(spec) {
    return !!(
      spec &&
      spec.tap_action &&
      spec.tap_action.executable === true &&
      (spec.tap_action.action === 'perform-action' || spec.tap_action.action === 'call-service') &&
      (spec.tap_action.perform_action || spec.tap_action.service)
    );
  }

  /**
   * @param {Object} tile
   * @param {Object} state
   */
  function syncTileIcon(tile, state) {
    if (!tile || !tile.iconWrap || !window.FlyscreenIcons) return;
    var nextName = window.FlyscreenIcons.resolve(tile.spec, state);
    if (nextName === tile.iconName) return;
    tile.iconName = nextName;
    while (tile.iconWrap.firstChild) tile.iconWrap.removeChild(tile.iconWrap.firstChild);
    tile.iconWrap.appendChild(
      window.FlyscreenIcons.createSvg(nextName, tile.isChip ? 'lucide-icon chip-lucide' : 'lucide-icon tile-lucide')
    );
  }

  /**
   * @param {Object} tile
   * @param {Object} state
   */
  function drawTile(tile, state) {
    var kind = tile.spec.type;
    var customTap = hasCompiledTapAction(tile.spec);
    var raw = state.state;
    var unavailable = raw === 'unavailable' || raw === 'unknown';
    var on = false;

    tile.raw = state;
    syncTileIcon(tile, state);
    if (kind === 'light') {
      on = raw === 'on';
      tile.on = on;
      tile.state.textContent = on && state.brightness ? state.brightness + '%' : raw;
      tile.node.setAttribute('aria-pressed', String(on));
      if (tile.dimBtn) {
        var isDimmable = state.dimmable === true || typeof state.brightness === 'number';
        tile.dimBtn.hidden = !isDimmable;
        if (isDimmable) {
          tile.dimBtn.textContent = (on && typeof state.brightness === 'number') ? state.brightness + '%' : 'Dim';
        }
      }
      setTileEnabled(tile, customTap ? !unavailable : (raw === 'on' || raw === 'off'));
      syncPopupState(tile.spec.entity, state);
    } else if (kind === 'switch' || kind === 'input_boolean') {
      on = raw === 'on';
      tile.on = on;
      tile.state.textContent = raw;
      tile.node.setAttribute('aria-pressed', String(on));
      setTileEnabled(tile, customTap ? !unavailable : (raw === 'on' || raw === 'off'));
    } else if (kind === 'scene' || kind === 'script') {
      var sceneUnavailable = raw === 'unavailable';
      on = raw === 'active';
      tile.state.textContent = sceneUnavailable ? raw : (on ? 'Activated' : 'Tap');
      setTileEnabled(tile, !sceneUnavailable);
    } else if (kind === 'climate') {
      on = raw !== 'off' && !unavailable;
      var target = typeof state.temperature === 'number' ? state.temperature.toFixed(1) + '\u00b0' : '\u2014';
      var curNum = typeof state.current_temperature === 'number' ? state.current_temperature.toFixed(1) + '\u00b0' : '';
      var current = curNum ? 'Now ' + curNum : '';
      if (customTap) {
        if (tile.isChip) {
          tile.state.textContent = unavailable ? raw : (curNum ? raw + ' ' + curNum : raw);
        } else {
          tile.state.textContent = raw;
          if (tile.sub) tile.sub.textContent = unavailable ? '' : curNum;
        }
      } else if (tile.isChip) {
        tile.state.textContent = unavailable ? raw : (target !== '\u2014' ? target + ' ' + raw : raw);
      } else {
        tile.state.textContent = target;
        if (tile.sub) tile.sub.textContent = unavailable ? raw : (raw + (current ? ' \u00b7 ' + current : ''));
      }
      setTileEnabled(tile, !unavailable);
    } else if (kind === 'cover') {
      on = raw === 'open' || raw === 'opening';
      tile.on = on;
      var pos = typeof state.position === 'number' ? ' ' + state.position + '%' : '';
      // Chips sit many to a row, so words are dropped where the icon already says open or closed.
      var drawn = tile.isChip && !unavailable && /^blinds/.test(tile.iconName);
      tile.state.textContent = drawn ? '' : raw + pos;
      if (tile.isChip) tile.node.setAttribute('aria-pressed', String(on));
      setTileEnabled(tile, !unavailable);
    } else if (kind === 'sensor') {
      var unit = state.unit ? ' ' + state.unit : '';
      tile.state.textContent = unavailable ? raw : shortNumber(raw) + unit;
      if (customTap) setTileEnabled(tile, !unavailable);
    } else if (kind === 'binary_sensor') {
      on = raw === 'on';
      tile.state.textContent = raw;
      if (customTap) setTileEnabled(tile, !unavailable);
    } else if (kind === 'camera') {
      on = raw === 'streaming' || raw === 'recording';
      tile.state.textContent = raw;
      if (customTap) setTileEnabled(tile, !unavailable);
    } else if (kind === 'alarm_control_panel') {
      on = raw !== 'disarmed' && !unavailable;
      tile.state.textContent = raw.replace(/_/g, ' ');
      if (customTap) setTileEnabled(tile, !unavailable);
    } else if (kind === 'input_number') {
      var numVal = numericValue(state);
      var numUnit = state.unit || tile.spec.unit || '';
      var unitSuffix = numUnit ? ' ' + numUnit : '';
      if (unavailable || numVal === null) {
        tile.state.textContent = unavailable ? raw : '\u2014';
      } else {
        tile.state.textContent = String(numVal) + unitSuffix;
      }
      setTileEnabled(tile, !unavailable && numVal !== null);
    } else if (kind === 'timer') {
      on = raw === 'active';
      tile.on = on;
      tile.node.setAttribute('aria-pressed', String(on));
      if (unavailable) {
        tile.state.textContent = raw;
        if (tile.sub) tile.sub.textContent = '';
      } else if (on) {
        var endMs = parseFinishesAt(state.finishes_at);
        if (!isNaN(endMs)) {
          tile.state.textContent = formatCountdown(endMs - Date.now());
        } else {
          tile.state.textContent = state.remaining || state.duration || 'Active';
        }
        if (tile.sub) tile.sub.textContent = 'Tap to cancel';
      } else if (raw === 'paused') {
        tile.state.textContent = state.remaining || state.duration || raw;
        if (tile.sub) tile.sub.textContent = 'Paused';
      } else {
        tile.state.textContent = state.duration || raw;
        if (tile.sub) tile.sub.textContent = 'Tap to start';
      }
      setTileEnabled(tile, !unavailable);
      syncTimerInterval();
    }

    tile.node.classList.toggle('is-on', on);
  }

  /**
   * @param {string} entity
   * @param {Object} state
   */
  function draw(entity, state) {
    var entries = tiles[entity];
    if (!entries) return;
    for (var i = 0; i < entries.length; i += 1) {
      drawTile(entries[i], state);
    }
  }

  /**
   * Creates an SVG element safely with stringified attributes.
   * @param {string} tag
   * @param {Object} attrs
   * @returns {SVGElement}
   */
  function createSvgEl(tag, attrs) {
    var el = document.createElementNS(SVG_NS, tag);
    var keys = Object.keys(attrs);
    for (var i = 0; i < keys.length; i += 1) {
      el.setAttribute(keys[i], String(attrs[keys[i]]));
    }
    return el;
  }

  /**
   * @param {number} n
   * @returns {string}
   */
  function fmtCoord(n) {
    return String(Math.round(n * 100) / 100);
  }

  /**
   * Filters a trend values array down to finite numbers.
   * @param {*} raw
   * @returns {Array<number>}
   */
  function cleanTrendValues(raw) {
    var out = [];
    if (!raw || !raw.length) return out;
    for (var i = 0; i < raw.length; i += 1) {
      var n = raw[i];
      if (typeof n === 'number' && !isNaN(n) && isFinite(n)) {
        out.push(n);
      }
    }
    return out;
  }

  /**
   * Renders an inline SVG sparkline inside a tile's .spark-wrap in place.
   * @param {HTMLElement} wrap
   * @param {string} kind
   * @param {Array<number>} values
   */
  function renderSparkline(wrap, kind, values) {
    while (wrap.firstChild) wrap.removeChild(wrap.firstChild);

    var W = 100;
    var H = 30;
    var i;

    if (kind === 'hourly_line') {
      if (values.length < 2) return;
      var padY = 3;
      var innerH = H - padY * 2;
      var minVal = values[0];
      var maxVal = values[0];
      for (i = 1; i < values.length; i += 1) {
        if (values[i] < minVal) minVal = values[i];
        if (values[i] > maxVal) maxVal = values[i];
      }
      var span = maxVal - minVal;
      var yFor = function (v) {
        if (span === 0) return H / 2;
        return padY + (1 - (v - minVal) / span) * innerH;
      };
      var pts = [];
      var lastY = H / 2;
      for (i = 0; i < values.length; i += 1) {
        var px = (i / (values.length - 1)) * W;
        var py = yFor(values[i]);
        pts.push(fmtCoord(px) + ',' + fmtCoord(py));
        lastY = py;
      }
      var linePts = pts.join(' ');
      var crossesZero = minVal < 0 && maxVal > 0;
      var baseY = crossesZero ? yFor(0) : H;
      var areaPts = '0,' + fmtCoord(baseY) + ' ' + linePts + ' 100,' + fmtCoord(baseY);

      var svg = createSvgEl('svg', {
        'class': 'spark',
        'viewBox': '0 0 100 30',
        'preserveAspectRatio': 'none',
        'aria-hidden': 'true'
      });
      svg.appendChild(createSvgEl('polygon', {
        'class': 'spark-area',
        'points': areaPts
      }));
      if (crossesZero) {
        var zY = fmtCoord(baseY);
        svg.appendChild(createSvgEl('line', {
          'class': 'spark-zero',
          'x1': '0',
          'y1': zY,
          'x2': '100',
          'y2': zY,
          'stroke-dasharray': '3,2',
          'vector-effect': 'non-scaling-stroke'
        }));
      }
      svg.appendChild(createSvgEl('polyline', {
        'class': 'spark-line-ink',
        'fill': 'none',
        'points': linePts,
        'vector-effect': 'non-scaling-stroke'
      }));
      svg.appendChild(createSvgEl('polyline', {
        'class': 'spark-line',
        'fill': 'none',
        'points': linePts,
        'vector-effect': 'non-scaling-stroke'
      }));
      wrap.appendChild(svg);

      var dot = document.createElement('span');
      dot.className = 'spark-dot';
      dot.style.left = '100%';
      dot.style.top = fmtCoord((lastY / H) * 100) + '%';
      wrap.appendChild(dot);
      return;
    }

    if (kind === 'daily_bars') {
      if (values.length < 1) return;
      var maxPos = 0;
      var minNeg = 0;
      for (i = 0; i < values.length; i += 1) {
        if (values[i] > maxPos) maxPos = values[i];
        if (values[i] < minNeg) minNeg = values[i];
      }
      var hasPos = maxPos > 0;
      var hasNeg = minNeg < 0;
      var barSvg = createSvgEl('svg', {
        'class': 'spark',
        'viewBox': '0 0 100 30',
        'preserveAspectRatio': 'none',
        'aria-hidden': 'true'
      });

      var zeroY = H;
      var usable = H - 2;
      var scale = maxPos;
      if (hasPos && hasNeg) {
        usable = H - 4;
        scale = maxPos - minNeg;
        zeroY = 2 + (maxPos / scale) * usable;
        var barZeroY = fmtCoord(zeroY);
        barSvg.appendChild(createSvgEl('line', {
          'class': 'spark-zero',
          'x1': '0',
          'y1': barZeroY,
          'x2': '100',
          'y2': barZeroY,
          'stroke-dasharray': '3,2',
          'vector-effect': 'non-scaling-stroke'
        }));
      } else if (hasNeg) {
        usable = H - 4;
        scale = -minNeg;
        zeroY = 2;
      }

      var count = values.length;
      var slotW = W / count;
      var barGap = Math.min(2.5, slotW * 0.22);
      var barW = Math.max(1, slotW - barGap);
      for (i = 0; i < count; i += 1) {
        var val = values[i];
        var bx = i * slotW + barGap / 2;
        var bh = scale > 0 ? (Math.abs(val) / scale) * usable : 0;
        if (val !== 0 && bh < 1) bh = 1;
        var by = val >= 0 ? zeroY - bh : zeroY;
        var cls = 'spark-bar' + (val < 0 ? ' is-neg' : '') + (i === count - 1 ? ' is-last' : '');
        barSvg.appendChild(createSvgEl('rect', {
          'class': cls,
          'x': fmtCoord(bx),
          'y': fmtCoord(by),
          'width': fmtCoord(barW),
          'height': fmtCoord(bh),
          'rx': '1',
          'ry': '1',
          'vector-effect': 'non-scaling-stroke'
        }));
      }
      wrap.appendChild(barSvg);
    }
  }

  /**
   * Updates all sparkline sensor tiles in place from a trends map.
   * @param {Object} trendsMap
   */
  function drawTrends(trendsMap) {
    if (!trendsMap || typeof trendsMap !== 'object') return;
    var keys = Object.keys(tiles);
    for (var i = 0; i < keys.length; i += 1) {
      var entity = keys[i];
      var entries = tiles[entity];
      var trend = trendsMap[entity];
      var values = trend ? cleanTrendValues(trend.values) : [];
      for (var j = 0; j < entries.length; j += 1) {
        var tile = entries[j];
        if (!tile.sparkWrap) continue;
        var kind = (trend && ALLOWED_SPARKLINES[trend.kind]) ? trend.kind : tile.spec.sparkline;
        renderSparkline(tile.sparkWrap, kind, values);
      }
    }
  }

  /**
   * Sends a command with optimistic UI draw and automatic rollback on failure or timeout.
   * @param {string} entity
   * @param {Object} payload Fields to include in the set message.
   * @param {Object|null} optimistic State to draw immediately.
   * @param {Object} match Condition that confirms the command ({state}, {states}, {temperature} or {onResult}).
   * @param {number} start Touch timestamp in ms.
   */
  function sendCommand(entity, payload, optimistic, match, start) {
    if (previewMode && !previewInteractive) return;
    var entries = tiles[entity];
    if (!entries || !entries.length) return;
    var id = ++lastId;
    var msg = { type: 'set', id: id, entity: entity };
    Object.keys(payload).forEach(function (k) { msg[k] = payload[k]; });
    if (!send(msg)) return;
    startFrameWatch(1500);
    pending[id] = { entity: entity, match: match, start: start };
    if (optimistic) draw(entity, optimistic);
    setTimeout(function () { giveUp(id); }, CONFIRM_MS);
  }

  /**
   * Shows the wanted state at once and asks for it.
   * @param {Object} tile
   */
  function tap(tile) {
    if (previewMode && !previewInteractive) return;
    if (!tile) return;
    var entity = tile.spec.entity;
    var start = tile.touched || performance.now();
    tile.touched = 0;
    if (hasCompiledTapAction(tile.spec)) {
      sendCommand(entity, { action: 'tap_action' }, null, { onResult: true }, start);
      return;
    }
    var kind = tile.spec.type;
    if (kind === 'scene' || kind === 'script') {
      sendCommand(entity, { action: 'turn_on' }, { state: 'active' }, { onResult: true }, start);
      setTimeout(function () {
        var entries = tiles[entity];
        if (entries && entries.length) draw(entity, entries[0].confirmed);
      }, 900);
      return;
    }
    if (kind === 'timer') {
      if (tile.on) {
        sendCommand(
          entity,
          { action: 'cancel' },
          { state: 'idle', duration: tile.raw.duration },
          { state: 'idle' },
          start
        );
      } else {
        sendCommand(
          entity,
          { action: 'start' },
          { state: 'active', remaining: tile.raw.remaining, duration: tile.raw.duration },
          { state: 'active' },
          start
        );
      }
      return;
    }
    if (kind === 'cover') {
      var curCover = tile.raw ? tile.raw.state : '';
      var isOpen = curCover === 'open' || curCover === 'opening';
      if (isOpen) {
        sendCommand(
          entity,
          { action: 'close_cover' },
          { state: 'closing' },
          { states: ['closing', 'closed'] },
          start
        );
      } else {
        sendCommand(
          entity,
          { action: 'open_cover' },
          { state: 'opening' },
          { states: ['opening', 'open'] },
          start
        );
      }
      return;
    }
    var wanted = tile.on ? 'off' : 'on';
    var opt = { state: wanted };
    if (kind === 'light') {
      opt.brightness = tile.raw.brightness;
      opt.dimmable = tile.raw.dimmable;
    }
    sendCommand(entity, { state: wanted }, opt, { state: wanted }, start);
  }

  /**
   * Goes back to the confirmed state when a command failed or Home Assistant never showed the change.
   * @param {number} id Command that is still waiting; anything else is ignored.
   */
  function giveUp(id) {
    var wait = pending[id];
    if (!wait) return;
    delete pending[id];
    var entries = tiles[wait.entity];
    if (entries && entries.length) draw(wait.entity, entries[0].confirmed);
  }

  /**
   * @param {string} entity
   * @param {Object} state As confirmed by Home Assistant.
   */
  function confirm(entity, state) {
    Object.keys(pending).forEach(function (id) {
      var wait = pending[id];
      if (wait.entity !== entity || !wait.match) return;
      var matched = false;
      if (typeof wait.match.temperature === 'number') {
        matched = wait.match.temperature === state.temperature;
      } else if (typeof wait.match.value === 'number') {
        var confirmedVal = numericValue(state);
        matched = confirmedVal !== null && Math.abs(confirmedVal - wait.match.value) < 0.0005;
      } else if (typeof wait.match.brightness === 'number') {
        matched = state.state === 'on' &&
          typeof state.brightness === 'number' &&
          Math.abs(state.brightness - wait.match.brightness) <= 1;
      } else if (wait.match.states) {
        matched = wait.match.states.indexOf(state.state) !== -1;
      } else if (wait.match.state) {
        matched = wait.match.state === state.state;
      }
      if (!matched) return;
      delete pending[id];
      timeUntilPainted('tap_result', wait.start);
    });
    var entries = tiles[entity];
    if (entries) {
      for (var i = 0; i < entries.length; i += 1) {
        entries[i].confirmed = state;
      }
      draw(entity, state);
    }
  }

  /**
   * Attaches fast touch/mouse press feedback listeners to a button element.
   * @param {HTMLElement} target
   * @param {Object} tile
   * @param {Function} onClick
   */
  function bindPress(target, tile, onClick) {
    function fromNestedControl(event) {
      if (target !== tile.node || !tile.dimBtn) return false;
      return event.target === tile.dimBtn || tile.dimBtn.contains(event.target);
    }
    function press(event) {
      if (fromNestedControl(event)) return;
      if (event.type === 'mousedown' && tile.touched) return;
      tile.touched = eventTime(event);
      target.classList.add('is-down');
      timeUntilPainted('tap_feedback', tile.touched);
    }
    function release(event) {
      if (event && fromNestedControl(event)) return;
      target.classList.remove('is-down');
    }
    function cancel(event) {
      if (event && fromNestedControl(event)) return;
      tile.touched = 0;
      release();
    }
    target.addEventListener('touchstart', press);
    target.addEventListener('mousedown', press);
    target.addEventListener('touchend', release);
    target.addEventListener('mouseup', release);
    target.addEventListener('touchcancel', cancel);
    target.addEventListener('mouseleave', cancel);
    target.addEventListener('click', function (event) {
      if (fromNestedControl(event)) return;
      event.stopPropagation();
      onClick();
    });
  }

  /**
   * Creates a small button for secondary controls inside a tile.
   * @param {string} label
   * @param {Object} tile
   * @param {Function} onClick
   * @returns {HTMLButtonElement}
   */
  function makeControl(label, tile, onClick) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'ctrl';
    btn.textContent = label;
    bindPress(btn, tile, onClick);
    return btn;
  }

  /**
   * Resolves whether an item should carry the high-contrast alert style.
   * @param {Object} spec
   * @param {Object|null} group
   * @returns {boolean}
   */
  function isAlertStyle(spec, group) {
    if (spec && spec.style === 'alert') return true;
    if (spec && spec.style === 'default') return false;
    return !!(group && group.style === 'alert');
  }

  /**
   * Caps a decimal reading at two places (two significant figures below 1) so a raw float cannot overflow its tile.
   * @param {string} raw Entity state.
   * @returns {string} The state, unchanged unless it is a decimal number.
   */
  function shortNumber(raw) {
    if (!/^-?\d+\.\d+$/.test(raw)) return raw;
    var value = Number(raw);
    // Below 1, two decimal places would show a small reading such as 0.004 kWh as 0.
    return String(Math.abs(value) < 1 ? Number(value.toPrecision(2)) : Math.round(value * 100) / 100);
  }

  /**
   * Builds a compact pill chip for a group with layout === 'chips'.
   * @param {Object} spec
   * @param {Object|null} group
   * @returns {HTMLElement}
   */
  function buildChip(spec, group) {
    var kind = spec.type;
    var customTap = hasCompiledTapAction(spec);
    var interactive = (
      customTap ||
      kind === 'light' ||
      kind === 'switch' ||
      kind === 'input_boolean' ||
      kind === 'scene' ||
      kind === 'script' ||
      kind === 'timer' ||
      kind === 'cover'
    );
    var node = document.createElement(interactive ? 'button' : 'div');
    var chipIcon = document.createElement('span');
    var name = document.createElement('span');
    var state = document.createElement('span');
    var confirmBadge = null;

    if (interactive) node.type = 'button';
    node.className = 'chip chip-' + kind + (isAlertStyle(spec, group) ? ' is-alert' : '');
    node.setAttribute('data-entity', spec.entity);
    chipIcon.className = 'chip-icon';
    chipIcon.setAttribute('aria-hidden', 'true');
    name.className = 'name chip-name';
    name.textContent = spec.name || spec.entity;
    state.className = 'state chip-state';

    node.appendChild(chipIcon);
    node.appendChild(name);
    node.appendChild(state);
    if (interactive && needsConfirm(spec)) {
      confirmBadge = document.createElement('span');
      confirmBadge.className = 'tile-confirm-badge';
      confirmBadge.textContent = 'Tap again';
      confirmBadge.hidden = true;
      node.appendChild(confirmBadge);
    }

    var tile = {
      spec: spec,
      node: node,
      iconWrap: chipIcon,
      iconName: '',
      state: state,
      sub: null,
      controls: [],
      confirmBadge: confirmBadge,
      dimBtn: null,
      sparkWrap: null,
      isChip: true,
      on: false,
      raw: { state: 'unavailable' },
      touched: 0,
      confirmed: { state: 'unavailable' }
    };
    syncTileIcon(tile, tile.raw);
    if (!tiles[spec.entity]) tiles[spec.entity] = [];
    tiles[spec.entity].push(tile);

    if (interactive) {
      bindPress(node, tile, function () {
        confirmOrRun(tile, 'tap', function () { tap(tile); });
      });
    }

    return node;
  }

  /**
   * @param {Object} spec Tile from the layout.
   * @param {Object|null} group Optional enclosing group metadata.
   * @returns {HTMLElement}
   */
  function build(spec, group) {
    var kind = spec.type;
    var customTap = hasCompiledTapAction(spec);
    var interactive = (
      customTap ||
      kind === 'light' ||
      kind === 'switch' ||
      kind === 'input_boolean' ||
      kind === 'scene' ||
      kind === 'script' ||
      kind === 'timer'
    );
    var node = document.createElement(interactive ? 'button' : 'div');
    var mainRow = document.createElement('div');
    var iconWrap = document.createElement('span');
    var content = document.createElement('div');
    var header = document.createElement('div');
    var typeLabel = document.createElement('span');
    var name = document.createElement('span');
    var body = document.createElement('div');
    var state = document.createElement('span');
    var sub = document.createElement('span');
    var controls = [];
    var confirmBadge = null;
    var dimBtn = null;
    var hasSpark = kind === 'sensor' && !!(spec.sparkline && ALLOWED_SPARKLINES[spec.sparkline]);
    var sparkWrap = null;

    if (interactive) node.type = 'button';
    node.className = 'tile tile-' + kind +
      (spec.span === 2 ? ' is-wide' : '') +
      (hasSpark ? ' has-spark' : '') +
      (isAlertStyle(spec, group) ? ' is-alert' : '');
    node.setAttribute('data-entity', spec.entity);
    mainRow.className = 'tile-main';
    iconWrap.className = 'tile-icon';
    iconWrap.setAttribute('aria-hidden', 'true');
    content.className = 'tile-content';
    typeLabel.className = 'tile-type';
    typeLabel.textContent = kind.replace(/_/g, ' ');
    name.className = 'name';
    name.textContent = spec.name || spec.entity;
    body.className = 'tile-meta';
    state.className = 'state';
    sub.className = 'sub';

    header.appendChild(typeLabel);
    header.appendChild(name);
    if (needsConfirm(spec)) {
      confirmBadge = document.createElement('span');
      confirmBadge.className = 'tile-confirm-badge';
      confirmBadge.textContent = 'Tap again';
      confirmBadge.hidden = true;
      node.appendChild(confirmBadge);
    }
    body.appendChild(state);
    if (kind === 'climate' || kind === 'timer') body.appendChild(sub);
    content.appendChild(header);
    content.appendChild(body);
    mainRow.appendChild(iconWrap);
    mainRow.appendChild(content);
    node.appendChild(mainRow);
    if (hasSpark) {
      sparkWrap = document.createElement('div');
      sparkWrap.className = 'spark-wrap';
      node.appendChild(sparkWrap);
    }

    var tile = {
      spec: spec,
      node: node,
      iconWrap: iconWrap,
      iconName: '',
      state: state,
      sub: sub,
      controls: controls,
      confirmBadge: confirmBadge,
      dimBtn: null,
      sparkWrap: sparkWrap,
      on: false,
      raw: { state: 'unavailable' },
      touched: 0,
      confirmed: { state: 'unavailable' }
    };
    syncTileIcon(tile, tile.raw);
    if (!tiles[spec.entity]) tiles[spec.entity] = [];
    tiles[spec.entity].push(tile);

    if (kind === 'light' && !customTap) {
      dimBtn = document.createElement('span');
      dimBtn.setAttribute('role', 'button');
      dimBtn.className = 'ctrl tile-dim-btn';
      dimBtn.textContent = 'Dim';
      dimBtn.hidden = true;
      dimBtn.addEventListener('click', function (event) {
        event.stopPropagation();
        if (tile.node.disabled) return;
        confirmOrRun(tile, 'dim', function () { openDimPopup(tile); });
      });
      tile.dimBtn = dimBtn;
      controls.push(dimBtn);
      mainRow.appendChild(dimBtn);
    }

    if (interactive) {
      bindPress(node, tile, function () {
        confirmOrRun(tile, 'tap', function () { tap(tile); });
      });
    }

    if (kind === 'climate' && !customTap) {
      var step = typeof spec.step === 'number' ? spec.step : 0.5;
      var climateRow = document.createElement('div');
      climateRow.className = 'controls';
      var downBtn = makeControl('\u2212', tile, function () {
        var start = tile.touched || performance.now();
        tile.touched = 0;
        if (typeof tile.raw.temperature !== 'number') return;
        var next = Math.round((tile.raw.temperature - step) * 10) / 10;
        sendCommand(
          spec.entity,
          { action: 'set_temperature', temperature: next },
          {
            state: tile.raw.state,
            current_temperature: tile.raw.current_temperature,
            temperature: next,
            min_temp: tile.raw.min_temp,
            max_temp: tile.raw.max_temp
          },
          { temperature: next },
          start
        );
      });
      var upBtn = makeControl('+', tile, function () {
        var start = tile.touched || performance.now();
        tile.touched = 0;
        if (typeof tile.raw.temperature !== 'number') return;
        var next = Math.round((tile.raw.temperature + step) * 10) / 10;
        sendCommand(
          spec.entity,
          { action: 'set_temperature', temperature: next },
          {
            state: tile.raw.state,
            current_temperature: tile.raw.current_temperature,
            temperature: next,
            min_temp: tile.raw.min_temp,
            max_temp: tile.raw.max_temp
          },
          { temperature: next },
          start
        );
      });
      controls.push(downBtn, upBtn);
      climateRow.appendChild(downBtn);
      climateRow.appendChild(upBtn);
      node.appendChild(climateRow);
    } else if (kind === 'input_number' && !customTap) {
      var numRow = document.createElement('div');
      numRow.className = 'controls controls-inline';
      var stepNumber = function (delta) {
        var start = tile.touched || performance.now();
        tile.touched = 0;
        var cur = numericValue(tile.raw);
        if (cur === null) return;
        var numStep = (typeof tile.raw.step === 'number' && tile.raw.step > 0)
          ? tile.raw.step
          : (typeof spec.step === 'number' && spec.step > 0 ? spec.step : 1);
        var next = Math.round((cur + delta * numStep) * 1000) / 1000;
        if (typeof tile.raw.min === 'number' && next < tile.raw.min) next = tile.raw.min;
        if (typeof tile.raw.max === 'number' && next > tile.raw.max) next = tile.raw.max;
        next = Math.round(next * 1000) / 1000;
        sendCommand(
          spec.entity,
          { action: 'set_value', value: next },
          {
            state: String(next),
            value: next,
            min: tile.raw.min,
            max: tile.raw.max,
            step: tile.raw.step,
            unit: tile.raw.unit
          },
          { value: next },
          start
        );
      };
      var decBtn = makeControl('\u2212', tile, function () { stepNumber(-1); });
      var incBtn = makeControl('+', tile, function () { stepNumber(1); });
      controls.push(decBtn, incBtn);
      numRow.appendChild(decBtn);
      numRow.appendChild(incBtn);
      mainRow.appendChild(numRow);
    } else if (kind === 'cover' && !customTap) {
      var coverRow = document.createElement('div');
      coverRow.className = 'controls';
      var openBtn = makeControl('Open', tile, function () {
        confirmOrRun(tile, 'open', function () {
          var start = tile.touched || performance.now();
          tile.touched = 0;
          sendCommand(spec.entity, { action: 'open_cover' }, { state: 'opening' }, { states: ['opening', 'open'] }, start);
        });
      });
      var stopBtn = makeControl('Stop', tile, function () {
        var start = tile.touched || performance.now();
        tile.touched = 0;
        sendCommand(spec.entity, { action: 'stop_cover' }, null, { onResult: true }, start);
      });
      var closeBtn = makeControl('Close', tile, function () {
        confirmOrRun(tile, 'close', function () {
          var start = tile.touched || performance.now();
          tile.touched = 0;
          sendCommand(spec.entity, { action: 'close_cover' }, { state: 'closing' }, { states: ['closing', 'closed'] }, start);
        });
      });
      controls.push(openBtn, stopBtn, closeBtn);
      coverRow.appendChild(openBtn);
      coverRow.appendChild(stopBtn);
      coverRow.appendChild(closeBtn);
      node.appendChild(coverRow);
    }

    return node;
  }

  /**
   * Clamps a view's max_columns value to 1..4 (default 2).
   * @param {*} value
   * @returns {number}
   */
  function clampColumns(value) {
    if (typeof value !== 'number' || isNaN(value)) return 2;
    var n = Math.floor(value);
    if (n < 1) return 1;
    if (n > 4) return 4;
    return n;
  }

  /**
   * Evaluates client-side screen visibility conditions via matchMedia.
   * @param {Array|null} conditions
   * @returns {boolean}
   */
  function matchesScreenConditions(conditions) {
    if (!conditions || !conditions.length) return true;
    if (typeof window.matchMedia !== 'function') return true;
    for (var i = 0; i < conditions.length; i += 1) {
      var cond = conditions[i];
      if (!cond || typeof cond.media_query !== 'string' || !cond.media_query) continue;
      try {
        var mql = window.matchMedia(cond.media_query);
        if (mql && mql.matches === false) return false;
      } catch (err) {
        // Treat an invalid media query as no restriction so the tile stays visible.
        void err;
      }
    }
    return true;
  }

  /**
   * Toggles visibility on screen-conditioned tile slots, hiding empty groups/sections.
   */
  function updateScreenConditions() {
    var s, g, k;
    for (s = 0; s < trackedSections.length; s += 1) {
      var sec = trackedSections[s];
      var secHasVisible = false;
      for (g = 0; g < sec.groups.length; g += 1) {
        var grp = sec.groups[g];
        var grpHasVisible = false;
        for (k = 0; k < grp.slots.length; k += 1) {
          var slotInfo = grp.slots[k];
          var visible = matchesScreenConditions(slotInfo.conditions);
          slotInfo.el.hidden = !visible;
          if (visible) grpHasVisible = true;
        }
        if (grp.heading) grp.heading.hidden = !grpHasVisible;
        grp.tilesEl.hidden = !grpHasVisible;
        if (grpHasVisible) secHasVisible = true;
      }
      sec.col.hidden = !secHasVisible;
    }
  }

  /**
   * @param {Array} views
   * @param {string} path
   * @returns {number} Index of the view at that path, or -1.
   */
  function indexOfViewPath(views, path) {
    var i;
    var fallback = -1;
    if (!path) return -1;
    for (i = 0; i < views.length; i += 1) {
      if (!views[i]) continue;
      if (views[i].path === path) return i;
      // The server appends -widget when a dashboard view already uses the path.
      if (views[i].path === path + '-widget') fallback = i;
    }
    return fallback;
  }

  /**
   * Preserves the active view across welcome updates by path, falling back to clamped index.
   * @param {Array} views
   * @returns {number}
   */
  function resolveActiveView(views) {
    var i = indexOfViewPath(views, activeViewPath);
    if (i >= 0) return i;
    if (activeViewIndex < 0) return 0;
    if (activeViewIndex >= views.length) return views.length - 1;
    return activeViewIndex;
  }

  /** Tells the settings page which view its preview is showing. */
  function reportView() {
    if (!previewMode || activeViewPath === reportedViewPath) return;
    reportedViewPath = activeViewPath;
    window.parent.postMessage({ type: 'flyscreen-view', path: activeViewPath }, location.origin);
  }

  /** @param {string} path View to show now, or on the next render when it does not exist yet. */
  function showViewPath(path) {
    var i = indexOfViewPath(viewSpecs, path);
    activeViewPath = path;
    if (i >= 0) selectView(i);
  }

  /**
   * Switches the visible view page in place without rebuilding DOM.
   * @param {number} idx
   */
  function selectView(idx) {
    var i;
    if (idx < 0 || idx >= viewPages.length) return;
    activeViewIndex = idx;
    activeViewPath = (viewSpecs[idx] && viewSpecs[idx].path) ? viewSpecs[idx].path : '';
    for (i = 0; i < viewPages.length; i += 1) {
      viewPages[i].hidden = i !== idx;
    }
    for (i = 0; i < viewNavButtons.length; i += 1) {
      var active = i === idx;
      viewNavButtons[i].classList.toggle('is-active', active);
      if (active) {
        viewNavButtons[i].setAttribute('aria-current', 'page');
      } else {
        viewNavButtons[i].removeAttribute('aria-current');
      }
    }
    reportView();
  }

  /**
   * @param {HTMLButtonElement} btn
   * @param {number} index
   */
  function bindViewNavButton(btn, index) {
    btn.addEventListener('click', function () {
      selectView(index);
    });
  }

  /**
   * Resolves a pending widget_call by id, invoking its callback and any onResult listeners.
   * @param {number} id
   * @param {boolean} ok
   * @returns {boolean} True if the id belonged to a pending widget call.
   */
  function resolveWidgetCall(id, ok) {
    var entry = pendingWidgetCalls[id];
    if (!entry) return false;
    delete pendingWidgetCalls[id];
    clearTimeout(entry.timer);
    var res = { id: id, ok: !!ok };
    if (entry.callback) {
      try {
        entry.callback(!!ok, id);
      } catch (err) {
        void err;
      }
    }
    var listeners = entry.inst && entry.inst.mounted ? entry.inst.onResultListeners.slice() : [];
    for (var i = 0; i < listeners.length; i += 1) {
      try {
        listeners[i](res);
      } catch (err2) {
        void err2;
      }
    }
    return true;
  }

  /**
   * Fails all pending widget calls (e.g. on disconnect or welcome rebuild).
   */
  function clearPendingWidgetCalls() {
    var ids = Object.keys(pendingWidgetCalls);
    for (var i = 0; i < ids.length; i += 1) {
      var id = Number(ids[i]);
      resolveWidgetCall(isNaN(id) ? ids[i] : id, false);
    }
    pendingWidgetCalls = {};
  }

  /**
   * Deep-copies a JSON-safe widget state object so one widget cannot mutate shared state.
   * @param {*} value
   * @returns {*}
   */
  function cloneJsonValue(value) {
    if (value === null || typeof value !== 'object') return value;
    try {
      return JSON.parse(JSON.stringify(value));
    } catch (err) {
      void err;
      return value;
    }
  }

  /**
   * @param {Object} inst
   * @returns {Object} Uploaded image URLs by slot; the character's win over the widget's own.
   */
  function widgetArt(inst) {
    var keys = ['widget-' + inst.name];
    var out = {};
    var i, slot, images;
    if (inst.character) keys.push('character-' + inst.character.id);
    for (i = 0; i < keys.length; i += 1) {
      images = artMap[keys[i]] || {};
      for (slot in images) {
        if (Object.prototype.hasOwnProperty.call(images, slot)) out[slot] = images[slot];
      }
    }
    return out;
  }

  /**
   * Creates the widget API handle bound to one mounted widget view instance.
   * @param {Object} inst
   * @returns {Object}
   */
  function createWidgetApi(inst) {
    return {
      readOnly: previewMode && !previewInteractive,
      character: inst.character ? cloneJsonValue(inst.character) : null,
      art: widgetArt(inst),
      getState: function (entityId) {
        if (typeof entityId !== 'string') return null;
        return Object.prototype.hasOwnProperty.call(widgetStates, entityId)
          ? cloneJsonValue(widgetStates[entityId])
          : null;
      },
      call: function (domain, service, data, callback) {
        if (previewMode && !previewInteractive) return null;
        if (!isOnline()) return null;
        if (typeof domain !== 'string' || !domain || typeof service !== 'string' || !service) return null;
        var id = ++lastId;
        var payload = {
          type: 'widget_call',
          id: id,
          widget: inst.name,
          domain: domain,
          service: service,
          data: (data && typeof data === 'object' && !Array.isArray(data)) ? data : {}
        };
        if (!send(payload)) return null;
        pendingWidgetCalls[id] = {
          inst: inst,
          callback: typeof callback === 'function' ? callback : null,
          timer: setTimeout(function () { resolveWidgetCall(id, false); }, WIDGET_CALL_TIMEOUT_MS)
        };
        return id;
      },
      onResult: function (fn) {
        if (typeof fn !== 'function') {
          return function () {};
        }
        inst.onResultListeners.push(fn);
        return function () {
          var idx = inst.onResultListeners.indexOf(fn);
          if (idx !== -1) inst.onResultListeners.splice(idx, 1);
        };
      }
    };
  }

  /**
   * Sets a plain text status placeholder inside an unmounted widget container.
   * @param {HTMLElement} container
   * @param {string} text
   */
  function setWidgetStatus(container, text) {
    while (container.firstChild) container.removeChild(container.firstChild);
    var statusEl = document.createElement('div');
    statusEl.className = 'widget-status';
    statusEl.textContent = text;
    container.appendChild(statusEl);
  }

  /**
   * Returns a deep copy of widgetStates so a widget cannot mutate shared state objects.
   * @returns {Object}
   */
  function snapshotWidgetStates() {
    return cloneJsonValue(widgetStates) || {};
  }

  /**
   * Mounts one widget instance using its registered definition and delivers initial states.
   * @param {Object} inst
   * @param {Object} def
   */
  function mountWidgetInstance(inst, def) {
    if (inst.mounted || !def) return;
    inst.def = def;
    inst.mounted = true;
    while (inst.container.firstChild) inst.container.removeChild(inst.container.firstChild);
    if (typeof def.mount === 'function') {
      try {
        def.mount(inst.container, inst.config, inst.api);
      } catch (err) {
        void err;
      }
    }
    if (typeof def.update === 'function') {
      try {
        def.update(snapshotWidgetStates(), inst.config, inst.api);
      } catch (err2) {
        void err2;
      }
    }
  }

  /**
   * Mounts any waiting widget view instances matching name once registered.
   * @param {string} name
   */
  function mountRegisteredWidgets(name) {
    var def = widgetRegistry[name];
    if (!def) return;
    for (var i = 0; i < mountedWidgets.length; i += 1) {
      var inst = mountedWidgets[i];
      if (inst.name === name && !inst.mounted) {
        mountWidgetInstance(inst, def);
      }
    }
  }

  /**
   * Loads /flyscreen/widgets/<name>.js at most once via a classic script tag.
   * @param {string} name
   */
  function loadWidgetScript(name) {
    if (!WIDGET_NAME_RE.test(name)) return;
    if (widgetScripts[name]) return;
    widgetScripts[name] = 'loading';
    var script = document.createElement('script');
    script.src = widgetUrls[name] || '/flyscreen/widgets/' + name + '.js';
    script.async = false;
    script.onload = function () {
      widgetScripts[name] = 'loaded';
      if (widgetRegistry[name]) {
        mountRegisteredWidgets(name);
      } else {
        for (var i = 0; i < mountedWidgets.length; i += 1) {
          if (mountedWidgets[i].name === name && !mountedWidgets[i].mounted) {
            setWidgetStatus(mountedWidgets[i].container, 'Widget "' + name + '" did not register.');
          }
        }
      }
    };
    script.onerror = function () {
      widgetScripts[name] = 'error';
      for (var i = 0; i < mountedWidgets.length; i += 1) {
        if (mountedWidgets[i].name === name && !mountedWidgets[i].mounted) {
          setWidgetStatus(mountedWidgets[i].container, 'Could not load widget "' + name + '".');
        }
      }
    };
    var parent = document.head || document.body;
    if (parent) parent.appendChild(script);
  }

  /**
   * Calls unmount on all mounted widget instances cleanly before rebuilding views.
   */
  function unmountWidgets() {
    clearPendingWidgetCalls();
    for (var i = 0; i < mountedWidgets.length; i += 1) {
      var inst = mountedWidgets[i];
      if (inst.mounted && inst.def && typeof inst.def.unmount === 'function') {
        try {
          inst.def.unmount(inst.container);
        } catch (err) {
          void err;
        }
      }
      inst.mounted = false;
      inst.onResultListeners = [];
    }
    mountedWidgets = [];
  }

  /**
   * Pushes updated widget_states in place to all currently mounted widgets.
   */
  function updateMountedWidgets() {
    for (var i = 0; i < mountedWidgets.length; i += 1) {
      var inst = mountedWidgets[i];
      if (inst.mounted && inst.def && typeof inst.def.update === 'function') {
        try {
          inst.def.update(snapshotWidgetStates(), inst.config, inst.api);
        } catch (err) {
          void err;
        }
      }
    }
  }

  window.Flyscreen = {
    registerWidget: function (name, def) {
      if (typeof name !== 'string' || !WIDGET_NAME_RE.test(name)) return;
      if (!def || typeof def !== 'object') return;
      widgetRegistry[name] = def;
      mountRegisteredWidgets(name);
    }
  };

  /**
   * Renders grouped views, sections, headings, tile slots, widget views, and bottom view navigation.
   * @param {Array} views
   */
  function renderViews(views) {
    var i, s, g, k;
    activeViewIndex = resolveActiveView(views);
    activeViewPath = (views[activeViewIndex] && views[activeViewIndex].path) ? views[activeViewIndex].path : '';
    reportView();

    for (i = 0; i < views.length; i += 1) {
      var view = views[i] || {};
      var page = document.createElement('div');
      page.hidden = i !== activeViewIndex;

      if (typeof view.widget === 'string' && WIDGET_NAME_RE.test(view.widget)) {
        page.className = 'view-page is-widget-view';
        page.setAttribute('data-widget', view.widget);
        if (view.path) page.setAttribute('data-view-path', view.path);
        var container = document.createElement('div');
        container.className = 'widget-container';
        var character = (view.character && isValidThemeId(view.character.id)) ? view.character : null;
        if (character) container.className += ' character-' + character.id;
        page.appendChild(container);
        list.appendChild(page);
        viewPages.push(page);
        viewSpecs.push(view);

        var inst = {
          name: view.widget,
          container: container,
          config: (view.config && typeof view.config === 'object') ? view.config : {},
          character: character,
          api: null,
          def: null,
          mounted: false,
          onResultListeners: []
        };
        inst.api = createWidgetApi(inst);
        mountedWidgets.push(inst);

        if (widgetRegistry[view.widget]) {
          mountWidgetInstance(inst, widgetRegistry[view.widget]);
        } else if (widgetScripts[view.widget] === 'error') {
          setWidgetStatus(container, 'Could not load widget "' + view.widget + '".');
        } else {
          setWidgetStatus(container, 'Loading widget\u2026');
          loadWidgetScript(view.widget);
        }
        continue;
      }

      page.className = 'view-page cols-' + clampColumns(view.max_columns) + characterClass;

      var sections = view.sections || [];
      for (s = 0; s < sections.length; s += 1) {
        var section = sections[s] || {};
        var sectionCol = document.createElement('div');
        sectionCol.className = 'section-col';
        var sectionEl = document.createElement('section');
        sectionEl.className = 'section';
        var groupEntries = [];

        var groups = section.groups || [];
        for (g = 0; g < groups.length; g += 1) {
          var group = groups[g] || {};
          var headingEl = null;
          if (group.heading) {
            headingEl = document.createElement('h2');
            headingEl.className = 'section-heading';
            headingEl.textContent = group.heading;
            sectionEl.appendChild(headingEl);
          }

          var isChips = group.layout === 'chips';
          var groupTilesEl = document.createElement('div');
          groupTilesEl.className = isChips ? 'group-chips' : 'group-tiles';
          var slotEntries = [];
          var items = group.items || [];
          for (k = 0; k < items.length; k += 1) {
            var item = items[k];
            if (!item || !item.entity) continue;
            var conds = item.screen_conditions && item.screen_conditions.length ? item.screen_conditions : null;
            if (isChips) {
              var chipEl = buildChip(item, group);
              groupTilesEl.appendChild(chipEl);
              slotEntries.push({ el: chipEl, conditions: conds });
            } else {
              var slot = document.createElement('div');
              slot.className = 'tile-slot' + (item.span === 2 ? ' is-wide' : '');
              slot.appendChild(build(item, group));
              groupTilesEl.appendChild(slot);
              slotEntries.push({ el: slot, conditions: conds });
            }
          }
          sectionEl.appendChild(groupTilesEl);
          groupEntries.push({ heading: headingEl, tilesEl: groupTilesEl, slots: slotEntries });
        }

        sectionCol.appendChild(sectionEl);
        page.appendChild(sectionCol);
        trackedSections.push({ col: sectionCol, groups: groupEntries });
      }

      list.appendChild(page);
      viewPages.push(page);
      viewSpecs.push(view);
    }

    if (views.length > 1 && viewNav) {
      hasViewNav = true;
      viewNav.hidden = false;
      for (i = 0; i < views.length; i += 1) {
        var navView = views[i] || {};
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'view-nav-btn';
        btn.textContent = navView.title || navView.path || ('View ' + (i + 1));
        if (i === activeViewIndex) {
          btn.classList.add('is-active');
          btn.setAttribute('aria-current', 'page');
        }
        bindViewNavButton(btn, i);
        viewNav.appendChild(btn);
        viewNavButtons.push(btn);
      }
    } else {
      hasViewNav = false;
      if (viewNav) viewNav.hidden = true;
    }

    syncBodyClass();
    updateScreenConditions();
  }

  /** Sends the tablet's versions and sensor readings. The app calls this when a reading changes. */
  function sendDevice() {
    if (previewMode || !app) return;
    var device = JSON.parse(app.device());
    send({ type: 'device', info: device.info, readings: device.readings });
  }
  window.flyscreenDevice = sendDevice;

  /** Reports the tablet's real CSS viewport size so HA preview matches 1:1. */
  function reportViewport() {
    if (previewMode || !isOnline()) return;
    var w = window.innerWidth;
    var h = window.innerHeight;
    if (w >= 100 && h >= 100) {
      send({ type: 'metrics', viewport: { width: w, height: h } });
    }
  }

  function scheduleViewportReport() {
    if (previewMode) return;
    if (viewportTimer) clearTimeout(viewportTimer);
    viewportTimer = setTimeout(reportViewport, 1000);
  }

  /** Tracks slow animation frames (> 50 ms) during active UI windows so idle tablets stay quiet. */
  function watchFrames(now) {
    if (!document.hidden && lastFrameTime > 0) {
      var delta = now - lastFrameTime;
      if (delta > SLOW_FRAME_MS && delta < MAX_FRAME_GAP_MS) {
        slowFrames += 1;
      }
    }
    lastFrameTime = now;
    if (now < frameWatchUntil) {
      requestAnimationFrame(watchFrames);
    } else {
      frameWatching = false;
      lastFrameTime = 0;
    }
  }

  /**
   * Starts or extends the slow-frame sampling window.
   * @param {number} durationMs
   */
  function startFrameWatch(durationMs) {
    var target = performance.now() + durationMs;
    if (target > frameWatchUntil) frameWatchUntil = target;
    if (!frameWatching) {
      frameWatching = true;
      requestAnimationFrame(watchFrames);
    }
  }

  /** Sends accumulated slow frames and JS heap memory usage periodically. */
  function reportMetrics() {
    if (!isOnline()) return;
    var payload = { type: 'metrics' };
    var hasData = false;
    if (slowFrames > 0) {
      payload.slow_frames = slowFrames;
      slowFrames = 0;
      hasData = true;
    }
    if (window.performance && window.performance.memory &&
        typeof window.performance.memory.usedJSHeapSize === 'number') {
      payload.memory_mb = Math.round(window.performance.memory.usedJSHeapSize / 104857.6) / 10;
      hasData = true;
    }
    if (hasData) send(payload);
  }

  /** @param {Object} data A welcome or preview payload carrying the current file addresses. */
  function takeSignedUrls(data) {
    artMap = (data.art && typeof data.art === 'object') ? data.art : {};
    widgetUrls = (data.widget_urls && typeof data.widget_urls === 'object') ? data.widget_urls : {};
  }

  /**
   * Applies CSS, appearance, states, widget_states, and trends in place without rebuilding DOM.
   * Used by preview/sidebar refreshes when the layout structure has not changed.
   * @param {Object} data
   */
  function updatePreviewInPlace(data) {
    takeSignedUrls(data);
    if (Array.isArray(data.available_themes)) {
      updateAvailableThemes(data.available_themes);
    }
    if (customCssEl) {
      customCssEl.textContent = (typeof data.custom_css === 'string') ? data.custom_css : '';
    }
    if (widgetCssEl) {
      widgetCssEl.textContent = (typeof data.widget_css === 'string') ? data.widget_css : '';
    }
    applySeasonCss(data);
    if (data.settings) applyAppearance(data.settings);
    applyTheme(
      data.settings && data.settings.theme ? data.settings.theme : (data.theme ? data.theme.id : data.layout.theme),
      data.theme,
      typeof data.theme_css === 'string' ? data.theme_css : ''
    );

    var states = data.states || {};
    Object.keys(states).forEach(function (entity) {
      var entries = tiles[entity];
      if (previewMode && !previewInteractive) {
        if (entries) {
          for (var i = 0; i < entries.length; i += 1) {
            entries[i].confirmed = states[entity];
          }
          draw(entity, states[entity]);
        }
      } else {
        confirm(entity, states[entity]);
      }
    });
    if (data.trends) drawTrends(data.trends);

    widgetStates = {};
    if (data.widget_states && typeof data.widget_states === 'object') {
      Object.keys(data.widget_states).forEach(function (eid) {
        widgetStates[eid] = data.widget_states[eid];
      });
    }
    updateMountedWidgets();
  }

  /**
   * Draws a welcome or preview payload.
   * @param {Object} data
   */
  function renderWelcome(data) {
    takeSignedUrls(data);
    disarm();
    stopTimerInterval();
    unmountWidgets();
    if (previewMode && !previewInteractive) closePopup();
    activeLayoutVersion = data.layout.version || 1;
    activePageVersion = data.page_version || '';
    try {
      lastLayoutSignature = JSON.stringify(data.layout || {});
    } catch (err) {
      void err;
      lastLayoutSignature = '';
    }
    if (customCssEl) {
      customCssEl.textContent = (typeof data.custom_css === 'string') ? data.custom_css : '';
    }
    if (!widgetCssEl && document.head) {
      widgetCssEl = document.createElement('style');
      widgetCssEl.id = 'widget-css';
      document.head.appendChild(widgetCssEl);
    }
    if (widgetCssEl) {
      widgetCssEl.textContent = (typeof data.widget_css === 'string') ? data.widget_css : '';
    }
    widgetStates = {};
    if (data.widget_states && typeof data.widget_states === 'object') {
      Object.keys(data.widget_states).forEach(function (eid) {
        widgetStates[eid] = data.widget_states[eid];
      });
    }
    if (Array.isArray(data.available_themes)) {
      updateAvailableThemes(data.available_themes);
    }
    applySeasonCss(data);
    if (data.settings) applyAppearance(data.settings);
    applyTheme(
      data.settings && data.settings.theme ? data.settings.theme : (data.theme ? data.theme.id : data.layout.theme),
      data.theme,
      typeof data.theme_css === 'string' ? data.theme_css : ''
    );
    setStatus('connected');
    list.innerHTML = '';
    if (viewNav) viewNav.innerHTML = '';
    tiles = {};
    pending = {};
    viewPages = [];
    viewNavButtons = [];
    viewSpecs = [];
    trackedSections = [];

    var views = data.layout && data.layout.views;
    characterClass = data.layout && isValidThemeId(data.layout.character) ? ' character-' + data.layout.character : '';
    // Only a layout without views draws straight into the list; views carry the class themselves.
    list.className = views && views.length ? '' : characterClass.slice(1);
    if (!views || !views.length) {
      hasViewNav = false;
      activeViewIndex = 0;
      activeViewPath = '';
      reportView();
      if (viewNav) viewNav.hidden = true;
      syncBodyClass();
      data.layout.tiles.forEach(function (spec) {
        list.appendChild(build(spec));
      });
    } else {
      renderViews(views);
    }

    if (activePopup && !tiles[activePopup.entity]) {
      closePopup();
    }

    var states = data.states || {};
    Object.keys(states).forEach(function (entity) {
      var entries = tiles[entity];
      if (previewMode && !previewInteractive) {
        if (entries) {
          for (var i = 0; i < entries.length; i += 1) {
            entries[i].confirmed = states[entity];
          }
          draw(entity, states[entity]);
        }
      } else {
        confirm(entity, states[entity]);
      }
    });
    if (data.trends) drawTrends(data.trends);
    say('');
  }

  /**
   * @param {Object} data Message from Home Assistant.
   */
  function receive(data) {
    if (data.type === 'welcome') {
      retry = RETRY_MIN_MS;
      renderWelcome(data);
      if (data.settings) {
        updateShortcut(data.settings.shortcut_package);
        if (app && app.settings) app.settings(JSON.stringify(data.settings));
      }
      if (!loaded) {
        timeUntilPainted('load', 0);
        loaded = true;
        if (!metricsTimer) metricsTimer = setInterval(reportMetrics, METRICS_MS);
        startFrameWatch(2000);
      } else if (disconnectedAt > 0) {
        timeUntilPainted('reconnect', disconnectedAt);
        disconnectedAt = 0;
        startFrameWatch(1500);
      }
      reportViewport();
      sendDevice();
    } else if (data.type === 'settings' && data.settings) {
      if (Array.isArray(data.available_themes)) {
        updateAvailableThemes(data.available_themes);
      }
      applySeasonCss(data);
      applyAppearance(data.settings);
      if (data.settings.theme && isValidThemeId(data.settings.theme)) {
        themeOverride = null;
        if (window.history && window.history.replaceState) {
          window.history.replaceState(null, '', location.pathname);
        }
        applyTheme(
          data.settings.theme,
          data.theme,
          typeof data.theme_css === 'string' ? data.theme_css : undefined
        );
      }
      if (app && app.settings) app.settings(JSON.stringify(data.settings));
      updateShortcut(data.settings.shortcut_package);
    } else if (data.type === 'wake') {
      if (app && app.wake) app.wake();
    } else if (data.type === 'state') {
      confirm(data.entity, data.state);
    } else if (data.type === 'widget_state') {
      if (typeof data.entity === 'string' && data.state && typeof data.state === 'object') {
        widgetStates[data.entity] = data.state;
        updateMountedWidgets();
      }
    } else if (data.type === 'trends') {
      drawTrends(data.trends || {});
    } else if (data.type === 'result') {
      if (resolveWidgetCall(data.id, !!data.ok)) {
        return;
      }
      if (!data.ok) {
        giveUp(data.id);
      } else if (pending[data.id] && pending[data.id].match && pending[data.id].match.onResult) {
        var wait = pending[data.id];
        delete pending[data.id];
        timeUntilPainted('tap_result', wait.start);
      }
    } else if (data.type === 'error' && data.error === 'unauthorized') {
      stopped = true;
      setStatus('error');
      app.unpaired();
    } else if (data.type === 'error' && data.error === 'unsupported_protocol') {
      setStatus('error');
      say('This app and Home Assistant do not match. Update the app on this tablet.');
    }
  }

  /** Connects, and keeps trying with growing pauses when the connection is lost. */
  function connect() {
    setStatus('connecting');
    var current = new WebSocket(location.origin.replace(/^http/, 'ws') + '/api/flyscreen/ws');
    socket = current;
    // Android can take minutes to give up on an address that does not answer.
    var silence = setTimeout(function () { current.close(); }, SILENCE_MS);
    current.onopen = function () {
      current.send(JSON.stringify({ type: 'hello', protocol: PROTOCOL, key: app.key() }));
    };
    current.onmessage = function (event) {
      clearTimeout(silence);
      receive(JSON.parse(event.data));
    };
    current.onclose = function () {
      clearTimeout(silence);
      stopTimerInterval();
      disarm();
      closePopup();
      clearPendingWidgetCalls();
      if (stopped) return;
      if (loaded && disconnectedAt === 0) disconnectedAt = performance.now();
      setStatus('connecting');
      if (!message.textContent) say('Reconnecting to Home Assistant');
      Object.keys(tiles).forEach(function (entity) {
        var entries = tiles[entity];
        for (var i = 0; i < entries.length; i += 1) {
          setTileEnabled(entries[i], false);
        }
      });
      setTimeout(connect, retry);
      retry = Math.min(retry * 2, RETRY_MAX_MS);
    };
  }

  setupGestures();
  if (previewMode) {
    window.addEventListener('message', function (event) {
      if (event.origin !== location.origin) return;
      if (!event.data) return;
      if (event.data.type === 'flyscreen-preview') {
        var nextInteractive = event.data.interactive === true;
        var nextLayoutSig = '';
        try {
          nextLayoutSig = JSON.stringify(event.data.layout || {});
        } catch (err) {
          void err;
          nextLayoutSig = '';
        }
        if (
          previewRendered &&
          nextInteractive === previewInteractive &&
          nextLayoutSig &&
          nextLayoutSig === lastLayoutSignature
        ) {
          themeOverride = null;
          updatePreviewInPlace(event.data);
        } else {
          previewInteractive = nextInteractive;
          themeOverride = null;
          renderWelcome(event.data);
          previewRendered = true;
        }
      } else if (event.data.type === 'flyscreen-select-view' && event.source === window.parent) {
        showViewPath(String(event.data.path || ''));
      } else if (
        event.data.type === 'flyscreen-result' &&
        previewInteractive &&
        event.source === window.parent
      ) {
        receive({ type: 'result', id: event.data.id, ok: !!event.data.ok });
      }
    });
    say('Waiting for preview data');
  } else if (app) {
    connect();
  } else {
    setStatus('error');
    say('Open this page in the Flyscreen app.');
  }
})();
