import { describe, expect, it } from "vitest";
import { canRecordIELTSAnswer, formatIELTSProgress } from "./ielts-progress";

describe("IELTS progress display", () => {
  it("shows Part 1 and the current question position", () => {
    expect(formatIELTSProgress("PART_1", { position: 2, count: 4 })).toEqual({
      partLabel: "Part 1",
      phaseLabel: "Interview questions",
      questionLabel: "Question 2 of 4",
    });
  });

  it("switches to the next exam phase without displaying a stale Part 1 counter", () => {
    expect(formatIELTSProgress("PART_2", null)).toEqual({
      partLabel: "Part 2",
      phaseLabel: "Cue card",
      questionLabel: null,
    });
    expect(formatIELTSProgress("PREPARATION", null).phaseLabel).toBe("Prepare your answer");
  });

  it("labels Part 3 as a discussion and shows its question position", () => {
    expect(formatIELTSProgress("PART_3", { position: 3, count: 4 })).toEqual({
      partLabel: "Part 3",
      phaseLabel: "Discussion",
      questionLabel: "Question 3 of 4",
    });
  });

  it("enables candidate recording only in answer phases after examiner playback", () => {
    expect(canRecordIELTSAnswer("PART_1", false)).toBe(true);
    expect(canRecordIELTSAnswer("LONG_TURN", false)).toBe(true);
    expect(canRecordIELTSAnswer("PREPARATION", false)).toBe(false);
    expect(canRecordIELTSAnswer("PART_3", true)).toBe(false);
    expect(canRecordIELTSAnswer("FINISHED", false)).toBe(false);
  });
});
