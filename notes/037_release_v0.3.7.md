# linux-idmap 0.3.7

Identity probes allow cold Docker commands up to 15 seconds within the existing
30-second acquisition deadline. Retirement keeps its 15-second deadline and
5-second command cap, preserving time to confirm removal after a lost reply.

The new `Bounds.cleanup_command_seconds` policy is independent of acquisition
latency and still respects a stricter `command_seconds` value. Existing
positional bounds arguments retain their meaning. Identity, cancellation,
resource-confinement and confirmed-retirement requirements remain intact.

A regression exercises delayed creation and a lost removal acknowledgement,
requiring post-removal inspection and engine confirmation before releasing maps.
