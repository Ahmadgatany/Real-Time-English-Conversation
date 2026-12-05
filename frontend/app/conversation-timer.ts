export const MAX_GENERAL_SESSION_SECONDS = 20 * 60;

export function parseUtcTimestamp(value: string): number {
  const hasTimezone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value);
  const normalized = value.includes("T") ? value : value.replace(" ", "T");
  return Date.parse(hasTimezone ? normalized : `${normalized}Z`);
}

export function elapsedSeconds(startedAtMs: number, nowMs = Date.now()): number {
  if (!Number.isFinite(startedAtMs) || !Number.isFinite(nowMs)) return 0;
  const elapsed = Math.max(0, Math.floor((nowMs - startedAtMs) / 1000));
  return Math.min(MAX_GENERAL_SESSION_SECONDS, elapsed);
}

export function formatElapsedTime(seconds: number): string {
  const safeSeconds = Math.min(MAX_GENERAL_SESSION_SECONDS, Math.max(0, Math.floor(seconds)));
  const minutes = Math.floor(safeSeconds / 60).toString().padStart(2, "0");
  const remainder = (safeSeconds % 60).toString().padStart(2, "0");
  return `${minutes}:${remainder}`;
}
