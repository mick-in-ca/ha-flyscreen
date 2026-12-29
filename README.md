# Flyscreen

A fast Home Assistant wall panel for old tablets, set up from your phone or desktop.

Early work: it can pair a panel and show one light. There is no Android app yet, so it is not ready to use. See the [design](docs/design.md) and the [protocol](docs/protocol.md) between panels and Home Assistant.

## Develop

You need [just](https://just.systems) and [mise](https://mise.jdx.dev). `mise install` gets the right versions of the rest.

```
just setup   # once
just test    # every fast test
just lint
just dev     # throwaway Home Assistant with fake lights at http://localhost:8123
```
