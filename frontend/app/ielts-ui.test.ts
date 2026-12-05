import { describe, expect, it } from "vitest";
import { buildIELTSSetup, formatIELTSTimer, getIELTSRecordAction, getIELTSStatus, toggleIELTSPartSelection } from "./ielts-ui";

describe("IELTS exam interface state", () => {
  it("labels the backend deadline by phase", () => {
    expect(formatIELTSTimer("PREPARATION", 59)).toBe("Preparation · 00:59 remaining");
    expect(formatIELTSTimer("LONG_TURN", 125)).toBe("Speaking · 02:05 remaining");
    expect(formatIELTSTimer("PART_1", 59)).toBeNull();
  });

  it("does not tell candidates to record while disconnected, waiting, or preparing", () => {
    expect(getIELTSRecordAction("PART_1", false, false, false, false)).toBe("Connecting…");
    expect(getIELTSRecordAction("PART_1", true, true, false, false)).toBe("Wait for the examiner");
    expect(getIELTSRecordAction("PREPARATION", true, false, false, false)).toBe("Not ready to record");
    expect(getIELTSRecordAction("PART_1", true, false, true, false)).toBe("Finish & respond");
  });

  it("shows playback, answer, and completion status without internal state names", () => {
    expect(getIELTSStatus("PART_1", true, true, false, false, "Examiner speaking...")).toBe("Examiner speaking…");
    expect(getIELTSStatus("PART_3", true, false, false, false, "Examiner listening")).toBe("Your turn to answer.");
    expect(getIELTSStatus("FINISHED", true, false, false, false, "Session completed")).toBe("Exam complete.");
    expect(getIELTSStatus("PART_1", true, false, false, false, "Examiner audio failed. Read the prompt, then respond.")).toContain("Read the prompt");
    expect(getIELTSStatus("PART_1", false, false, false, false, "Reconnecting…")).toBe("Reconnecting…");
  });

  it("keeps Full Mock in all three parts and only sends topics for selected Practice parts", () => {
    expect(buildIELTSSetup("full_mock", [2], { "1": "daily_life", "2": "learn_skill", "3": "learn_skill" }).parts).toEqual([1, 2, 3]);
    expect(buildIELTSSetup("practice", [3, 1], { "1": "home", "2": "learn_skill", "3": "useful_object" })).toEqual({
      mode: "practice",
      parts: [1, 3],
      topics: { "1": "home", "3": "useful_object" },
    });
  });

  it("keeps selected Practice parts in their configured order", () => {
    expect(toggleIELTSPartSelection([1, 3], 2)).toEqual([1, 2, 3]);
    expect(toggleIELTSPartSelection([1, 2, 3], 2)).toEqual([1, 3]);
  });
});
