# Example widget

`widgets/star-chart.*` is a chore list that follows the panel theme and takes a character.

1. In HA, create an `input_boolean` for each chore.
2. In the Flyscreen **Widgets** tab, create a widget named `star-chart` and paste in the three files.
3. In the **Overlay** tab, add a view:

```yaml
widget_views:
  - path: kid
    title: My kid
    widget: star-chart
    config:
      name: Sky
      character: ninja
      items:
        - entity: input_boolean.make_bed
          label: Make bed
    allow:
      entities: [input_boolean.make_bed]
      services: [input_boolean.turn_on, input_boolean.turn_off]
```

`character:` takes `ninja`, `dollhouse`, or one you made in the **Characters** tab (copy a built-in to start).
