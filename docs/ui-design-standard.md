# UI design standard

Design each screen so an operator can recognize its state, find the relevant
control and predict what it will do. Apply this standard to authorized changes
in Qt and the read-only Web observer. An approved redesign may replace conventions
from versions never formally deployed. For current behavior and permissions, see
[architecture](architecture.md#display-and-web), [configuration](configuration.md)
and [communication](communication.md).

## Visible text and actions

- First consider which words or controls can be removed while the operator can
  still understand and complete the task. Remove duplicate actions, redundant
  headings, defensive copy and instructions that repeat an obvious step. Keep
  consequences that affect a decision.
- Put an action beside its target. Use the same familiar icon for the same
  action. Refresh beside a list can use an icon alone. Keep a short visible
  label when the action, target, unit or state could be misunderstood.
  A register write needs a verb beside its address and value.

## State and feedback

- Show the state reported by the owner. Distinguish saved settings from active
  settings when they differ. Keep a product rejection, a technical error and a
  Production fault distinguishable.
- Tie feedback to the operation that produced it. On failure, say what failed,
  how it affects the task and what the operator can do next, if anything. Keep
  optional technical explanations in existing details or diagnostics available
  to that role.

## Layout and disclosure

- Give evidence and frequent actions enough room to read and use comfortably.
  Keep related controls together and use gaps to separate tasks. Frequently
  used cards can stay expanded when space permits. Reserve disclosure mainly
  for advanced settings, occasional actions and secondary detail.
- Reuse the [Qt style](../src/capsule_vision/ui/style.py) for spacing, touch
  targets, themed icons and interaction states. Size navigation and actions for
  the current language and reserve space for alternate action states. Mirror ordinary tabs, forms, tables, menus and navigation icons
  in the window’s reading direction. Keep the Inspect Batch card on the physical
  left and the Production player on the physical right in action order.
  Preserve camera positions, channels, exposure indicators,
  image axes and NG gallery geometry. When space is tight, wrap related controls
  together and keep labels with their values.
- Design for the two [workstation profiles](field-ui-validation.md#native-screenshots-and-geometry)
  with normal application fonts. Prefer native Qt layout and ordinary elision.
  Add custom sizing only for a demonstrated need on those profiles.

## Localization and accessibility

Use Qt's native text layout. Display technical fields and cells in LTR, and isolate
complete inline technical expressions in translated text. Keep editable values,
clipboard contents and evidence in their original form. Use the existing
catalog for complete phrases. Preserve stored names and identifiers. Give shortened captions and icon-only actions full localized
accessible names. Preserve touch and keyboard access, visible focus and
selection in both themes. Make decision-critical information available without
hover. When text is elided, retain the full value in its tooltip and accessible
text.
