# Flyscreen: HA wall panel configured from your phone or desktop

**Rule:** the tablet only displays and gets tapped. After installing the app once, all setup happens in HA.

## Three parts
- **HA integration** (Python, installed through HACS): pairing, settings, layout editor, live data. Targets Home Assistant Container and Home Assistant OS: it needs no add-ons, so it should work on any supported install.
- **Panel page** (plain HTML/CSS/JS, no framework): draws a layout in a theme. Served by the integration, so page updates need no tablet work.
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
- A "Flyscreen" sidebar page: choose rooms and entities, reorder tiles, pick a theme. Saving updates the tablet straight away.
- **Preview button:** shows unsaved changes at the tablet's real screen size and shape, scaled to fit, with live states. Taps do nothing in preview, so you can't switch a light by accident.
- First layout is filled in automatically from HA areas, so a new panel is useful at once.
- Per-panel settings: brightness, idle time, wake source (touch, proximity, any HA motion sensor), shortcut to another app on the tablet, return-to-panel time.
- HA also shows WebView version, memory and live sensor readings.

## Same panel as a dashboard in HA
- Each panel can also appear in the HA sidebar, on desktop and in the HA phone app, using your normal HA login.
- Tablet, preview and dashboard all use the same page, layout and theme, so a change shows up in all three.
- On a phone, tiles reflow to fit by default. A "match tablet" switch shows the exact wall layout, scaled down.
- The page only uses features the tablet's older WebView supports, so newer browsers don't show something the tablet can't.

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
4. **Setup and look in HA:** focuses on a curated, fast set of built-in elements (in-place DOM updates only — zero full-page re-renders, zero external CDN dependencies) and HA settings rather than asking users to bring custom HTML or wrestle a heavy card editor:
   - **4a — Discovery, auto layout & dashboard import:** Zeroconf LAN discovery (keeping manual IP entry for Docker bridge networks), automatic first layout from HA areas (spans all areas, saved to disk on first use when no layout file or explicit light is set so tile positions stay stable across restarts), and read-only import from an existing HA Lovelace dashboard (extracting supported domains and reporting skipped cards/entities).
   - **4b — Sidebar editor, unsaved preview & dashboard view:** live unsaved preview at the tablet's real viewport, Import / Auto-generate actions, and interactive HA dashboard view.
   - **4c — Appearance, seasons & lightweight effects:** per-panel HA settings for `color_mode` (`auto` from `sun.sun`, `light`, `dark`), `season` (`auto` by date, `off`, `xmas`, `easter`, `halloween`), and `effects` (`on`/`off` for GPU-friendly `transform`/`opacity` animations). Zero external image/font assets: seasonal flair uses tiny inline SVG data URIs.
   - **Next (4d):** core fast primitives from real wall-panel use — grouped sections, double-tap safety confirm, brightness slider popup, extra domains (`input_boolean`, `input_number`, `timer`, `binary_sensor`, `script`), optional "Needs attention" section, and hourly energy sparklines.
5. **Release:** HACS packaging, signed APK, short install guide. Test a clean install from start to finish.

Test against Home Assistant Container throughout.
