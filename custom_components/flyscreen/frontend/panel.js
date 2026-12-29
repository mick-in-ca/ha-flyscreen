(function () {
  'use strict';

  var PROTOCOL = 1;
  var RETRY_MIN_MS = 1000;
  var RETRY_MAX_MS = 30000;
  var SILENCE_MS = 5000;
  var CONFIRM_MS = 5000;
  var METRICS_MS = 60000;
  var SLOW_FRAME_MS = 50;
  var MAX_FRAME_GAP_MS = 2000;
  var ALLOWED_THEMES = { comic: true, minimal: true };
  var ALLOWED_MODES = { light: true, dark: true };
  var ALLOWED_SEASONS = { off: true, xmas: true, easter: true, halloween: true };
  var ALLOWED_EFFECTS = { on: true, off: true };

  var app = window.FlyscreenApp;
  var list = document.getElementById('tiles');
  var message = document.getElementById('message');
  var drawer = document.getElementById('drawer');
  var drawerScrim = document.getElementById('drawer-scrim');
  var drawerClose = document.getElementById('drawer-close');
  var drawerStatus = document.getElementById('drawer-status');
  var drawerStatusText = document.getElementById('drawer-status-text');
  var drawerReload = document.getElementById('drawer-reload');
  var drawerShortcut = document.getElementById('drawer-shortcut');
  var drawerMeta = document.getElementById('drawer-meta');
  var comicBtn = document.getElementById('theme-comic-btn');
  var minimalBtn = document.getElementById('theme-minimal-btn');
  var pullIndicator = document.getElementById('pull-indicator');
  var tiles = {};
  var pending = {};
  var socket = null;
  var retry = RETRY_MIN_MS;
  var lastId = 0;
  var loaded = false;
  var stopped = false;
  var disconnectedAt = 0;
  var activeTheme = 'minimal';
  var activeColorMode = 'dark';
  var activeSeason = 'off';
  var activeEffects = 'on';
  var activeLayoutVersion = 1;
  var activePageVersion = '';
  var drawerOpen = false;
  var themeOverride = null;
  var previewMode = /[?&]preview=1(?:&|$)/.test(location.search);
  var previewInteractive = false;
  var slowFrames = 0;
  var lastFrameTime = 0;
  var frameWatchUntil = 0;
  var frameWatching = false;
  var metricsTimer = null;
  var viewportTimer = null;

  /**
   * Reads an optional ?theme=comic|minimal override for side-by-side comparison.
   * @returns {string|null}
   */
  function queryTheme() {
    var match = /[?&]theme=([a-z]+)/.exec(location.search);
    return match && ALLOWED_THEMES[match[1]] ? match[1] : null;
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
    document.body.className =
      'theme-' + activeTheme +
      ' mode-' + activeColorMode +
      ' season-' + activeSeason +
      ' effects-' + activeEffects;
  }

  /**
   * @param {string} themeId
   */
  function applyTheme(themeId) {
    var chosen = themeOverride || queryTheme() || (ALLOWED_THEMES[themeId] ? themeId : 'minimal');
    activeTheme = chosen;
    syncBodyClass();
    if (comicBtn) comicBtn.classList.toggle('is-active', chosen === 'comic');
    if (minimalBtn) minimalBtn.classList.toggle('is-active', chosen === 'minimal');
    updateMeta();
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
    if (settings.effective_season && ALLOWED_SEASONS[settings.effective_season]) {
      activeSeason = settings.effective_season;
    } else if (settings.season && ALLOWED_SEASONS[settings.season]) {
      activeSeason = settings.season;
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
    if (comicBtn) {
      comicBtn.addEventListener('click', function () {
        themeOverride = 'comic';
        rememberTheme('comic');
        applyTheme('comic');
      });
    }
    if (minimalBtn) {
      minimalBtn.addEventListener('click', function () {
        themeOverride = 'minimal';
        rememberTheme('minimal');
        applyTheme('minimal');
      });
    }
    window.addEventListener('resize', function () {
      updateMeta();
      scheduleViewportReport();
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
      if (event.touches.length !== 1) return;
      var touch = event.touches[0];
      startX = touch.clientX;
      startY = touch.clientY;
      tracking = true;
      pullReady = false;
      edgeSwipe = !drawerOpen && startX >= window.innerWidth - 40;
    });

    document.addEventListener('touchmove', function (event) {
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
      if (data.type !== 'set' || !window.parent || window.parent === window) return false;
      window.parent.postMessage({ type: 'flyscreen-command', payload: data }, location.origin);
      return true;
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
      tile.controls[i].disabled = !enabled;
    }
  }

  /**
   * @param {string} entity
   * @param {Object} state
   */
  function draw(entity, state) {
    var tile = tiles[entity];
    if (!tile) return;
    var kind = tile.spec.type;
    var raw = state.state;
    var unavailable = raw === 'unavailable' || raw === 'unknown';
    var on = false;

    tile.raw = state;
    if (kind === 'light') {
      on = raw === 'on';
      tile.on = on;
      tile.state.textContent = on && state.brightness ? state.brightness + '%' : raw;
      tile.node.setAttribute('aria-pressed', String(on));
      setTileEnabled(tile, raw === 'on' || raw === 'off');
    } else if (kind === 'switch') {
      on = raw === 'on';
      tile.on = on;
      tile.state.textContent = raw;
      tile.node.setAttribute('aria-pressed', String(on));
      setTileEnabled(tile, raw === 'on' || raw === 'off');
    } else if (kind === 'scene') {
      on = raw === 'active';
      tile.state.textContent = unavailable ? raw : (on ? 'Activated' : 'Tap');
      setTileEnabled(tile, !unavailable);
    } else if (kind === 'climate') {
      on = raw !== 'off' && !unavailable;
      var target = typeof state.temperature === 'number' ? state.temperature.toFixed(1) + '\u00b0' : '\u2014';
      var current = typeof state.current_temperature === 'number'
        ? 'Now ' + state.current_temperature.toFixed(1) + '\u00b0'
        : '';
      tile.state.textContent = target;
      tile.sub.textContent = unavailable ? raw : (raw + (current ? ' \u00b7 ' + current : ''));
      setTileEnabled(tile, !unavailable);
    } else if (kind === 'cover') {
      on = raw === 'open' || raw === 'opening';
      var pos = typeof state.position === 'number' ? ' ' + state.position + '%' : '';
      tile.state.textContent = raw + pos;
      setTileEnabled(tile, !unavailable);
    } else if (kind === 'sensor') {
      var unit = state.unit ? ' ' + state.unit : '';
      tile.state.textContent = unavailable ? raw : raw + unit;
    }

    tile.node.classList.toggle('is-on', on);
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
    var tile = tiles[entity];
    if (!tile) return;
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
   * @param {string} entity
   */
  function tap(entity) {
    if (previewMode && !previewInteractive) return;
    var tile = tiles[entity];
    if (!tile) return;
    var start = tile.touched || performance.now();
    tile.touched = 0;
    var kind = tile.spec.type;
    if (kind === 'scene') {
      sendCommand(entity, { action: 'turn_on' }, { state: 'active' }, { onResult: true }, start);
      setTimeout(function () {
        if (tiles[entity]) draw(entity, tiles[entity].confirmed);
      }, 900);
      return;
    }
    var wanted = tile.on ? 'off' : 'on';
    sendCommand(
      entity,
      { state: wanted },
      { state: wanted, brightness: tile.raw.brightness },
      { state: wanted },
      start
    );
  }

  /**
   * Goes back to the confirmed state when a command failed or Home Assistant never showed the change.
   * @param {number} id Command that is still waiting; anything else is ignored.
   */
  function giveUp(id) {
    var wait = pending[id];
    if (!wait) return;
    delete pending[id];
    if (tiles[wait.entity]) draw(wait.entity, tiles[wait.entity].confirmed);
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
      } else if (wait.match.states) {
        matched = wait.match.states.indexOf(state.state) !== -1;
      } else if (wait.match.state) {
        matched = wait.match.state === state.state;
      }
      if (!matched) return;
      delete pending[id];
      timeUntilPainted('tap_result', wait.start);
    });
    if (tiles[entity]) {
      tiles[entity].confirmed = state;
      draw(entity, state);
    }
  }

  /**
   * Attaches fast touch/mouse press feedback listeners to a button element.
   * @param {HTMLElement} target
   * @param {string} entity
   * @param {Function} onClick
   */
  function bindPress(target, entity, onClick) {
    function press(event) {
      if (event.type === 'mousedown' && tiles[entity].touched) return;
      tiles[entity].touched = eventTime(event);
      target.classList.add('is-down');
      timeUntilPainted('tap_feedback', tiles[entity].touched);
    }
    function release() { target.classList.remove('is-down'); }
    function cancel() { tiles[entity].touched = 0; release(); }
    target.addEventListener('touchstart', press);
    target.addEventListener('mousedown', press);
    target.addEventListener('touchend', release);
    target.addEventListener('mouseup', release);
    target.addEventListener('touchcancel', cancel);
    target.addEventListener('mouseleave', cancel);
    target.addEventListener('click', function (event) {
      event.stopPropagation();
      onClick();
    });
  }

  /**
   * Creates a small button for secondary controls inside a tile.
   * @param {string} label
   * @param {string} entity
   * @param {Function} onClick
   * @returns {HTMLButtonElement}
   */
  function makeControl(label, entity, onClick) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'ctrl';
    btn.textContent = label;
    bindPress(btn, entity, onClick);
    return btn;
  }

  /**
   * @param {Object} spec Tile from the layout.
   */
  function build(spec) {
    var kind = spec.type;
    var interactive = kind === 'light' || kind === 'switch' || kind === 'scene';
    var node = document.createElement(interactive ? 'button' : 'div');
    var header = document.createElement('div');
    var typeLabel = document.createElement('span');
    var name = document.createElement('span');
    var body = document.createElement('div');
    var state = document.createElement('span');
    var sub = document.createElement('span');
    var controls = [];

    if (interactive) node.type = 'button';
    node.className = 'tile tile-' + kind + (spec.span === 2 ? ' is-wide' : '');
    typeLabel.className = 'tile-type';
    typeLabel.textContent = kind;
    name.className = 'name';
    name.textContent = spec.name;
    state.className = 'state';
    sub.className = 'sub';

    header.appendChild(typeLabel);
    header.appendChild(name);
    body.appendChild(state);
    if (kind === 'climate') body.appendChild(sub);
    node.appendChild(header);
    node.appendChild(body);

    tiles[spec.entity] = {
      spec: spec,
      node: node,
      state: state,
      sub: sub,
      controls: controls,
      on: false,
      raw: { state: 'unavailable' },
      touched: 0,
      confirmed: { state: 'unavailable' }
    };

    if (interactive) {
      bindPress(node, spec.entity, function () { tap(spec.entity); });
    }

    if (kind === 'climate') {
      var step = typeof spec.step === 'number' ? spec.step : 0.5;
      var climateRow = document.createElement('div');
      climateRow.className = 'controls';
      var downBtn = makeControl('\u2212', spec.entity, function () {
        var tile = tiles[spec.entity];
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
      var upBtn = makeControl('+', spec.entity, function () {
        var tile = tiles[spec.entity];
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
    } else if (kind === 'cover') {
      var coverRow = document.createElement('div');
      coverRow.className = 'controls';
      var openBtn = makeControl('Open', spec.entity, function () {
        var start = tiles[spec.entity].touched || performance.now();
        tiles[spec.entity].touched = 0;
        sendCommand(spec.entity, { action: 'open_cover' }, { state: 'opening' }, { states: ['opening', 'open'] }, start);
      });
      var stopBtn = makeControl('Stop', spec.entity, function () {
        var start = tiles[spec.entity].touched || performance.now();
        tiles[spec.entity].touched = 0;
        sendCommand(spec.entity, { action: 'stop_cover' }, null, { onResult: true }, start);
      });
      var closeBtn = makeControl('Close', spec.entity, function () {
        var start = tiles[spec.entity].touched || performance.now();
        tiles[spec.entity].touched = 0;
        sendCommand(spec.entity, { action: 'close_cover' }, { state: 'closing' }, { states: ['closing', 'closed'] }, start);
      });
      controls.push(openBtn, stopBtn, closeBtn);
      coverRow.appendChild(openBtn);
      coverRow.appendChild(stopBtn);
      coverRow.appendChild(closeBtn);
      node.appendChild(coverRow);
    }

    list.appendChild(node);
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

  /**
   * Draws a welcome or preview payload.
   * @param {Object} data
   */
  function renderWelcome(data) {
    activeLayoutVersion = data.layout.version || 1;
    activePageVersion = data.page_version || '';
    if (data.settings) applyAppearance(data.settings);
    applyTheme(data.settings && data.settings.theme ? data.settings.theme : (data.theme ? data.theme.id : data.layout.theme));
    setStatus('connected');
    list.innerHTML = '';
    tiles = {};
    pending = {};
    data.layout.tiles.forEach(build);
    Object.keys(data.states).forEach(function (entity) {
      if (previewMode && !previewInteractive) {
        if (tiles[entity]) {
          tiles[entity].confirmed = data.states[entity];
          draw(entity, data.states[entity]);
        }
      } else {
        confirm(entity, data.states[entity]);
      }
    });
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
      applyAppearance(data.settings);
      if (data.settings.theme && ALLOWED_THEMES[data.settings.theme]) {
        themeOverride = null;
        if (window.history && window.history.replaceState) {
          window.history.replaceState(null, '', location.pathname);
        }
        applyTheme(data.settings.theme);
      }
      if (app && app.settings) app.settings(JSON.stringify(data.settings));
      updateShortcut(data.settings.shortcut_package);
    } else if (data.type === 'wake') {
      if (app && app.wake) app.wake();
    } else if (data.type === 'state') {
      confirm(data.entity, data.state);
    } else if (data.type === 'result') {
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
      if (stopped) return;
      if (loaded && disconnectedAt === 0) disconnectedAt = performance.now();
      setStatus('connecting');
      if (!message.textContent) say('Reconnecting to Home Assistant');
      Object.keys(tiles).forEach(function (entity) {
        setTileEnabled(tiles[entity], false);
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
        previewInteractive = event.data.interactive === true;
        themeOverride = null;
        renderWelcome(event.data);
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
