# Example widget

`widgets/star-chart.*` is a chore list that follows the panel theme and takes a character.

1. In HA, create an `input_boolean` for each chore.
2. On the Flyscreen page, open **⋯ → Custom widgets** and create a widget named `star-chart` and paste in the three files.
3. Press **+ Add widget page** under the preview, pick Star chart, and tick the jobs.

   Or write the view yourself under **⋯ → Edit YAML and CSS**:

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

`character:` takes `ninja`, `dollhouse`, or one you made in **⋯ → Edit characters** (copy a built-in to start).

## Form settings

A widget's `.json` can declare `settings`, which the Flyscreen page draws as a form so the widget can be set up without YAML. Each has a `key` (written into the view's `config`), a `label` and a `type`: `text`, `character`, `color`, `select` (with `options` of `value` and `label`) or `toggles` (a list of `{entity, label}`). A page added by form is allowed the manifest's `services` and `entities`, plus any entity picked in a `toggles` list.
