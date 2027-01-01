# Flyscreen: HA wall panel configured from your phone or desktop

**Rule:** the tablet only displays and gets tapped. After installing the app once, all setup happens in HA.

## Three parts
- **HA integration** (Python, installed through HACS): pairing, settings, live HA dashboard compiler, overlay/recipes, live data. Targets Home Assistant Container and Home Assistant OS: it needs no add-ons, so it should work on any supported install.
- **Panel page** (plain HTML/CSS/JS, no framework): draws a compiled dashboard in a theme, plus optional drop-in widgets. Served by the integration, so page updates need no tablet work.
- **Android app** (Kotlin, minSdk 23): full-screen WebView, screen sleep/wake, sensors, start on boot. Never replaces the launcher.

## Repository
One repository, because the integration and the apps share the pairing and data format in [protocol.md](protocol.md).

- `custom_components/flyscreen/`: the integration, with the panel page in `frontend/`.
- `apps/android/`: the Android app. Other apps would go beside it.
- `tests/` and `justfile`: `just test` and `just lint` run the same checks locally and in CI.
- Each release has one version and two files: a zip with only the integration, which HACS downloads, and the signed APK. The app and integration compare protocol versions, so the tablet only needs an update when that changes.

## Pairing
- Tablet shows a 6-digit code and its IP address. You enter both in HA on your phone.
- Where the network allows it, HA discovers the tablet and you only enter the code. Docker bridge networking usually blocks discovery, so entering the IP always stays available.
- Code expires after a few minutes, works once and has limited attempts.
- HA then gives the tablet its own key, which you can revoke. It is not an HA login: it only reaches the entities on that panel.

## Configured in HA
- **HA dashboard as the source of truth:** Flyscreen does not maintain a parallel dashboard designer. Each panel binds live to a Home Assistant dashboard (built with HA's own Sections visual editor or YAML: views/tabs, sections, headings, half/full `grid_options`, `visibility` conditions, `tap_action`, `confirmation`). Saving changes in HA recompiles and updates the tablet automatically on `lovelace_updated`. When no dashboard is bound yet, a first layout is filled in automatically from HA areas so a new panel is useful at once.
- **Thin overlay & shareable recipes:** an optional, git-reviewable YAML file on disk (`/config/flyscreen/<panel>.yaml`, plus optional custom CSS and widgets) layers wall-panel presentation over the HA dashboard without modifying HA's Storage config. `/config/flyscreen/` never stores tokens, pairing keys, or secrets (those stay in HA config entry storage). Rules match stable identifiers (panel defaults, section heading, entity ID, view path) so dragging and reordering cards in HA's visual editor never breaks them (`layout: chips`, `style: alert`, `sparkline`, `confirm_style: double_tap`, theme overrides). Sharing a recipe runs an export step that strips or replaces personal entity IDs, room names, and view paths with placeholders; imported custom CSS is treated as untrusted and validated server-side to reject external `url(...)` and `@import` rules (local assets or inline `data:` URIs only, keeping zero external dependencies).
- **File access:** anything a household adds (widget scripts, theme CSS, art) needs a login or a Home Assistant signed path; only the integration's own page files are open. Paired pages receive signed addresses over their keyed connection. This is a rule for future work too: household-made assets often carry names and show how a home works, so a new route serving them must require auth, and Flyscreen never writes them to `www/`, which Home Assistant serves to anyone.
<<<<<<< HEAD
- **Drop-in widgets (optional escape hatch):** for bespoke, app-like views (such as gamified chore boards with custom art and structured attribute parsing) that do not fit standard Lovelace cards, only an HA admin can install and enable plain JS/CSS files from `/config/flyscreen/widgets/` via a small `Flyscreen.registerWidget(...)` hook. Access is enforced server-side as the intersection of the panel's admin-configured allowlist and any widget declaration: a widget declaration can only narrow access, never widen it. Widget code must follow the same Android 6 WebView JS/CSS baseline as `panel.js`.
- **Settings page (admin-only):** one Flyscreen page in HA per household. A live preview at the tablet's real screen size and shape (taps work, and control real devices), the dashboard its pages come from, and tabs for **This page** (widget pages: added, filled in and removed by the form the widget declares), **Style** (theme, light or dark, decoration, holidays, animations) and **Device** (brightness, sleep, wake, shortcut, HA menu entry). Changes save as they are made. Code editors, recipes and **Troubleshooting** (the compiled layout YAML, matched overlay rules and skipped cards, so nothing behaves like a black box) sit behind the page's menu.
=======
- **Drop-in widgets (optional escape hatch):** for bespoke, app-like views (such as gamified chore boards with custom art and structured attribute parsing) that do not fit standard Lovelace cards, only an HA admin can install and enable plain JS/CSS files from `/config/flyscreen/widgets/` via a small `Flyscreen.registerWidget(...)` hook. Access is enforced server-side as the intersection of the panel's admin-configured allowlist and any widget declaration: a widget declaration can only narrow access, never widen it. Adding a widget page by form writes that panel allowlist: the admin is shown what the widget declares, and saving grants those services and entities plus the ones they tick. Later edits never add services. Widget code must follow the same Android 6 WebView JS/CSS baseline as `panel.js`.
- **Settings page (admin-only):** one Flyscreen page in HA per household. A live preview at the tablet's real screen size and shape (taps work, and control real devices), the dashboard its pages come from, and two tabs: **Style** (theme, light or dark, decoration, holidays, animations) and **Device** (brightness, sleep, wake, shortcut, HA menu entry). Changes save as they are made. Code editors, recipes and **Troubleshooting** (the compiled layout YAML, matched overlay rules and skipped cards, so nothing behaves like a black box) sit behind the page's menu.
>>>>>>> feat/widget-pages-api
- **Per-panel settings:** brightness, idle time, wake source (touch, proximity, any HA motion sensor), appearance (theme, color mode, season, effects, character), shortcut to another app on the tablet, return-to-panel time.
- HA also shows WebView version, memory and live sensor readings.

## How a screen's look is put together
What is on screen comes from the HA dashboard, adjusted by the overlay and widgets. How it looks comes from three layers, each on top of the one before:

| Layer | Answers | Examples | Applies to |
|---|---|---|---|
| **Theme** | What does the house look like? | `comic`, `minimal` | the whole panel |
| **Character** | Whose screen is this? | `ninja`, `dollhouse` | every screen on a panel, or one widget view |
| **Occasion** | What time of year is it? | xmas, a birthday | every view, by schedule |

- Any character works with any theme and any occasion.
- All three are plain files under `/config/flyscreen/`, editable in HA and through `ha-mcp` without code or SSH. Built-ins are examples to copy.
- Nothing about one household is built in: names, child IDs and which view gets which character live in the admin's own config.
- A **recipe** is a shareable export of the overlay and custom CSS. It is not a theme.

## Same panel as a dashboard in HA
- Each panel can optionally register as its own **full-bleed entry in HA's left sidebar** (custom title and icon, no editor chrome), working on desktop, phone browsers, and the HA Companion app using your normal HA login.
- **Auth and allowlist:** sidebar entries are admin-only by default (opt-in for non-admin HA users per panel). Commands from the sidebar run in the signed-in HA user's context **and** remain constrained by the panel's compiled allowlist—enforcing the intersection of the user's HA permissions and the panel allowlist so neither can bypass the other.
- Tablet, scaled preview, and HA sidebar dashboard all use the same compiled layout, page, and theme, so every change shows up everywhere with a common look and feel.
- **Responsive layout & Android 6 WebView baseline (Chrome 44):** on a phone, tiles reflow into a single column with a bottom view bar and HA's menu button; on tablet and desktop, sections wrap up to the view's `max_columns`. The scaled 1:1 tablet viewport check lives in the Flyscreen setup/preview page. All page and widget code targets the stock Android 6.0 WebView baseline (**Chrome 44**): flexbox (`flex-wrap`) with explicit margins and theme classes (no CSS Grid, no flex `gap`, no `position: sticky`, no unguarded CSS custom properties `var()`), and ES5 JS only (no ES modules, no optional chaining, no `fetch` assumptions), so newer browsers never rely on features the tablet cannot run.

## Measuring speed
- **Load:** time from opening the page to tiles on screen, then to live HA states.
- **Tap feedback:** time from touch to the tile visibly changing.
- **Tap result:** time from touch to HA confirming the new state.
- **Also:** slow frames, memory after hours of running, and reconnect time after a Wi-Fi drop.
- Starting targets on the tablet: tiles in 3 s, feedback in 100 ms, HA confirmation in 500 ms. Adjust after the first real run.
- Report the median and the slowest 5%, tagged with page version and theme, so slowdowns show up between versions.
- Results appear in HA for each panel, from step 1.
- A small standalone script takes the load and tap feedback timings, so any other dashboard page can be measured the same way.
- Layouts and themes are versioned JSON, so results can be tied to an exact design.
- Page timings miss touchscreen and display lag, so check a few taps with slow-motion phone video.

### Step 1 baseline
First real tablet run over Wi-Fi against local test Home Assistant (`just dev`) with a fake light (plain step 1 page, single tile):

| Metric | Result | Starting target |
| --- | --- | --- |
| Load | 714 ms | 3,000 ms |
| Tap feedback | 76 ms | 100 ms |
| Tap result | 157 ms | 500 ms |

- Measured inside the WebView only; real physical lights will increase tap result time.
- No proximity or ambient light sensors reported on the tablet, so step 3 wake should not rely on them.

## Build order
1. **One real light, end to end:** a basic Android client shows its code and IP address, you pair it in HA, and HA serves a plain page with one working light. Load, tap feedback and tap result times, WebView version and sensor readings appear in HA.
   - All the pairing protections above are included from the start: expiry, single use, limited attempts and a revocable key limited to that panel.
   - Test the page in the client on Android 6 from this step on.
   - After this, page and theme changes come from HA. Only client changes need a reinstall on the tablet.
   - The sensor readings show whether proximity is useful before wake is designed around it.
2. **Page and themes:** all first-release tiles (lights, switches, scenes, climate, sensors, covers), a comic theme, one contrasting theme, the remaining measurements and the standalone timing script. The layout is a hand-written file for now.
   - Compare looks and speed with an existing hand-built dashboard shown in the same client. Stop and rethink if it is slow.
3. **Wall-ready client:** real screen sleep and wake (no dim overlay or tap-to-wake), start on boot, app shortcut, recovery from crashes and Wi-Fi drops.
   - `FLAG_KEEP_SCREEN_ON` stays set while the panel is active (or permanently when idle timeout is `0`). When the idle timeout expires, Flyscreen clears `FLAG_KEEP_SCREEN_ON` so Android turns the screen off cleanly using its own timeout instead of showing a fake dim overlay. Because it relies on the system timeout, actual screen-off occurs after `idle_timeout` plus the tablet's configured display sleep timeout (so keep the system timeout short, not "never").
   - Once paired, the panel activity shows over the lock screen (`setShowWhenLocked` on API 27+, `FLAG_SHOW_WHEN_LOCKED` and `FLAG_DISMISS_KEYGUARD` on API 23–26) so waking from the power button or HA skips the swipe-to-unlock screen. These flags are cleared when returning to the pairing screen; on a device with a secure lock, the panel appears above the lock while access to the rest of the tablet stays locked.
   - Per-panel settings appear as ordinary controls on the tablet's device page in HA, so they can be changed from a phone before the editor exists.
   - Done when it has run on a real wall for a week with no manual restarts and has woken reliably.
4. **Setup and look in HA:** focuses on keeping the HTML layer as thin as possible over native Home Assistant dashboards (in-place DOM updates only — zero full-page re-renders, zero external CDN dependencies, no custom dashboard designer to maintain):
   - **4a — Discovery, auto layout & dashboard import (done):** Zeroconf LAN discovery (keeping manual IP entry for Docker bridge networks), automatic first layout from HA areas, and initial read-only Lovelace inspection.
   - **4b — Sidebar preview & dashboard bridge (done):** live scaled viewport preview and interactive HA dashboard bridge (the temporary tile-list editor from this step is removed in 4d in favor of editing directly in HA).
   - **4c — Appearance, seasons & lightweight effects (done):** per-panel HA settings for `color_mode` (`auto` from `sun.sun`, `light`, `dark`), `season` (`auto` by date, `off`, `xmas`, `easter`, `halloween`), and `effects` (`on`/`off` for GPU-friendly `transform`/`opacity` animations). Zero external image/font assets: seasonal flair uses tiny inline SVG data URIs.
   - **4d — Live HA Sections compiler & inspect view (done):** bind a panel live to an HA Lovelace dashboard (`views`, `sections`, `heading`, `grid_options`, `tap_action`, `confirmation`). State-based HA `visibility` conditions (`state`, `state_not`, `numeric_state`, `and`, `or`) evaluate server-side so hidden alerts never send traffic to the tablet; `screen` conditions evaluate client-side; `user` and unknown conditions fail closed (hidden) on anonymous wall tablets and are reported in Inspect. Auto-recompile on `lovelace_updated`, remove the built-in tile editor, and add a read-only **Inspect** view showing compiled YAML, matched rules, and skipped cards.
     - *Done when:* compiler unit tests cover Sections YAML fixtures, visibility condition transitions, allowlist extraction, and skipped-card reporting, and editing a bound HA dashboard updates the tablet automatically with the old tile editor removed.
   - **4e — Native HA sidebar dashboard & grouped view layout (done):** opt-in full-bleed sidebar entry per panel (admin-only by default; commands enforce the intersection of the signed-in HA user's permissions and the panel allowlist), responsive Chrome 44 flexbox layout (single column + bottom view bar + HA menu button on phone; multi-column up to `max_columns` on tablet/desktop), grouped sections, and bottom view navigation.
     - *Done when:* a multi-view HA Sections dashboard renders cleanly on Android 6 WebView, desktop, and the HA Companion app with matching look and feel, and tests verify sidebar auth/allowlist enforcement.
   - **4f — Fast wall-panel tile primitives (built-in defaults) (done):** double-tap safety confirm (default when a card sets HA `confirmation`), brightness slider popup, extra domains (`input_boolean`, `input_number`, `timer`, `binary_sensor`, `script`, plus read-only `camera` and `alarm_control_panel` status tiles), server-compiled Lovelace `tap_action` execution, and hourly/daily energy sparklines (default for sensor cards with `graph: line` or statistics).
     - *Done when:* all new domains, popups, and sparklines update in place within the tap-feedback and tap-result targets on Android 6, backed by backend service-allowlist and frontend tests.
   - **4g — Overlay YAML & shareable recipes/themes (done):** separate `/config/flyscreen/<panel>.yaml` overlay adding per-section/entity/view overrides over the 4f built-in defaults (`chips`, `alert`, `sparkline`, `confirm_style`), server-side validated local-only custom CSS (rejecting external `url()`/`@import`), and recipe export that strips or placeholders personal entity IDs, room names, and paths.
     - *Done when:* a real multi-section wall dashboard gets full overlay styling without modifying HA Storage config, and automated tests verify overlay matching, CSS sanitization, and privacy scrubbing on export.
   - **4h — Drop-in widget hook (done):** lightweight `Flyscreen.registerWidget(...)` contract for admin-installed ES5 JS/CSS views in `/config/flyscreen/widgets/`, with entity/service access granted in server-side panel config and strictly intersected server-side with any widget declaration.
     - *Done when:* a drop-in widget runs on Android 6 WebView within the Chrome 44 baseline, and tests confirm calls outside the server-side panel allowlist are rejected.
   - **4i — In-HA overlay/widget editing & admin HA services (`ha-mcp` ready) (done):** admin-only `Overlay` (YAML + custom CSS + recipe import) and `Widgets` (create/edit/delete) tabs inside the Flyscreen HA page, plus matching admin-only `flyscreen.*` Home Assistant services (`list_panels`, `bind_dashboard`, `get_overlay`, `set_overlay`, `list_widgets`, `get_widget`, `save_widget`, `delete_widget`, `inspect`, `export_recipe`) backed by `/config/flyscreen/` so all setup works inside HA or through `ha-mcp` without SSH or manual file uploads.
5. **Themes, characters, occasions & artwork platform:** makes built-in themes look finished out of the box, lets users author and share their own themes, characters and seasonal/personal occasions, and makes generating/uploading panel artwork effortless:
   - **5a — Core themes refresh & offline Lucide icons (done):** bundle a curated offline subset of ISC-licensed Lucide stroke SVG icons (mapped from Lovelace `icon:` and HA domains/device classes, theme-styled or hideable in CSS), switch core tile layouts to compact horizontal rows so dense dashboards fit cleanly on 1280×800 tablets, refine `comic` (ligne-claire ink lines, cream paper, section-border badges, soft dark outlines) and `minimal` core themes, and fix regex-literal handling in the Chrome 44 widget compatibility scanner.
   - **5b — Pluggable user themes (`/config/flyscreen/themes/`) (done):** allow admins and `ha-mcp` to inspect/duplicate built-in themes (`comic`, `minimal`) and install/edit custom themes (`<slug>.json` with `name`, optional `base` inheritance from `comic`/`minimal`/`none`, and optional `art_slots` declarations + `<slug>.css` validated for local-only & Chrome 44 safety), dynamically discovered across panel settings, overlay YAML, HA `select` entity, tablet drawer, and a **Themes** editor tab, plus admin-only `flyscreen.list_themes` / `get_theme` / `save_theme` / `delete_theme` services.
   - **5c — Widgets follow the theme (done):** themes style a small set of documented shared classes (card, heading, button and the like) that widgets use, so widget CSS keeps only layout and artwork. Shared classes rather than CSS variables, which the Chrome 44 baseline lacks. Occasion decorations (5e) must reach widget views through the same classes.
     - *Done when:* switching theme, including to a blank one, restyles a widget view without editing the widget; a blank theme leaves it plain and unstyled but usable.
   - **5d — Pluggable characters (`/config/flyscreen/characters/`) (done):** a character gives a panel, or one widget view, its identity (accent color, scene art, wording, rank names, celebrations) as installable files, edited in HA or through `ha-mcp` like themes. Widget config picks one with `character:`, which overrides the panel's character and takes over from a widget's own `theme:` setting so that "theme" means one thing. Widget config is still passed through untouched, so an existing widget that reads `theme:` keeps working until it switches over. Characters are data, CSS and artwork only, with no code: CSS gets the same validation as 5b themes (local-only, Chrome 44 safe), and a character grants no entity or service access beyond the panel's allowlist.
     - *Done when:* a new character can be added and assigned to a view without editing widget code.
   - **5e — Pluggable seasons & occasions (`/config/flyscreen/occasions/`) (done):** occasion CSS is deliberately not scoped: unlike a character, an occasion decorates the whole panel while it is active. make built-in seasons (`xmas`, `easter`, `halloween`) inspectable/overridable and let admins and `ha-mcp` create custom occasions (birthdays, anniversaries, school holidays, sports days) with `<slug>.json` (`name`, `priority`, `schedule` rules — annual date/range, Easter-relative, or HA entity/calendar state trigger — plus optional `art_slots`) and `<slug>.css` (Chrome 44 validated), dynamically listed in the HA `season` selector and preview bar, with an in-HA **Occasions** tab and `flyscreen.list_occasions` / `get_occasion` / `save_occasion` / `delete_occasion` services.
   - **5f — Managed artwork (`/config/flyscreen/art/`) & prompt packs (done):** raster-only (`/flyscreen/art/<pack>/<slot>.<ext>?v=<hash>`) storage served same-origin with live cache busting and server-supplied `art` availability maps in `welcome`, paired with declared `art_slots` prompts in themes/characters/occasions/widgets, an in-HA **Art** tab (copy prompt / copy all prompts + browser upload & resize), and `flyscreen.list_art` / `flyscreen.save_art` / `flyscreen.delete_art` services so humans or AI agents can generate and install artwork with zero SSH. Characters also declare pose slots (`cast-ready`, `cast-action`, `cast-victory`, `cast-sleep`, `flyby`) that widgets swap between; movement is CSS on still pictures, not sprite sheets, which image generators draw inconsistently. Prompts ask for a magenta backdrop, which the in-HA upload removes.
6. **Release:** HACS packaging, signed APK, short install guide. Test a clean install from start to finish.

Test against Home Assistant Container throughout.
