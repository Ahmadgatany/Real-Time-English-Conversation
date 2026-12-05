import { describe, expect, it } from "vitest";
import { elapsedSeconds, formatElapsedTime, MAX_GENERAL_SESSION_SECONDS, parseUtcTimestamp } from "./conversation-timer";

describe("General Conversation elapsed timer", () => {
  it("starts at zero and counts up from the persisted start time", () => {
    const startedAt = 1_000_000;
    expect(elapsedSeconds(startedAt, startedAt)).toBe(0);
    expect(elapsedSeconds(startedAt, startedAt + 61_000)).toBe(61);
  });

  it("catches up after delayed background timer updates and caps at twenty minutes", () => {
    const startedAt = 1_000_000;
    expect(elapsedSeconds(startedAt, startedAt + 19 * 60_000 + 59_000)).toBe(1199);
    expect(elapsedSeconds(startedAt, startedAt + 21 * 60_000)).toBe(MAX_GENERAL_SESSION_SECONDS);
    expect(formatElapsedTime(elapsedSeconds(startedAt, startedAt + 21 * 60_000))).toBe("20:00");
  });

  it("does not report negative time when the client clock precedes the start", () => {
    expect(elapsedSeconds(2_000, 1_000)).toBe(0);
  });

  it("interprets timezone-less backend timestamps as UTC", () => {
    expect(parseUtcTimestamp("2026-12-03T19:00:00")).toBe(Date.UTC(2026, 11, 3, 19));
    expect(parseUtcTimestamp("2026-12-03T19:00:00+02:00")).toBe(Date.UTC(2026, 11, 3, 17));
  });
});
