from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator


class AuthInput(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=100)


class LoginInput(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class PreferencesInput(BaseModel):
    display_name: str | None = Field(default=None, max_length=100)
    voice: str = Field(default="Kore", max_length=60)
    speaking_style: str = Field(default="natural", max_length=40)
    auto_start: bool = True


class UserOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    email: EmailStr
    display_name: str
    preferences: dict[str, Any]
    created_at: datetime


class ConversationCreate(BaseModel):
    topic: str = Field(default="Free Conversation", min_length=1, max_length=120)
    mode: Literal["general", "ielts"] = "general"
    exam_config: "IELTSSetup | None" = None

    @model_validator(mode="after")
    def validate_exam_config(self):
        if self.mode == "ielts" and self.exam_config is None:
            self.exam_config = IELTSSetup()
        elif self.mode != "ielts" and self.exam_config is not None:
            raise ValueError("Exam configuration is only valid for IELTS sessions")
        return self


class IELTSSetup(BaseModel):
    mode: Literal["full_mock", "practice"] = "full_mock"
    parts: list[int] = Field(default_factory=lambda: [1, 2, 3], min_length=1, max_length=3)
    topics: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_parts(self):
        from app.services.ielts.engine import IELTSConfig, IELTSExamSession
        from app.services.ielts.question_bank import QUESTION_BANK
        if any(part not in (1, 2, 3) for part in self.parts) or len(set(self.parts)) != len(self.parts):
            raise ValueError("Choose each IELTS part at most once")
        if self.mode == "full_mock" and self.parts != [1, 2, 3]:
            raise ValueError("Full Mock runs Parts 1, 2, and 3 in order")
        if "1" in self.topics and self.topics["1"] not in QUESTION_BANK.part1_topic_ids:
            raise ValueError("Unknown Part 1 topic")
        if "2" in self.topics and self.topics["2"] not in QUESTION_BANK.cue_card_ids:
            raise ValueError("Unknown Part 2 cue card")
        if "3" in self.topics and self.topics["3"] not in QUESTION_BANK.cue_card_ids:
            raise ValueError("Unknown Part 3 topic")
        # Keep selection behavior and bounds in one place.
        IELTSExamSession(IELTSConfig(exam_mode=self.mode, parts=tuple(self.parts), topics=self.topics))
        return self


class ConversationOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    topic: str
    mode: str
    started_at: datetime
    ended_at: datetime | None
    duration_seconds: int
    summary: str | None
    feedback: dict[str, Any]
    exam_config: dict[str, Any] | None = None


class MessageOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    role: str
    text: str
    created_at: datetime
    sequence: int


class ConversationDetail(ConversationOutput):
    messages: list[MessageOutput]


class EndConversationInput(BaseModel):
    duration_seconds: int = Field(ge=0, le=86400)


class TopicOutput(BaseModel):
    id: str
    title: str
    description: str
    prompt: str


class EvaluationOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    conversation_id: str
    scores: dict[str, Any]
    metrics: dict[str, Any]
    feedback: dict[str, Any]
    recommendations: list[str]
    coach_exercises: list[dict[str, Any]]
    is_ai_estimate: bool
    created_at: datetime


class IELTSHistoryItem(BaseModel):
    conversation_id: str
    started_at: datetime
    ended_at: datetime | None
    mode: Literal["full_mock", "practice"]
    parts: list[int]
    status: Literal["active", "completed", "incomplete"]
    evaluation_status: Literal["not_ready", "pending", "available"]
    overall_band: float | None = None


class IELTSReportEvaluation(BaseModel):
    scores: dict[str, float | None]
    feedback: dict[str, Any]
    recommendations: list[str]
    is_ai_estimate: bool


class IELTSReportOutput(BaseModel):
    conversation_id: str
    started_at: datetime
    ended_at: datetime | None
    duration_seconds: int
    mode: Literal["full_mock", "practice"]
    parts: list[int]
    status: Literal["completed", "incomplete"]
    evaluation_status: Literal["not_ready", "pending", "available"]
    evaluation: IELTSReportEvaluation | None
    answers: list[dict[str, Any]]


class PracticeCreate(BaseModel):
    skill: str = Field(min_length=1, max_length=60)
    prompt: str = Field(min_length=1, max_length=500)
    target_duration_seconds: int = Field(default=60, ge=15, le=600)


class PracticeOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    conversation_id: str
    evaluation_id: str
    skill: str
    prompt: str
    target_duration_seconds: int
    transcript: str
    metrics: dict[str, Any]
    comparison: dict[str, Any]
    created_at: datetime
