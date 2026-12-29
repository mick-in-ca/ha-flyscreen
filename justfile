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

# Checks style and that the page only uses JavaScript old tablets understand.
lint:
    uv run --locked ruff check .
    uv run --locked ruff format --check .
    npx --no-install eslint .

# Fixes the style problems that can be fixed automatically.
fix:
    uv run --locked ruff check --fix .
    uv run --locked ruff format .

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
