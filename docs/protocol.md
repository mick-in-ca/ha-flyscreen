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

The app calls `window.flyscreenDevice()` when a reading changes, and the page then reads `device()` again. The app must only offer this object to pages from the paired address.

## Live connection

The page opens a WebSocket at `/api/flyscreen/ws`. Every message is a JSON object with a `type`. The first must arrive within 10 seconds:

```
{"type": "hello", "protocol": 1, "key": "<secret>"}
```

Home Assistant answers with `welcome`, or with `error` and closes:

```
{"type": "welcome", "layout": {"version": 1, "tiles": [{"entity": "light.sofa", "type": "light", "name": "Sofa"}]},
 "states": {"light.sofa": {"state": "on", "brightness": 60}}}
{"type": "error", "error": "unauthorized"}
```

- `unauthorized`: the key was revoked. This is the only error that unpairs the panel.
- `not_ready`: the panel is known but not loaded, for example while Home Assistant starts. Try again.
- `unsupported_protocol`: the versions do not match. Show a message.

After that, Home Assistant sends:

- `{"type": "state", "entity": "light.sofa", "state": {"state": "off"}}` on every change
- `{"type": "result", "id": 1, "ok": false}` for each command

The page sends:

- `{"type": "set", "id": 1, "entity": "light.sofa", "state": "on"}` to switch an entity `on` or `off`
- `{"type": "timing", "kind": "load", "ms": 850}`, where `kind` is `load`, `tap_feedback` or `tap_result`
- `{"type": "device", "info": {...}, "readings": {...}}` with the contents of `device()`
