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
```
