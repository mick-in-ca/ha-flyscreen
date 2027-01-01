# Example widget

`widgets/star-chart.*` is a chore list that follows the panel theme and takes a character.

1. In HA, create an `input_boolean` for each chore.
2. In the Flyscreen **Widgets** tab, create a widget named `star-chart` and paste in the three files.
3. Under **Settings → Devices & services → Flyscreen**, choose **Add widget page** on your tablet, pick Star chart and choose the chores.

   Or write the view yourself in the **Overlay** tab:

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

## Form settings

A widget's `.json` can declare `settings`, which Home Assistant draws as the **Add widget page** dialog. Each has a `key` (written into the view's `config`), a `label` and a `type`: `text`, `character`, `color`, `select` (with `options` of `value` and `label`) or `toggles` (entities to tick off, stored as `{entity, label}`). A page added this way is allowed the manifest's `services` and `entities`, plus any entity picked in a `toggles` field.
