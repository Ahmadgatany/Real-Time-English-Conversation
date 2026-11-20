import { describe, expect, it } from "vitest";
import { MAX_RECONNECT_ATTEMPTS, reconnectDelay } from "./reconnect-policy";

describe("WebSocket reconnect policy", () => {
  it("uses exponential delays and caps the wait", () => {
    expect([1, 2, 3, 4, 5, 6].map(reconnectDelay)).toEqual([500, 1000, 2000, 4000, 8000, 8000]);
  });

  it("bounds automatic retries", () => {
    expect(MAX_RECONNECT_ATTEMPTS).toBe(5);
    expect(() => reconnectDelay(0)).toThrow("positive integer");
  });
});
