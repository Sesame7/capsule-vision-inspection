# Product scope

## Boundaries

One Windows IPC handles local inspection, setup and production evidence for 30
or 36 channels. A 72-channel machine uses two independent 36-channel IPCs.
Equipment owns motion, safety interlocks, reject actuation and IPC synchronization.

Production uses Basler. Folder Replay supports engineering and testing. The
intended machine rotates each capsule in place across four triggers with
simultaneous upper and lower views. Validate identity, lighting, detection and
PLC consumption on equipment. Changing to one inspection per group requires
detection and timing evidence. [Inspection](architecture.md#inspection-and-results) · [Reporting modes](communication.md#plc-group-reporting)

The LAN observer is read-only. Remote control, arbitrary per-Recipe PLC addresses,
alarm acknowledgment and notifications, guaranteed image indexing and general
migration of obsolete schemas are outside scope.
[Capsule 3D research handoff and recovery](studies/capsule-3d-handoff.md)

## Open decisions

- **ViMo enablement.** The target is full-camera ViMo on every exposure. Saved
  Recipes can disable it. Decide how to handle those Recipes before enforcing
  the target. [Recipe format](configuration.md#recipe)
- **Table readability.** Representative values and readable column minima for
  each changed table still need agreement on the two workstation profiles.
  [UI design standard](ui-design-standard.md) · [Field profiles](field-ui-validation.md#native-screenshots-and-geometry)
