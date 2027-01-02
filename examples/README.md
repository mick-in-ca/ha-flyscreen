# Example page type

A plain **Checklist** page type is built in: choose **Add page** and tick your items. Star chart is a fancier one to copy and change.

`page_types/star-chart.*` is a chore list that follows the panel theme and takes a character.

1. In HA, create an `input_boolean` for each chore.
2. Under ⋯ → **Custom page types** on the Flyscreen page, create a page type named `star-chart` and paste in the three files.
3. Open **Flyscreen** in the sidebar, choose **Add page**, pick Star chart and choose the chores.

   Or write the view yourself under ⋯ → **Edit YAML and CSS**:

```yaml
custom_pages:
  - path: kid
    title: My kid
    page_type: star-chart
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

`character:` takes `ninja`, `dollhouse`, or one you made under ⋯ → **Edit characters** (copy a built-in to start).

## Form settings

A page type's `.json` can declare `settings`, which the Flyscreen page draws as the **Add page** form. Each has a `key` (written into the view's `config`), a `label` and a `type`: `text`, `character`, `color`, `select` (with `options` of `value` and `label`) or `toggles` (entities to tick off, stored as `{entity, label}`). A page added this way is allowed the manifest's `services` and `entities`, plus any entity picked in a `toggles` field.
