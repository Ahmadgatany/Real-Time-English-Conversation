const ACTIVE_OUTPUT_MODES = new Set(["incremental", "buffered", "legacy"]);

/** Use the server-reported active output path, never the requested setting. */
export function actualOutputTransportMode(sessionReady: { outputTransportMode?: unknown }): string {
  const mode = sessionReady.outputTransportMode;
  return typeof mode === "string" && ACTIVE_OUTPUT_MODES.has(mode) ? mode : "unknown";
}
