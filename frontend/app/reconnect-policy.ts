export const MAX_RECONNECT_ATTEMPTS = 5;

/** Delay before retry number `attempt` (1-based), capped to keep outages bounded. */
export function reconnectDelay(attempt: number): number {
  if (!Number.isInteger(attempt) || attempt < 1) throw new RangeError("attempt must be a positive integer");
  return Math.min(8000, 500 * 2 ** (attempt - 1));
}
