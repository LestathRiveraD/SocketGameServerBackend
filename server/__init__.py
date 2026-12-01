"""Sketchmon game server: python-socketio over ASGI (served by uvicorn).

Spec: docs/SPEC.md in the sketchmon repo, sections 2, 5 and 6. The client/server contract lives in
that repo's packages/shared (types.ts, events.ts, rules.ts); contract/rules.json is exported from it.
"""
