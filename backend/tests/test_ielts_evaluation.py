import asyncio
import json

import pytest

from app.services.evaluation.engine import (
    EvaluationEngine,
    EvaluationProviderError,
    NullPronunciationAnalyzer,
)


class FixedLanguageModel:
    def __init__(self, response=None, error=None):
        self.response = response or self.response_for([6.0, 6.5, 5.5])
        self.error = error
        self.prompts = []

    async def respond(self, messages):
        self.prompts.extend(message["content"] for message in messages)
        if self.error:
            raise self.error
        return self.response

    @staticmethod
    def response_for(bands):
        names = ["fluency_coherence", "lexical_resource", "grammatical_range_accuracy"]
        criteria = {}
        for name, band in zip(names, bands):
            criteria[name] = {
                "band_estimate": band,
                "explanation": f"Evidence supports {name} at this level.",
                "strengths": ["The answer gives a clear reason."],
                "improvements": ["Add one specific supporting detail."],
                "examples": ["I enjoy travel"],
            }
        return json.dumps({"criteria": criteria, "linguistic_analysis": {"grammar_issues": []}})


class AudioPronunciation:
    async def analyze(self, audio_metrics):
        return {
            "available": True,
            "band_estimate": 6.0,
            "explanation": "Audio analysis found generally intelligible key words.",
            "strengths": ["Key words were generally intelligible."],
            "improvements": ["Make word endings clearer."],
        }


class BrokenPronunciation:
    async def analyze(self, audio_metrics):
        raise RuntimeError("audio analyzer offline")


def run(coro):
    return asyncio.run(coro)


def transcript_answer(text="I enjoy travel because it helps me relax.", state="PART_1"):
    return {"state": state, "question_index": 0, "text": text}


def test_full_mock_scores_three_transcript_criteria_but_no_pronunciation_or_overall_without_audio():
    language_model = FixedLanguageModel()
    result = run(EvaluationEngine(language_model).evaluate_ielts(
        [transcript_answer(), transcript_answer("I also visit quiet places with my family because we discuss the stories and compare different neighborhoods.", "PART_3")],
        exam_mode="full_mock", selected_parts=[1, 2, 3], completed=True, duration_seconds=300,
    ))

    assert result.scores == {
        "fluency": 6.0, "vocabulary": 6.5, "grammar": 5.5, "pronunciation": None,
    }
    assert result.overall_band is None
    assert "overall" not in result.as_dict()["scores"]
    assert result.feedback["criteria"]["pronunciation"]["band_estimate"] is None
    assert result.feedback["criteria"]["pronunciation"]["evidence_available"] is False
    assert result.coach_exercises == [
        {"skill": "grammar", "prompt": "Explain a change you would make and give two reasons", "target_duration_seconds": 90}
    ]
    assert "infer speed, pauses, or delivery" in language_model.prompts[0]
    assert "speaking_rate_wpm" not in result.metrics["transcript"]


def test_full_mock_overall_uses_all_four_scores_and_ielts_rounding():
    result = run(EvaluationEngine(FixedLanguageModel(), AudioPronunciation()).evaluate_ielts(
        [transcript_answer(), transcript_answer("I also visit quiet places with my family because we discuss the stories and compare different neighborhoods.", "PART_3")],
        exam_mode="full_mock", selected_parts=[1, 2, 3], completed=True, duration_seconds=300,
        audio_metrics={"audio_derived": True},
    ))
    assert result.overall_band == 6.0
    assert result.as_dict()["scores"]["overall"] == 6.0
    assert EvaluationEngine.ielts_overall_band([6.0, 6.0, 6.5, 6.5]) == 6.5
    assert EvaluationEngine.ielts_overall_band([6.5, 6.5, 7.0, 7.0]) == 7.0


@pytest.mark.parametrize("part,state", [(1, "PART_1"), (2, "LONG_TURN"), (3, "PART_3")])
def test_practice_evaluates_only_selected_part_and_never_calculates_overall(part, state):
    language_model = FixedLanguageModel()
    answers = [
        transcript_answer("This unrelated answer contains many other words and should never appear.", "PART_3" if part == 1 else "PART_1"),
        transcript_answer("I enjoy travel because it helps me relax.", state),
        transcript_answer("I also visit quiet places with my family because we discuss the stories and compare different neighborhoods.", state),
    ]
    result = run(EvaluationEngine(language_model).evaluate_ielts(
        answers, exam_mode="practice", selected_parts=[part], completed=True, duration_seconds=90,
    ))
    assert "unrelated answer" not in language_model.prompts[0]
    assert result.overall_band is None
    assert "overall" not in result.as_dict()["scores"]


def test_insufficient_transcript_is_explicitly_unscored_without_calling_model():
    language_model = FixedLanguageModel()
    result = run(EvaluationEngine(language_model).evaluate_ielts(
        [transcript_answer("Yes."), transcript_answer("Sometimes.", "PART_3")],
        exam_mode="full_mock", selected_parts=[1, 2, 3], completed=True, duration_seconds=100,
    ))
    assert language_model.prompts == []
    assert result.scores["fluency"] is None
    assert result.scores["pronunciation"] is None
    assert result.overall_band is None
    assert "not enough" in result.feedback["criteria"]["fluency_coherence"]["explanation"]


def test_part_two_long_turn_answer_is_used_as_practice_evidence():
    language_model = FixedLanguageModel()
    run(EvaluationEngine(language_model).evaluate_ielts(
        [transcript_answer("I enjoy travel because it helps me relax and learn about people, their local traditions, and the history of different places.", "LONG_TURN")],
        exam_mode="practice", selected_parts=[2], completed=True, duration_seconds=100,
    ))
    assert "I enjoy travel" in language_model.prompts[0]


@pytest.mark.parametrize("response", ["not json", '{"criteria": {}}'])
def test_malformed_or_incomplete_model_output_is_rejected_for_retry(response):
    with pytest.raises(EvaluationProviderError):
        run(EvaluationEngine(FixedLanguageModel(response=response)).evaluate_ielts(
            [transcript_answer(), transcript_answer("I also visit quiet places with my family because we discuss the stories and compare different neighborhoods.", "PART_3")],
            exam_mode="full_mock", selected_parts=[1, 2, 3], completed=True, duration_seconds=300,
        ))


def test_invalid_band_and_fabricated_quote_are_rejected():
    bad_score = json.loads(FixedLanguageModel.response_for([9.5, 6.0, 6.0]))
    with pytest.raises(EvaluationProviderError):
        run(EvaluationEngine(FixedLanguageModel(response=json.dumps(bad_score))).evaluate_ielts(
            [transcript_answer(), transcript_answer("I also visit quiet places with my family because we discuss the stories and compare different neighborhoods.", "PART_3")],
            exam_mode="full_mock", selected_parts=[1, 2, 3], completed=True, duration_seconds=300,
        ))
    bad_quote = json.loads(FixedLanguageModel().response)
    bad_quote["criteria"]["lexical_resource"]["examples"] = ["I said something I never said."]
    with pytest.raises(EvaluationProviderError):
        run(EvaluationEngine(FixedLanguageModel(response=json.dumps(bad_quote))).evaluate_ielts(
            [transcript_answer(), transcript_answer("I also visit quiet places with my family because we discuss the stories and compare different neighborhoods.", "PART_3")],
            exam_mode="full_mock", selected_parts=[1, 2, 3], completed=True, duration_seconds=300,
        ))


def test_provider_failure_can_be_retried_and_does_not_fabricate_scores():
    engine = EvaluationEngine(FixedLanguageModel(error=RuntimeError("provider offline")))
    with pytest.raises(EvaluationProviderError):
        run(engine.evaluate_ielts(
            [transcript_answer(), transcript_answer("I also visit quiet places with my family because we often talk about local traditions and enjoy learning together.", "PART_3")],
            exam_mode="full_mock", selected_parts=[1, 2, 3], completed=True, duration_seconds=300,
        ))
    retry = run(EvaluationEngine(FixedLanguageModel()).evaluate_ielts(
        [transcript_answer(), transcript_answer("I also visit quiet places with my family because we discuss the stories and compare different neighborhoods.", "PART_3")],
        exam_mode="full_mock", selected_parts=[1, 2, 3], completed=True, duration_seconds=300,
    ))
    assert retry.scores["fluency"] == 6.0


def test_incomplete_mock_cannot_be_evaluated():
    with pytest.raises(ValueError, match="incomplete"):
        run(EvaluationEngine(FixedLanguageModel()).evaluate_ielts(
            [transcript_answer()], exam_mode="full_mock", selected_parts=[1, 2, 3],
            completed=False, duration_seconds=20,
        ))


def test_null_pronunciation_analyzer_explicitly_reports_missing_audio_evidence():
    result = run(EvaluationEngine(FixedLanguageModel(), NullPronunciationAnalyzer()).evaluate_ielts(
        [transcript_answer(), transcript_answer("I also visit quiet places with my family because we discuss the stories and compare different neighborhoods.", "PART_3")],
        exam_mode="full_mock", selected_parts=[1, 2, 3], completed=True, duration_seconds=300,
    ))
    assert result.feedback["criteria"]["pronunciation"]["band_estimate"] is None
    assert "text transcript alone" in result.feedback["criteria"]["pronunciation"]["explanation"]


def test_audio_analyzer_failure_keeps_transcript_feedback_and_leaves_pronunciation_unknown():
    result = run(EvaluationEngine(FixedLanguageModel(), BrokenPronunciation()).evaluate_ielts(
        [transcript_answer(), transcript_answer("I also visit quiet places with my family because we discuss the stories and compare different neighborhoods.", "PART_3")],
        exam_mode="full_mock", selected_parts=[1, 2, 3], completed=True, duration_seconds=300,
    ))
    assert result.scores["fluency"] == 6.0
    assert result.scores["pronunciation"] is None
    assert result.overall_band is None
    assert "failed" in result.feedback["criteria"]["pronunciation"]["explanation"]
