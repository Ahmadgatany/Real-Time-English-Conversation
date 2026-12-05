"""Original IELTS-style content and deterministic selection helpers."""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from typing import Protocol


class Sampler(Protocol):
    def sample(self, population, k: int): ...


@dataclass(frozen=True)
class Question:
    id: str
    part: int
    topic: str
    text: str


@dataclass(frozen=True)
class CueCard:
    id: str
    part: int
    topic: str
    category: str
    prompt: str
    points: tuple[str, ...]
    discussion: tuple[Question, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "part": self.part,
            "topic": self.topic,
            "category": self.category,
            "prompt": self.prompt,
            "points": list(self.points),
        }


@dataclass(frozen=True)
class IELTSQuestionBank:
    part1_topics: dict[str, tuple[Question, ...]]
    cue_cards: dict[str, CueCard]
    part1_topic_labels: dict[str, str] = field(default_factory=dict)

    @property
    def part1_topic_ids(self) -> frozenset[str]:
        return frozenset(self.part1_topics)

    @property
    def cue_card_ids(self) -> frozenset[str]:
        return frozenset(self.cue_cards)

    def part1_topic_label(self, topic_id: str) -> str:
        try:
            return self.part1_topic_labels[topic_id]
        except KeyError as error:
            raise ValueError(f"Unknown Part 1 topic: {topic_id}") from error

    def select_part1(
        self, topic_id: str, count: int, *, rng: Sampler | None = None
    ) -> list[Question]:
        if topic_id not in self.part1_topics:
            raise ValueError(f"Unknown Part 1 topic: {topic_id}")
        return self._select(self.part1_topics[topic_id], count, rng)

    def select_cue_card(self, card_id: str | None = None, *, rng: Sampler | None = None) -> CueCard:
        if card_id is not None:
            try:
                return self.cue_cards[card_id]
            except KeyError as error:
                raise ValueError(f"Unknown Part 2 cue card: {card_id}") from error
        chooser = rng or random.SystemRandom()
        return chooser.sample(tuple(self.cue_cards.values()), 1)[0]

    def select_part3(
        self, topic_id: str, count: int, *, rng: Sampler | None = None
    ) -> list[Question]:
        try:
            card = self.cue_cards[topic_id]
        except KeyError as error:
            raise ValueError(f"Unknown Part 3 topic: {topic_id}") from error
        selected = self._select(card.discussion, count, rng)
        selected_ids = {question.id for question in selected}
        # Keep varied subsets in the bank's authored discussion progression.
        return [question for question in card.discussion if question.id in selected_ids]

    @staticmethod
    def _select(
        questions: tuple[Question, ...], count: int, rng: Sampler | None
    ) -> list[Question]:
        if count < 1:
            raise ValueError("Question count must be positive")
        if not questions:
            raise ValueError("The selected topic has no questions")
        sampler = rng or random.SystemRandom()
        return sampler.sample(questions, min(count, len(questions)))

    def validation_errors(self) -> list[str]:
        errors: list[str] = []
        identifiers: set[str] = set()
        text_by_topic: set[tuple[int, str, str]] = set()

        def register(identifier: str, part: int, topic: str, text: str, location: str) -> None:
            if not identifier.strip():
                errors.append(f"{location}: question ID is missing")
            elif identifier in identifiers:
                errors.append(f"{location}: duplicate question ID {identifier!r}")
            else:
                identifiers.add(identifier)
            if part not in {1, 2, 3}:
                errors.append(f"{location}: invalid part number {part}")
            if not topic.strip():
                errors.append(f"{location}: topic is missing")
            if not text.strip():
                errors.append(f"{location}: question text is empty")
            normalized = re.sub(r"\s+", " ", text.strip().casefold())
            if normalized:
                text_key = (part, topic, normalized)
                if text_key in text_by_topic:
                    errors.append(f"{location}: duplicate question text in topic {topic!r}")
                text_by_topic.add(text_key)

        for topic_id, questions in self.part1_topics.items():
            if not topic_id.strip() or not questions:
                errors.append(f"Part 1 topic {topic_id!r} has no questions")
            for question in questions:
                register(question.id, question.part, question.topic, question.text, "Part 1")
                if question.part != 1 or question.topic != topic_id:
                    errors.append(f"Part 1 question {question.id!r} has mismatched part/topic")

        for card_id, card in self.cue_cards.items():
            register(card.id, card.part, card_id, card.prompt, "Part 2")
            if not card.category.strip():
                errors.append(f"Part 2 cue card {card_id!r} has no category")
            if card.id != card_id or card.part != 2:
                errors.append(f"Part 2 cue card {card_id!r} has mismatched ID/part")
            if len(card.points) < 3 or any(not point.strip() for point in card.points):
                errors.append(f"Part 2 cue card {card_id!r} needs at least three non-empty points")
            if not card.discussion:
                errors.append(f"Part 2 cue card {card_id!r} has no related Part 3 questions")
            for question in card.discussion:
                register(question.id, question.part, question.topic, question.text, "Part 3")
                if question.part != 3 or question.topic != card_id:
                    errors.append(f"Part 3 question {question.id!r} does not match cue card {card_id!r}")
        return errors


def _questions(part: int, topic: str, entries: tuple[tuple[str, str], ...]) -> tuple[Question, ...]:
    return tuple(Question(identifier, part, topic, text) for identifier, text in entries)


_PART1 = {
    "daily_life": _questions(1, "daily_life", (
        ("p1.daily_life.01", "What is the busiest part of your day?"),
        ("p1.daily_life.02", "Do you prefer mornings or evenings?"),
        ("p1.daily_life.03", "How do you organise your daily tasks?"),
        ("p1.daily_life.04", "Would you like to change anything about your routine?"),
        ("p1.daily_life.05", "Do you usually plan your day in advance?"),
        ("p1.daily_life.06", "Which part of your day do you look forward to most?"),
    )),
    "home": _questions(1, "home", (
        ("p1.home.01", "What do you like most about your home?"),
        ("p1.home.02", "How long have you lived there?"),
        ("p1.home.03", "Which room do you use most often?"),
        ("p1.home.04", "Would you prefer to live somewhere else in the future?"),
        ("p1.home.05", "Is there anything you would like to improve about your home?"),
        ("p1.home.06", "What kind of home would you like to live in one day?"),
    )),
    "free_time": _questions(1, "free_time", (
        ("p1.free_time.01", "What do you enjoy doing in your free time?"),
        ("p1.free_time.02", "Do you prefer spending free time alone or with others?"),
        ("p1.free_time.03", "Has the way you spend your free time changed?"),
        ("p1.free_time.04", "Is there a new activity you would like to try?"),
        ("p1.free_time.05", "How much free time do you usually have?"),
        ("p1.free_time.06", "Do you prefer relaxing at home or going out?"),
    )),
}

_CUE_CARDS = {
    "learn_skill": CueCard(
        "learn_skill", 2, "a skill you would like to learn", "skills", "Describe a skill you would like to learn.",
        ("what the skill is", "why you want to learn it", "how you would learn it", "and explain how it could help you"),
        _questions(3, "learn_skill", (
            ("p3.learn_skill.01", "Why do adults decide to learn new skills?"),
            ("p3.learn_skill.02", "How can schools encourage students to keep learning?"),
            ("p3.learn_skill.03", "Should employers provide training for their staff? Why?"),
            ("p3.learn_skill.04", "How might technology change the way people learn?"),
            ("p3.learn_skill.05", "Is practical experience more valuable than formal education?"),
            ("p3.learn_skill.06", "Who should take responsibility for helping adults learn?"),
        )),
    ),
    "memorable_place": CueCard(
        "memorable_place", 2, "a place you visited and remember well", "places", "Describe a place you visited and remember well.",
        ("where it is", "when you went there", "what you did there", "and explain why you remember it"),
        _questions(3, "memorable_place", (
            ("p3.memorable_place.01", "Why do people enjoy visiting unfamiliar places?"),
            ("p3.memorable_place.02", "How can tourism affect local communities?"),
            ("p3.memorable_place.03", "Should historic places be preserved even when this is expensive?"),
            ("p3.memorable_place.04", "How might travel habits change in the future?"),
            ("p3.memorable_place.05", "What makes a city a good place to live in?"),
            ("p3.memorable_place.06", "How can visitors show respect for local culture?"),
        )),
    ),
    "useful_object": CueCard(
        "useful_object", 2, "an object that is useful in your daily life", "objects", "Describe an object that is useful in your daily life.",
        ("what it is", "how long you have had it", "how you use it", "and explain why it is useful"),
        _questions(3, "useful_object", (
            ("p3.useful_object.01", "How have everyday objects changed in recent decades?"),
            ("p3.useful_object.02", "Why do some people keep possessions for a long time?"),
            ("p3.useful_object.03", "Should products be designed to last longer?"),
            ("p3.useful_object.04", "How does advertising influence what people buy?"),
            ("p3.useful_object.05", "Why do people replace objects that still work?"),
            ("p3.useful_object.06", "How can people reduce waste from everyday products?"),
        )),
    ),
}

QUESTION_BANK = IELTSQuestionBank(
    part1_topics=_PART1,
    cue_cards=_CUE_CARDS,
    part1_topic_labels={
        "daily_life": "daily life",
        "home": "your home",
        "free_time": "your free time",
    },
)
DEFAULT_PART1_TOPIC = "daily_life"


def validate_question_bank() -> bool:
    """Compatibility helper for callers that only need a quick validity check."""
    return not QUESTION_BANK.validation_errors()
