from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.services.ielts.question_bank import DEFAULT_PART1_TOPIC, QUESTION_BANK


class IELTSState(StrEnum):
    START = "START"
    INTRO = "INTRO"
    PART_1 = "PART_1"
    PART_2 = "PART_2"
    PREPARATION = "PREPARATION"
    LONG_TURN = "LONG_TURN"
    PART_3 = "PART_3"
    FINISHED = "FINISHED"


class InvalidExamTransition(RuntimeError):
    pass


@dataclass(frozen=True)
class IELTSConfig:
    part1_questions: int = 4
    part3_questions: int = 4
    preparation_seconds: int = 60
    long_turn_seconds: int = 120
    exam_mode: str = "full_mock"
    parts: tuple[int, ...] = (1, 2, 3)
    topics: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ExamTurn:
    state: IELTSState
    prompt: str | None = None
    deadline_at: float | None = None
    transition: IELTSState | None = None


@dataclass
class IELTSExamSession:
    config: IELTSConfig = field(default_factory=IELTSConfig)
    state: IELTSState = IELTSState.START
    phase_started_at: float | None = None
    deadline_at: float | None = None
    part1_index: int = 0
    part3_index: int = 0
    intro_index: int = 0
    active_part_index: int = 0
    answers: list[dict[str, Any]] = field(default_factory=list)
    cue_card: dict[str, Any] = field(default_factory=dict)
    selected_part1: list[str] = field(default_factory=list)
    selected_part3: list[str] = field(default_factory=list)
    part1_topic_id: str = DEFAULT_PART1_TOPIC
    part3_topic_id: str = "learn_skill"
    selected_part1_ids: list[str] = field(default_factory=list)
    selected_part3_ids: list[str] = field(default_factory=list)

    INTRO_PROMPTS = (
        "Good morning. My name is your examiner. Can you tell me your full name, please?",
        "Thank you. What is the name of the place you come from?",
    )

    def __post_init__(self) -> None:
        if self.config.exam_mode not in {"full_mock", "practice"}:
            raise ValueError("Invalid IELTS exam mode")
        if not self.config.parts or any(part not in (1, 2, 3) for part in self.config.parts):
            raise ValueError("Select one or more valid IELTS parts")
        if len(set(self.config.parts)) != len(self.config.parts):
            raise ValueError("IELTS parts must not repeat")
        if min(self.config.preparation_seconds, self.config.long_turn_seconds) <= 0:
            raise ValueError("IELTS timer durations must be positive")
        if self.config.exam_mode == "full_mock":
            self.config = IELTSConfig(**{**self.config.__dict__, "parts": (1, 2, 3)})
        selected_topics = self.config.topics
        self.part1_topic_id = selected_topics.get("1") or DEFAULT_PART1_TOPIC
        part1_questions = QUESTION_BANK.select_part1(
            self.part1_topic_id, max(1, self.config.part1_questions)
        )
        self.selected_part1_ids = [question.id for question in part1_questions]
        self.selected_part1 = [question.text for question in part1_questions]
        card = QUESTION_BANK.select_cue_card(selected_topics.get("2"))
        self.cue_card = card.as_dict()
        self.part3_topic_id = (
            card.id if self.config.exam_mode == "full_mock"
            else selected_topics.get("3") or card.id
        )
        part3_questions = QUESTION_BANK.select_part3(
            self.part3_topic_id, max(1, self.config.part3_questions)
        )
        self.selected_part3_ids = [question.id for question in part3_questions]
        self.selected_part3 = [question.text for question in part3_questions]
        self.config = IELTSConfig(**{**self.config.__dict__,
            "part1_questions": len(self.selected_part1),
            "part3_questions": len(self.selected_part3)})

    @classmethod
    def restore(cls, data: dict[str, Any]) -> IELTSExamSession:
        config_data = dict(data.get("config", {}))
        config_data["parts"] = tuple(config_data.get("parts", (1, 2, 3)))
        config = IELTSConfig(**config_data)
        exam = cls(config=config)
        for key in ("state", "phase_started_at", "deadline_at", "part1_index", "part3_index", "intro_index", "active_part_index", "answers", "cue_card", "selected_part1", "selected_part3", "part1_topic_id", "part3_topic_id", "selected_part1_ids", "selected_part3_ids"):
            if key in data:
                setattr(exam, key, IELTSState(data[key]) if key == "state" else data[key])
        if not data.get("selected_part1_ids"):
            exam.selected_part1_ids = exam._ids_for_saved_texts(
                1, exam.part1_topic_id, exam.selected_part1
            )
        if not data.get("selected_part3_ids"):
            exam.selected_part3_ids = exam._ids_for_saved_texts(
                3, exam.part3_topic_id, exam.selected_part3
            )
        if not exam.cue_card.get("id"):
            matching = [
                card for card in QUESTION_BANK.cue_cards.values()
                if list(card.points) == exam.cue_card.get("points")
            ]
            if len(matching) != 1:
                raise ValueError("Saved IELTS cue card cannot be matched to the question bank")
            exam.cue_card = matching[0].as_dict()
        else:
            saved_card = QUESTION_BANK.cue_cards.get(exam.cue_card["id"])
            if saved_card is None:
                raise ValueError("Saved IELTS cue card is unavailable")
            exam.cue_card = saved_card.as_dict()
        if "part3_topic_id" not in data:
            exam.part3_topic_id = config.topics.get("3") or exam.cue_card["id"]
        exam.validate_restored_state()
        return exam

    @staticmethod
    def _ids_for_saved_texts(part: int, topic_id: str, texts: list[str]) -> list[str]:
        if part == 1:
            questions = QUESTION_BANK.part1_topics.get(topic_id, ())
        else:
            card = QUESTION_BANK.cue_cards.get(topic_id)
            questions = card.discussion if card else ()
        ids_by_text = {question.text: question.id for question in questions}
        try:
            return [ids_by_text[text] for text in texts]
        except KeyError as error:
            raise ValueError("Saved IELTS question cannot be matched to the question bank") from error

    def validate_restored_state(self) -> None:
        if not isinstance(self.answers, list) or any(not isinstance(answer, dict) for answer in self.answers):
            raise ValueError("Saved IELTS answers are invalid")
        if not 0 <= self.intro_index <= len(self.INTRO_PROMPTS):
            raise ValueError("Saved IELTS introduction position is invalid")
        if not 0 <= self.part1_index <= self.config.part1_questions:
            raise ValueError("Saved IELTS Part 1 position is invalid")
        if not 0 <= self.part3_index <= self.config.part3_questions:
            raise ValueError("Saved IELTS Part 3 position is invalid")
        if self.state == IELTSState.PART_1 and self.part1_index >= self.config.part1_questions:
            raise ValueError("Saved IELTS Part 1 is already exhausted")
        if self.state == IELTSState.PART_3 and self.part3_index >= self.config.part3_questions:
            raise ValueError("Saved IELTS Part 3 is already exhausted")
        finished = self.state == IELTSState.FINISHED
        maximum_part_index = len(self.config.parts) if finished else len(self.config.parts) - 1
        if not 0 <= self.active_part_index <= maximum_part_index:
            raise ValueError("Saved IELTS part position is invalid")
        if finished and self.active_part_index != len(self.config.parts):
            raise ValueError("Saved IELTS completion position is invalid")
        if self.state in {IELTSState.START, IELTSState.INTRO} and self.active_part_index != 0:
            raise ValueError("Saved IELTS introduction position does not match selected parts")
        if self.state in {IELTSState.PREPARATION, IELTSState.LONG_TURN} and self.deadline_at is None:
            raise ValueError("Saved IELTS timer deadline is missing")
        if (len(self.selected_part1) != len(self.selected_part1_ids)
                or len(self.selected_part3) != len(self.selected_part3_ids)):
            raise ValueError("Saved IELTS question IDs do not match selected questions")
        if len(set(self.selected_part1_ids)) != len(self.selected_part1_ids):
            raise ValueError("Saved IELTS Part 1 selection repeats a question")
        if len(set(self.selected_part3_ids)) != len(self.selected_part3_ids):
            raise ValueError("Saved IELTS Part 3 selection repeats a question")
        part1_by_id = {q.id: q for questions in QUESTION_BANK.part1_topics.values() for q in questions}
        if any(part1_by_id.get(qid) is None or part1_by_id[qid].text != text
               or part1_by_id[qid].topic != self.part1_topic_id
               for qid, text in zip(self.selected_part1_ids, self.selected_part1)):
            raise ValueError("Saved IELTS Part 1 selection does not match the question bank")
        cue = QUESTION_BANK.cue_cards.get(self.cue_card.get("id"))
        if cue is None or cue.as_dict() != self.cue_card:
            raise ValueError("Saved IELTS cue card does not match the question bank")
        part3_card = QUESTION_BANK.cue_cards.get(self.part3_topic_id)
        if part3_card is None:
            raise ValueError("Saved IELTS Part 3 topic is unavailable")
        part3_by_id = {q.id: q for q in part3_card.discussion}
        if any(part3_by_id.get(qid) is None or part3_by_id[qid].text != text
               for qid, text in zip(self.selected_part3_ids, self.selected_part3)):
            raise ValueError("Saved IELTS Part 3 selection does not match its cue card")
        if self.state == IELTSState.PART_1 and self.config.parts[self.active_part_index] != 1:
            raise ValueError("Saved IELTS Part 1 does not match selected parts")
        if self.state in {IELTSState.PART_2, IELTSState.PREPARATION, IELTSState.LONG_TURN} and self.config.parts[self.active_part_index] != 2:
            raise ValueError("Saved IELTS Part 2 does not match selected parts")
        if self.state == IELTSState.PART_3 and self.config.parts[self.active_part_index] != 3:
            raise ValueError("Saved IELTS Part 3 does not match selected parts")
        intro_answers = sum(answer.get("state") == IELTSState.INTRO.value for answer in self.answers)
        part1_answers = sum(answer.get("state") == IELTSState.PART_1.value for answer in self.answers)
        part3_answers = sum(answer.get("state") == IELTSState.PART_3.value for answer in self.answers)
        if (intro_answers, part1_answers, part3_answers) != (self.intro_index, self.part1_index, self.part3_index):
            raise ValueError("Saved IELTS answer history does not match question positions")
        for answer_state, expected_count in (
            (IELTSState.INTRO, self.intro_index),
            (IELTSState.PART_1, self.part1_index),
            (IELTSState.PART_3, self.part3_index),
        ):
            indexes = [
                answer.get("question_index")
                for answer in self.answers
                if answer.get("state") == answer_state.value
            ]
            if indexes != list(range(expected_count)):
                raise ValueError("Saved IELTS answer order does not match question positions")

    def serialize(self) -> dict[str, Any]:
        return deepcopy({"config": {**self.config.__dict__, "parts": list(self.config.parts)}, "state": self.state.value,
            "phase_started_at": self.phase_started_at, "deadline_at": self.deadline_at, "part1_index": self.part1_index,
            "part3_index": self.part3_index, "intro_index": self.intro_index, "active_part_index": self.active_part_index,
            "answers": self.answers, "cue_card": self.cue_card, "selected_part1": self.selected_part1,
            "selected_part3": self.selected_part3, "part1_topic_id": self.part1_topic_id,
            "part3_topic_id": self.part3_topic_id, "selected_part1_ids": self.selected_part1_ids,
            "selected_part3_ids": self.selected_part3_ids})

    def start(self, now: float) -> ExamTurn:
        self._require(IELTSState.START)
        self._enter(IELTSState.INTRO, now)
        return ExamTurn(self.state, self.INTRO_PROMPTS[0])

    def handle_candidate(self, text: str, now: float) -> ExamTurn:
        clean_text = " ".join(text.split())
        if not clean_text:
            raise InvalidExamTransition("An empty answer cannot advance the exam")
        if self.state in {IELTSState.START, IELTSState.FINISHED}:
            raise InvalidExamTransition(f"Cannot accept an answer while exam is {self.state}")
        if self.state == IELTSState.PREPARATION:
            raise InvalidExamTransition("Preparation time is still running")
        if self.deadline_at is not None and now >= self.deadline_at:
            raise InvalidExamTransition("The response time has expired")
        if self.state not in {IELTSState.INTRO, IELTSState.PART_1, IELTSState.LONG_TURN, IELTSState.PART_3}:
            raise InvalidExamTransition(f"Cannot accept an answer while exam is {self.state}")
        self.answers.append({"state": self.state.value, "question_index": self._question_index(), "text": clean_text})
        if self.state == IELTSState.INTRO:
            self.intro_index += 1
            if self.intro_index < len(self.INTRO_PROMPTS):
                return ExamTurn(self.state, self.INTRO_PROMPTS[self.intro_index])
            return self._begin_part(now)
        if self.state in {IELTSState.PART_1, IELTSState.PART_3}:
            if self.state == IELTSState.PART_1:
                self.part1_index += 1
                if self.part1_index < self.config.part1_questions:
                    return ExamTurn(self.state, self._part1_question())
            else:
                self.part3_index += 1
                if self.part3_index < self.config.part3_questions:
                    return ExamTurn(self.state, self._part3_question())
            return self._next_part(now)
        if self.state == IELTSState.LONG_TURN:
            return ExamTurn(self.state)
        raise InvalidExamTransition(f"Unhandled exam state: {self.state}")

    def finish_long_turn(self, now: float) -> ExamTurn:
        self._require(IELTSState.LONG_TURN)
        return self._next_part(now)

    def advance_after_prompt(self, now: float) -> ExamTurn:
        self._require(IELTSState.PART_2)
        self._enter(IELTSState.PREPARATION, now, self.config.preparation_seconds)
        return ExamTurn(self.state, deadline_at=self.deadline_at)

    def tick(self, now: float) -> ExamTurn | None:
        if self.deadline_at is None or now < self.deadline_at:
            return None
        if self.state == IELTSState.PREPARATION:
            preparation_deadline = self.deadline_at
            long_turn_deadline = preparation_deadline + self.config.long_turn_seconds
            self._enter(IELTSState.LONG_TURN, preparation_deadline, self.config.long_turn_seconds)
            if now >= long_turn_deadline:
                return self._next_part(long_turn_deadline)
            return ExamTurn(self.state, "Now, please speak about the topic. I will stop you when the time is up.", deadline_at=self.deadline_at)
        if self.state == IELTSState.LONG_TURN:
            return self._next_part(self.deadline_at)
        return None

    def metadata(self) -> dict[str, Any]:
        return {"type": "ielts_speaking", "mode": self.config.exam_mode, "parts": list(self.config.parts),
            "state": self.state.value, "part1_questions_answered": self.part1_index,
            "part3_questions_answered": self.part3_index, "cue_card": self.cue_card, "answers": list(self.answers)}

    def input_position(self) -> tuple[IELTSState, int, int, int, int]:
        return (self.state, self.active_part_index, self.intro_index, self.part1_index, self.part3_index)

    def _begin_part(self, now: float) -> ExamTurn:
        return self._enter_part(self.config.parts[0], now)

    def _next_part(self, now: float) -> ExamTurn:
        self.active_part_index += 1
        if self.active_part_index >= len(self.config.parts):
            self._enter(IELTSState.FINISHED, now)
            return ExamTurn(self.state, "Thank you. That is the end of the speaking test.")
        return self._enter_part(self.config.parts[self.active_part_index], now)

    def _enter_part(self, part: int, now: float) -> ExamTurn:
        if part == 1:
            self._enter(IELTSState.PART_1, now)
            return ExamTurn(
                self.state,
                f"Let's talk about {QUESTION_BANK.part1_topic_label(self.part1_topic_id)}. {self._part1_question()}",
            )
        if part == 2:
            self._enter(IELTSState.PART_2, now)
            return ExamTurn(self.state, self._cue_card_prompt(), transition=IELTSState.PREPARATION)
        self._enter(IELTSState.PART_3, now)
        discussion_topic = QUESTION_BANK.cue_cards[self.part3_topic_id].topic
        previous_part = self.config.parts[self.active_part_index - 1] if self.active_part_index else None
        if previous_part == 2 and self.cue_card["id"] == self.part3_topic_id:
            transition = f"We've been talking about {discussion_topic}. Now I'd like to ask you some more general questions. "
        else:
            transition = f"Now I'd like to discuss {discussion_topic} in more general terms. "
        return ExamTurn(self.state, transition + self._part3_question())

    def _part1_question(self) -> str:
        return self.selected_part1[self.part1_index]

    def _part3_question(self) -> str:
        return self.selected_part3[self.part3_index]

    def _question_index(self) -> int | None:
        if self.state == IELTSState.PART_1: return self.part1_index
        if self.state == IELTSState.PART_3: return self.part3_index
        if self.state == IELTSState.INTRO: return self.intro_index
        return None

    def _cue_card_prompt(self) -> str:
        return "Here is your task card. You have one minute to prepare. " + self.cue_card["prompt"] + " You should say: " + "; ".join(self.cue_card["points"]) + "."

    def _enter(self, state: IELTSState, now: float, duration: int | None = None) -> None:
        self.state, self.phase_started_at = state, now
        self.deadline_at = now + duration if duration is not None else None

    def _require(self, expected: IELTSState) -> None:
        if self.state != expected:
            raise InvalidExamTransition(f"Expected {expected}, current state is {self.state}")
