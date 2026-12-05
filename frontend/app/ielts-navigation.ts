export type IELTSHistoryAction = "resume" | "report";
export type IELTSHistoryViewState = "loading" | "error" | "empty" | "ready";

export function getIELTSHistoryViewState(loading: boolean, error: string, examCount: number): IELTSHistoryViewState {
  if (loading) return "loading";
  if (error) return "error";
  return examCount ? "ready" : "empty";
}

export function getIELTSHistoryAction(status: "active" | "completed" | "incomplete"): IELTSHistoryAction {
  return status === "active" ? "resume" : "report";
}

export function getIELTSSessionDestination(mode: "ielts" | "practice" | "general", completed: boolean): "report" | "evaluation" | "history" {
  if (mode === "ielts") return completed ? "report" : "history";
  return mode === "practice" && completed ? "evaluation" : "history";
}
