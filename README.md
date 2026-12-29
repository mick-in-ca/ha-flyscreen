# Flyscreen

A fast Home Assistant wall panel for old tablets, set up from your phone or desktop.

Early work: step 1 pairs an Android 6+ tablet with Home Assistant and shows one light. See the [design](docs/design.md) and the [protocol](docs/protocol.md) between panels and Home Assistant.

## Develop

You need [just](https://just.systems) and [mise](https://mise.jdx.dev). `mise install` gets the right versions of the rest.

```
just setup          # once
just test           # every fast test
just lint
just dev            # throwaway Home Assistant with fake lights at http://localhost:8123
just test-android   # Android unit tests (needs Android SDK)
just build-android  # debug APK in apps/android/app/build/outputs/apk/debug/
just serve-apk      # download latest CI debug APK and serve it over Wi-Fi
```

## Try on a tablet

You don't need the Android SDK or a USB cable:

1. On a trusted Wi-Fi network, run `just serve-apk` (needs `gh` signed in; defaults to the latest `main` build, or pass a run ID) and open the printed `http://<ip>:8000/app-debug.apk` URL on your tablet.
2. Tap the download to install (on Android 6, turn on **Settings → Security → Unknown sources**). Stop the server with `Ctrl-C`.
   - This is a test-only debug APK signed with a different key on each CI run, so uninstall the old copy before installing a newer one.
3. Run `just dev`, then on your computer or phone open `http://localhost:8123`, add **Flyscreen**, and enter the IP and 6-digit code shown on the tablet. Make sure your computer's firewall allows the tablet to reach port `8123`; if Home Assistant asks for its address, use `http://<ip>:8123`.
