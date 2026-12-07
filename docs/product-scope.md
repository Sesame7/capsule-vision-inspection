# Product scope

## Boundaries

Capsule Vision Inspection covers local vision inspection, engineering setup
and production evidence on one Windows IPC. One IPC supports 30 or 36 channels.
A 72-channel machine uses two independent 36-channel IPCs. Mechanical control,
safety interlocks, reject actuation and synchronization between IPCs belong to
the equipment. Basler is the production source. Folder Replay supports
engineering and testing.

The intended hardware workflow inspects a capsule rotating in place across four
triggers. Its upper and lower images are simultaneous optical views. Stable
physical identity, lighting, detection accuracy and the PLC’s consumption of
results require equipment validation. Per-Cycle and single-Cycle reporting
remain supported. Changing to once-per-group inspection would require measured
detection and timing evidence. [Inspection](architecture.md#inspection-and-results) · [PLC attribution](communication.md#plc-group-reporting)

Keep the five workspaces, local multilingual operation, engineering access to
Models and reference images, manual reports and portable review. Web observation
is read-only on a trusted LAN. Remote production control, arbitrary per-Recipe
PLC address programming, alarm acknowledgment or notification systems, guaranteed
image indexing and general migration of obsolete development schemas are outside
the product boundary. The capsule 3D study remains available for research.
[Research handoff and recovery](studies/capsule-3d-handoff.md)

## Open decisions

- **ViMo enablement.** The target is full-camera ViMo on every exposure. Saved
  Recipes can disable it. Decide how to handle those Recipes before enforcing
  the target. [Recipe format](configuration.md#recipe)
- **Table readability.** Representative values and readable column minima for
  each changed table still need agreement on the two workstation profiles.
  [UI design standard](ui-design-standard.md) · [Field profiles](field-ui-validation.md#native-screenshots-and-geometry)
