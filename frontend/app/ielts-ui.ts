export function formatIELTSTimer(state: string, remainingSeconds: number | null): string | null {
  if (remainingSeconds == null || !["PREPARATION", "LONG_TURN"].includes(state)) return null;
  const minutes = Math.floor(remainingSeconds / 60).toString().padStart(2, "0");
  const seconds = (remainingSeconds % 60).toString().padStart(2, "0");
  const phase = state === "PREPARATION" ? "Preparation" : "Speaking";
  return `${phase} · ${minutes}:${seconds} remaining`;
}

export function toggleIELTSPartSelection(parts: number[], part: number): number[] {
  return (parts.includes(part) ? parts.filter((item) => item !== part) : [...parts, part]).sort((left, right) => left - right);
}

export function buildIELTSSetup(
  mode: "full_mock" | "practice",
  selectedParts: number[],
  topics: Record<string, string>,
): { mode: "full_mock" | "practice"; parts: number[]; topics: Record<string, string> } {
  const parts = mode === "full_mock" ? [1, 2, 3] : [...selectedParts].sort((left, right) => left - right);
  return {
    mode,
    parts,
    topics: Object.fromEntries(parts.flatMap((part) => topics[String(part)] ? [[String(part), topics[String(part)]]] : [])),
  };
}

export function getIELTSStatus(
  state: string,
  connected: boolean,
  promptPending: boolean,
  recording: boolean,
  sessionUnavailable: boolean,
  transportStatus: string,
): string {
  if (sessionUnavailable) return "This exam session is unavailable.";
  if (!connected) return transportStatus || "Connecting to your exam…";
  if (transportStatus.toLowerCase().includes("examiner audio") || transportStatus.toLowerCase().includes("audio playback failed")) return transportStatus;
  if (recording) return "Recording your answer…";
  if (transportStatus === "Thinking...") return "Sending your answer to the examiner…";
  if (promptPending) {
    return transportStatus.toLowerCase().includes("speaking")
      ? "Examiner speaking…"
      : "Examiner preparing the prompt…";
  }
  if (state === "FINISHED") return "Exam complete.";
  if (state === "PREPARATION") return "Prepare your answer. You can speak when the timer ends.";
  if (state === "LONG_TURN") return "Your long turn. You may finish speaking early.";
  if (["INTRO", "PART_1", "PART_3"].includes(state)) return "Your turn to answer.";
  return "Restoring your exam…";
}

export function getIELTSRecordAction(
  state: string,
  connected: boolean,
  promptPending: boolean,
  recording: boolean,
  sessionUnavailable: boolean,
): string {
  if (recording) return "Finish & respond";
  if (sessionUnavailable) return "Session unavailable";
  if (!connected) return "Connecting…";
  if (promptPending) return "Wait for the examiner";
  return ["INTRO", "PART_1", "LONG_TURN", "PART_3"].includes(state) ? "Speak" : "Not ready to record";
}
