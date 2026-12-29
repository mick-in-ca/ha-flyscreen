(function () {
  'use strict';

  var PROTOCOL = 1;
  var RETRY_MIN_MS = 1000;
  var RETRY_MAX_MS = 30000;
  var SILENCE_MS = 5000;
  var CONFIRM_MS = 5000;

  var app = window.FlyscreenApp;
  var list = document.getElementById('tiles');
  var message = document.getElementById('message');
  var tiles = {};
  var pending = {};
  var socket = null;
  var retry = RETRY_MIN_MS;
  var lastId = 0;
  var loaded = false;
  var stopped = false;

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
    if (!socket || socket.readyState !== 1) return false;
    socket.send(JSON.stringify(data));
    return true;
  }

  /**
   * Reports a timing once the changes made so far are on screen.
   * @param {string} kind load, tap_feedback or tap_result.
   * @param {number} start In ms since the page was opened.
   */
  function timeUntilPainted(kind, start) {
    requestAnimationFrame(function () {
      setTimeout(function () {
        send({ type: 'timing', kind: kind, ms: Math.max(0, performance.now() - start) });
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
   * @param {string} entity
   * @param {Object} state
   */
  function draw(entity, state) {
    var tile = tiles[entity];
    if (!tile) return;
    var on = state.state === 'on';
    tile.on = on;
    tile.node.classList.toggle('is-on', on);
    tile.node.setAttribute('aria-pressed', String(on));
    tile.node.disabled = !socket || socket.readyState !== 1 || (state.state !== 'on' && state.state !== 'off');
    tile.state.textContent = on && state.brightness ? state.brightness + '%' : state.state;
  }

  /**
   * Shows the wanted state at once and asks for it.
   * @param {string} entity
   */
  function tap(entity) {
    var tile = tiles[entity];
    var wanted = tile.on ? 'off' : 'on';
    var id = ++lastId;
    var start = tile.touched || performance.now();
    tile.touched = 0;
    if (!send({ type: 'set', id: id, entity: entity, state: wanted })) return;
    pending[id] = { entity: entity, state: wanted, start: start };
    draw(entity, { state: wanted });
    setTimeout(function () { giveUp(id); }, CONFIRM_MS);
  }

  /**
   * Goes back to the confirmed state when a tap failed or Home Assistant never showed the change.
   * @param {number} id Command that is still waiting; anything else is ignored.
   */
  function giveUp(id) {
    var wait = pending[id];
    if (!wait) return;
    delete pending[id];
    draw(wait.entity, tiles[wait.entity].confirmed);
  }

  /**
   * @param {string} entity
   * @param {Object} state As confirmed by Home Assistant.
   */
  function confirm(entity, state) {
    Object.keys(pending).forEach(function (id) {
      var wait = pending[id];
      if (wait.entity !== entity || wait.state !== state.state) return;
      delete pending[id];
      timeUntilPainted('tap_result', wait.start);
    });
    if (tiles[entity]) tiles[entity].confirmed = state;
    draw(entity, state);
  }

  /**
   * @param {Object} spec Tile from the layout.
   */
  function build(spec) {
    var node = document.createElement('button');
    var name = document.createElement('span');
    var state = document.createElement('span');
    node.type = 'button';
    node.className = 'tile';
    name.className = 'name';
    name.textContent = spec.name;
    state.className = 'state';
    node.appendChild(name);
    node.appendChild(state);

    // Android delays :active while it checks for a scroll, so the press is drawn on touch.
    function press(event) {
      if (event.type === 'mousedown' && tiles[spec.entity].touched) return;
      tiles[spec.entity].touched = eventTime(event);
      node.classList.add('is-down');
      timeUntilPainted('tap_feedback', tiles[spec.entity].touched);
    }
    function release() { node.classList.remove('is-down'); }
    function cancel() { tiles[spec.entity].touched = 0; release(); }
    node.addEventListener('touchstart', press);
    node.addEventListener('mousedown', press);
    node.addEventListener('touchend', release);
    node.addEventListener('mouseup', release);
    node.addEventListener('touchcancel', cancel);
    node.addEventListener('mouseleave', cancel);
    node.addEventListener('click', function () { tap(spec.entity); });

    tiles[spec.entity] = { node: node, state: state, on: false, touched: 0, confirmed: { state: 'unavailable' } };
    list.appendChild(node);
  }

  /** Sends the tablet's versions and sensor readings. The app calls this when a reading changes. */
  function sendDevice() {
    var device = JSON.parse(app.device());
    send({ type: 'device', info: device.info, readings: device.readings });
  }
  window.flyscreenDevice = sendDevice;

  /**
   * @param {Object} data Message from Home Assistant.
   */
  function receive(data) {
    if (data.type === 'welcome') {
      retry = RETRY_MIN_MS;
      list.innerHTML = '';
      tiles = {};
      pending = {};
      data.layout.tiles.forEach(build);
      Object.keys(data.states).forEach(function (entity) { confirm(entity, data.states[entity]); });
      say('');
      if (!loaded) timeUntilPainted('load', 0);
      loaded = true;
      sendDevice();
    } else if (data.type === 'state') {
      confirm(data.entity, data.state);
    } else if (data.type === 'result' && !data.ok) {
      giveUp(data.id);
    } else if (data.type === 'error' && data.error === 'unauthorized') {
      stopped = true;
      app.unpaired();
    } else if (data.type === 'error' && data.error === 'unsupported_protocol') {
      say('This app and Home Assistant do not match. Update the app on this tablet.');
    }
  }

  /** Connects, and keeps trying with growing pauses when the connection is lost. */
  function connect() {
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
      if (!message.textContent) say('Reconnecting to Home Assistant');
      Object.keys(tiles).forEach(function (entity) { tiles[entity].node.disabled = true; });
      setTimeout(connect, retry);
      retry = Math.min(retry * 2, RETRY_MAX_MS);
    };
  }

  if (app) connect();
  else say('Open this page in the Flyscreen app.');
})();
