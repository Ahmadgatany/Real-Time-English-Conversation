# Shared code status

The `shared/` directory currently contains documentation placeholders only. Frontend/backend API models and the realtime WebSocket protocol are implemented in their owning application directories; no shared package, generated client, or common contract module is wired into either build.

If a cross-application contract is added later, keep it framework-neutral and update both consumers and their checks in the same change. Current setup and runtime details are in the root README.
