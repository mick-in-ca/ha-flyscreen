# Timing helper

`measure-dashboard.js` measures `load` and `tap_feedback` timings the exact same way Flyscreen does (`performance.now()` plus `requestAnimationFrame` + `setTimeout(0)`), so you can compare Flyscreen against any other Home Assistant dashboard in the same browser or WebView.

## Usage

1. Open the dashboard page you want to measure (e.g. via Chrome DevTools or remote WebView inspection).
2. Paste the contents of `tools/measure-dashboard.js` into the console and press Enter.
3. Tap several controls normally.
4. Run `flyscreenMeasure.report()` in the console to print median, slowest 5%, and sample counts.
