# UI design standard

## Actions and feedback

Place actions beside their targets. Use project icons consistently and keep a
visible verb, target or unit when an icon alone is ambiguous. Show the state
reported by its owner. Distinguish saved settings, active settings, rejected
product, technical error and Production fault. On failure say what happened,
what it affects and what the operator can do.

## Layout

Use the shared Qt style for spacing, touch targets, icons and interaction states.
Give frequent tasks and inspection evidence room. Group related controls and wrap
whole groups. Keep secondary detail behind disclosure. [Qt style](../src/capsule_vision/ui/style.py)

Size ordinary controls from the active language’s shaped captions and reserve
space for alternate action states. Keep the five destinations on one navigation
row. Mirror navigation, forms and tables with the reading direction. Keep the
Inspect Batch card on the physical left and the player on the right in action
order. Preserve camera and channel order, exposure positions, image axes and NG
gallery geometry.

For Records, register watches and Recipe/Model tables, give each column enough
space for its header, representative values, padding and icons before sharing
extra width. Reflow or allow horizontal scrolling when the viewport is too small.
Use the two workstation profiles with normal application fonts. [Field profiles](field-ui-validation.md#native-screenshots-and-geometry)

## Localization and accessibility

Use the existing catalog for complete phrases and Qt’s native text layout.
Keep technical fields LTR and isolate inline technical expressions. Preserve
stored names, clipboard values and evidence. Give shortened or icon-only actions
localized accessible names. Keep decision-critical information visible and
provide full elided values in tooltips and accessible text. Preserve touch,
keyboard access, visible focus and selection in both themes. Update geometry
tests when an approved presentation change alters their contract.
