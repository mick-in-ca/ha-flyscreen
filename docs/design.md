# Flyscreen: HA wall panel configured from your phone or desktop

**Rule:** the tablet only displays and gets tapped. After installing the app once, all setup happens in HA.

## Three parts
- **HA integration** (Python, installed through HACS): pairing, settings, layout editor, live data. Targets Home Assistant Container and Home Assistant OS: it needs no add-ons, so it should work on any supported install.
- **Panel page** (plain HTML/CSS/JS, no framework): draws a layout in a theme. Served by the integration, so page updates need no tablet work.
- **Android app** (Kotlin, minSdk 23): full-screen WebView, screen dimming and wake, sensors, start on boot. Never replaces the launcher.

## Pairing
- Tablet shows a 6-digit code and its IP address. HA discovers it, and you type the code into HA on your phone.
- If discovery is blocked, which is common with Docker bridge networking, you enter the tablet's IP in HA instead.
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
- In step 1, results go to a small local test server. From step 2 they appear in HA for each panel.
- A small standalone script takes the load and tap feedback timings, so any other dashboard page can be measured the same way.
- Layouts and themes are versioned JSON, so results can be tied to an exact design.
- Page timings miss touchscreen and display lag, so check a few taps with slow-motion phone video.

## Build order
1. **Client and page together:** a basic Android client that shows the page full screen, with sample data. The page has the renderer, a comic theme, one contrasting theme and the load, tap feedback and slow-frame measurements.
   - All tablet testing happens in the client, on Android 6. Compare looks and speed with an existing hand-built dashboard shown in the same client. Stop and rethink if it is slow.
2. **Integration and pairing:** pairing from HA, layout storage, live states and taps, automatic first layout, sidebar editor, preview, HA dashboard view, and the remaining measurements. Test against Home Assistant Container.
3. **Finish the client:** dim and wake (the waking touch never presses a tile), sensors, start on boot, app shortcut, recovery from crashes and Wi-Fi drops.
4. **Release:** HACS packaging, signed APK, short install guide. Test a clean install from start to finish.
