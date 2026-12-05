import random

import pytest

from app.services.ielts.engine import IELTSConfig, IELTSExamSession
from app.services.ielts.question_bank import (
    QUESTION_BANK,
    CueCard,
    IELTSQuestionBank,
    Question,
)


def test_bank_has_stable_structured_questions_and_complete_cue_cards():
    assert not QUESTION_BANK.validation_errors()
    for topic, questions in QUESTION_BANK.part1_topics.items():
        assert questions
        assert all(q.part == 1 and q.topic == topic and q.id and q.text.strip() for q in questions)
    for card_id, card in QUESTION_BANK.cue_cards.items():
        assert card.id == card_id and card.part == 2 and card.prompt.strip()
        assert len(card.points) >= 3
        assert card.discussion
        assert all(q.part == 3 and q.topic == card_id and q.text.strip() for q in card.discussion)


def test_selector_filters_by_topic_and_samples_without_replacement():
    first = QUESTION_BANK.select_part1("home", 6, rng=random.Random(9))
    second = QUESTION_BANK.select_part1("home", 6, rng=random.Random(10))
    assert len({q.id for q in first}) == 6
    assert {q.topic for q in first + second} == {"home"}
    assert [q.id for q in first] != [q.id for q in second]
    assert all(q.topic == "useful_object" for q in QUESTION_BANK.select_part3("useful_object", 20))
    discussion_order = [q.id for q in QUESTION_BANK.cue_cards["learn_skill"].discussion]
    for seed in range(5):
        selected = QUESTION_BANK.select_part3("learn_skill", 4, rng=random.Random(seed))
        selected_ids = [q.id for q in selected]
        assert selected_ids == [qid for qid in discussion_order if qid in selected_ids]
        assert len(set(selected_ids)) == 4
    with pytest.raises(ValueError, match="Unknown Part 1"):
        QUESTION_BANK.select_part1("unknown", 2)


def test_insufficient_count_clamps_to_available_and_invalid_count_errors():
    questions = QUESTION_BANK.select_part1("daily_life", 100, rng=random.Random(4))
    assert len(questions) == len(QUESTION_BANK.part1_topics["daily_life"])
    with pytest.raises(ValueError, match="positive"):
        QUESTION_BANK.select_part1("daily_life", 0)


def test_validation_reports_duplicate_ids_empty_text_and_invalid_cue_links():
    invalid = IELTSQuestionBank(
        part1_topics={"daily_life": (
            Question("same", 1, "daily_life", ""),
            Question("same", 4, "wrong", "Text"),
        )},
        cue_cards={"card": CueCard("card", 2, "topic", "category", "Prompt", ("one",), ())},
    )
    errors = " ".join(invalid.validation_errors())
    assert "duplicate question ID" in errors
    assert "empty" in errors
    assert "invalid part number" in errors
    assert "mismatched part/topic" in errors
    assert "at least three" in errors
    assert "no related Part 3" in errors


def test_engine_selection_is_saved_and_part_three_can_use_its_selected_theme():
    exam = IELTSExamSession(IELTSConfig(
        exam_mode="practice", parts=(2, 3),
        topics={"2": "learn_skill", "3": "memorable_place"},
        part3_questions=2,
    ))
    restored = IELTSExamSession.restore(exam.serialize())
    assert restored.cue_card["id"] == "learn_skill"
    assert restored.part3_topic_id == "memorable_place"
    assert restored.selected_part3_ids == exam.selected_part3_ids
    assert restored.selected_part3 == exam.selected_part3
    assert len(set(restored.selected_part3_ids)) == len(restored.selected_part3_ids)
