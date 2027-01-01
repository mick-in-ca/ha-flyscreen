ha_version := "2026.12.4"

# Lists the commands.
default:
    @just --list

# Installs everything the tests need. Run once, and again when a lock file changes.
setup:
    uv sync --locked
    npm ci

# Runs every fast test.
test: test-page test-ha

# Tests the Home Assistant integration. Extra words go to pytest: `just test-ha -k pairing`.
test-ha *args:
    uv run --locked pytest -q {{args}}

# Tests the panel page.
test-page:
    node --test tests/page/*.test.js

# Tests the Android app's Kotlin code (needs Android SDK).
test-android:
    cd apps/android && ./gradlew --no-daemon testDebugUnitTest

# Builds the debug Android APK (needs Android SDK).
build-android:
    cd apps/android && ./gradlew --no-daemon lintDebug assembleDebug

# Downloads the latest main-branch test-only debug APK and serves it on your trusted Wi-Fi. Needs `gh`.
serve-apk run_id="" port="8000":
    #!/usr/bin/env bash
    set -euo pipefail
    id={{quote(run_id)}}
    port={{quote(port)}}
    if [ -z "$id" ]; then
        id="$(gh run list --workflow android.yml --branch main --status success --limit 1 --json databaseId --jq '.[0].databaseId')"
    fi
    if [ -z "$id" ] || [ "$id" = "null" ]; then
        echo "No successful main Android build found. Pass a run ID or run the Android workflow first." >&2
        exit 1
    fi
    dir="$(mktemp -d)"
    trap 'rm -rf "$dir"' EXIT
    if ! gh run download "$id" --name flyscreen-debug-apk --dir "$dir"; then
        echo "Could not download flyscreen-debug-apk from run $id (artifacts expire after 14 days)." >&2
        exit 1
    fi
    ip="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || hostname -I 2>/dev/null | awk '{print $1}' || true)"
    ip="${ip:-<your-ip>}"
    echo "Open on your tablet (trusted Wi-Fi only): http://${ip}:${port}/app-debug.apk (Ctrl-C to stop)"
    # Prefer macOS system python3 when Command Line Tools are installed so the firewall allows LAN connections.
    py=python3
    if [ "$(uname -s)" = "Darwin" ] && xcode-select -p >/dev/null 2>&1 && [ -x /usr/bin/python3 ]; then
        py=/usr/bin/python3
    fi
    "$py" -m http.server "$port" --bind 0.0.0.0 --directory "$dir"

# Checks style and that the page only uses JavaScript old tablets understand.
lint:
    uv run --locked ruff check .
    uv run --locked ruff format --check .
    npx --no-install eslint .

# Fixes the style problems that can be fixed automatically.
fix:
    uv run --locked ruff check --fix .
    uv run --locked ruff format .

# Pairs with `just dev` in place of a tablet. A different ID gives another panel.
fake-panel id="":
    uv run --locked python tools/fake_panel.py {{quote(id)}}

# Starts a throwaway Home Assistant with fake lights on port 8123, using the integration from this folder. Ctrl-C stops it; its data stays in dev/config.
dev:
    #!/usr/bin/env bash
    set -euo pipefail
    export VIRTUAL_ENV="$PWD/dev/.venv"
    [ -d "$VIRTUAL_ENV" ] || uv venv --quiet "$VIRTUAL_ENV"
    uv pip install --quiet homeassistant=={{ha_version}}
    mkdir -p dev/config/custom_components
    ln -sfn ../../../custom_components/flyscreen dev/config/custom_components/flyscreen
    PATH="$VIRTUAL_ENV/bin:$PATH" exec "$VIRTUAL_ENV/bin/hass" --config dev/config
