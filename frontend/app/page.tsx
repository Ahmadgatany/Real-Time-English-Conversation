"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { PcmStreamPlayer } from "./pcm-stream-player";
import { MAX_RECONNECT_ATTEMPTS, reconnectDelay } from "./reconnect-policy";
import { createBenchmarkId } from "./benchmark-ids";
import { BufferedPcmOutput } from "./buffered-pcm-output";
import { actualOutputTransportMode } from "./benchmark-metadata";
import { canRecordIELTSAnswer, formatIELTSProgress } from "./ielts-progress";
import { formatIELTSBand, formatIELTSParts, requestIELTSReportPdfDownload } from "./ielts-report";
import { buildIELTSSetup, formatIELTSTimer, getIELTSRecordAction, getIELTSStatus, toggleIELTSPartSelection } from "./ielts-ui";
import { getIELTSHistoryAction, getIELTSHistoryViewState, getIELTSSessionDestination } from "./ielts-navigation";
import { IELTSIncrementalAudioUpload, sendIELTSRecording } from "./ielts-audio-upload";
import { getIELTSPcmChunkError, getIELTSPcmEndError, getIELTSPromptRecovery } from "./ielts-pcm-protocol";
import { resolveServiceUrls } from "./service-urls";
import { elapsedSeconds, formatElapsedTime, MAX_GENERAL_SESSION_SECONDS, parseUtcTimestamp } from "./conversation-timer";

type CapturedLatencyTurn = {
  end_of_speech_to_first_text_ms: number | null;
  backend_end_of_speech_to_first_gemini_audio_ms: number | null;
  backend_end_of_speech_to_first_audio_sent_ms: number | null;
  frontend_end_of_speech_to_first_audio_ms: number | null;
  frontend_end_of_speech_to_playback_start_ms: number | null;
  backend_audio_generation_complete_ms: number | null;
  backend_first_gemini_audio_to_generation_complete_ms: number | null;
  backend_gemini_first_chunk_to_first_send_ms: number | null;
  backend_last_audio_send_to_generation_complete_ms: number | null;
  frontend_audio_chunk_intervals_ms: number[];
  backend_gemini_audio_chunk_intervals_ms: number[];
  frontend_playback_complete_ms: number | null;
  backend_audio_chunk_intervals_ms: number[];
};

type User = { id: string; email: string; display_name: string; preferences: Preferences };
type Preferences = { voice: string; speaking_style: string; auto_start: boolean };
type Topic = { id: string; title: string; description: string; prompt: string };
type ExamSetup = { mode: "full_mock" | "practice"; parts: number[]; topics: Record<string, string> };
type ExamCueCard = { topic: string; prompt: string; points: string[] };
type Conversation = { id: string; topic: string; mode: "general" | "ielts" | "practice"; started_at: string; ended_at: string | null; duration_seconds: number; summary: string | null; feedback: Record<string, unknown>; exam_config?: ExamSetup | null };
type CriterionFeedback = { band_estimate: number | null; explanation: string; strengths: string[]; improvements: string[]; examples: string[]; evidence_available?: boolean };
type Evaluation = { id: string; conversation_id: string; scores: Record<string, number | null>; metrics: Record<string, unknown>; feedback: { strengths: string[]; weaknesses: string[]; examples: string[]; estimate_notice: string; criteria?: Record<string, CriterionFeedback>; overall_band_available?: boolean }; recommendations: string[]; coach_exercises: Exercise[]; is_ai_estimate: boolean; created_at: string };
type IELTSHistoryItem = { conversation_id: string; started_at: string; ended_at: string | null; mode: "full_mock" | "practice"; parts: number[]; status: "active" | "completed" | "incomplete"; evaluation_status: "not_ready" | "pending" | "available"; overall_band: number | null };
type IELTSReportEvaluation = { scores: Record<string, number | null>; feedback: { estimate_notice?: string; criteria?: Record<string, CriterionFeedback> }; recommendations: string[]; is_ai_estimate: boolean };
type IELTSReport = { conversation_id: string; started_at: string; ended_at: string | null; duration_seconds: number; mode: "full_mock" | "practice"; parts: number[]; status: "completed" | "incomplete"; evaluation_status: "not_ready" | "pending" | "available"; evaluation: IELTSReportEvaluation | null; answers: Array<{ part: number; question: string; answer: string }> };
type Exercise = { skill: string; prompt: string; target_duration_seconds: number };
type PracticeAttempt = { id: string; conversation_id: string; evaluation_id: string; skill: string; prompt: string; target_duration_seconds: number; transcript: string; metrics: Record<string, number>; comparison: { improvements?: string[]; remaining_weaknesses?: string[] } };
type Progress = { score_history: Array<{ created_at: string; scores: Record<string, number>; kind: string }>; trends: Record<string, { latest: number | null; change: number }>; recurring_weaknesses: string[]; recommended_next: Exercise; cost: { total_usd: number; records: number } };
type Line = { role: "user" | "assistant"; text: string };
type BenchmarkDocument = { schema_version: number; conversation_id: string; generated_at: string; updated_at?: string; metadata: Record<string, unknown> & { capture_id: string; export_id: string }; completed_turns: CapturedLatencyTurn[]; turn_ids: string[]; turn_timestamps: string[] };
type View = "home" | "ielts_setup" | "conversation" | "incomplete" | "evaluation" | "ielts_report" | "progress" | "history" | "profile" | "settings";

const { apiBase, websocketBase } = resolveServiceUrls({
  production: process.env.NODE_ENV === "production",
  apiUrl: process.env.NEXT_PUBLIC_API_URL,
  websocketUrl: process.env.NEXT_PUBLIC_WS_URL,
});

async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, { ...options, credentials: "include", headers: { "Content-Type": "application/json", ...options.headers } });
  if (!response.ok) throw new Error((await response.json().catch(() => null))?.detail ?? "Something went wrong");
  return response.status === 204 ? (undefined as T) : response.json();
}

export default function HomePage() {
  const [user, setUser] = useState<User | null>(null);
  const [view, setView] = useState<View>("home");
  const [topics, setTopics] = useState<Topic[]>([]);
  const [history, setHistory] = useState<Conversation[]>([]);
  const [activeConversation, setActiveConversation] = useState<Conversation | null>(null);
  const [evaluationId, setEvaluationId] = useState<string | null>(null);
  const [evaluationPractice, setEvaluationPractice] = useState(false);
  const [reportConversationId, setReportConversationId] = useState<string | null>(null);
  const [practiceAttemptId, setPracticeAttemptId] = useState<string | null>(null);
  const ieltsStartPendingRef = useRef(false);
  const ieltsAudioContextRef = useRef<AudioContext | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    Promise.all([api<User>("/api/auth/me"), api<Topic[]>("/api/topics"), api<Conversation | null>("/api/conversations/active-ielts"), api<Conversation | null>("/api/conversations/active-general")])
      .then(([currentUser, availableTopics, activeExam, activeGeneral]) => {
        setUser(currentUser);
        setTopics(availableTopics);
        if (activeExam || activeGeneral) { setActiveConversation(activeExam ?? activeGeneral); setView("conversation"); }
      })
      .catch(() => undefined)
      .finally(() => setLoading(false));
  }, []);

  async function signOut() {
    await api<void>("/api/auth/logout", { method: "POST" });
    setUser(null);
    setView("home");
  }

  async function authenticated(currentUser: User) {
    setUser(currentUser);
    try {
      const activeExam = await api<Conversation | null>("/api/conversations/active-ielts");
      const activeGeneral = await api<Conversation | null>("/api/conversations/active-general");
      if (activeExam || activeGeneral) { setActiveConversation(activeExam ?? activeGeneral); setView("conversation"); }
    } catch { /* A signed-in user can still use the rest of the application. */ }
  }

  async function startConversation(topic: string, mode: "general" | "ielts" = "general", exam_config?: ExamSetup) {
    if (mode === "ielts" && ieltsStartPendingRef.current) return;
    if (mode === "ielts") ieltsStartPendingRef.current = true;
    try {
      if (mode === "ielts" && typeof window !== "undefined" && "AudioContext" in window) {
        const currentContext = ieltsAudioContextRef.current;
        const audioContext = currentContext && currentContext.state !== "closed" ? currentContext : new AudioContext({ sampleRate: 16000 });
        ieltsAudioContextRef.current = audioContext;
        if (audioContext.state === "suspended") await audioContext.resume();
      }
      if (mode === "ielts") {
        const activeExam = await api<Conversation | null>("/api/conversations/active-ielts");
        if (activeExam) { setActiveConversation(activeExam); setView("conversation"); return; }
      }
      const conversation = await api<Conversation>("/api/conversations", { method: "POST", body: JSON.stringify({ topic, mode, exam_config }) });
      setActiveConversation(conversation);
      setView("conversation");
    } catch (reason) {
      if (mode === "ielts") {
        const activeExam = await api<Conversation | null>("/api/conversations/active-ielts").catch(() => null);
        if (activeExam) { setActiveConversation(activeExam); setView("conversation"); return; }
      }
      setError(reason instanceof Error ? reason.message : "Could not start conversation");
    } finally {
      if (mode === "ielts") ieltsStartPendingRef.current = false;
    }
  }

  if (loading) return <main className="app-loading">Loading your space...</main>;
  if (!user) return <AuthScreen onAuthenticated={authenticated} />;

  return (
    <main className="app-shell">
      <aside className="sidebar">
        <div className="brand">say<span>.</span></div>
        <nav aria-label="Main navigation">
          {(["home", "conversation", "evaluation", "progress", "history", "profile", "settings"] as View[]).map((item) => (
            <button key={item} className={view === item ? "nav-item active" : "nav-item"} onClick={() => setView(item)}>
              <span className="nav-mark"><NavigationIcon item={item} /></span>
              {item[0].toUpperCase() + item.slice(1)}
            </button>
          ))}
        </nav>
        <button className="sign-out" onClick={signOut}>Sign out</button>
      </aside>
      <section className="app-content">
        <header className="topbar"><span>{view === "ielts_report" ? "IELTS exam report" : view === "evaluation" ? "Evaluation" : view === "progress" ? "Progress" : view === "conversation" && activeConversation?.mode === "ielts" ? "IELTS Speaking" : "General conversation"}</span><span className="user-chip">{user.display_name.slice(0, 1).toUpperCase()}</span></header>
        {error && <div className="notice error">{error}<button onClick={() => setError("")}>Dismiss</button></div>}
        {view === "home" && <HomeView user={user} topics={topics} onStart={(topic, mode) => mode === "ielts" ? setView("ielts_setup") : startConversation(topic, mode)} onHistory={() => setView("history")} />}
        {view === "ielts_setup" && <IELTSSetupView onBack={() => setView("home")} onStart={(setup) => startConversation(setup.mode === "full_mock" ? "IELTS Full Mock" : "IELTS Part Practice", "ielts", setup)} />}
        {view === "incomplete" && activeConversation && <div className="page"><p className="eyebrow">IELTS attempt · incomplete</p><h1>This session ended early.</h1><p>Your attempt is saved as incomplete. It is not a completed Full Mock and has no overall mock band.</p><button className="quiet-button" onClick={() => { setActiveConversation(null); setView("history"); }}>Back to history</button><button className="primary-button" onClick={() => setView("ielts_setup")}>Start a new IELTS session</button></div>}
        {view === "conversation" && activeConversation && <ConversationView conversation={activeConversation} prewarmedAudioContext={activeConversation.mode === "ielts" ? ieltsAudioContextRef.current : null} onDone={(finished) => { const destination = getIELTSSessionDestination(finished.mode, finished.mode === "ielts" ? finished.feedback.completed === true : finished.ended_at !== null); if (destination === "report") { setReportConversationId(finished.id); setEvaluationId(finished.id); setEvaluationPractice(finished.exam_config?.mode === "practice"); setView("ielts_report"); } else if (destination === "evaluation") { setView("evaluation"); } else { setView("history"); } setActiveConversation(null); }} />}
        {view === "evaluation" && evaluationId && <EvaluationView evaluationId={evaluationId} isPractice={evaluationPractice} practiceAttemptId={practiceAttemptId} onStartPractice={(attempt) => { setPracticeAttemptId(attempt.id); setActiveConversation({ id: attempt.conversation_id, topic: attempt.prompt, mode: "practice", started_at: new Date().toISOString(), ended_at: null, duration_seconds: 0, summary: null, feedback: {} }); setView("conversation"); }} />}
        {view === "ielts_report" && reportConversationId && <IELTSReportView conversationId={reportConversationId} onBack={() => setView("history")} />}
        {view === "progress" && <ProgressView />}
        {view === "history" && <HistoryView onSelect={(item) => { if (getIELTSHistoryAction(item.status) === "report") { setReportConversationId(item.conversation_id); setEvaluationId(item.conversation_id); setEvaluationPractice(item.mode === "practice"); setView("ielts_report"); } else { void api<Conversation>(`/api/conversations/${item.conversation_id}`).then((conversation) => { setActiveConversation(conversation); setView("conversation"); }).catch((reason) => setError(reason instanceof Error ? reason.message : "Could not resume this IELTS session")); } }} onSelectConversation={(conversation) => { setActiveConversation(conversation); setView("conversation"); }} />}
        {view === "profile" && <ProfileView user={user} onSaved={setUser} />}
        {view === "settings" && <SettingsView user={user} onSaved={setUser} />}
      </section>
    </main>
  );
}

function NavigationIcon({ item }: { item: View }) {
  const paths: Record<View, string> = {
    home: "M3 10.5 12 3l9 7.5M5.5 9v11h13V9M9.5 20v-6h5v6",
    ielts_setup: "M4 5h16v14H4zM8 9h8M8 13h5",
    conversation: "M4 5h16v12H10l-6 4zM8 10h8M8 13h5",
    incomplete: "M4 5h16v14H4zM8 9h8M8 13h5",
    evaluation: "m12 3 2.7 5.5 6.1.9-4.4 4.3 1 6.1-5.4-2.9-5.4 2.9 1-6.1-4.4-4.3 6.1-.9z",
    ielts_report: "M5 3h14v18H5zM8 8h8M8 12h8M8 16h5",
    progress: "M4 18V6M4 18h16M7 14l4-4 3 2 5-6",
    history: "M12 4a8 8 0 1 1-7.2 4.5M4 4v5h5M12 8v4l3 2",
    profile: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8M4 21a8 8 0 0 1 16 0",
    settings: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8M12 2v3M12 19v3M4.9 4.9 7 7M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1",
  };
  return <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><path d={paths[item]} /></svg>;
}
function AuthScreen({ onAuthenticated }: { onAuthenticated: (user: User) => void }) {
  const [mode, setMode] = useState<"login" | "signup">("signup");
  const [email, setEmail] = useState(""); const [password, setPassword] = useState(""); const [name, setName] = useState(""); const [error, setError] = useState(""); const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError("");
    try { onAuthenticated(await api<User>(`/api/auth/${mode}`, { method: "POST", body: JSON.stringify({ email, password, display_name: name }) })); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not authenticate"); } finally { setBusy(false); }
  }
  return <main className="auth-shell"><div className="auth-card"><div className="brand">say<span>.</span></div><p className="eyebrow">A better way to speak</p><h1>Find your voice<br /><i>in conversation.</i></h1><p className="auth-copy">Practice English out loud with a patient, natural conversation partner.</p><form onSubmit={submit}>{mode === "signup" && <input required placeholder="Your name" value={name} onChange={(event) => setName(event.target.value)} />}<input required type="email" placeholder="Email address" value={email} onChange={(event) => setEmail(event.target.value)} /><input required minLength={8} type="password" placeholder="Password (8+ characters)" value={password} onChange={(event) => setPassword(event.target.value)} />{error && <p className="form-error">{error}</p>}<button className="primary-button" disabled={busy}>{busy ? "Opening..." : mode === "signup" ? "Create account" : "Log in"}</button></form><button className="switch-auth" onClick={() => setMode(mode === "signup" ? "login" : "signup")}>{mode === "signup" ? "Already have an account? Log in" : "New here? Create an account"}</button></div></main>;
}

function HomeView({ user, topics, onStart, onHistory }: { user: User; topics: Topic[]; onStart: (topic: string, mode?: "general" | "ielts") => void; onHistory: () => void }) {
  return <div className="page"><div className="hero-row"><div><p className="eyebrow">Good to see you, {user.display_name.split(" ")[0]}</p><h1>What would you<br /><i>like to talk about?</i></h1></div><div className="hero-note">Your English gets better<br />one real conversation at a time.</div></div><section className="start-panel"><div><span className="panel-kicker">START A SESSION</span><h2>Choose your mode.</h2><p>Practice freely or take a timed IELTS speaking exam.</p></div><div><button className="free-button" onClick={() => onStart("Free Conversation", "general")}>General conversation <span>↗</span></button><button className="free-button" onClick={() => onStart("IELTS Speaking", "ielts")}>IELTS Speaking <span>↗</span></button></div></section><div className="section-heading"><h2>Suggested topics</h2><button onClick={onHistory}>View history →</button></div><div className="topic-grid">{topics.map((topic) => <button className="topic-card" key={topic.id} onClick={() => onStart(topic.title, "general")}><span className="topic-number">0{topics.indexOf(topic) + 1}</span><strong>{topic.title}</strong><p>{topic.description}</p><span className="topic-arrow">↗</span></button>)}</div><div className="future-strip"><span>AVAILABLE NOW</span><strong>IELTS Speaking</strong><strong>General conversation</strong><em>Choose a mode above to begin.</em></div></div>;
}

function IELTSSetupView({ onBack, onStart }: { onBack: () => void; onStart: (setup: ExamSetup) => Promise<void> | void }) {
  const [mode, setMode] = useState<ExamSetup["mode"]>("full_mock"); const [parts, setParts] = useState<number[]>([1, 2, 3]); const [topics, setTopics] = useState<Record<string, string>>({ "1": "daily_life", "2": "learn_skill", "3": "learn_skill" }); const [starting, setStarting] = useState(false);
  function togglePart(part: number) { setParts((current) => toggleIELTSPartSelection(current, part)); }
  return <div className="page ielts-setup-page"><p className="eyebrow">IELTS Speaking setup</p><h1>Choose your session.</h1><p>Full Mock follows Parts 1, 2 and 3. Practice lets you select one or more parts and runs them in the order shown.</p><section className="start-panel"><div><h2>Session type</h2><button className="free-button" aria-pressed={mode === "full_mock"} onClick={() => { setMode("full_mock"); setParts([1, 2, 3]); }}>Full Mock Test</button><button className="free-button" aria-pressed={mode === "practice"} onClick={() => { setMode("practice"); setParts([1]); }}>Practice Mode</button></div><fieldset className="exam-parts"><legend>Parts</legend>{[1, 2, 3].map((part) => <label key={part}><input type="checkbox" disabled={mode === "full_mock" || starting} checked={parts.includes(part)} onChange={() => togglePart(part)} /> Part {part}</label>)}</fieldset></section>{mode === "practice" && <section className="start-panel"><div><h2>Topics</h2><p>Choose a topic for each selected part.</p></div><div className="exam-topics">{parts.includes(1) && <label>Part 1 topic <select value={topics["1"]} disabled={starting} onChange={(event) => setTopics({ ...topics, "1": event.target.value })}><option value="daily_life">Daily life</option><option value="home">Home</option><option value="free_time">Free time</option></select></label>}{parts.includes(2) && <label>Part 2 cue card <select value={topics["2"]} disabled={starting} onChange={(event) => setTopics({ ...topics, "2": event.target.value })}><option value="learn_skill">Learning a skill</option><option value="memorable_place">A memorable place</option><option value="useful_object">A useful object</option></select></label>}{parts.includes(3) && <label>Part 3 topic <select value={topics["3"]} disabled={starting} onChange={(event) => setTopics({ ...topics, "3": event.target.value })}><option value="learn_skill">Learning</option><option value="memorable_place">Places and travel</option><option value="useful_object">Objects and buying</option></select></label>}</div></section>}<section><h2>Before you start</h2><ul><li>The examiner asks one question at a time and gives no coaching during the test.</li><li>Part 2 includes one minute to prepare and up to two minutes to speak.</li><li>Feedback appears after this session. Practice feedback is not an official overall IELTS band.</li></ul><button className="quiet-button" disabled={starting} onClick={onBack}>Back</button><button className="primary-button" disabled={!parts.length || starting} onClick={async () => { setStarting(true); await onStart(buildIELTSSetup(mode, parts, topics)); setStarting(false); }}>{starting ? "Starting…" : `Start ${mode === "full_mock" ? "Full Mock" : "Practice"}`}</button></section></div>;
}

function ConversationView({ conversation, prewarmedAudioContext = null, onDone }: { conversation: Conversation; prewarmedAudioContext?: AudioContext | null; onDone: (conversation: Conversation) => void }) {
  const startedAtRef = useRef(parseUtcTimestamp(conversation.started_at) || Date.now());
  const ieltsUploadRef = useRef<IELTSIncrementalAudioUpload | null>(null);
  const ieltsStopEpochRef = useRef<number>(0);
  const inFlightIELTSRecordingRef = useRef<{ audio: Blob; contentType: string; userAnswerCount: number; turnId: string; clientStopEpochMs: number } | null>(null);
  const pendingIELTSRecordingRef = useRef<{ audio: Blob; contentType: string; userAnswerCount: number; turnId: string; clientStopEpochMs: number } | null>(null);
  const [connected, setConnected] = useState(false); const [recording, setRecording] = useState(false); const [status, setStatus] = useState("Preparing your conversation"); const [sessionUnavailable, setSessionUnavailable] = useState(false); const [lines, setLines] = useState<Line[]>([]); const [seconds, setSeconds] = useState(() => conversation.mode === "general" ? elapsedSeconds(startedAtRef.current) : 0); const [examState, setExamState] = useState("START"); const [examDeadline, setExamDeadline] = useState<number | null>(null); const [examRemaining, setExamRemaining] = useState<number | null>(null); const [examPosition, setExamPosition] = useState<{ position: number; count: number } | null>(null); const [examCueCard, setExamCueCard] = useState<ExamCueCard | null>(null); const [examPromptPending, setExamPromptPending] = useState(false); const [ieltsAudioRecovery, setIeltsAudioRecovery] = useState(false);
  const [latencies, setLatencies] = useState<number[]>([]); const [latestLatency, setLatestLatency] = useState<{ ttft?: number; firstAudio?: number; playbackStart?: number; playbackComplete?: number } | null>(null);
  const [latestBackendLatency, setLatestBackendLatency] = useState<Record<string, unknown> | null>(null);
  const ieltsFailedPromptIdRef = useRef<string | null>(null);
  const [benchmarkTurns, setBenchmarkTurns] = useState<CapturedLatencyTurn[]>([]);
  const benchmarkTurnsRef = useRef<CapturedLatencyTurn[]>([]);
  const [benchmarkIdentity] = useState(() => ({ captureId: createBenchmarkId(), exportId: createBenchmarkId(), generatedAt: new Date().toISOString() }));
  const benchmarkReadyRef = useRef<Promise<BenchmarkDocument | null> | null>(null);
  const benchmarkRestoreFailedRef = useRef(false);
  const benchmarkSaveQueueRef = useRef<Promise<void>>(Promise.resolve());
  const unsavedBenchmarkTurnsRef = useRef<Array<{ turn: CapturedLatencyTurn; turnId: string; turnTimestamp: string }>>([]);
  const [bufferedPcmOutput] = useState(() => new BufferedPcmOutput());
  const microphoneDeniedRef = useRef(false);
  const bufferedPcmRef = useRef(false);
  const socketRef = useRef<WebSocket | null>(null); const activeExamPromptIdRef = useRef<string | null>(null); const streamingPromptIdRef = useRef<string | null>(null); const examStateRef = useRef("START"); const streamRef = useRef<MediaStream | null>(null); const microphoneRequestRef = useRef<Promise<MediaStream> | null>(null); const recorderRef = useRef<MediaRecorder | null>(null); const audioContextRef = useRef<AudioContext | null>(prewarmedAudioContext); const audioSourceRef = useRef<AudioBufferSourceNode | null>(null); const audioQueueRef = useRef<Blob[]>([]); const audioPlayingRef = useRef(false); const playbackPendingRef = useRef(false); const audioGenerationRef = useRef(0); const browserSpeechRef = useRef(false); const chunksRef = useRef<Blob[]>([]); const responseChunksRef = useRef<Blob[]>([]); const lastAssistantTextRef = useRef(""); const responseMimeRef = useRef("audio/wav"); const connectionAttemptRef = useRef(0); const reconnectTimerRef = useRef<number | null>(null); const stableConnectionTimerRef = useRef<number | null>(null); const reconnectAttemptsRef = useRef(0); const endedRef = useRef(false); const endingRef = useRef(false); const liveTransportRef = useRef(false); const recordingRef = useRef(false); const liveActivityRef = useRef(false); const pcmSourcesRef = useRef<Set<AudioBufferSourceNode>>(new Set()); const nextPcmStartRef = useRef(0); const liveAudioEndedRef = useRef(false); const captureSourceRef = useRef<MediaStreamAudioSourceNode | null>(null); const captureNodeRef = useRef<ScriptProcessorNode | null>(null); const clientTurnStartRef = useRef<number | null>(null); const firstAudioReceivedRef = useRef<number | null>(null); const turnTextAtRef = useRef<number | null>(null); const playbackStartedRef = useRef(false); const pcmStreamPlayerRef = useRef<PcmStreamPlayer | null>(null); const streamingPcmRef = useRef(false); const pendingPcmSequenceRef = useRef<number | null>(null); const activePcmStreamIdRef = useRef<number | null>(null); const nextClientPcmSequenceRef = useRef(0); const previousClientAudioAtRef = useRef<number | null>(null); const currentTurnRef = useRef<{ start: number; firstText?: number; firstAudio?: number; playbackStart?: number; playbackComplete?: number; chunkIntervals: number[]; backend?: Record<string, unknown> } | null>(null); const benchmarkMetadataRef = useRef<Record<string, unknown>>({});
  useEffect(() => {
    endedRef.current = false;
    const updateElapsed = () => setSeconds(conversation.mode === "general"
      ? elapsedSeconds(startedAtRef.current)
      : Math.floor((Date.now() - startedAtRef.current) / 1000));
    updateElapsed();
    const timer = window.setInterval(updateElapsed, 1000);
    const attempt = ++connectionAttemptRef.current;
    benchmarkReadyRef.current = api<BenchmarkDocument | null>(`/api/conversations/${conversation.id}/benchmark`).then((document) => {
      if (document) {
        benchmarkIdentity.captureId = document.metadata.capture_id;
        benchmarkIdentity.exportId = document.metadata.export_id;
        benchmarkIdentity.generatedAt = document.generated_at;
        benchmarkMetadataRef.current = document.metadata;
        benchmarkTurnsRef.current = document.completed_turns;
        setBenchmarkTurns(document.completed_turns);
        setLatencies(document.completed_turns.flatMap((turn) => typeof turn.frontend_playback_complete_ms === "number" ? [turn.frontend_playback_complete_ms] : []));
      }
      return document;
    }).catch((reason) => {
      console.error("[conversation] Could not restore benchmark document", reason);
      benchmarkRestoreFailedRef.current = true;
      if (!socketRef.current) setStatus("Benchmark history could not be loaded; saving is paused to protect its original IDs.");
      return null;
    });
    api<{ messages: Array<{ role: string; text: string; sequence: number }> }>(`/api/conversations/${conversation.id}`)
      .then((saved) => {
        if (attempt !== connectionAttemptRef.current || endedRef.current) return;
        setLines(saved.messages
          .filter((message): message is typeof message & { role: "user" | "assistant" } => message.role === "user" || message.role === "assistant")
          .sort((left, right) => left.sequence - right.sequence)
          .map((message) => ({ role: message.role, text: message.text })));
        void start(attempt, false);
      })
      .catch(() => { if (attempt === connectionAttemptRef.current && !endedRef.current) void start(attempt, false); });
    return () => { window.clearInterval(timer); connectionAttemptRef.current += 1; cleanup(); };
  }, []);
  useEffect(() => { if (!examDeadline) { setExamRemaining(null); return; } const update = () => setExamRemaining(Math.max(0, Math.ceil((examDeadline - Date.now()) / 1000))); update(); const timer = window.setInterval(update, 250); return () => window.clearInterval(timer); }, [examDeadline]);
  useEffect(() => { if (conversation.mode === "general" && seconds >= MAX_GENERAL_SESSION_SECONDS) void end(); }, [conversation.mode, seconds]);
  async function start(attempt: number, acquireMicrophone = true) { try { if (attempt !== connectionAttemptRef.current || endedRef.current) return; if (acquireMicrophone && !streamRef.current) { let request = microphoneRequestRef.current; if (!request) { request = navigator.mediaDevices.getUserMedia({ audio: true }); microphoneRequestRef.current = request; void request.catch(() => { if (microphoneRequestRef.current === request) microphoneRequestRef.current = null; }); } const stream = await request; if (attempt !== connectionAttemptRef.current || endedRef.current) { if (endedRef.current) { stream.getTracks().forEach((track) => track.stop()); if (microphoneRequestRef.current === request) microphoneRequestRef.current = null; } return; } streamRef.current = stream; if (microphoneRequestRef.current === request) microphoneRequestRef.current = null; await ensureAudioContext().catch((error) => console.error("[conversation] Initial AudioContext setup failed", error)); } if (attempt !== connectionAttemptRef.current || endedRef.current) return; setStatus(reconnectAttemptsRef.current ? "Reconnecting..." : "Connecting..."); const socket = new WebSocket(`${websocketBase}?conversation_id=${conversation.id}&mode=${conversation.mode}&voice=gemini`); socketRef.current = socket; socket.binaryType = "blob"; socket.onopen = () => { if (attempt !== connectionAttemptRef.current || endedRef.current) { socket.close(); return; } if (stableConnectionTimerRef.current !== null) window.clearTimeout(stableConnectionTimerRef.current); stableConnectionTimerRef.current = window.setTimeout(() => { reconnectAttemptsRef.current = 0; stableConnectionTimerRef.current = null; }, 30000); setConnected(true); setSessionUnavailable(false); setStatus("Connected. Restoring conversation..."); }; socket.onmessage = (event) => { if (socketRef.current === socket && !endedRef.current) handleMessage(event); }; socket.onerror = () => { if (socketRef.current === socket) setStatus("Connection interrupted..."); }; socket.onclose = (event) => { if (socketRef.current !== socket || endedRef.current || attempt !== connectionAttemptRef.current) return; socketRef.current = null; if (stableConnectionTimerRef.current !== null) window.clearTimeout(stableConnectionTimerRef.current); stableConnectionTimerRef.current = null; if (conversation.mode === "ielts" && inFlightIELTSRecordingRef.current) { pendingIELTSRecordingRef.current = inFlightIELTSRecordingRef.current; inFlightIELTSRecordingRef.current = null; setIeltsAudioRecovery(true); } setConnected(false); const keepIELTSRecording = conversation.mode === "ielts" && recorderRef.current?.state === "recording"; if (!keepIELTSRecording) { recordingRef.current = false; setRecording(false); } liveActivityRef.current = false; const recorder = recorderRef.current; if (recorder && !keepIELTSRecording) { recorder.ondataavailable = null; recorder.onstop = null; if (recorder.state !== "inactive") recorder.stop(); } if (!keepIELTSRecording) { recorderRef.current = null; chunksRef.current = []; } captureNodeRef.current?.disconnect(); captureSourceRef.current?.disconnect(); captureNodeRef.current = null; captureSourceRef.current = null; responseChunksRef.current = []; currentTurnRef.current = null; clientTurnStartRef.current = null; stopAssistantAudio(); if (event.code === 4412 && conversation.mode === "general") { setSeconds(MAX_GENERAL_SESSION_SECONDS); void end(); return; } if (event.code === 4410) setSessionUnavailable(true); if (event.code === 4409) { setSessionUnavailable(true); setStatus("This IELTS session is already open elsewhere or is no longer active."); return; } if (reconnectAttemptsRef.current >= MAX_RECONNECT_ATTEMPTS) { setStatus("Disconnected. Please end this session and try again."); return; } const delay = reconnectDelay(reconnectAttemptsRef.current + 1); reconnectAttemptsRef.current += 1; setStatus(`Connection lost. Reconnecting (${reconnectAttemptsRef.current}/${MAX_RECONNECT_ATTEMPTS})...`); reconnectTimerRef.current = window.setTimeout(() => { if (!endedRef.current && attempt === connectionAttemptRef.current) void start(attempt, false); }, delay); }; } catch { if (!endedRef.current && attempt === connectionAttemptRef.current) setStatus("Microphone access is required"); } }
  async function ensureAudioContext() { const currentContext = audioContextRef.current; const context = currentContext && currentContext.state !== "closed" ? currentContext : new AudioContext({ sampleRate: 16000 }); audioContextRef.current = context; if (context.state === "suspended") await context.resume(); console.info("[conversation] AudioContext ready", context.state); return context; }
  async function retryIELTSRecording() {
    const pending = pendingIELTSRecordingRef.current;
    const socket = socketRef.current;
    if (!pending || !socket || socket.readyState !== WebSocket.OPEN || activeExamPromptIdRef.current !== null) return;
    try {
      const saved = await api<{ messages: Array<{ role: string; text: string; sequence: number }> }>(`/api/conversations/${conversation.id}`);
      const savedUserAnswers = saved.messages.filter((message) => message.role === "user");
      if (savedUserAnswers.length > pending.userAnswerCount) {
        setLines(saved.messages.filter((message): message is typeof message & { role: "user" | "assistant" } => message.role === "user" || message.role === "assistant").sort((left, right) => left.sequence - right.sequence).map((message) => ({ role: message.role, text: message.text })));
        pendingIELTSRecordingRef.current = null;
        setIeltsAudioRecovery(false);
        setStatus("Your answer was already saved. The current exam question has been restored.");
        return;
      }
      if (savedUserAnswers.length < pending.userAnswerCount) throw new Error("Saved answer history could not be verified");
      if (!canRecordIELTSAnswer(examStateRef.current, false)) throw new Error("The saved exam state cannot accept a retry; your answer was not resent");
      inFlightIELTSRecordingRef.current = pending;
      const submitted = await sendIELTSRecording(socket, pending.audio, pending.contentType, pending.turnId, pending.clientStopEpochMs);
      if (!submitted) {
        inFlightIELTSRecordingRef.current = null;
        throw new Error("The upload was interrupted again");
      }
      pendingIELTSRecordingRef.current = null;
      setIeltsAudioRecovery(false);
      setStatus("Transcribing your answer...");
    } catch (reason) {
      setStatus(reason instanceof Error ? `${reason.message}. Your saved recording is still available to retry.` : "Could not retry the upload. Your saved recording is still available to retry.");
    }
  }
  function stopAssistantAudio() { playbackPendingRef.current = false; audioGenerationRef.current += 1; audioQueueRef.current = []; responseChunksRef.current = []; audioPlayingRef.current = false; pcmStreamPlayerRef.current?.stop(); pcmStreamPlayerRef.current = null; streamingPcmRef.current = false; bufferedPcmRef.current = false; bufferedPcmOutput.clear(); pendingPcmSequenceRef.current = null; activePcmStreamIdRef.current = null; for (const pcmSource of pcmSourcesRef.current) { try { pcmSource.stop(); } catch { /* source may already have ended */ } pcmSource.disconnect(); } pcmSourcesRef.current.clear(); if ("speechSynthesis" in window) window.speechSynthesis.cancel(); browserSpeechRef.current = false; const source = audioSourceRef.current; audioSourceRef.current = null; if (source) { try { source.stop(); } catch { /* source may already have ended */ } source.disconnect(); } console.info("[conversation] assistant audio stopped"); }
  function recoverIELTSPcmPlayback(message: string, failedPromptId: string | null = streamingPromptIdRef.current) {
    if (conversation.mode === "ielts") {
      const recovery = getIELTSPromptRecovery(activeExamPromptIdRef.current, failedPromptId, message);
      if (!recovery || browserSpeechRef.current || ieltsFailedPromptIdRef.current === recovery.promptId) return;
      stopAssistantAudio();
      streamingPromptIdRef.current = recovery.promptId;
      ieltsFailedPromptIdRef.current = recovery.promptId;
      setStatus(`${recovery.message} Using device voice...`);
      speakImmediately(lastAssistantTextRef.current, recovery.promptId);
      return;
    }
    stopAssistantAudio();
    setStatus("Live audio stream was interrupted");
  }
  function cleanup() { endedRef.current = true; if (reconnectTimerRef.current !== null) window.clearTimeout(reconnectTimerRef.current); if (stableConnectionTimerRef.current !== null) window.clearTimeout(stableConnectionTimerRef.current); reconnectTimerRef.current = null; stableConnectionTimerRef.current = null; recordingRef.current = false; if (recorderRef.current) { recorderRef.current.ondataavailable = null; recorderRef.current.onstop = null; if (recorderRef.current.state !== "inactive") recorderRef.current.stop(); } recorderRef.current = null; captureNodeRef.current?.disconnect(); captureSourceRef.current?.disconnect(); captureNodeRef.current = null; captureSourceRef.current = null; streamRef.current?.getTracks().forEach((track) => track.stop()); stopAssistantAudio(); const audioContext = audioContextRef.current; audioContextRef.current = null; if (audioContext && audioContext.state !== "closed") void audioContext.close().catch(() => undefined); socketRef.current?.close(); socketRef.current = null; }
  function send(event: Record<string, string>) { if (socketRef.current?.readyState === WebSocket.OPEN) socketRef.current.send(JSON.stringify(event)); }
  async function startLiveCapture(stream: MediaStream) {
    try {
      const context = await ensureAudioContext();
      if (!recordingRef.current || socketRef.current?.readyState !== WebSocket.OPEN) return;
      liveActivityRef.current = true;
      send({ type: "audio_start", contentType: "audio/pcm;rate=16000" });
      const source = context.createMediaStreamSource(stream);
      const processor = context.createScriptProcessor(2048, 1, 1);
      processor.onaudioprocess = (event) => {
        if (!recordingRef.current || socketRef.current?.readyState !== WebSocket.OPEN) return;
        const samples = event.inputBuffer.getChannelData(0);
        const ratio = context.sampleRate / 16000;
        const pcm = new Int16Array(Math.floor(samples.length / ratio));
        for (let index = 0; index < pcm.length; index += 1) pcm[index] = Math.max(-1, Math.min(1, samples[Math.min(samples.length - 1, Math.floor(index * ratio))])) * 0x7fff;
        socketRef.current.send(pcm.buffer);
      };
      source.connect(processor);
      processor.connect(context.destination);
      captureSourceRef.current = source;
      captureNodeRef.current = processor;
    } catch (error) {
      recordingRef.current = false;
      liveActivityRef.current = false;
      setRecording(false);
      setStatus("Microphone audio could not start. Check microphone permission and try again.");
      console.error("[conversation] Live microphone setup failed", error);
    }
  }
  function beginRecording() {
    const stream = streamRef.current;
    if (recordingRef.current || socketRef.current?.readyState !== WebSocket.OPEN) return;
    if (conversation.mode === "ielts" && !canRecordIELTSAnswer(examStateRef.current, activeExamPromptIdRef.current !== null)) return;
    if (!stream) {
      let request = microphoneRequestRef.current;
      if (!request) {
        request = navigator.mediaDevices.getUserMedia({ audio: true });
        microphoneRequestRef.current = request;
      }
      void request.then((acquired) => {
        microphoneRequestRef.current = null;
        microphoneDeniedRef.current = false;
        if (endedRef.current) { acquired.getTracks().forEach((track) => track.stop()); return; }
        streamRef.current = acquired;
        beginRecording();
      }).catch((error) => {
        microphoneRequestRef.current = null;
        microphoneDeniedRef.current = true;
        setStatus("Microphone access is unavailable. Check permission, then press Speak to retry.");
        console.error("[conversation] Microphone request failed", error);
      });
      setStatus("Waiting for microphone access...");
      return;
    }
    stopAssistantAudio();
    recordingRef.current = true;
    if (liveTransportRef.current) {
      setRecording(true);
      void startLiveCapture(stream);
      setStatus("Listening... Press again when you are finished.");
      return;
    }
    void (async () => {
      try {
        await ensureAudioContext();
        const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? "audio/webm;codecs=opus" : "audio/webm";
        const recorder = new MediaRecorder(stream, { mimeType: mime });
        chunksRef.current = [];
        const uploadSocket = socketRef.current;
        const ieltsUpload = conversation.mode === "ielts" && uploadSocket?.readyState === WebSocket.OPEN
          ? new IELTSIncrementalAudioUpload(uploadSocket, mime)
          : null;
        ieltsUploadRef.current = ieltsUpload;
        recorder.onerror = (event) => {
          console.error("[conversation] MediaRecorder failed", event);
          recordingRef.current = false;
          setRecording(false);
          setStatus("Microphone recording failed. Please try again.");
        };
        recorder.ondataavailable = (event) => {
          if (!event.data.size) return;
          chunksRef.current.push(event.data);
          ieltsUpload?.add(event.data);
        };
        recorder.onstop = async () => {
          try {
            const audio = new Blob(chunksRef.current, { type: mime });
            if (conversation.mode === "ielts") {
              setStatus("Uploading your answer...");
              const turnId = ieltsUpload?.turnId ?? crypto.randomUUID();
              const recordingForRecovery = {
                audio,
                contentType: mime,
                userAnswerCount: lines.filter((line) => line.role === "user").length,
                turnId,
                clientStopEpochMs: ieltsStopEpochRef.current,
              };
              inFlightIELTSRecordingRef.current = recordingForRecovery;
              const uploadedIncrementally = ieltsUpload ? await ieltsUpload.finish(ieltsStopEpochRef.current) : false;
              const uploadedAsCompleteRecording = !uploadedIncrementally && uploadSocket
                ? await sendIELTSRecording(uploadSocket, audio, mime, turnId, ieltsStopEpochRef.current)
                : false;
              ieltsUploadRef.current = null;
              chunksRef.current = [];
              if (uploadedIncrementally || uploadedAsCompleteRecording) {
                setStatus("Transcribing your answer...");
              } else {
                inFlightIELTSRecordingRef.current = null;
                pendingIELTSRecordingRef.current = recordingForRecovery;
                setIeltsAudioRecovery(true);
                setStatus("Your answer is saved in this browser, but the upload was interrupted. Reconnect, then retry it.");
              }
            } else {
              send({ type: "audio_start", contentType: mime });
              if (audio.size && socketRef.current?.readyState === WebSocket.OPEN) {
                socketRef.current.send(await audio.arrayBuffer());
                send({ type: "audio_end" });
                setStatus("Thinking...");
              }
            }
          } catch (error) {
            setStatus("The recording could not be sent. Please try again.");
            console.error("[conversation] Could not send recording", error);
          }
        };
        recorderRef.current = recorder;
        recorder.start(250);
        setRecording(true);
        setStatus("Listening... Press again when you are finished.");
      } catch (error) {
        recordingRef.current = false;
        setRecording(false);
        setStatus("Microphone recording could not start. Check microphone permission and try again.");
        console.error("[conversation] MediaRecorder setup failed", error);
      }
    })();
  }
  function finishRecording() { recordingRef.current = false; clientTurnStartRef.current = performance.now(); if (conversation.mode === "ielts") ieltsStopEpochRef.current = Date.now(); currentTurnRef.current = { start: clientTurnStartRef.current, chunkIntervals: [] }; previousClientAudioAtRef.current = null; playbackStartedRef.current = false; firstAudioReceivedRef.current = null; turnTextAtRef.current = null; if (conversation.mode === "ielts") setStatus("Uploading your answer..."); if (liveTransportRef.current) { captureNodeRef.current?.disconnect(); captureSourceRef.current?.disconnect(); captureNodeRef.current = null; captureSourceRef.current = null; if (liveActivityRef.current) send({ type: "audio_end" }); liveActivityRef.current = false; setStatus(conversation.mode === "ielts" ? "Transcribing your answer..." : "Thinking..."); } if (recorderRef.current?.state === "recording") recorderRef.current.stop(); recorderRef.current = null; setRecording(false); }
  async function playPcmChunk(blob: Blob) { const generation = audioGenerationRef.current; const context = await ensureAudioContext(); const data = new DataView(await blob.arrayBuffer()); const frames = Math.floor(data.byteLength / 2); const buffer = context.createBuffer(1, frames, 24000); const channel = buffer.getChannelData(0); for (let index = 0; index < frames; index += 1) channel[index] = data.getInt16(index * 2, true) / 0x8000; const source = context.createBufferSource(); source.buffer = buffer; source.connect(context.destination); const startAt = Math.max(context.currentTime + 0.03, nextPcmStartRef.current); nextPcmStartRef.current = startAt + buffer.duration; audioPlayingRef.current = true; pcmSourcesRef.current.add(source); if (clientTurnStartRef.current !== null && !playbackStartedRef.current) recordPlaybackStart(); source.onended = () => { pcmSourcesRef.current.delete(source); if (generation !== audioGenerationRef.current) return; if (pcmSourcesRef.current.size === 0 && liveAudioEndedRef.current) { audioPlayingRef.current = false; recordPlaybackComplete(); setStatus("Press Speak when you are ready."); } }; source.start(startAt); }
  function recordPlaybackStart(playbackPerformanceTime = performance.now()) { const turn = currentTurnRef.current; if (!turn || playbackStartedRef.current) return; playbackStartedRef.current = true; turn.playbackStart = playbackPerformanceTime - turn.start; const playbackStart = turn.playbackStart; const firstAudio = firstAudioReceivedRef.current === null ? undefined : firstAudioReceivedRef.current - turn.start; const ttft = turn.firstText === undefined ? undefined : turn.firstText - turn.start; setLatestLatency({ ttft, firstAudio, playbackStart }); }
  function recordPlaybackComplete(playbackPerformanceTime = performance.now()) {
    playbackPendingRef.current = false;
    const turn = currentTurnRef.current;
    if (!turn) return;
    turn.playbackComplete = playbackPerformanceTime - turn.start;
    const playbackComplete = turn.playbackComplete;
    setLatestLatency((prior) => ({ ...prior, playbackComplete }));
    setLatencies((all) => [...all, playbackComplete].slice(-100));
    commitBenchmarkTurn();
  }

  function commitBenchmarkTurn() {
    const turn = currentTurnRef.current;
    if (!turn || turn.playbackComplete === undefined || !turn.backend) return;
    const captured: CapturedLatencyTurn = {
      end_of_speech_to_first_text_ms: turn.firstText === undefined ? null : Math.round(turn.firstText - turn.start),
      backend_end_of_speech_to_first_gemini_audio_ms: typeof turn.backend.endOfSpeechToFirstAudioMs === "number" ? turn.backend.endOfSpeechToFirstAudioMs as number : null,
      backend_end_of_speech_to_first_audio_sent_ms: typeof turn.backend.endOfSpeechToFirstAudioSentMs === "number" ? turn.backend.endOfSpeechToFirstAudioSentMs as number : null,
      frontend_end_of_speech_to_first_audio_ms: firstAudioReceivedRef.current === null ? null : Math.round(firstAudioReceivedRef.current - turn.start),
      frontend_end_of_speech_to_playback_start_ms: turn.playbackStart === undefined ? null : Math.round(turn.playbackStart),
      backend_audio_generation_complete_ms: typeof turn.backend.audioGenerationCompleteMs === "number" ? turn.backend.audioGenerationCompleteMs as number : null,
      backend_first_gemini_audio_to_generation_complete_ms: typeof turn.backend.firstGeminiAudioToGenerationCompleteMs === "number" ? turn.backend.firstGeminiAudioToGenerationCompleteMs as number : null,
      backend_gemini_first_chunk_to_first_send_ms: typeof turn.backend.geminiFirstChunkToBackendFirstSendMs === "number" ? turn.backend.geminiFirstChunkToBackendFirstSendMs as number : null,
      backend_last_audio_send_to_generation_complete_ms: typeof turn.backend.lastAudioSendToGenerationCompleteMs === "number" ? turn.backend.lastAudioSendToGenerationCompleteMs as number : null,
      frontend_audio_chunk_intervals_ms: turn.chunkIntervals.map((value) => Math.round(value * 10) / 10),
      backend_gemini_audio_chunk_intervals_ms: Array.isArray(turn.backend.geminiAudioChunkIntervalsMs) ? turn.backend.geminiAudioChunkIntervalsMs as number[] : [],
      frontend_playback_complete_ms: Math.round(turn.playbackComplete),
      backend_audio_chunk_intervals_ms: Array.isArray(turn.backend.backendChunkIntervalsMs) ? turn.backend.backendChunkIntervalsMs as number[] : [],
    };
    const updatedTurns = [...benchmarkTurnsRef.current, captured];
    benchmarkTurnsRef.current = updatedTurns;
    setBenchmarkTurns(updatedTurns);
    unsavedBenchmarkTurnsRef.current.push({ turn: captured, turnId: createBenchmarkId(), turnTimestamp: new Date().toISOString() });
    benchmarkSaveQueueRef.current = benchmarkSaveQueueRef.current.then(async () => {
      while (unsavedBenchmarkTurnsRef.current.length) {
        const pending = unsavedBenchmarkTurnsRef.current[0];
        await retrySaveBenchmarkTurn(pending.turn, pending.turnId, pending.turnTimestamp);
        unsavedBenchmarkTurnsRef.current.shift();
      }
    }).catch((reason) => {
      console.error("[conversation] Benchmark export persistence failed", reason);
      setStatus("A latency update could not be saved. Keep the conversation open and complete another turn to retry.");
    });
    currentTurnRef.current = null;
    clientTurnStartRef.current = null;
  }

  async function playNextAudio(generation: number) {
    if (audioPlayingRef.current || audioQueueRef.current.length === 0 || generation !== audioGenerationRef.current) return;
    const blob = audioQueueRef.current.shift();
    if (!blob) return;
    audioPlayingRef.current = true;
    try {
      const context = await ensureAudioContext();
      if (generation !== audioGenerationRef.current) { audioPlayingRef.current = false; return; }
      const buffer = await context.decodeAudioData(await blob.arrayBuffer());
      if (generation !== audioGenerationRef.current) { audioPlayingRef.current = false; return; }
      const source = context.createBufferSource();
      source.buffer = buffer;
      source.connect(context.destination);
      audioSourceRef.current = source;
      console.info("[conversation] Playing assistant audio", { bytes: blob.size, duration: buffer.duration });
      recordPlaybackStart();
      source.onended = () => {
        if (audioSourceRef.current === source) audioSourceRef.current = null;
        audioPlayingRef.current = false;
        if (generation !== audioGenerationRef.current) return;
        if (audioQueueRef.current.length) void playNextAudio(generation);
        else { recordPlaybackComplete(); acknowledgeExamPrompt(); setStatus("Press Speak when you are ready."); }
      };
      source.start();
      if (conversation.mode === "ielts" && activeExamPromptIdRef.current) setStatus("Examiner speaking...");
    } catch (error) {
      audioPlayingRef.current = false;
      console.error("[conversation] Audio playback failed", error);
      if (conversation.mode === "ielts" && activeExamPromptIdRef.current) recoverIELTSPcmPlayback("Examiner audio failed.", streamingPromptIdRef.current);
      else { setStatus("Audio playback failed"); void playNextAudio(generation); }
    }
  }
  function acknowledgeExamPrompt(promptId: string | null = activeExamPromptIdRef.current) { if (conversation.mode !== "ielts" || promptId === null || activeExamPromptIdRef.current !== promptId) return; activeExamPromptIdRef.current = null; setExamPromptPending(false); send({ type: "exam_prompt_played", promptId }); }
  function speakImmediately(text: string, promptId: string | null = null) {
    if (!("speechSynthesis" in window)) {
      if (promptId !== null) {
        ieltsFailedPromptIdRef.current = null;
        acknowledgeExamPrompt(promptId);
        setStatus("Device voice is unavailable. Read the question, then press Speak.");
      } else setStatus("Device voice is unavailable.");
      return;
    }
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.rate = 0.98;
    const availableVoices = window.speechSynthesis.getVoices();
    const englishVoice = availableVoices.find((voice) => voice.lang.toLowerCase().startsWith("en-gb"))
      ?? availableVoices.find((voice) => voice.lang.toLowerCase().startsWith("en-"));
    if (englishVoice) {
      utterance.voice = englishVoice;
      utterance.lang = englishVoice.lang;
    } else utterance.lang = "en-GB";
    browserSpeechRef.current = true;
    if (promptId !== null) setStatus("Examiner preparing the prompt...");
    utterance.onstart = () => {
      browserSpeechRef.current = true;
      if (promptId !== null) setStatus("Examiner speaking...");
      console.info("[conversation] Browser speech started");
    };
    utterance.onend = () => {
      browserSpeechRef.current = false;
      ieltsFailedPromptIdRef.current = null;
      acknowledgeExamPrompt(promptId);
      setStatus("Press Speak when you are ready.");
    };
    utterance.onerror = (error) => {
      browserSpeechRef.current = false;
      console.error("[conversation] Browser speech failed", error);
      if (promptId !== null) {
        ieltsFailedPromptIdRef.current = null;
        acknowledgeExamPrompt(promptId);
        setStatus("Device voice could not start. Read the question, then press Speak.");
      }
    };
    window.speechSynthesis.resume();
    window.speechSynthesis.speak(utterance);
  }
  function handleMessage(event: MessageEvent) {
    if (typeof event.data !== "string") {
      if (conversation.mode === "ielts" && ieltsFailedPromptIdRef.current === activeExamPromptIdRef.current) return;
      const chunk = event.data instanceof Blob ? event.data : new Blob([event.data]);
      const receivedAt = performance.now();
      const turn = currentTurnRef.current;
      if (turn && firstAudioReceivedRef.current === null) firstAudioReceivedRef.current = receivedAt;
      if (turn && previousClientAudioAtRef.current !== null) turn.chunkIntervals.push(receivedAt - previousClientAudioAtRef.current);
      previousClientAudioAtRef.current = receivedAt;
      if (bufferedPcmRef.current) {
        try {
          bufferedPcmOutput.append(chunk);
        } catch (error) {
          console.error("[conversation] Invalid buffered PCM response", error);
          stopAssistantAudio();
          setStatus("Buffered audio response was interrupted");
        }
        return;
      }
      if (streamingPcmRef.current) {
        const sequence = pendingPcmSequenceRef.current;
        pendingPcmSequenceRef.current = null;
        if (sequence === null || !pcmStreamPlayerRef.current) {
          console.error("[conversation] PCM data arrived without an audio_chunk event");
          if (conversation.mode === "ielts" && streamingPromptIdRef.current) recoverIELTSPcmPlayback("Examiner audio data was missing.");
          return;
        }
        void pcmStreamPlayerRef.current.append(sequence, chunk).catch((error) => {
          console.error("[conversation] Invalid or out-of-order PCM stream", error);
          recoverIELTSPcmPlayback("Examiner audio was interrupted.");
        });
        return;
      }
      if (responseMimeRef.current.startsWith("audio/pcm")) { void playPcmChunk(chunk); return; }
      responseChunksRef.current.push(chunk);
      console.info("[conversation] Received audio chunk", chunk.size);
      return;
    }
    const message = JSON.parse(event.data) as { type: string; text?: string; promptId?: string; mimeType?: string; message?: string; state?: string; deadlineAt?: number | null; remainingSeconds?: number | null; part?: number; questionPosition?: number | null; questionCount?: number | null; cueCard?: ExamCueCard | null; mode?: string; transport?: string; provider?: string; model?: string; streamingMode?: string; outputTransportMode?: unknown; latencyConfig?: Record<string, unknown> | null; streaming?: boolean; streamId?: number; sequence?: number; chunkCount?: number; sampleRateHz?: number; channels?: number; pcmFormat?: string; interrupted?: boolean; [key: string]: unknown };
    console.info("[conversation] Received event", message.type);
    if (message.type === "session_ended" && conversation.mode === "general") {
      setSeconds(MAX_GENERAL_SESSION_SECONDS);
      setStatus("Session ended after 20 minutes.");
      void end();
    }
    if (message.type === "latency_metrics") {
      setLatestBackendLatency(message);
      if (currentTurnRef.current) { currentTurnRef.current.backend = message; commitBenchmarkTurn(); }
      console.info("[conversation] Backend latency metrics", message);
    }
    if (message.type === "session_ready") {
      liveTransportRef.current = message.transport === "live_pcm" || message.transport === "live_transcribe_pcm";
      benchmarkMetadataRef.current = { provider: message.provider, model: message.model, streamingMode: message.streamingMode, outputTransportMode: actualOutputTransportMode(message), latencyConfig: message.latencyConfig, voiceMode: message.voiceMode, transport: message.transport, conversationMode: conversation.mode };
      setStatus("Press Speak when you are ready.");
    }
    if (message.type === "transcript" && message.text) setLines((items) => [...items, { role: "user", text: message.text! }]);
    if (message.type === "assistant_delta" && turnTextAtRef.current === null) {
      turnTextAtRef.current = performance.now();
      if (currentTurnRef.current) currentTurnRef.current.firstText = turnTextAtRef.current;
    }
    if (message.type === "assistant_text" && message.text) {
      if (conversation.mode === "ielts" && typeof message.promptId === "string") { activeExamPromptIdRef.current = message.promptId; setExamPromptPending(true); setStatus("Examiner preparing the prompt..."); }
      if (turnTextAtRef.current === null) {
        turnTextAtRef.current = performance.now();
        if (currentTurnRef.current) currentTurnRef.current.firstText = turnTextAtRef.current;
      }
      lastAssistantTextRef.current = message.text;
      setLines((items) => items.at(-1)?.role === "assistant" && items.at(-1)?.text === message.text
        ? items
        : [...items, { role: "assistant", text: message.text! }]);
    }
    if (message.type === "exam_state" && message.state) { inFlightIELTSRecordingRef.current = null; examStateRef.current = message.state; setExamState(message.state); setExamDeadline(message.deadlineAt ?? null); setExamRemaining(message.remainingSeconds ?? null); setExamPosition(typeof message.questionPosition === "number" && typeof message.questionCount === "number" ? { position: message.questionPosition, count: message.questionCount } : null); setExamCueCard(message.cueCard ?? null); setStatus(message.state === "PREPARATION" ? "Preparation time" : message.state === "LONG_TURN" ? "Your long turn" : message.state === "FINISHED" ? "Session completed" : "Examiner listening"); }
    if (message.type === "processing") setStatus(conversation.mode === "ielts" ? "Transcribing your answer..." : "Thinking...");
    if (message.type === "voice_mode") { browserSpeechRef.current = message.mode === "browser"; if (conversation.mode === "ielts" && message.mode === "browser" && typeof message.promptId === "string") speakImmediately(lastAssistantTextRef.current, message.promptId); }
    if ((message.type === "exam_prompt_fallback" || message.type === "exam_prompt_audio_error") && typeof message.promptId === "string" && activeExamPromptIdRef.current === message.promptId && !browserSpeechRef.current && ieltsFailedPromptIdRef.current !== message.promptId) {
      streamingPromptIdRef.current = message.promptId;
      // A TTS service failure must not leave the exam waiting for manual recovery.
      ieltsFailedPromptIdRef.current = message.promptId;
      setStatus("Examiner audio service unavailable. Using device voice...");
      speakImmediately(lastAssistantTextRef.current, message.promptId);
    }
    if (message.type === "audio_start") {
      if (conversation.mode === "ielts" && typeof message.promptId === "string" && message.promptId !== activeExamPromptIdRef.current) return;
      if (conversation.mode === "ielts" && message.streaming && typeof message.promptId !== "string") { recoverIELTSPcmPlayback("Examiner audio is missing its prompt ID."); return; }
      playbackPendingRef.current = true;
      responseChunksRef.current = [];
      responseMimeRef.current = message.mimeType ?? "audio/wav"; if (conversation.mode === "ielts" && typeof message.promptId === "string") { streamingPromptIdRef.current = message.promptId; ieltsFailedPromptIdRef.current = null; setExamPromptPending(true); setStatus("Examiner preparing the prompt..."); }
      liveAudioEndedRef.current = false;
      if (message.buffered && responseMimeRef.current.startsWith("audio/pcm")) {
        if (message.sampleRateHz !== 24000 || message.channels !== 1 || message.pcmFormat !== "s16le" || typeof message.streamId !== "number") {
          console.error("[conversation] Unsupported buffered Live PCM format", message);
          stopAssistantAudio();
          return;
        }
        pcmStreamPlayerRef.current?.stop();
        pcmStreamPlayerRef.current = null;
        bufferedPcmRef.current = true;
        bufferedPcmOutput.begin(message.streamId);
        nextClientPcmSequenceRef.current = 0;
        pendingPcmSequenceRef.current = null;
        activePcmStreamIdRef.current = message.streamId;
      }
      if (message.streaming && responseMimeRef.current.startsWith("audio/pcm")) {
        if (message.sampleRateHz !== 24000 || message.channels !== 1 || message.pcmFormat !== "s16le") {
          console.error("[conversation] Unsupported Live PCM format", message);
          if (conversation.mode === "ielts") recoverIELTSPcmPlayback("Examiner audio format was invalid.", message.promptId ?? null);
          return;
        }
        const context = audioContextRef.current;
        if (!context) { if (conversation.mode === "ielts") recoverIELTSPcmPlayback("Audio playback is unavailable.", message.promptId ?? null); else setStatus("Audio playback is unavailable"); return; }
        pcmStreamPlayerRef.current?.stop();
        pcmStreamPlayerRef.current = new PcmStreamPlayer(context, {
          onPlaybackStart: (time) => recordPlaybackStart(time),
          onPlaybackComplete: (time) => { recordPlaybackComplete(time); const promptId = streamingPromptIdRef.current; streamingPromptIdRef.current = null; if (promptId && activeExamPromptIdRef.current === promptId) acknowledgeExamPrompt(promptId); setStatus("Press Speak when you are ready."); },
        }, message.sampleRateHz);
        pcmStreamPlayerRef.current.start();
        streamingPcmRef.current = true;
        nextClientPcmSequenceRef.current = 0;
        pendingPcmSequenceRef.current = null;
        activePcmStreamIdRef.current = typeof message.streamId === "number" ? message.streamId : null;
      }
      if (responseMimeRef.current.startsWith("audio/pcm") && pcmSourcesRef.current.size === 0) nextPcmStartRef.current = 0;
      console.info("[conversation] Audio stream started", responseMimeRef.current);
    }
    if (message.type === "audio_chunk" && streamingPcmRef.current) {
      if (conversation.mode === "ielts" && typeof message.promptId === "string" && message.promptId !== streamingPromptIdRef.current) return;
      if (conversation.mode === "ielts" && message.promptId !== streamingPromptIdRef.current) { recoverIELTSPcmPlayback("Examiner audio chunk is missing its prompt ID."); return; }
      const protocolError = conversation.mode === "ielts"
        ? getIELTSPcmChunkError(message.streamId, activePcmStreamIdRef.current, message.sequence, nextClientPcmSequenceRef.current, pendingPcmSequenceRef.current !== null)
        : null;
      if (protocolError || (conversation.mode !== "ielts" && (message.streamId !== activePcmStreamIdRef.current || message.sequence !== nextClientPcmSequenceRef.current || pendingPcmSequenceRef.current !== null))) {
        console.error("[conversation] Invalid PCM chunk sequence", message.sequence);
        recoverIELTSPcmPlayback(protocolError === "stream_id_mismatch" ? "Examiner audio stream changed unexpectedly." : "Examiner audio arrived out of order.", message.promptId ?? null);
        return;
      }
      pendingPcmSequenceRef.current = message.sequence ?? null;
      nextClientPcmSequenceRef.current += 1;
    }
    if (message.type === "audio_chunk" && bufferedPcmRef.current) {
      try {
        if (typeof message.streamId !== "number" || typeof message.sequence !== "number") {
          throw new Error("Buffered PCM chunk is missing its sequence metadata");
        }
        bufferedPcmOutput.expectChunk(message.streamId, message.sequence);
        nextClientPcmSequenceRef.current += 1;
      } catch (error) {
        console.error("[conversation] Invalid buffered PCM sequence", error);
        stopAssistantAudio();
      }
    }
    if (message.type === "audio_end" && !browserSpeechRef.current) {
      if (conversation.mode === "ielts" && ieltsFailedPromptIdRef.current === message.promptId) return;
      if (bufferedPcmRef.current) {
        try {
          if (typeof message.streamId !== "number" || typeof message.chunkCount !== "number") {
            throw new Error("Buffered PCM end event is missing stream metadata");
          }
          const audio = bufferedPcmOutput.finish(message.streamId, message.chunkCount);
          bufferedPcmRef.current = false;
          activePcmStreamIdRef.current = null;
          if (message.interrupted) {
            stopAssistantAudio();
            currentTurnRef.current = null;
            clientTurnStartRef.current = null;
          } else if (audio) {
            const context = audioContextRef.current;
            if (!context) {
              setStatus("Audio playback is unavailable");
              return;
            }
            const player = new PcmStreamPlayer(context, {
              onPlaybackStart: (time) => recordPlaybackStart(time),
              onPlaybackComplete: (time) => { recordPlaybackComplete(time); setStatus("Press Speak when you are ready."); },
            });
            pcmStreamPlayerRef.current?.stop();
            pcmStreamPlayerRef.current = player;
            player.start();
            void player.append(0, audio).then(() => player.finish()).catch((error) => {
              console.error("[conversation] Buffered PCM playback failed", error);
              stopAssistantAudio();
              setStatus("Buffered audio playback failed");
            });
          } else {
            playbackPendingRef.current = false;
            setStatus("Press Speak when you are ready.");
          }
        } catch (error) {
          console.error("[conversation] Invalid buffered PCM end event", error);
          stopAssistantAudio();
          currentTurnRef.current = null;
          clientTurnStartRef.current = null;
        }
      } else if (streamingPcmRef.current) {
        const isIELTSPromptStream = conversation.mode === "ielts" && streamingPromptIdRef.current !== null;
        if (isIELTSPromptStream && ieltsFailedPromptIdRef.current === streamingPromptIdRef.current) return;
        if (isIELTSPromptStream && typeof message.promptId === "string" && message.promptId !== streamingPromptIdRef.current) return;
        if (isIELTSPromptStream && message.promptId !== streamingPromptIdRef.current) { recoverIELTSPcmPlayback("Examiner audio end is missing its prompt ID."); return; }
        const endError = isIELTSPromptStream
          ? getIELTSPcmEndError(message.streamId, activePcmStreamIdRef.current, message.chunkCount, nextClientPcmSequenceRef.current, pendingPcmSequenceRef.current !== null)
          : null;
        if (endError) {
          console.error("[conversation] PCM end event stream ID mismatch");
          recoverIELTSPcmPlayback(endError === "missing_final_chunk" ? "Examiner audio ended before all chunks arrived." : "Examiner audio stream did not finish correctly.", message.promptId ?? null);
          return;
        }
        if (!isIELTSPromptStream && message.streamId !== activePcmStreamIdRef.current) { console.error("[conversation] PCM end event stream ID mismatch"); stopAssistantAudio(); return; }
        if (message.interrupted) {
          if (isIELTSPromptStream) recoverIELTSPcmPlayback("Examiner audio was interrupted.");
          else stopAssistantAudio();
          currentTurnRef.current = null;
          clientTurnStartRef.current = null;
        }
        else if (pendingPcmSequenceRef.current !== null) {
          console.error("[conversation] PCM stream ended before its chunk data frame");
          stopAssistantAudio();
        } else {
          pcmStreamPlayerRef.current?.finish();
          liveAudioEndedRef.current = true;
          streamingPcmRef.current = false;
        }
      } else if (responseMimeRef.current.startsWith("audio/pcm")) {
        liveAudioEndedRef.current = true;
        if (pcmSourcesRef.current.size === 0) { playbackPendingRef.current = false; setStatus("Press Speak when you are ready."); }
      } else {
        const generation = audioGenerationRef.current;
        const audio = new Blob(responseChunksRef.current, { type: responseMimeRef.current });
        console.info("[conversation] Audio stream complete", { bytes: audio.size, contentType: responseMimeRef.current });
        if (audio.size) { audioQueueRef.current.push(audio); void playNextAudio(generation); }
        else { playbackPendingRef.current = false; if (conversation.mode === "ielts" && typeof message.promptId === "string") recoverIELTSPcmPlayback("Examiner audio was empty.", message.promptId); else setStatus("Press Speak when you are ready."); }
      }
    }
    if (message.type === "response_interrupted") {
      stopAssistantAudio();
      currentTurnRef.current = null;
      clientTurnStartRef.current = null;
    }
    if (message.type === "transport_changed" && message.transport === "legacy") {
      liveTransportRef.current = false;
      recordingRef.current = false;
      liveActivityRef.current = false;
      setRecording(false);
      captureNodeRef.current?.disconnect();
      captureSourceRef.current?.disconnect();
      captureNodeRef.current = null;
      captureSourceRef.current = null;
      setStatus("Backup voice ready. Press Speak to continue.");
    }
    if (message.type === "ready" && !(conversation.mode === "ielts" && microphoneDeniedRef.current)) setStatus(playbackPendingRef.current || audioPlayingRef.current || streamingPcmRef.current || pcmSourcesRef.current.size > 0 || browserSpeechRef.current ? "Playing response..." : examStateRef.current === "PREPARATION" ? "Preparation time" : examStateRef.current === "LONG_TURN" ? "Your long turn" : "Press Speak when you are ready.");
    if (message.type === "conversation_ending") setStatus("Wrapping up...");
    if (message.type === "exam_finished") { setStatus("Session completed. Preparing your feedback..."); void end(); }
    if (message.type === "voice_error") setStatus(message.message ?? "Voice playback unavailable");
    if (message.type === "exam_wait") setStatus(message.message ?? "Please wait for the examiner");
    if (message.type === "error") { if (conversation.mode === "ielts") inFlightIELTSRecordingRef.current = null; setStatus(message.message ?? "Something went wrong"); }
  }
  async function saveBenchmarkTurn(turn: CapturedLatencyTurn, turnId: string, turnTimestamp: string) {
    await benchmarkReadyRef.current;
    if (benchmarkRestoreFailedRef.current) throw new Error("Benchmark history could not be restored; refusing to overwrite its IDs.");
    const agent = navigator.userAgent;
    const browser = agent.match(/Edg\/(\S+)/) ? { name: "Edge", version: agent.match(/Edg\/(\S+)/)?.[1] } : agent.match(/Firefox\/(\S+)/) ? { name: "Firefox", version: agent.match(/Firefox\/(\S+)/)?.[1] } : agent.match(/(?:Chrome|CriOS)\/(\S+)/) ? { name: "Chrome", version: agent.match(/(?:Chrome|CriOS)\/(\S+)/)?.[1] } : agent.match(/Version\/(\S+).*Safari/) ? { name: "Safari", version: agent.match(/Version\/(\S+).*Safari/)?.[1] } : { name: "unknown", version: "unknown" };
    const navigatorWithHints = navigator as Navigator & { userAgentData?: { platform?: string } };
    const platform = navigatorWithHints.userAgentData?.platform || navigator.platform || "unknown";
    const operatingSystem = /Windows/i.test(agent) ? "Windows" : /Android/i.test(agent) ? "Android" : /iPhone|iPad|iPod/i.test(agent) ? "iOS" : /Mac OS/i.test(agent) ? "macOS" : /Linux/i.test(agent) ? "Linux" : "unknown";
    const device = { platform, hardware_concurrency: navigator.hardwareConcurrency ?? "unknown", device_memory_gb: (navigator as Navigator & { deviceMemory?: number }).deviceMemory ?? "unknown" };
    const metadata = {
      ...benchmarkMetadataRef.current,
      transport_mode: benchmarkMetadataRef.current.transport_mode ?? benchmarkMetadataRef.current.outputTransportMode ?? "unknown",
      provider: benchmarkMetadataRef.current.provider ?? "unknown",
      model: benchmarkMetadataRef.current.model ?? "unknown",
      browser: browser.name,
      browser_version: browser.version ?? "unknown",
      operating_system: operatingSystem,
      device,
      session_id: conversation.id,
      capture_id: benchmarkIdentity.captureId,
      export_id: benchmarkIdentity.exportId,
      independent_sessions: 1,
      completed_turns: benchmarkTurnsRef.current.length,
      test_datetime: benchmarkIdentity.generatedAt,
      audio_configuration: benchmarkMetadataRef.current.latencyConfig ?? "unknown",
    };
    await api<void>(`/api/conversations/${conversation.id}/benchmark/turns`, {
      method: "POST",
      body: JSON.stringify({ conversation_id: conversation.id, capture_id: benchmarkIdentity.captureId, export_id: benchmarkIdentity.exportId, generated_at: benchmarkIdentity.generatedAt, turn_id: turnId, turn_timestamp: turnTimestamp, metadata, turn }),
    });
  }

  async function retrySaveBenchmarkTurn(turn: CapturedLatencyTurn, turnId: string, turnTimestamp: string) {
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try { await saveBenchmarkTurn(turn, turnId, turnTimestamp); return; }
      catch (reason) {
        if (attempt === 2) throw reason;
        await new Promise((resolve) => window.setTimeout(resolve, 500 * (attempt + 1)));
      }
    }
  }

  async function end() {
    if (endingRef.current) return;
    endingRef.current = true;
    await benchmarkSaveQueueRef.current;
    if (unsavedBenchmarkTurnsRef.current.length) {
      endingRef.current = false;
      setStatus("The latest latency update is not saved yet. Keep the conversation open and retry.");
      return;
    }
    if (conversation.mode === "ielts") {
      try {
        const finished = await api<Conversation>(`/api/conversations/${conversation.id}/end`, { method: "POST", body: JSON.stringify({ duration_seconds: seconds }) });
        send({ type: "close" }); cleanup(); onDone(finished);
      } catch {
        endingRef.current = false;
        setStatus("Could not save the end of this IELTS session. Your exam is still open; press End session to retry.");
      }
      return;
    }
    send({ type: "close" }); cleanup();
    void api<Conversation>(`/api/conversations/${conversation.id}/end`, { method: "POST", body: JSON.stringify({ duration_seconds: seconds }) }).then(onDone).catch(() => onDone(conversation));
  }
  const orderedLatencies = [...latencies].sort((a, b) => a - b);
  const percentile = (p: number) => orderedLatencies.length ? orderedLatencies[Math.ceil(p * orderedLatencies.length) - 1] : 0;
  const examProgress = formatIELTSProgress(examState, examPosition);
  const examTimer = formatIELTSTimer(examState, examRemaining);
  const speakingDeadlineReached = examState === "LONG_TURN" && examRemaining === 0;
  const ieltsStatus = microphoneDeniedRef.current ? status : speakingDeadlineReached && !recording ? "Speaking time ended. Moving on." : getIELTSStatus(examState, connected, examPromptPending, recording, sessionUnavailable, status);
  const recordAction = speakingDeadlineReached && !recording ? "Speaking time ended" : getIELTSRecordAction(examState, connected, examPromptPending, recording, sessionUnavailable);
  const recordingDisabled = sessionUnavailable || (conversation.mode === "general" && (seconds >= MAX_GENERAL_SESSION_SECONDS || endingRef.current)) || (conversation.mode === "ielts" && (!connected || ieltsAudioRecovery || ["Uploading your answer...", "Transcribing your answer...", "Thinking..."].includes(status) || speakingDeadlineReached && !recording || !canRecordIELTSAnswer(examState, examPromptPending)));
  return <div className={conversation.mode === "ielts" ? "page conversation-page ielts-conversation-page" : "page conversation-page"}>
    <div className="conversation-header">
      <div><p className="eyebrow">{conversation.mode === "ielts" ? `IELTS Speaking | ${examProgress.partLabel}` : conversation.topic}</p><h1>{conversation.mode === "ielts" ? "The speaking test." : "Stay curious."}</h1></div>
      {sessionUnavailable ? <button className="quiet-button" onClick={() => onDone(conversation)}>Back to history</button> : <button className="quiet-button" onClick={end}>End session</button>}
    </div>
    <div className="session-meta">
      <span className={connected ? "live-dot" : ""} aria-live="polite" aria-atomic="true">{conversation.mode === "ielts" ? ieltsStatus : status}</span>
      <span role={conversation.mode === "ielts" && examTimer ? "timer" : undefined} aria-live="off">{conversation.mode === "ielts" && examTimer ? examTimer : conversation.mode === "general" ? `${formatElapsedTime(seconds)} elapsed` : `${Math.floor(seconds / 60).toString().padStart(2, "0")} : ${(seconds % 60).toString().padStart(2, "0")}${conversation.mode === "ielts" ? " elapsed" : ""}`}</span>
    </div>
    {conversation.mode === "ielts" && <section className="exam-progress" aria-label="Exam progress"><strong>{examProgress.partLabel}</strong><span>{examProgress.phaseLabel}</span>{examProgress.questionLabel && <span>{examProgress.questionLabel}</span>}</section>}
    {conversation.mode === "ielts" && examState === "FINISHED" && <section className="exam-completion" role="status"><h2>Speaking test complete</h2><p>Your answers are saved. Preparing your practice feedback.</p></section>}
    {conversation.mode === "ielts" && examCueCard && ["PART_2", "PREPARATION", "LONG_TURN"].includes(examState) && <section className="start-panel exam-cue-card"><div><h2>Task card</h2><p>{examCueCard.prompt}</p></div><ul>{examCueCard.points.map((point) => <li key={point}>{point}</li>)}</ul></section>}
    {(conversation.mode === "ielts" || latestLatency) && <details className="latency-panel"><summary>Voice latency - {latencies.length} completed turns</summary><p>TTFT {latestLatency?.ttft?.toFixed(0) ?? "-"} ms - first audio {latestLatency?.firstAudio?.toFixed(0) ?? "-"} ms - playback start {latestLatency?.playbackStart?.toFixed(0) ?? "-"} ms - complete {latestLatency?.playbackComplete?.toFixed(0) ?? "-"} ms</p>{(conversation.mode === "ielts" || latestBackendLatency) && <p>Backend first Gemini chunk {typeof latestBackendLatency?.endOfSpeechToFirstAudioMs === "number" ? latestBackendLatency.endOfSpeechToFirstAudioMs.toFixed(0) : "-"} ms - first chunk sent {typeof latestBackendLatency?.endOfSpeechToFirstAudioSentMs === "number" ? latestBackendLatency.endOfSpeechToFirstAudioSentMs.toFixed(0) : "-"} ms - generation complete {typeof latestBackendLatency?.audioGenerationCompleteMs === "number" ? latestBackendLatency.audioGenerationCompleteMs.toFixed(0) : "-"} ms</p>}{latencies.length > 0 && <small>Complete playback avg {(latencies.reduce((a, b) => a + b, 0) / latencies.length).toFixed(0)} ms - min {Math.min(...latencies).toFixed(0)} ms - max {Math.max(...latencies).toFixed(0)} ms - P50 {percentile(0.5).toFixed(0)} ms - P95 {percentile(0.95).toFixed(0)} ms</small>}</details>}
    <div className="transcript-panel" aria-live={conversation.mode === "ielts" ? "polite" : undefined} aria-relevant={conversation.mode === "ielts" ? "additions" : undefined}>{lines.length === 0 ? <div className="empty-transcript"><span aria-hidden="true" /><p>{conversation.mode === "ielts" ? "Your examiner prompt will appear here." : <>Take your time.<br />Your conversation will unfold here.</>}</p></div> : lines.map((line, index) => <div className={`transcript-line ${line.role}`} key={`${line.role}-${index}`}><small>{line.role === "user" ? "YOU" : "EXAMINER"}</small><p>{line.text}</p></div>)}</div>
    <div className="conversation-controls">
      <button className={recording ? "record-button active" : "record-button"} aria-pressed={recording} disabled={recording ? sessionUnavailable : recordingDisabled} onClick={recording ? finishRecording : beginRecording}>{conversation.mode === "ielts" ? recordAction : recording ? "Finish & respond" : "Speak"}</button>
      {conversation.mode === "ielts" && ieltsAudioRecovery && <button className="quiet-button" disabled={!connected || examPromptPending} onClick={() => void retryIELTSRecording()}>Retry saved answer upload</button>}
      <span>{conversation.mode === "ielts" ? (recording ? "Recording your answer. Select Finish & respond when you are done." : ieltsStatus) : connected ? "Press Speak to start, then Finish & respond when done" : "Connecting..."}</span>
    </div>
  </div>;
}

function EvaluationView({ evaluationId, isPractice, practiceAttemptId, onStartPractice }: { evaluationId: string; isPractice: boolean; practiceAttemptId: string | null; onStartPractice: (attempt: PracticeAttempt) => void }) {
  const [evaluation, setEvaluation] = useState<Evaluation | null>(null);
  const [attempt, setAttempt] = useState<PracticeAttempt | null>(null);
  const [error, setError] = useState("");
  useEffect(() => { api<Evaluation>(`/api/conversations/${evaluationId}/evaluation`).then(setEvaluation).catch((reason) => setError(reason instanceof Error ? reason.message : "Evaluation is not available")); }, [evaluationId]);
  useEffect(() => { if (practiceAttemptId) api<PracticeAttempt>(`/api/practice/${practiceAttemptId}`).then(setAttempt).catch(() => undefined); }, [practiceAttemptId]);
  async function startExercise(exercise: Exercise) { if (!evaluation) return; try { const created = await api<PracticeAttempt>(`/api/evaluations/${evaluation.id}/practice`, { method: "POST", body: JSON.stringify(exercise) }); onStartPractice(created); } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not start practice"); } }
  if (!evaluation) return <main className="page"><p className="eyebrow">Evaluation</p><h1>Preparing your report.</h1>{error && <p className="form-error">{error}</p>}</main>;
  return <div className="page evaluation-page"><p className="eyebrow">{isPractice ? "IELTS practice feedback · not an official overall band" : "AI estimate, not official IELTS scoring"}</p><h1>{isPractice ? "Your practice feedback." : "Your speaking report."}</h1>{isPractice && <p>This feedback covers the selected practice parts only and does not represent a reliable overall IELTS band.</p>}<p className="evaluation-notice">{evaluation.feedback.estimate_notice}</p><div className="score-grid">{(isPractice ? ["fluency", "vocabulary", "grammar", "pronunciation"] : ["overall", "fluency", "vocabulary", "grammar", "pronunciation"]).map((key) => <div className="score-card" key={key}><span>{key}</span><strong>{evaluation.scores[key]?.toFixed(1) ?? "-"}</strong></div>)}</div><div className="evaluation-columns"><section><h2>What is working</h2><ul>{evaluation.feedback.strengths.map((item) => <li key={item}>{item}</li>)}</ul><h2>Focus next</h2><ul>{evaluation.feedback.weaknesses.map((item) => <li key={item}>{item}</li>)}</ul><h2>Recommendations</h2><ul>{evaluation.recommendations.map((item) => <li key={item}>{item}</li>)}</ul></section><section><h2>Coach exercises</h2>{evaluation.coach_exercises.map((exercise) => <div className="exercise-card" key={`${exercise.skill}-${exercise.prompt}`}><span>{exercise.skill}</span><strong>{exercise.prompt}</strong><small>{exercise.target_duration_seconds}s target</small><button className="primary-button" onClick={() => startExercise(exercise)}>Start practice</button></div>)}</section></div>{attempt && <section className="comparison-panel"><h2>Practice comparison</h2><p>{attempt.comparison.improvements?.join(" ") || "Your first attempt is now recorded."}</p><p>Remaining focus: {attempt.comparison.remaining_weaknesses?.join(", ") || "Keep building consistency."}</p></section>}</div>;
}

function ProgressView() {
  const [progress, setProgress] = useState<Progress | null>(null);
  useEffect(() => { api<Progress>("/api/progress").then(setProgress).catch(() => setProgress(null)); }, []);
  if (!progress) return <main className="page"><p className="eyebrow">Progress</p><h1>Building your path.</h1></main>;
  return <div className="page"><p className="eyebrow">Your long-term practice</p><h1>Progress.</h1><section className="recommendation-panel"><span>RECOMMENDED NEXT</span><strong>{progress.recommended_next.prompt}</strong><p>{progress.recommended_next.skill} · {progress.recommended_next.target_duration_seconds}s</p></section><div className="score-grid">{Object.entries(progress.trends).map(([skill, trend]) => <div className="score-card" key={skill}><span>{skill}</span><strong>{trend.latest?.toFixed(1) ?? "-"}</strong><small>{trend.change > 0 ? `+${trend.change.toFixed(1)}` : trend.change.toFixed(1)} trend</small></div>)}</div><div className="evaluation-columns"><section><h2>Recurring weaknesses</h2><ul>{progress.recurring_weaknesses.length ? progress.recurring_weaknesses.map((skill) => <li key={skill}>{skill}</li>) : <li>No recurring weakness yet.</li>}</ul></section><section><h2>Score history</h2><ul>{progress.score_history.slice(-6).map((entry) => <li key={`${entry.created_at}-${entry.kind}`}>{entry.kind} · {new Date(entry.created_at).toLocaleDateString()} · overall {entry.scores.overall?.toFixed(1) ?? "-"}</li>)}</ul><p className="cost-note">Tracked AI usage: ${progress.cost.total_usd.toFixed(4)} across {progress.cost.records} records.</p></section></div></div>;
}

function IELTSReportView({ conversationId, onBack }: { conversationId: string; onBack: () => void }) {
  const [report, setReport] = useState<IELTSReport | null>(null);
  const [error, setError] = useState("");
  const [downloadError, setDownloadError] = useState("");
  const [retry, setRetry] = useState(0);
  const [automaticRetries, setAutomaticRetries] = useState(0);
  useEffect(() => { setReport(null); setError(""); api<IELTSReport>(`/api/ielts/${conversationId}/report`).then(setReport).catch((reason) => setError(reason instanceof Error ? reason.message : "This report is unavailable")); }, [conversationId, retry]);
  useEffect(() => {
    if (!report || report.status !== "completed" || report.evaluation || automaticRetries >= 2) return;
    const timer = window.setTimeout(() => {
      void api<IELTSReport>(`/api/ielts/${conversationId}/report`)
        .then((updatedReport) => { setAutomaticRetries((count) => count + 1); setReport(updatedReport); })
        .catch(() => setAutomaticRetries((count) => count + 1));
    }, 5000);
    return () => window.clearTimeout(timer);
  }, [automaticRetries, conversationId, report]);
  if (!report) return <main className="page"><button className="quiet-button" onClick={onBack}>Back to history</button><h1>{error ? "Report unavailable." : "Preparing your report."}</h1>{error && <><p className="form-error">{error}</p><button className="quiet-button" onClick={() => setRetry((current) => current + 1)}>Retry report</button></>}</main>;
  const practice = report.mode === "practice";
  const criteria = [
    ["fluency_coherence", "fluency", "Fluency and Coherence"],
    ["lexical_resource", "vocabulary", "Lexical Resource"],
    ["grammatical_range_accuracy", "grammar", "Grammatical Range and Accuracy"],
    ["pronunciation", "pronunciation", "Pronunciation"],
  ] as const;
  const missing = criteria.filter(([, scoreKey]) => report.evaluation?.scores[scoreKey] == null).map(([, , label]) => label);
  const overallText = formatIELTSBand(report.evaluation?.scores.overall);
  function downloadPdf() {
    setDownloadError("");
    try {
      requestIELTSReportPdfDownload(() => window.print(), document);
    } catch {
      setDownloadError("Could not open the PDF download dialog. Please try again or check your browser settings.");
    }
  }
  return <div className="page evaluation-page ielts-report-page">
    <div className="report-actions pdf-hide"><button className="quiet-button" onClick={onBack}>Back to history</button><button className="primary-button" onClick={downloadPdf}>Download PDF</button></div>
    {downloadError && <p className="form-error pdf-hide" role="alert">{downloadError}</p>}
    <p className="eyebrow">IELTS Speaking · {practice ? "Practice" : "Full Mock"} · {report.status}</p>
    <h1>{report.status === "completed" ? "Your exam report." : "Your attempt."}</h1>
    <p>{new Date(report.started_at).toLocaleDateString()} · {practice ? formatIELTSParts(report.parts) : "Parts 1, 2 and 3"} · {Math.ceil(report.duration_seconds / 60)} min</p>
    {report.status === "incomplete" && <section className="notice"><strong>Incomplete attempt</strong><p>This session ended before the exam was completed. It is not a completed mock and has no overall IELTS band.</p></section>}
    {report.status === "completed" && report.evaluation && <>
      {practice ? <section className="score-card"><span>Practice feedback · {formatIELTSParts(report.parts)}</span><p>This session evaluates the selected practice part{report.parts.length > 1 ? "s" : ""}; it does not provide an overall IELTS Speaking band.</p></section> : <section className="score-card"><span>AI-estimated practice score · not an official IELTS result</span><strong>{overallText}</strong>{overallText === "Unavailable" && <p>An overall estimate requires evidence for all four speaking criteria. Unavailable: {missing.join(", ") || "the saved evaluation does not include a complete valid overall score"}.</p>}</section>}
      {report.evaluation.feedback.estimate_notice && <p className="evaluation-notice">{report.evaluation.feedback.estimate_notice}</p>}
      <h2>Assessment criteria</h2>
      <div className="evaluation-columns">{criteria.map(([criterionKey, scoreKey, label]) => {
        const item = report.evaluation?.feedback.criteria?.[criterionKey];
        const score = report.evaluation?.scores[scoreKey];
        return <section className="score-card" key={criterionKey}><h3>{label}</h3><strong>{formatIELTSBand(score)}</strong>
          {item ? <><p>{item.explanation}</p>{item.strengths.length > 0 && <><h4>Strengths</h4><ul>{item.strengths.map((text, index) => <li key={index}>{text}</li>)}</ul></>}{item.improvements.length > 0 && <><h4>Areas to improve</h4><ul>{item.improvements.map((text, index) => <li key={index}>{text}</li>)}</ul></>}{item.examples.length > 0 && <><h4>From your answer</h4><ul>{item.examples.map((text, index) => <li key={index}>“{text}”</li>)}</ul></>}</> : <p>No criterion-level feedback was saved for this session.</p>}
        </section>;
      })}</div>
      {report.evaluation.recommendations.length > 0 && <section><h2>Suggested next steps</h2><ul>{report.evaluation.recommendations.map((text, index) => <li key={index}>{text}</li>)}</ul></section>}
    </>}
    {report.answers.length > 0 && <details className="transcript-panel"><summary>Review your answers</summary>{report.answers.map((entry, index) => <section className="transcript-line user" key={`${entry.part}-${index}`}><small>PART {entry.part} · EXAMINER QUESTION</small><p>{entry.question}</p><small>YOUR ANSWER</small><p>{entry.answer}</p></section>)}</details>}
    {report.status === "completed" && !report.evaluation && <section className="notice"><p>Evaluation is temporarily unavailable. Your completed exam and saved answers are safe. We will retry automatically.</p><button className="quiet-button" onClick={() => { setAutomaticRetries(0); setRetry((current) => current + 1); }}>Retry evaluation</button></section>}
  </div>;
}

function HistoryView({ onSelect, onSelectConversation }: { onSelect: (item: IELTSHistoryItem) => void; onSelectConversation: (conversation: Conversation) => void }) {
  const [exams, setExams] = useState<IELTSHistoryItem[]>([]);
  const [items, setItems] = useState<Conversation[]>([]);
  const [benchmarks, setBenchmarks] = useState<Record<string, BenchmarkDocument | null>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    Promise.all([api<IELTSHistoryItem[]>("/api/ielts/history"), api<Conversation[]>("/api/conversations")]).then(async ([history, conversations]) => {
      setExams(history);
      const general = conversations.filter((conversation) => conversation.mode !== "ielts");
      setItems(general);
      const saved = await Promise.all(general.map(async (conversation) => {
        try { return [conversation.id, await api<BenchmarkDocument | null>(`/api/conversations/${conversation.id}/benchmark`)] as const; }
        catch { return [conversation.id, null] as const; }
      }));
      setBenchmarks(Object.fromEntries(saved));
    }).catch((reason) => setError(reason instanceof Error ? reason.message : "Could not load your history")).finally(() => setLoading(false));
  }, []);
  async function downloadBenchmark(conversationId: string) {
    const response = await fetch(`${apiBase}/api/conversations/${conversationId}/benchmark/download`, { credentials: "include" });
    if (!response.ok) throw new Error("Could not download benchmark export");
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a"); link.href = url; link.download = `benchmark-${conversationId}.json`; link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  async function remove(item: Conversation) {
    if (!window.confirm(`Delete “${item.topic}”? This cannot be undone.`)) return;
    await api<void>(`/api/conversations/${item.id}`, { method: "DELETE" });
    setItems((current) => current.filter((candidate) => candidate.id !== item.id));
  }
  const viewState = getIELTSHistoryViewState(loading, error, exams.length);
  if (viewState === "loading") return <main className="page"><h1>Loading your history.</h1></main>;
  if (viewState === "error") return <main className="page"><h1>History unavailable.</h1><p className="form-error">{error}</p></main>;
  return <div className="page ielts-history-page"><div className="page-heading"><div><p className="eyebrow">Your archive</p><h1>IELTS exam history.</h1></div><span>{exams.length} exams</span></div>
    {exams.length === 0 ? <div className="empty-state-large"><strong>No IELTS exams yet.</strong><p>Your completed tests and practice sessions will appear here.</p></div> : <div className="history-list ielts-history-list">{exams.map((item) => <div className="history-item" key={item.conversation_id}><button aria-label={`Open ${item.mode === "full_mock" ? "Full Mock" : `Practice ${formatIELTSParts(item.parts)}`} from ${new Date(item.started_at).toLocaleDateString()}, ${item.status}`} onClick={() => onSelect(item)}><span className="history-date">{new Date(item.started_at).toLocaleDateString()}</span><strong>{item.mode === "full_mock" ? "Full Mock" : `Practice · ${formatIELTSParts(item.parts)}`}</strong><span>{item.status === "completed" ? "Completed" : item.status === "incomplete" ? "Incomplete" : "Active"}</span><span>{item.mode === "practice" ? (item.evaluation_status === "available" ? "Practice feedback available" : item.status === "incomplete" ? "No completed feedback" : "") : item.overall_band == null ? (item.evaluation_status === "available" ? "Overall band unavailable" : item.evaluation_status === "pending" ? "Evaluation pending" : "") : `Estimated band ${formatIELTSBand(item.overall_band)}`}</span><span aria-hidden="true">→</span></button></div>)}</div>}
    <div className="section-heading"><h2>Other conversations</h2><span>{items.length} sessions</span></div>
    {items.length === 0 ? <p>No other conversations yet.</p> : <div className="history-list">{items.map((item) => <div className="history-item" key={item.id}><button onClick={() => onSelectConversation(item)}><span className="history-date">{new Date(item.started_at).toLocaleDateString()}</span><strong>{item.topic}</strong><span>{item.mode === "practice" ? "Practice" : item.duration_seconds ? `${Math.ceil(item.duration_seconds / 60)} min` : "In progress"}</span><span>→</span></button><button className="history-delete" aria-label={`Delete ${item.topic}`} onClick={() => void remove(item)}>Delete</button>{benchmarks[item.id] && <button className="quiet-button" onClick={() => void downloadBenchmark(item.id)}>Download Benchmark</button>}</div>)}</div>}
  </div>;
}
function ProfileView({ user, onSaved }: { user: User; onSaved: (user: User) => void }) { const [name, setName] = useState(user.display_name); const [saved, setSaved] = useState(false); async function save() { const updated = await api<User>("/api/auth/me", { method: "PATCH", body: JSON.stringify({ ...user.preferences, display_name: name }) }); onSaved(updated); setSaved(true); } return <div className="page narrow-page"><p className="eyebrow">Your account</p><h1>Profile.</h1><div className="form-section"><label>Display name<input value={name} onChange={(event) => { setName(event.target.value); setSaved(false); }} /></label><label>Email<input value={user.email} disabled /></label><button className="primary-button" onClick={save}>{saved ? "Saved" : "Save profile"}</button></div></div>; }

function SettingsView({ user, onSaved }: { user: User; onSaved: (user: User) => void }) { const [preferences, setPreferences] = useState(() => ({ ...user.preferences, auto_start: user.preferences.auto_start ?? true })); async function save() { const updated = await api<User>("/api/auth/me", { method: "PATCH", body: JSON.stringify(preferences) }); onSaved(updated); } return <div className="page narrow-page"><p className="eyebrow">Make it yours</p><h1>Settings.</h1><div className="form-section"><label>Voice<select value={preferences.voice} onChange={(event) => setPreferences({ ...preferences, voice: event.target.value })}><option>Kore</option><option>Puck</option><option>Aoede</option><option>Charon</option></select></label><label>Conversation style<select value={preferences.speaking_style} onChange={(event) => setPreferences({ ...preferences, speaking_style: event.target.value })}><option value="natural">Natural and easy</option><option value="friendly">Friendly and energetic</option><option value="calm">Calm and thoughtful</option></select></label><label className="checkbox"><input type="checkbox" checked={preferences.auto_start} onChange={(event) => setPreferences({ ...preferences, auto_start: event.target.checked })} /> Start listening automatically</label><button className="primary-button" onClick={save}>Save settings</button></div></div>; }
