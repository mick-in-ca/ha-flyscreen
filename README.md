# Flyscreen

A fast Home Assistant wall panel for old tablets, set up from your phone or desktop.

The tablet only displays and gets tapped. After installing the app once, everything is set up in Home Assistant.

- Shows a Home Assistant dashboard you build with HA's own editor, restyled for a wall tablet.
- Runs on Android 6 and later.
- Themes, characters for kids' screens, seasonal decorations and your own artwork.
- Extra pages from **Add page**, such as the built-in checklist. Write your own page types for screens a dashboard cannot express (see the [example](examples/README.md)).

Early work: there are no releases yet, and the Android app is a test-only debug build.

## Install

You need Home Assistant 2026.10.0 or newer.

1. In HACS, open **⋮ → Custom repositories** and add `https://github.com/mick-in-ca/ha-flyscreen` as an **Integration**.
2. Download **Flyscreen**, then restart Home Assistant.

Without HACS, copy `custom_components/flyscreen` into your `config/custom_components/` folder and restart.

## Set up a tablet

1. Get the app: download `flyscreen-debug-apk` from the latest [Android run](https://github.com/mick-in-ca/ha-flyscreen/actions/workflows/android.yml) (needs a GitHub login, kept for 14 days), or from a checkout run `just serve-apk` and open the printed address on the tablet.
2. Install it. On Android 6, turn on **Settings → Security → Unknown sources** first. Each debug build is signed with a new key, so uninstall the old one before a newer one.
3. Open the app. It shows an IP address and a 6-digit code.
4. In Home Assistant, go to **Settings → Devices & services → Add integration → Flyscreen** and enter them.

The tablet and Home Assistant must reach each other on your local network (Home Assistant's port, usually 8123, and port 8126 on the tablet). To unpair, delete the panel's entry in Home Assistant.

## Develop

You need [just](https://just.systems) and [mise](https://mise.jdx.dev). `mise install` gets the right versions of the rest.

```
just setup          # once
just test           # every fast test
just lint
just dev            # throwaway Home Assistant with fake lights at http://localhost:8123
just test-android   # Android unit tests (needs Android SDK)
just build-android  # debug APK in apps/android/app/build/outputs/apk/debug/
```

### Without a tablet

A fake panel lets you work on screens with `just dev` and no hardware.

1. Run `just dev`, and in a second terminal `just fake-panel`.
2. At http://localhost:8123, go to **Settings → Devices & services → Add integration → Flyscreen**. Enter `127.0.0.1` and any six digits.
3. Stop the fake panel with Ctrl-C. It is only needed for pairing.
4. Open **Flyscreen** in the sidebar to preview the panel and pick its pages. Settings such as theme and brightness are on its device page; custom pages are added on the integration page, and its **Configure** button makes themes and characters.

The panel shows as disconnected, which is expected. For a second panel, run `just fake-panel dev-panel-0002`. A panel's ID also names its overlay and layout files in `dev/config/flyscreen/`. The fake panel answers on your own machine only, so it cannot pair with a Home Assistant elsewhere, including one in a container.

See the [design](docs/design.md) and the [protocol](docs/protocol.md) between panels and Home Assistant.

## Licence

[GPL-3.0](LICENSE). Bundled icons are from [Lucide](https://lucide.dev) (ISC and MIT).
