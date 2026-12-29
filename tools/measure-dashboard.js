/* Standalone ES5 dashboard timing helper.
 * Measures load and tap_feedback times the same way Flyscreen does, so any
 * other Home Assistant dashboard can be compared side by side.
 */
(function () {
  'use strict';

  var samples = { load: [], tap_feedback: [] };
  var lastTouch = 0;

  function percentile(values, percent) {
    if (!values.length) return null;
    var sorted = values.slice().sort(function (a, b) { return a - b; });
    var idx = Math.max(0, Math.ceil(sorted.length * percent / 100) - 1);
    return Math.round(sorted[idx]);
  }

  function eventTime(event) {
    var now = performance.now();
    var time = event.timeStamp;
    if (time > 1e12 && performance.timing) time -= performance.timing.navigationStart;
    return time > 0 && time <= now && now - time < 5000 ? time : now;
  }

  function record(kind, start) {
    requestAnimationFrame(function () {
      setTimeout(function () {
        var ms = Math.max(0, performance.now() - start);
        samples[kind].push(ms);
        if (window.console && console.log) {
          console.log('[flyscreen-measure] ' + kind + ': ' + Math.round(ms) + ' ms');
        }
      }, 0);
    });
  }

  function onPress(event) {
    if (event.type === 'mousedown' && lastTouch) return;
    lastTouch = eventTime(event);
    var start = lastTouch;
    record('tap_feedback', start);
    if (event.type === 'mousedown') lastTouch = 0;
  }

  function clearTouch() { lastTouch = 0; }

  document.addEventListener('touchstart', onPress, true);
  document.addEventListener('mousedown', onPress, true);
  document.addEventListener('touchend', clearTouch, true);
  document.addEventListener('touchcancel', clearTouch, true);

  if (document.readyState === 'complete') {
    record('load', 0);
  } else {
    window.addEventListener('load', function () { record('load', 0); });
  }

  window.flyscreenMeasure = {
    samples: samples,
    report: function () {
      return {
        load_ms: {
          median: percentile(samples.load, 50),
          slowest_5_percent: percentile(samples.load, 95),
          samples: samples.load.length
        },
        tap_feedback_ms: {
          median: percentile(samples.tap_feedback, 50),
          slowest_5_percent: percentile(samples.tap_feedback, 95),
          samples: samples.tap_feedback.length
        }
      };
    },
    reset: function () {
      samples.load = [];
      samples.tap_feedback = [];
    }
  };
})();
