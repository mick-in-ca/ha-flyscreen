/*
 * Example page_type: a chore list that takes its look from the panel theme (fs-* classes)
 * and its identity from the view's character (api.character). A character's uploaded pose art
 * (cast-ready, cast-action, cast-victory, cast-sleep, flyby) shows when present (api.art).
 *
 * Page type config:
 *   name: Kid's display name
 *   character: a character ID, such as ninja or dollhouse
 *   items: [{ entity: input_boolean.make_bed, label: Make bed }]
 */
(function () {
  function word(api, key, fallback) {
    var words = api.character && api.character.words;
    return (words && Object.prototype.hasOwnProperty.call(words, key)) ? words[key] : fallback;
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function flyBy(src) {
    // One at a time: animationend never fires while the page is hidden, so old ones would pile up.
    var old = document.querySelector('.star-chart-fly');
    if (old) old.parentNode.removeChild(old);
    var img = el('img', 'star-chart-fly');
    img.src = src;
    img.alt = '';
    img.addEventListener('animationend', function () { img.parentNode.removeChild(img); });
    document.body.appendChild(img);
  }

  window.Flyscreen.registerPageType('star-chart', {
    mount: function (container, config, api) {
      var items = (config && config.items) || [];
      var card = el('div', 'star-chart fs-card');
      var title = word(api, 'title', '{name}').replace('{name}', (config && config.name) || '');
      var refs = [];
      var cheers = (api.character && api.character.celebrations) || ['Done!'];
      var cheer = el('div', 'star-chart-cheer fs-badge');
      card.appendChild(el('div', 'fs-title', title));
      card.appendChild(el('div', 'fs-heading', word(api, 'tasks', 'Today')));
      var bar = el('span', 'fs-bar');
      var fill = el('span', 'fs-bar-fill');
      bar.appendChild(fill);
      card.appendChild(bar);
      var pose = el('img', 'star-chart-pose');
      pose.alt = '';
      card.appendChild(pose);
      items.forEach(function (item) {
        var button = el('button', 'star-chart-item fs-btn', item.label || item.entity);
        button.type = 'button';
        button.disabled = !!api.readOnly;
        button.addEventListener('click', function () {
          var state = api.getState(item.entity);
          var done = !!state && state.state === 'on';
          if (!done) {
            cheer.textContent = cheers[Math.floor(Math.random() * cheers.length)];
            cheer.hidden = false;
            if (api.art && api.art.flyby) flyBy(api.art.flyby);
          }
          api.call('input_boolean', done ? 'turn_off' : 'turn_on', { entity_id: item.entity });
        });
        refs.push({ entity: item.entity, button: button });
        card.appendChild(button);
      });
      cheer.hidden = true;
      card.appendChild(cheer);
      container.appendChild(card);
      api.chart = { refs: refs, fill: fill, pose: pose };
    },
    update: function (states, config, api) {
      var chart = api.chart;
      var done = 0;
      if (!chart) return;
      chart.refs.forEach(function (ref) {
        var on = !!states[ref.entity] && states[ref.entity].state === 'on';
        if (on) done += 1;
        ref.button.className = 'star-chart-item fs-btn' + (on ? ' is-on' : '');
        ref.button.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
      chart.fill.style.width = (chart.refs.length ? Math.round(100 * done / chart.refs.length) : 0) + '%';
      var state = done ? 'action' : 'ready';
      if (chart.refs.length && done === chart.refs.length) state = new Date().getHours() >= 19 ? 'sleep' : 'victory';
      var src = (api.art || {})['cast-' + state];
      chart.pose.hidden = !src;
      // Reassigning the same address would make the old WebView reload the picture.
      if (src && chart.pose.getAttribute('src') !== src) chart.pose.setAttribute('src', src);
    }
  });
}());
