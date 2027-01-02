# Flyscreen protocol, version 1

What any panel app must do to work with the Home Assistant integration. All traffic is plain HTTP on the local network, so anyone who can record that network can read it, including the panel key while pairing. A panel key only reaches that panel's own entities.

## Pairing

An unpaired panel shows a 6-digit code and its IP address, and listens on TCP port 8126. Home Assistant sends:

```
POST /pair
{"protocol": 1, "code": "123456", "key": "<secret>", "urls": ["http://192.0.2.10:8123"], "port": 8123}
```

The panel must check the code before anything else, and then:

1. Try each of `urls`, then `http://<address the request came from>:<port>`, until `GET <url>/flyscreen/` answers 200.
2. Store the key and that address in private storage, and stop listening.
3. Answer `200 {"protocol": 1, "id": "<stable unique ID>", "name": "...", "model": "...", "app_version": "..."}`.

Refusals are `{"error": "<reason>"}`:

- `403 wrong_code`: the code is wrong or has expired
- `429 too_many_attempts`: the code was replaced after 5 wrong attempts
- `502 cannot_reach_ha`: no address worked; the code stays valid
- `400 unsupported_protocol`: the versions do not match
- `400 invalid_request`: malformed JSON or missing required fields

A code comes from a secure random source, lasts 5 minutes and works once. After expiry or 5 wrong attempts the panel shows a new one.

## Page

The app opens `<url>/flyscreen/` full screen and gives the page an object named `FlyscreenApp`:

- `key()` returns the panel key
- `unpaired()` is called when Home Assistant no longer accepts the key; the app forgets the key and shows a new code
- `device()` returns JSON: `{"info": {"app_version": "1.0", "webview": "44.0", "os_version": "6.0.1"}, "readings": {"proximity": {"name": "Proximity", "value": 5, "unit": "cm"}}}`
- `settings(json)` (optional) receives per-panel settings JSON from Home Assistant (`brightness`, `idle_timeout`, `shortcut_package`, `return_after`)
- `wake()` (optional) wakes the screen when Home Assistant triggers a wake
- `shortcutPackage()` / `openShortcut()` (optional) expose and launch the configured shortcut app, returning to Flyscreen after `return_after` seconds

The app calls `window.flyscreenDevice()` when a reading changes, and the page then reads `device()` again. The app must only offer this object to pages from the paired address.

## Live connection

The page opens a WebSocket at `/api/flyscreen/ws`. Every message is a JSON object with a `type`. The first must arrive within 10 seconds:

```
{"type": "hello", "protocol": 1, "key": "<secret>"}
```

Home Assistant answers with `welcome`, or with `error` and closes:

```
{"type": "welcome", "layout": {"version": 1, "theme": "comic", "tiles": [{"entity": "light.sofa", "type": "light", "name": "Sofa"}]},
 "theme": {"id": "comic", "name": "Comic", "version": 1},
 "settings": {"theme": "comic", "brightness": 80, "idle_timeout": 120, "wake_sensor": "", "shortcut_package": "", "return_after": 60},
 "page_version": "0.3.0",
 "states": {"light.sofa": {"state": "on", "brightness": 60, "dimmable": true}}}
{"type": "error", "error": "unauthorized"}
```

- `unauthorized`: the key was revoked. This is the only error that unpairs the panel.
- `not_ready`: the panel is known but not loaded, for example while Home Assistant starts. Try again.
- `unsupported_protocol`: the versions do not match. Show a message.

After that, Home Assistant sends:

- `{"type": "state", "entity": "light.sofa", "state": {"state": "off"}}` on every change
  - Supported tile types are `light`, `switch`, `scene`, `climate`, `sensor`, `cover`, `input_boolean`, `input_number`, `timer`, `binary_sensor`, `script`, `camera`, and `alarm_control_panel`; tile and view items may include `"confirm": true` when confirmation is required, optional `"style": "default" | "alert"` for high-contrast alert emphasis, optional compiled `"tap_action"` (for server-validated Lovelace `perform-action` / `call-service` calls), and `sensor` tiles may include `"sparkline": "hourly_line" | "daily_bars"`.
  - View groups may include optional presentation fields `"layout": "tiles" | "chips"` (rendering compact pill chips) and `"style": "default" | "alert"` (inherited by items without an explicit `style`). Home Assistant view badges compile to a `chips` group at the top of the view's first section.
  - `welcome` may include optional `"custom_css"` (non-empty string of server-side validated local-only CSS applied into `<style id="custom-css">`); omitting it clears any previously applied custom CSS.
  - `welcome` may include drop-in page type views inside `layout.views` (`{"path": "chores", "title": "Chores", "page_type": "chores", "config": {...}}`), optional `"page_type_states"` (mapping each allowlisted page type entity to JSON-safe, size-capped `{"state": "...", "attributes": {...}}`, up to 64 KB per entity and 256 KB total per `welcome` snapshot—excess snapshot entries fall back to `{"state": "...", "attributes": {}, "truncated": true}`), and optional `"page_type_css"` (server-side validated local-only CSS applied into `<style id="page-type-css">`, cleared when omitted).
  - State payloads include domain-specific fields when present: `light` (`brightness` 1–100, `dimmable`: `true` when brightness-capable even while off), `cover` (`position`), `climate` (`current_temperature`, `temperature`, `min_temp`, `max_temp`, `hvac_modes`), `sensor` (`unit`), `binary_sensor` (`device_class`), `scene`/`script` (`state`: `"ready"` unless `unavailable`/`unknown`), `input_number` (`value`, `min`, `max`, `step`, `unit`), and `timer` (`finishes_at`, `remaining`, `duration`).
- `{"type": "page_type_state", "entity": "sensor.chores", "state": {"state": "2", "attributes": {...}}}` when an allowlisted page type entity changes state (JSON-safe and size-capped, tracked separately from normal tile entities)
- `{"type": "trends", "trends": {"sensor.power": {"kind": "hourly_line", "values": [1.2, 1.5]}}}` when recorder sparkline trend data is refreshed (also included as optional `"trends"` in `welcome` when non-empty)
- `{"type": "settings", "settings": {...}}` when per-panel settings change in Home Assistant (`theme` applies immediately in the page; hardware settings take effect when the app implements optional `FlyscreenApp.settings(json)`)
- `{"type": "wake"}` when the configured wake motion sensor turns on or the wake button is pressed (forwarded to optional `FlyscreenApp.wake()`)
- `{"type": "result", "id": 1, "ok": false}` for each command

The page sends:

- `{"type": "set", "id": 1, "entity": "light.sofa", "state": "on"}` to switch a light, switch, or `input_boolean` `on` or `off`, or with `"action"` for typed tile commands (`turn_on` with optional `brightness_pct`, `turn_off`, `open_cover`, `close_cover`, `stop_cover`, `set_temperature` with `temperature`, `set_hvac_mode` with `hvac_mode`, `set_value` with numeric `value` for `input_number`, `start` and `cancel` for `timer`, or `tap_action` to run a tile's server-compiled Lovelace `perform-action` / `call-service` without accepting client-supplied service names or targets; `tap_action` targets are compiled server-side from the admin-managed dashboard and are not added to the panel's general `set` allowlist)
- `{"type": "page_type_call", "id": 2, "page_type": "chores", "domain": "input_boolean", "service": "turn_on", "data": {"entity_id": "input_boolean.chore_1"}}` to invoke an allowlisted service from an enabled drop-in page type. Home Assistant enforces the server-side intersection of the panel overlay `allow` list and any optional `<name>.json` page type manifest, rejects wildcards/indirect targets (`all`, `area_id`, `device_id`, `floor_id`, `label_id`, `target`), caps concurrent in-flight calls per connection, and replies with `{"type": "result", "id": 2, "ok": true|false}`.
- `{"type": "timing", "kind": "load", "ms": 850, "theme": "comic", "layout_version": 1}`, where `kind` is `load`, `tap_feedback`, `tap_result` or `reconnect` (`theme` and `layout_version` optional)
- `{"type": "metrics", "slow_frames": 2, "memory_mb": 14.5, "viewport": {"width": 1280, "height": 800}}` (all fields optional, at least one required)
- `{"type": "device", "info": {...}, "readings": {...}}` with the contents of `device()`

## Drop-in page types

An HA admin can install ES5 page type scripts and optional CSS/manifest files inside `/config/flyscreen/page_types/` (`<name>.js`, optional `<name>.css`, optional `<name>.json`) and enable them per panel in the overlay YAML under `custom_pages:`.

- `GET /flyscreen/page_types/<name>.js` serves validated page type JavaScript only when `<name>` is actively enabled on at least one loaded panel, returning `404` otherwise, with `Cache-Control: no-cache` and `X-Content-Type-Options: nosniff`. Like `/flyscreen/`, this route is unauthenticated and shared across panels on the HA instance, so page type JS must contain no personal data or secrets (keep per-panel settings in overlay `config` and live data in Home Assistant entities). The request needs a login or the signed address from `welcome.page_type_urls` (see File access).
- **Trust model:** only Home Assistant administrators can install and enable page type files under `/config/flyscreen/page_types/`. On paired tablets (no HA login), the server-side allowlist intersection strictly bounds what the page type can read and invoke. Inside HA's preview and sidebar iframes, the panel page runs same-origin with Home Assistant (like custom Lovelace cards), so page type JS is trusted admin-installed code in browser sessions and must not be installed from untrusted sources.
- Page type scripts must target the Android 6 WebView baseline (ES5 JS, Chrome 44 CSS) and register via `window.Flyscreen.registerPageType(name, { mount(container, config, api), update(states, config, api), unmount(container) })`.
- **Follow the theme:** style page types with the shared classes and keep page type CSS to layout and artwork. Hard-coded colors, borders and fonts in page type CSS do not change with the theme.

  | Class | Use | States |
  |---|---|---|
  | `fs-card` | panel that groups content | |
  | `fs-title` | the view's main title | |
  | `fs-heading` | section heading | |
  | `fs-btn` | anything tappable | `is-on`, `is-active`, `:disabled` |
  | `fs-badge` | short count or label | |
  | `fs-muted` | secondary text | |
  | `fs-bar` with a `fs-bar-fill` child | progress; set the fill's `width` | |

  A blank theme (`base: none`) leaves these plain but usable. A theme restyles them with `body.theme-<id> .fs-card` and so on.
- **Characters:** a view whose `config.character` names a character gets the class `character-<id>` on its container and `api.character` (`id`, `name`, and when set `accent`, `words`, `ranks`, `celebrations`; otherwise `null`). Take wording from `words` with your own fallbacks. Character CSS is served with the page type CSS, and every selector must start with `body .character-<id>` (body may carry classes), so it cannot restyle anything outside its view. Characters are `<id>.json` + `<id>.css` files in `/config/flyscreen/characters/`, managed in the **Characters** tab or by the `flyscreen.*_character` services. `examples/page_types/star-chart.js` shows both.
- **Occasions:** `welcome` and `settings` carry `season_css`, the CSS of the active occasion (empty when none), and the body has `season-<id>`. Occasions are `<id>.json` (`name`, `priority` 0-100, `schedule`, optional `art_slots`) plus `<id>.css` in `/config/flyscreen/occasions/`, managed in the **Occasions** tab or by the `flyscreen.*_occasion` services. A schedule rule is one of `{"type": "date", "start": "MM-DD", "end": "MM-DD"}` (may run over New Year), `{"type": "easter", "start": days, "end": days}` (relative to Easter Sunday) or `{"type": "entity", "entity_id": "calendar.holidays", "state": "on"}`. With season `auto`, the matching occasion with the highest priority wins. Saving a built-in ID (`xmas`, `easter`, `halloween`) overrides it until deleted. Occasion CSS is not scoped: it may restyle anything on the panel while the occasion is active.
- **Artwork:** images live in `/config/flyscreen/art/<pack>/<slot>.<png|jpg|webp>` (2 MB each), where `<pack>` is `theme-<id>`, `character-<id>`, `occasion-<id>` or `page-type-<name>`. They are served at `/flyscreen/art/<pack>/<slot>.<ext>?v=<hash>` (signed, see below). `welcome` carries `art` as `{pack: {slot: url}}`. Theme, character and occasion CSS refer to a slot with `url("art:<slot>")`; while the slot is empty that declaration is dropped, so put a fallback before it. Page types get their own and their character's images as `api.art`. Packs and page type manifests declare `art_slots` (`id`, `label`, `prompt`, optional `style_prefix`, `size`, `transparent`), which the **Art** tab and `flyscreen.list_art` / `save_art` / `delete_art` work from. Flyscreen does not generate images.
- **File access:** page type scripts, custom theme CSS and art need a Home Assistant login or a signed address (`authSig`, Home Assistant's signed paths). `welcome` carries `page_type_urls` (`{name: url}`), a `url` on each custom entry of `available_themes`, and signed art URLs. Page type code must not load household images or data from `/local/` (`/config/www/`), which is open to anyone; use art slots. A signature opens one file for up to 7 days and dies when Home Assistant restarts. Pages get new ones when they reconnect, and from a `welcome` pushed unprompted at 03:00 on days when an address has been renewed. A page that has been offline for more than 7 days may request an old address before it reconnects; Home Assistant counts that as a failed login, which matters only if `ip_ban_enabled` is on.
- `api` provides `getState(entityId)`, `call(domain, service, data[, callback])` (sends `page_type_call` on the tablet or interactive dashboard/sidebar; safe no-op in read-only preview), `onResult(fn)` (subscribes to `{id, ok}` command outcomes and returns an unsubscribe function), and `readOnly`.
