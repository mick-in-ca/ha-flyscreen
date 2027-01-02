/* Built-in page type: on/off items to tick, with a bar showing how many are done. */
(function () {
  function el(tag, className, text) {
    var node = document.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  window.Flyscreen.registerPageType('checklist', {
    mount: function (container, config, api) {
      var items = (config && config.items) || [];
      var card = el('div', 'checklist fs-card');
      var bar = el('span', 'fs-bar');
      var fill = el('span', 'fs-bar-fill');
      var refs = [];
      bar.appendChild(fill);
      card.appendChild(bar);
      items.forEach(function (item) {
        var button = el('button', 'checklist-item fs-btn', item.label || item.entity);
        button.type = 'button';
        button.disabled = !!api.readOnly;
        button.addEventListener('click', function () {
          var state = api.getState(item.entity);
          var done = !!state && state.state === 'on';
          api.call('input_boolean', done ? 'turn_off' : 'turn_on', { entity_id: item.entity });
        });
        refs.push({ entity: item.entity, button: button });
        card.appendChild(button);
      });
      if (!items.length) card.appendChild(el('div', 'fs-heading', 'Nothing to tick yet. Edit this page in Home Assistant.'));
      container.appendChild(card);
      api.list = { refs: refs, fill: fill };
    },
    update: function (states, config, api) {
      var list = api.list;
      var done = 0;
      if (!list) return;
      list.refs.forEach(function (ref) {
        var on = !!states[ref.entity] && states[ref.entity].state === 'on';
        if (on) done += 1;
        ref.button.className = 'checklist-item fs-btn' + (on ? ' is-on' : '');
        ref.button.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
      list.fill.style.width = (list.refs.length ? Math.round(100 * done / list.refs.length) : 0) + '%';
    }
  });
}());
