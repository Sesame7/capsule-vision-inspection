# UI design standard

## Actions and feedback

Place actions beside their targets. Use project icons and label ambiguous
actions or units. Show the owner's actual state. Distinguish saved from active
settings and rejection from technical error or Production fault. Explain what
failed, its impact and the operator's next step.

## Layout

Use the [Qt style](../src/capsule_vision/ui/style.py) for spacing, touch targets,
icons and states. Prioritize frequent tasks and evidence. Wrap related controls
as a group and disclose secondary detail on demand.

Show shared setup guidance once. Keep independent warnings visible and
preserve their details when a higher-priority message takes the status bar.
Keep the status fields steady when the final message and its separator hide.
Reserve the Batch details area while browsing rows and collapse it for an
empty list.

Size ordinary controls from the active language’s shaped captions and reserve
space for alternate action states. Keep the five destinations on one navigation
row. Mirror navigation, forms and tables with the reading direction. Keep the
Inspect Batch card on the physical left and the player on the right in action
order. Preserve camera and channel order, exposure positions, image axes and NG
gallery geometry.

Size Records, register watch and Recipe/Model columns for headers, representative
values, padding and icons before distributing extra width. Reflow or scroll
horizontally on narrow screens. Check both [field profiles](field-ui-validation.md#native-screenshots-and-geometry)
at normal fonts.

## Localization and accessibility

Use the existing catalog for complete phrases and Qt’s native text layout.
Keep technical fields LTR and isolate inline technical expressions. Preserve
stored names, clipboard values and evidence. Give shortened or icon-only actions
localized accessible names. Keep decision-critical information visible and
provide full elided values in tooltips and accessible text. Preserve touch,
keyboard access, visible focus and selection in both themes. Update geometry
tests when an approved presentation change alters their contract.
