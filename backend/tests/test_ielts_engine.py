import pytest

from app.services.ielts.engine import (
    IELTSConfig,
    IELTSExamSession,
    IELTSState,
    InvalidExamTransition,
)
from app.services.ielts.question_bank import validate_question_bank


def get_to_part1(exam):
    if exam.state == IELTSState.START:
        exam.start(0)
    if exam.intro_index == 0:
        exam.handle_candidate("My name is Ahmed", 1)
    return exam.handle_candidate("I come from Cairo", 2)


def test_full_mock_follows_parts_and_separate_intro_questions():
    exam = IELTSExamSession(IELTSConfig(part1_questions=1, part3_questions=1))
    assert exam.start(0).prompt.endswith("full name, please?")
    assert exam.handle_candidate("Ahmed", 1).prompt.endswith("place you come from?")
    assert get_to_part1(exam).state == IELTSState.PART_1
    cue = exam.handle_candidate("I enjoy quiet evenings", 3)
    assert cue.state == IELTSState.PART_2 and cue.transition == IELTSState.PREPARATION
    assert "task card" in cue.prompt
    preparation = exam.advance_after_prompt(4)
    assert preparation.deadline_at == 64
    assert exam.tick(63) is None
    long_turn = exam.tick(64)
    assert long_turn and long_turn.state == IELTSState.LONG_TURN
    assert exam.handle_candidate("First, I would learn by taking a class", 65).state == IELTSState.LONG_TURN
    assert exam.finish_long_turn(66).state == IELTSState.PART_3
    assert exam.handle_candidate("Adults learn for work", 67).state == IELTSState.FINISHED


def test_full_mock_default_question_count_completes_each_part_before_transition():
    exam = IELTSExamSession()
    default_part1_count = exam.config.part1_questions
    default_part3_count = exam.config.part3_questions
    assert default_part1_count == 4
    assert default_part3_count == 4
    assert len(exam.selected_part1) >= default_part1_count
    assert len(exam.selected_part3) >= default_part3_count
    get_to_part1(exam)
    for index in range(default_part1_count - 1):
        assert exam.handle_candidate(f"Part one answer {index}", 3 + index).state == IELTSState.PART_1
    assert exam.handle_candidate("The final Part one answer", 10).state == IELTSState.PART_2
    exam.advance_after_prompt(11)
    assert exam.tick(71).state == IELTSState.LONG_TURN
    assert exam.finish_long_turn(72).state == IELTSState.PART_3
    for index in range(default_part3_count - 1):
        assert exam.handle_candidate(f"Part three answer {index}", 73 + index).state == IELTSState.PART_3
    assert exam.handle_candidate("The final Part three answer", 80).state == IELTSState.FINISHED


def test_full_mock_part_three_stays_linked_to_cue_card_and_completes_at_count():
    exam = IELTSExamSession(IELTSConfig(
        part1_questions=1,
        part3_questions=2,
        topics={"2": "memorable_place", "3": "learn_skill"},
    ))
    assert exam.part3_topic_id == "memorable_place"
    assert all(question_id.startswith("p3.memorable_place.") for question_id in exam.selected_part3_ids)
    get_to_part1(exam)
    assert exam.handle_candidate("I enjoy travelling", 3).state == IELTSState.PART_2
    exam.advance_after_prompt(4)
    long_turn = exam.tick(64)
    assert long_turn.state == IELTSState.LONG_TURN
    discussion = exam.finish_long_turn(65)
    assert discussion.state == IELTSState.PART_3
    assert discussion.prompt.startswith("We've been talking about a place you visited and remember well.")
    assert exam.handle_candidate("Tourism can support local businesses", 66).state == IELTSState.PART_3
    assert exam.part3_index == 1
    assert exam.handle_candidate("Cities need public spaces", 67).state == IELTSState.FINISHED
    assert exam.part3_index == 2


def test_part_three_practice_introduces_its_topic_and_finishes_without_another_part():
    exam = IELTSExamSession(IELTSConfig(
        exam_mode="practice", parts=(3,), topics={"3": "useful_object"}, part3_questions=2,
    ))
    exam.start(0)
    exam.handle_candidate("Sam", 1)
    turn = exam.handle_candidate("Cairo", 2)
    assert turn.state == IELTSState.PART_3
    assert turn.prompt.startswith("Now I'd like to discuss an object that is useful in your daily life in more general terms.")
    exam.handle_candidate("People keep useful items", 4)
    assert exam.handle_candidate("Products should last longer", 5).state == IELTSState.FINISHED
    assert exam.active_part_index == len(exam.config.parts)


def test_part_two_cue_card_has_complete_content_and_survives_restore():
    exam = IELTSExamSession(IELTSConfig(exam_mode="practice", parts=(2,), topics={"2": "learn_skill"}))
    restored = IELTSExamSession.restore(exam.serialize())
    prompt = restored._cue_card_prompt()
    assert "Describe a skill you would like to learn" in prompt
    assert all(point in prompt for point in restored.cue_card["points"])
    assert restored.cue_card["id"] == "learn_skill"


def test_practice_can_select_one_or_multiple_parts_and_topics():
    one_part = IELTSExamSession(IELTSConfig(exam_mode="practice", parts=(1,), topics={"1": "home"}, part1_questions=2))
    assert one_part.start(0).state == IELTSState.INTRO
    one_part.handle_candidate("Ahmed", 1)
    assert one_part.handle_candidate("Cairo", 2).prompt.startswith("Let's talk about your home.")
    assert one_part.handle_candidate("I like the light", 3).state == IELTSState.PART_1
    assert one_part.handle_candidate("I have lived there for years", 4).state == IELTSState.FINISHED
    multiple = IELTSExamSession(IELTSConfig(exam_mode="practice", parts=(3, 1), part3_questions=1, part1_questions=1))
    multiple.start(0)
    multiple.handle_candidate("Ahmed", 1)
    multiple.handle_candidate("Cairo", 2)
    assert multiple.state == IELTSState.PART_3
    assert multiple.handle_candidate("People value learning", 3).state == IELTSState.PART_1


def test_question_bank_valid_and_counts_clamped_to_available_questions():
    assert validate_question_bank()
    exam = IELTSExamSession(IELTSConfig(part1_questions=100, part3_questions=100, topics={"1": "home", "3": "useful_object"}))
    assert exam.config.part1_questions == len(exam.selected_part1)
    assert exam.config.part3_questions == len(exam.selected_part3)


def test_early_finish_and_timer_progression_are_authoritative():
    exam = IELTSExamSession(IELTSConfig(exam_mode="practice", parts=(2,), preparation_seconds=10, long_turn_seconds=20))
    exam.start(0)
    exam.handle_candidate("Name", 1)
    cue = exam.handle_candidate("Place", 2)
    assert cue.state == IELTSState.PART_2
    exam.advance_after_prompt(3)
    assert exam.tick(12) is None
    assert exam.tick(13).state == IELTSState.LONG_TURN
    assert exam.tick(32) is None
    assert exam.tick(33).state == IELTSState.FINISHED
    with pytest.raises(InvalidExamTransition):
        exam.finish_long_turn(34)


def test_late_candidate_cannot_advance_an_expired_speaking_phase():
    exam = IELTSExamSession(IELTSConfig(exam_mode="practice", parts=(2,), preparation_seconds=10, long_turn_seconds=20))
    exam.start(0)
    exam.handle_candidate("Name", 1)
    exam.handle_candidate("Place", 2)
    exam.advance_after_prompt(3)
    exam.tick(13)
    before = exam.serialize()
    with pytest.raises(InvalidExamTransition, match="expired"):
        exam.handle_candidate("I continued after the timer", 34)
    assert exam.serialize() == before
    assert exam.tick(34).state == IELTSState.FINISHED
    assert exam.tick(35) is None


def test_restored_part_two_deadlines_catch_up_after_disconnect():
    exam = IELTSExamSession(IELTSConfig(exam_mode="practice", parts=(2,), preparation_seconds=10, long_turn_seconds=20))
    exam.start(0)
    exam.handle_candidate("Name", 1)
    exam.handle_candidate("Place", 2)
    exam.advance_after_prompt(3)
    restored = IELTSExamSession.restore(exam.serialize())
    long_turn = restored.tick(32)
    assert long_turn.state == IELTSState.LONG_TURN
    assert long_turn.deadline_at == 33

    restored = IELTSExamSession.restore(exam.serialize())
    finished = restored.tick(33)
    assert finished.state == IELTSState.FINISHED
    assert restored.tick(34) is None


def test_restoration_rejects_inconsistent_saved_question_position():
    exam = IELTSExamSession(IELTSConfig(exam_mode="practice", parts=(1,), part1_questions=2))
    get_to_part1(exam)
    saved = exam.serialize()
    saved["part1_index"] = 2
    with pytest.raises(ValueError, match="exhausted"):
        IELTSExamSession.restore(saved)


def test_exam_state_round_trips_with_deadline_answers_and_position():
    exam = IELTSExamSession(IELTSConfig(exam_mode="practice", parts=(1,), part1_questions=1))
    get_to_part1(exam)
    exam.handle_candidate("I spend time outdoors", 3)
    restored = IELTSExamSession.restore(exam.serialize())
    assert restored.state == IELTSState.FINISHED
    assert restored.answers == exam.answers
    assert restored.config.parts == (1,)


def test_invalid_transition_rejected_and_no_empty_answer():
    exam = IELTSExamSession()
    with pytest.raises(InvalidExamTransition):
        exam.handle_candidate("Too early", 0)
    exam.start(0)
    with pytest.raises(InvalidExamTransition):
        exam.handle_candidate("  ", 1)


def test_part_one_waits_for_each_answer_and_keeps_short_valid_answers_in_order():
    exam = IELTSExamSession(IELTSConfig(
        exam_mode="practice", parts=(1,), topics={"1": "free_time"}, part1_questions=2,
    ))
    first = exam.start(0)
    assert "full name" in first.prompt
    hometown = exam.handle_candidate("Sam", 1)
    assert "place you come from" in hometown.prompt
    transition = exam.handle_candidate("Cairo", 2)
    assert transition.prompt.startswith("Let's talk about your free time.")
    assert "free_time" not in transition.prompt
    first_question = transition.prompt.split(". ", 1)[1]
    assert exam.part1_index == 0
    with pytest.raises(InvalidExamTransition):
        exam.handle_candidate("   ", 3)
    assert exam.part1_index == 0
    assert exam.handle_candidate("Yes", 4).state == IELTSState.PART_1
    assert exam.part1_index == 1
    assert exam.selected_part1[0] == first_question
    assert exam.handle_candidate("I enjoy walking", 5).state == IELTSState.FINISHED
    assert exam.part1_index == 2


def test_part_one_full_mock_moves_to_cue_card_without_in_exam_feedback():
    exam = IELTSExamSession(IELTSConfig(part1_questions=1, part3_questions=1))
    get_to_part1(exam)
    transition = exam.handle_candidate("Sometimes, yes", 3)
    assert transition.state == IELTSState.PART_2
    assert transition.transition == IELTSState.PREPARATION
    assert transition.prompt and "task card" in transition.prompt.lower()
    assert not any(word in transition.prompt.lower() for word in ("score", "band", "correction", "mistake"))
