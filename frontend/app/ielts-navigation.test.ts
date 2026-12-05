import { describe, expect, it } from "vitest";
import { getIELTSHistoryAction, getIELTSHistoryViewState, getIELTSSessionDestination } from "./ielts-navigation";

describe("IELTS navigation", () => {
  it("routes completed Full Mock and selected-part Practice to the saved report", () => {
    expect(getIELTSSessionDestination("ielts", true)).toBe("report");
  });

  it("keeps coach practice and general conversation on their existing destinations", () => {
    expect(getIELTSSessionDestination("practice", true)).toBe("evaluation");
    expect(getIELTSSessionDestination("general", true)).toBe("history");
  });

  it("opens reports for ended attempts and resumes only active exams", () => {
    expect(getIELTSHistoryAction("active")).toBe("resume");
    expect(getIELTSHistoryAction("completed")).toBe("report");
    expect(getIELTSHistoryAction("incomplete")).toBe("report");
  });

  it("distinguishes history loading, error, empty, and ready states", () => {
    expect(getIELTSHistoryViewState(true, "", 0)).toBe("loading");
    expect(getIELTSHistoryViewState(false, "Could not load", 0)).toBe("error");
    expect(getIELTSHistoryViewState(false, "", 0)).toBe("empty");
    expect(getIELTSHistoryViewState(false, "", 2)).toBe("ready");
  });
});
