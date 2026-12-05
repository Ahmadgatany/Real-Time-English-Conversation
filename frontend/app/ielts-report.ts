export function formatIELTSBand(score: number | null | undefined): string {
  if (score == null || !Number.isFinite(score) || score < 0 || score > 9 || score * 2 !== Math.round(score * 2)) {
    return "Unavailable";
  }
  return score.toFixed(1);
}

export function formatIELTSParts(parts: number[]): string {
  return parts.filter((part) => part === 1 || part === 2 || part === 3).map((part) => `Part ${part}`).join(", ");
}

export function ieltsReportPdfFilename(date: Date): string {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `IELTS-Exam-Report-${year}-${month}-${day}.pdf`;
}

export function requestIELTSReportPdfDownload(
  print: () => void,
  documentRef: Pick<Document, "title" | "defaultView">,
  date = new Date(),
): string {
  const filename = ieltsReportPdfFilename(date);
  const previousTitle = documentRef.title;
  const restoreTitle = () => {
    documentRef.title = previousTitle;
    documentRef.defaultView?.removeEventListener("afterprint", restoreTitle);
  };

  documentRef.title = filename.slice(0, -4);
  documentRef.defaultView?.addEventListener("afterprint", restoreTitle, { once: true });
  try {
    print();
    return filename;
  } catch (error) {
    restoreTitle();
    throw error;
  }
}
