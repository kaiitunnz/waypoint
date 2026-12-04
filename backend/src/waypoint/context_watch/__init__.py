"""Backend-owned context watches (docs/context-watch.md).

A watch alerts a lead session when a watched session's context usage crosses
two thresholds and delivers the compaction pair (``/compact``, then a grounding
message) the lead asks for. The runtime service reacts to the watched session's
status and usage writes; nothing polls, and no code here branches on a backend
id.
"""
