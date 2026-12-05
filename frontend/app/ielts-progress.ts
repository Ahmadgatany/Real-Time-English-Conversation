export type IELTSProgress = {
  partLabel: string;
  phaseLabel: string;
  questionLabel: string | null;
};

export function formatIELTSProgress(
  state: string,
  position: { position: number; count: number } | null,
): IELTSProgress {
  const partLabel = state === "INTRO"
    ? "Introduction"
    : state === "PART_1" ? "Part 1"
      : state === "PART_2" || state === "PREPARATION" || state === "LONG_TURN" ? "Part 2"
        : state === "PART_3" ? "Part 3" : "Exam";
  const phaseLabel = state === "INTRO" ? "Introduction"
    : state === "PART_1" ? "Interview questions"
    : state === "PART_2" ? "Cue card"
    : state === "PART_3" ? "Discussion"
    : state === "PREPARATION" ? "Prepare your answer"
    : state === "LONG_TURN" ? "Long turn"
      : state === "FINISHED" ? "Completed" : "Waiting to begin";
  return {
    partLabel,
    phaseLabel,
    questionLabel: position && (state === "PART_1" || state === "PART_3")
      ? `Question ${position.position} of ${position.count}` : null,
  };
}

export function canRecordIELTSAnswer(state: string, promptPending: boolean): boolean {
  return !promptPending && ["INTRO", "PART_1", "LONG_TURN", "PART_3"].includes(state);
}
