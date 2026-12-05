import { describe, expect, it } from "vitest";
import { formatIELTSBand, formatIELTSParts, ieltsReportPdfFilename, requestIELTSReportPdfDownload } from "./ielts-report";

describe("IELTS report labels", () => {
  it("formats valid estimated bands and makes missing evidence explicit", () => {
    expect(formatIELTSBand(6.5)).toBe("6.5");
    expect(formatIELTSBand(null)).toBe("Unavailable");
    expect(formatIELTSBand(9.5)).toBe("Unavailable");
  });

  it("labels only valid selected practice parts", () => {
    expect(formatIELTSParts([2])).toBe("Part 2");
    expect(formatIELTSParts([1, 3])).toBe("Part 1, Part 3");
  });

  it("creates the requested dated PDF filename and restores the page title after printing", () => {
    const view = new EventTarget();
    const documentRef = { title: "IELTS exam report", defaultView: view as unknown as Document["defaultView"] };
    const print = () => undefined;
    const filename = requestIELTSReportPdfDownload(print, documentRef, new Date(2026, 0, 9));
    expect(filename).toBe("IELTS-Exam-Report-2026-01-09.pdf");
    expect(documentRef.title).toBe("IELTS-Exam-Report-2026-01-09");
    view.dispatchEvent(new Event("afterprint"));
    expect(documentRef.title).toBe("IELTS exam report");
    expect(ieltsReportPdfFilename(new Date(2026, 11, 5))).toBe("IELTS-Exam-Report-2026-12-05.pdf");
  });

  it("restores the page title and surfaces print failures", () => {
    const documentRef = { title: "Original title", defaultView: null } as unknown as Pick<Document, "title" | "defaultView">;
    expect(() => requestIELTSReportPdfDownload(() => { throw new Error("blocked"); }, documentRef, new Date(2026, 0, 9))).toThrow("blocked");
    expect(documentRef.title).toBe("Original title");
  });
});
