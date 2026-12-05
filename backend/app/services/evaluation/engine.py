from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from itertools import pairwise
from typing import Any, ClassVar, Protocol

from app.services.ai.providers import LanguageModel


class PronunciationAnalyzer(Protocol):
    async def analyze(self, audio_metrics: dict[str, Any] | None) -> dict[str, Any]: ...


class EvaluationProviderError(RuntimeError):
    """Evaluation could not produce a validated response and can be retried."""


class NullPronunciationAnalyzer:
    async def analyze(self, audio_metrics: dict[str, Any] | None) -> dict[str, Any]:
        return {
            "available": False,
            "intelligibility": None,
            "word_stress": None,
            "issues": [],
            "note": "No phoneme-level pronunciation provider is configured yet.",
        }


@dataclass(frozen=True)
class SpeechMetrics:
    word_count: int
    duration_seconds: int
    speaking_rate_wpm: float
    filler_count: int
    repetition_count: int
    pause_count: int
    vocabulary_diversity: float
    sentence_count: int
    average_sentence_length: float
    complex_sentence_ratio: float


@dataclass(frozen=True)
class EvaluationResult:
    scores: dict[str, float | None]
    overall_band: float | None
    metrics: dict[str, Any]
    feedback: dict[str, Any]
    recommendations: list[str]
    coach_exercises: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        result = asdict(self)
        if self.overall_band is not None:
            result["scores"]["overall"] = self.overall_band
        else:
            result["scores"].pop("overall", None)
        return result


class EvaluationEngine:
    IELTS_CRITERIA: ClassVar[dict[str, str]] = {
        "fluency_coherence": "Fluency and Coherence",
        "lexical_resource": "Lexical Resource",
        "grammatical_range_accuracy": "Grammatical Range and Accuracy",
    }

    def __init__(
        self,
        language_model: LanguageModel | None = None,
        pronunciation_analyzer: PronunciationAnalyzer | None = None,
    ) -> None:
        self.language_model = language_model
        self.pronunciation_analyzer = pronunciation_analyzer or NullPronunciationAnalyzer()

    async def evaluate(
        self,
        transcript: list[dict[str, str]],
        duration_seconds: int,
        audio_metrics: dict[str, Any] | None = None,
    ) -> EvaluationResult:
        candidate_text = " ".join(
            message["text"] for message in transcript if message.get("role") == "user"
        ).strip()
        metrics = self.speech_metrics(candidate_text, duration_seconds)
        try:
            pronunciation = await self.pronunciation_analyzer.analyze(audio_metrics)
        except Exception:  # noqa: BLE001 - analyzer outages must not invalidate transcript feedback
            pronunciation = {"available": False, "note": "Audio-derived pronunciation analysis failed."}
        linguistic = await self._linguistic_analysis(candidate_text, metrics)
        scores = self._scores(metrics, linguistic, pronunciation)
        weaknesses = self._weaknesses(scores, metrics, pronunciation)
        recommendations = self._recommendations(weaknesses, metrics)
        exercises = self._exercises(weaknesses)
        feedback = {
            "strengths": self._strengths(scores, metrics),
            "weaknesses": weaknesses,
            "examples": linguistic.get("examples", []),
            "linguistic_analysis": linguistic,
            "pronunciation": pronunciation,
            "estimate_notice": "AI estimate only. This is not an official IELTS score.",
        }
        return EvaluationResult(
            scores=scores,
            overall_band=round(sum(scores.values()) / len(scores), 1),
            metrics={"speech": asdict(metrics), "pronunciation": pronunciation},
            feedback=feedback,
            recommendations=recommendations,
            coach_exercises=exercises,
        )

    async def evaluate_ielts(
        self,
        answers: list[dict[str, Any]],
        *,
        exam_mode: str,
        selected_parts: list[int],
        completed: bool,
        duration_seconds: int,
        audio_metrics: dict[str, Any] | None = None,
    ) -> EvaluationResult:
        """Evaluate only persisted IELTS answers with evidence-aware band estimates."""
        if exam_mode not in {"full_mock", "practice"}:
            raise ValueError("Unknown IELTS exam mode")
        if (
            not selected_parts
            or any(isinstance(part, bool) or not isinstance(part, int) or part not in {1, 2, 3} for part in selected_parts)
            or len(set(selected_parts)) != len(selected_parts)
        ):
            raise ValueError("Invalid IELTS practice parts")
        if not completed:
            raise ValueError("An incomplete IELTS session cannot be evaluated as completed")
        if exam_mode == "full_mock" and selected_parts != [1, 2, 3]:
            raise ValueError("A Full Mock must include Parts 1, 2, and 3")

        allowed_states = {f"PART_{part}" for part in selected_parts}
        if 2 in selected_parts:
            allowed_states.add("LONG_TURN")
        candidate_answers = [
            " ".join(str(answer.get("text", "")).split())
            for answer in answers
            if isinstance(answer, dict) and answer.get("state") in allowed_states and isinstance(answer.get("text"), str)
            and answer.get("text", "").strip()
        ]
        text = " ".join(candidate_answers).strip()
        words = re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", text)
        sentences = [part.strip() for part in re.split(r"[.!?]+", text) if part.strip()]
        transcript_metrics = {
            "evidence_source": "candidate_transcript",
            "answer_count": len(candidate_answers),
            "word_count": len(words),
            "sentence_count": len(sentences),
            "vocabulary_diversity": round(len({word.casefold() for word in words}) / len(words), 3) if words else None,
            "repeated_adjacent_words": sum(
                left.casefold() == right.casefold() for left, right in pairwise(words)
            ),
        }
        sufficient_text = len(words) >= 20 and (
            len(candidate_answers) >= 2 or (selected_parts == [2] and len(candidate_answers) == 1)
        )
        linguistic = self._unknown_ielts_criteria(
            "There is not enough candidate transcript evidence for a reliable estimate."
        )
        if sufficient_text and self.language_model:
            try:
                linguistic = await self._ielts_criteria_analysis(text)
            except Exception as error:
                raise EvaluationProviderError(
                    "IELTS language evaluation was unavailable or failed response validation."
                ) from error
        elif sufficient_text:
            linguistic = self._unknown_ielts_criteria(
                "Language analysis is unavailable; no criterion bands were estimated."
            )

        try:
            pronunciation = await self.pronunciation_analyzer.analyze(audio_metrics)
        except Exception:  # noqa: BLE001 - provider errors become an explicit unavailable result
            pronunciation = {
                "available": False,
                "note": "Audio-derived pronunciation analysis failed; pronunciation cannot be assessed from a text transcript alone.",
            }
        if not isinstance(pronunciation, dict):
            pronunciation = {"available": False, "note": "Audio-derived pronunciation evidence is unavailable."}
        pronunciation_score = self._validated_band(pronunciation.get("band_estimate")) if pronunciation.get("available") is True else None
        if pronunciation_score is None:
            pronunciation_feedback = {
                "band_estimate": None,
                "explanation": (
                    f"{pronunciation.get('note')} Pronunciation cannot be assessed from a text transcript alone."
                    if pronunciation.get("note")
                    else "Pronunciation cannot be assessed from a text transcript alone."
                ),
                "strengths": [],
                "improvements": ["Use an audio-based assessment to receive pronunciation feedback."],
                "examples": [],
                "evidence_available": False,
            }
        else:
            pronunciation_feedback = {
                "band_estimate": pronunciation_score,
                "explanation": str(pronunciation.get("explanation", "Estimated from supplied audio-derived analysis.")),
                "strengths": self._string_list(pronunciation.get("strengths")),
                "improvements": self._string_list(pronunciation.get("improvements")),
                "examples": [],
                "evidence_available": True,
            }

        scores: dict[str, float | None] = {
            "fluency": linguistic["criteria"]["fluency_coherence"]["band_estimate"],
            "vocabulary": linguistic["criteria"]["lexical_resource"]["band_estimate"],
            "grammar": linguistic["criteria"]["grammatical_range_accuracy"]["band_estimate"],
            "pronunciation": pronunciation_score,
        }
        all_available = all(scores[key] is not None for key in ("fluency", "vocabulary", "grammar", "pronunciation"))
        overall_band = self.ielts_overall_band([float(value) for value in scores.values()]) if exam_mode == "full_mock" and all_available else None
        criteria = dict(linguistic["criteria"])
        criteria["pronunciation"] = pronunciation_feedback
        feedback = {
            "criteria": criteria,
            "strengths": [item for criterion in criteria.values() for item in criterion["strengths"]][:6],
            "weaknesses": [item for criterion in criteria.values() for item in criterion["improvements"]][:6],
            "examples": [item for criterion in criteria.values() for item in criterion["examples"]][:8],
            "linguistic_analysis": linguistic.get("linguistic_analysis", {}),
            "pronunciation": pronunciation,
            "estimate_notice": "AI practice estimate only. This is not an official IELTS result.",
            "overall_band_available": overall_band is not None,
        }
        recommendations = list(dict.fromkeys(feedback["weaknesses"]))[:6]
        return EvaluationResult(
            scores=scores,
            overall_band=overall_band,
            metrics={"transcript": transcript_metrics, "pronunciation": pronunciation},
            feedback=feedback,
            recommendations=recommendations,
            coach_exercises=self._exercises(
                [key for key, score in scores.items() if score is not None and score < 6]
            ),
        )

    async def _ielts_criteria_analysis(self, text: str) -> dict[str, Any]:
        assert self.language_model is not None
        prompt = (
            "Assess this IELTS Speaking transcript for practice feedback. Return JSON only with a criteria object "
            "containing fluency_coherence, lexical_resource, grammatical_range_accuracy. Each criterion must have "
            "band_estimate (number 0 to 9 in 0.5 increments), explanation, strengths (array), improvements (array), "
            "and examples (array). Ground examples in exact words from the transcript. Do not assess pronunciation. "
            "For fluency, use only organization, linking, repetition, or transcript-visible hesitation words; do not "
            "infer speed, pauses, or delivery. Be conservative and leave a band null if evidence is insufficient. "
            "Also return linguistic_analysis as an object. Transcript:\n" + text
        )
        raw = await self.language_model.respond([{"role": "user", "content": prompt}])
        parsed = self._parse_json(raw)
        return self._validate_ielts_analysis(parsed, text)

    @classmethod
    def _validate_ielts_analysis(cls, payload: dict[str, Any], transcript: str) -> dict[str, Any]:
        raw_criteria = payload.get("criteria")
        if not isinstance(raw_criteria, dict):
            raise TypeError("IELTS criteria are missing")
        result: dict[str, Any] = {"criteria": {}, "linguistic_analysis": payload.get("linguistic_analysis", {})}
        transcript_folded = transcript.casefold()
        for key, label in cls.IELTS_CRITERIA.items():
            item = raw_criteria.get(key)
            if not isinstance(item, dict):
                raise TypeError(f"Missing IELTS criterion: {label}")
            band = cls._validated_band(item.get("band_estimate"))
            explanation = item.get("explanation")
            if not isinstance(explanation, str) or not explanation.strip():
                raise ValueError(f"Missing explanation for {label}")
            examples = [
                example for example in cls._string_list(item.get("examples"))
                if example.casefold() in transcript_folded
            ]
            if item.get("examples") and not examples:
                # A fabricated quote invalidates this response rather than being shown as evidence.
                raise ValueError(f"Examples for {label} do not match the candidate transcript")
            strengths = cls._string_list(item.get("strengths"))
            improvements = cls._string_list(item.get("improvements"))
            if band is not None and (not strengths or not improvements):
                raise ValueError(f"Criterion feedback is incomplete for {label}")
            result["criteria"][key] = {
                "band_estimate": band,
                "explanation": explanation.strip(),
                "strengths": strengths,
                "improvements": improvements,
                "examples": examples,
                "evidence_available": band is not None,
            }
        if not isinstance(result["linguistic_analysis"], dict):
            result["linguistic_analysis"] = {}
        return result

    @classmethod
    def _unknown_ielts_criteria(cls, explanation: str) -> dict[str, Any]:
        return {
            "criteria": {
                key: {
                    "band_estimate": None,
                    "explanation": explanation,
                    "strengths": [],
                    "improvements": ["Provide more candidate speech for a reliable criterion estimate."],
                    "examples": [],
                    "evidence_available": False,
                }
                for key in cls.IELTS_CRITERIA
            },
            "linguistic_analysis": {},
        }

    @staticmethod
    def _validated_band(value: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("IELTS band must be numeric or null")
        band = float(value)
        if not math.isfinite(band) or not 0 <= band <= 9 or band * 2 != round(band * 2):
            raise ValueError("IELTS band must be between 0 and 9 in 0.5 increments")
        return band

    @staticmethod
    def _string_list(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [item.strip() for item in value if isinstance(item, str) and item.strip()][:6]

    @staticmethod
    def ielts_overall_band(criterion_bands: list[float]) -> float:
        if len(criterion_bands) != 4 or any(
            not math.isfinite(score) or score < 0 or score > 9 or score * 2 != round(score * 2)
            for score in criterion_bands
        ):
            raise ValueError("Overall IELTS band requires four valid criterion bands")
        mean = sum(criterion_bands) / 4
        return math.floor(mean * 2 + 0.5) / 2

    @staticmethod
    def speech_metrics(text: str, duration_seconds: int) -> SpeechMetrics:
        words = re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", text.lower())
        word_count = len(words)
        effective_duration = duration_seconds or max(1, round(word_count / 2.0))
        sentences = [part for part in re.split(r"[.!?]+", text) if part.strip()]
        sentence_count = len(sentences) or (1 if words else 0)
        filler_words = {"um", "uh", "erm", "well", "like", "actually", "you know"}
        filler_count = sum(1 for word in words if word in filler_words)
        repetition_count = sum(1 for first, second in pairwise(words) if first == second)
        unique_count = len(set(words))
        complex_markers = {"because", "although", "while", "which", "that", "however", "therefore"}
        complex_sentences = sum(
            1 for sentence in sentences if complex_markers.intersection(set(re.findall(r"[A-Za-z]+", sentence.lower())))
        )
        return SpeechMetrics(
            word_count=word_count,
            duration_seconds=effective_duration,
            speaking_rate_wpm=round(word_count / effective_duration * 60, 1),
            filler_count=filler_count,
            repetition_count=repetition_count,
            pause_count=max(0, text.count("...")),
            vocabulary_diversity=round(unique_count / word_count, 3) if word_count else 0,
            sentence_count=sentence_count,
            average_sentence_length=round(word_count / sentence_count, 1) if sentence_count else 0,
            complex_sentence_ratio=round(complex_sentences / sentence_count, 3) if sentence_count else 0,
        )

    async def _linguistic_analysis(self, text: str, metrics: SpeechMetrics) -> dict[str, Any]:
        fallback = {
            "grammar_issues": [],
            "grammar_complexity": "basic" if metrics.complex_sentence_ratio < 0.25 else "developing",
            "advanced_vocabulary": [],
            "repeated_words": [],
            "examples": [],
        }
        if not self.language_model or not text:
            return fallback
        prompt = (
            "Analyze this IELTS Speaking candidate transcript. Return JSON only with keys "
            "grammar_issues (array of short strings), grammar_complexity (basic/developing/varied), "
            "advanced_vocabulary (array), repeated_words (array), examples (array of actionable examples). "
            "Do not score pronunciation or invent audio evidence. Transcript:\n" + text
        )
        try:
            response = await self.language_model.respond([{"role": "user", "content": prompt}])
            parsed = self._parse_json(response)
            return {**fallback, **parsed}
        except Exception:  # noqa: BLE001 - legacy evaluator falls back when optional analysis fails
            return fallback

    @staticmethod
    def _parse_json(response: str) -> dict[str, Any]:
        match = re.search(r"\{.*\}", response, re.DOTALL)
        if not match:
            return {}
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else {}

    @staticmethod
    def _scores(metrics: SpeechMetrics, linguistic: dict[str, Any], pronunciation: dict[str, Any]) -> dict[str, float]:
        fluency = 5.0 + min(2.0, max(-2.0, (metrics.speaking_rate_wpm - 90) / 60))
        fluency -= min(1.5, metrics.filler_count / max(metrics.word_count, 1) * 8)
        fluency -= min(0.8, metrics.repetition_count / max(metrics.word_count, 1) * 8)
        vocabulary = 4.5 + min(2.5, metrics.vocabulary_diversity * 3)
        vocabulary += min(0.8, len(linguistic.get("advanced_vocabulary", [])) / 8)
        grammar = 4.5 + min(2.5, metrics.complex_sentence_ratio * 4)
        grammar -= min(1.5, len(linguistic.get("grammar_issues", [])) * 0.25)
        pronunciation_score = 5.5
        if pronunciation.get("available") and pronunciation.get("intelligibility") is not None:
            pronunciation_score = 3 + float(pronunciation["intelligibility"]) * 6
        return {key: round(max(0, min(9, value)) * 2) / 2 for key, value in {
            "fluency": fluency,
            "vocabulary": vocabulary,
            "grammar": grammar,
            "pronunciation": pronunciation_score,
        }.items()}

    @staticmethod
    def _strengths(scores: dict[str, float], metrics: SpeechMetrics) -> list[str]:
        strengths = []
        if scores["fluency"] >= 6:
            strengths.append("Your speaking rate supports a steady response flow.")
        if metrics.vocabulary_diversity >= 0.55:
            strengths.append("You used a reasonably varied vocabulary.")
        if metrics.complex_sentence_ratio >= 0.25:
            strengths.append("You attempted connected and complex sentence structures.")
        return strengths or ["You completed the speaking sample and communicated your main ideas."]

    @staticmethod
    def _weaknesses(scores: dict[str, float], metrics: SpeechMetrics, pronunciation: dict[str, Any]) -> list[str]:
        weaknesses = [key for key, score in scores.items() if score < 6]
        if metrics.filler_count > 2 and "fluency" not in weaknesses:
            weaknesses.append("fluency")
        if not pronunciation.get("available") and "pronunciation" not in weaknesses:
            weaknesses.append("pronunciation")
        return weaknesses[:3]

    @staticmethod
    def _recommendations(weaknesses: list[str], metrics: SpeechMetrics) -> list[str]:
        recommendations = []
        if "fluency" in weaknesses:
            recommendations.append("Use a two-second pause instead of fillers, then continue with one clear idea.")
        if "vocabulary" in weaknesses:
            recommendations.append("Replace repeated general words with one precise word before adding another idea.")
        if "grammar" in weaknesses:
            recommendations.append("Join two short ideas with because, although, or which to practise complex sentences.")
        if "pronunciation" in weaknesses:
            recommendations.append("Record a short answer and replay it, checking whether every key word is intelligible.")
        return recommendations or ["Keep extending answers with a reason and a specific example."]

    @staticmethod
    def _exercises(weaknesses: list[str]) -> list[dict[str, Any]]:
        catalog = {
            "fluency": ("Describe a familiar routine without stopping", 60),
            "vocabulary": ("Compare two places, products, or experiences using precise adjectives", 75),
            "grammar": ("Explain a change you would make and give two reasons", 90),
            "pronunciation": ("Describe a memorable event clearly, stressing the important words", 60),
        }
        return [
            {"skill": skill, "prompt": catalog[skill][0], "target_duration_seconds": catalog[skill][1]}
            for skill in weaknesses if skill in catalog
        ]

    @staticmethod
    def compare_attempts(previous: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
        improvements = []
        remaining = []
        for skill in ("fluency", "vocabulary", "grammar", "pronunciation"):
            before = float(previous.get(skill, 0))
            after = float(current.get(skill, 0))
            if after > before:
                improvements.append(f"{skill.title()} improved from {before:g} to {after:g}.")
            elif after <= before:
                remaining.append(skill)
        return {"improvements": improvements, "remaining_weaknesses": remaining}
