import { expect, test } from "@playwright/test";
import { activeExamId, answer, installBrowserFixtures, signUp, startSetup } from "./helpers";

test("Full Mock runs through all parts, resumes, and opens its saved report", async ({ page }) => {
  await installBrowserFixtures(page);
  await signUp(page);
  await startSetup(page, "Full Mock Test");
  await page.getByRole("button", { name: "Start Full Mock" }).click();
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("Introduction");
  await expect(page.locator(".latency-panel")).toBeVisible();
  await expect(page.getByRole("button", { name: "Wait for the examiner" })).toBeDisabled();
  await expect.poll(() => page.evaluate(() => {
    const events = (window as Window & { __e2eMessages?: Array<{ type?: string }> }).__e2eMessages ?? [];
    return events.some((event) => event.type === "exam_prompt_fallback");
  })).toBeTruthy();
  await page.getByRole("button", { name: "Use device voice" }).click();

  // Candidate name and hometown are separate examiner turns.
  await answer(page, "Alex Morgan");
  await expect(page.getByText(/What is the name of the place you come from\?/)).toBeVisible();
  await expect.poll(() => page.evaluate(() => {
    const received = (window as Window & { __e2eMessages?: Array<{ type?: string; promptId?: string }> }).__e2eMessages ?? [];
    const sent = (window as Window & { __e2eClientMessages?: Array<{ type?: string; promptId?: string }> }).__e2eClientMessages ?? [];
    return received.some((event) => event.type === "audio_start" && sent.some((clientEvent) => clientEvent.type === "exam_prompt_played" && clientEvent.promptId === event.promptId));
  }), { timeout: 15_000 }).toBeTruthy();
  await page.locator(".latency-panel summary").click();
  await expect(page.locator(".latency-panel")).toContainText(/TTFT \d+ ms - first audio \d+ ms - playback start \d+ ms - complete \d+ ms/);
  await expect(page.locator(".latency-panel")).toContainText(/Backend first Gemini chunk (?:\d+|-) ms - first chunk sent (?:\d+|-) ms - generation complete (?:\d+|-) ms/);
  await expect(page.locator(".latency-panel")).toContainText(/Complete playback avg \d+ ms - min \d+ ms - max \d+ ms - P50 \d+ ms - P95 \d+ ms/);
  await answer(page, "I come from Cairo.");
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("Part 1");
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("1 of 1");

  const createdId = await activeExamId(page);
  const duplicateStart = await page.evaluate(async () => {
    const response = await fetch("http://127.0.0.1:8100/api/conversations", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topic: "IELTS Full Mock", mode: "ielts", exam_config: { mode: "full_mock", parts: [1, 2, 3], topics: { "1": "daily_life", "2": "learn_skill", "3": "learn_skill" } } }),
    });
    return { status: response.status, body: await response.json() };
  });
  expect(duplicateStart.status).toBe(200);
  expect(duplicateStart.body.id).toBe(createdId);

  // Reload during an active Part 1 question; the same position and saved transcript return.
  const firstQuestion = await page.locator(".transcript-line.assistant").last().locator("p").innerText();
  await page.reload();
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("Part 1");
  await expect(page.locator(".transcript-line.assistant").last().locator("p")).toHaveText(firstQuestion);
  await expect(page.locator(".transcript-line.assistant")).toHaveCount(3);
  const socketCount = await page.evaluate(() => (window as Window & { __e2eSockets?: WebSocket[] }).__e2eSockets?.length ?? 0);
  await page.evaluate(() => (window as Window & { __e2eSockets?: WebSocket[] }).__e2eSockets?.at(-1)?.close(4000, "simulated network interruption"));
  await expect.poll(() => page.evaluate(() => (window as Window & { __e2eSockets?: WebSocket[] }).__e2eSockets?.length ?? 0), { timeout: 15_000 }).toBeGreaterThan(socketCount);
  await expect(page.locator(".transcript-line.assistant")).toHaveCount(3);
  await answer(page);

  await expect(page.getByRole("heading", { name: "Task card" })).toBeVisible();
  await expect(page.locator(".exam-cue-card ul li")).toHaveCount(4);
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("Part 2");
  const cueCard = await page.locator(".exam-cue-card").innerText();
  const conversationId = await activeExamId(page);
  const initialTimer = await page.getByRole("timer").innerText();
  expect(initialTimer).toMatch(/Preparation.*(?:01:00|00:[0-5]\d) remaining/);
  const initialSeconds = initialTimer.match(/(\d{2}):(\d{2}) remaining/);
  expect(initialSeconds).toBeTruthy();
  await page.waitForTimeout(1_300);
  await page.reload();
  await expect.poll(() => page.evaluate(() =>
    ((window as Window & { __e2eMessages?: Array<{ type?: string }> }).__e2eMessages ?? [])
      .some((event) => event.type === "session_ready"),
  )).toBeTruthy();
  await expect(page.locator(".exam-cue-card")).toContainText(cueCard.split("\n")[1]);
  await expect(page.getByRole("timer")).toContainText("Preparation");
  await expect.poll(async () => {
    const resumedTimer = await page.getByRole("timer").innerText();
    const resumedSeconds = resumedTimer.match(/(\d{2}):(\d{2}) remaining/);
    return resumedSeconds ? Number(resumedSeconds[1]) * 60 + Number(resumedSeconds[2]) : Number.MAX_SAFE_INTEGER;
  }).toBeLessThan(Number(initialSeconds![1]) * 60 + Number(initialSeconds![2]));
  await page.goto("about:blank");
  const expired = await page.request.post(`http://127.0.0.1:8100/__e2e/expire-deadline/${conversationId}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  expect(expired.ok()).toBeTruthy();
  const expiredProgress = await page.request.get(`http://127.0.0.1:8100/__e2e/progress/${conversationId}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  expect((await expiredProgress.json()).deadline_at).toBeLessThan(Date.now() / 1_000);
  await page.goto("/");
  await expect.poll(() => page.evaluate(() =>
    ((window as Window & { __e2eMessages?: Array<{ type?: string }> }).__e2eMessages ?? [])
      .some((event) => event.type === "exam_state" && (event as { state?: string }).state === "LONG_TURN"),
  )).toBeTruthy();
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("Part 2");
  await expect(page.getByRole("button", { name: "Finish speaking early" })).toBeEnabled({ timeout: 10_000 });
  await expect(page.getByRole("timer")).toContainText(/Speaking.*01:[0-5]\d remaining/);
  await expect(page.locator(".exam-cue-card")).toContainText(cueCard.split("\n")[1]);
  await answer(page);
  await page.getByRole("button", { name: "Finish speaking early" }).click();
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("Part 3");
  await answer(page);

  await expect(page.getByRole("heading", { name: "Your exam report." })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("AI-estimated practice score · not an official IELTS result")).toBeVisible();
  await expect(page.getByText("Pronunciation cannot be assessed from a text transcript alone.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Download PDF" })).toBeVisible();
  for (const criterion of ["Fluency and Coherence", "Lexical Resource", "Grammatical Range and Accuracy", "Pronunciation"]) {
    await expect(page.getByRole("heading", { name: criterion })).toBeVisible();
  }
  await expect(page.getByText("Ideas are connected in the recorded answers.")).toBeVisible();
  await expect(page.getByText("Answers include reasons.")).toBeVisible();
  await expect(page.getByText("Extend one answer with an example.")).toHaveCount(2);
  await expect(page.getByRole("heading", { name: "From your answer" })).toBeVisible();
  await expect(page.locator(".ielts-report-page li").filter({ hasText: "I enjoy learning English" })).toHaveCount(1);
  await page.getByText("Review your answers").click();
  await expect(page.getByText("Alex Morgan", { exact: true })).toBeVisible();
  await expect(page.getByText("I come from Cairo.", { exact: true })).toBeVisible();
  const reportPdf = await page.pdf({ format: "A4", printBackground: true });
  const printedPageCount = reportPdf.toString("latin1").match(/\/Type\s*\/Page\b/g)?.length ?? 0;
  expect(printedPageCount).toBeGreaterThan(1);
  const pageTitle = await page.title();
  await page.evaluate(() => { window.print = () => undefined; });
  await page.getByRole("button", { name: "Download PDF" }).click();
  await expect.poll(() => page.title()).toMatch(/^IELTS-Exam-Report-\d{4}-\d{2}-\d{2}$/);
  await page.evaluate(() => window.dispatchEvent(new Event("afterprint")));
  await expect.poll(() => page.title()).toBe(pageTitle);
  await page.evaluate(() => { window.print = () => { throw new Error("print blocked"); }; });
  await page.getByRole("button", { name: "Download PDF" }).click();
  await expect(page.locator(".ielts-report-page [role='alert']")).toContainText("Could not open the PDF download dialog");
  await expect(page.getByRole("navigation", { name: "Main navigation" }).getByRole("button", { name: /History/ })).toBeVisible();
  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("button", { name: /History/ }).click();
  await expect(page.getByRole("heading", { name: "IELTS exam history." })).toBeVisible();
  await page.getByRole("button", { name: /Open Full Mock/ }).click();
  await expect(page.getByRole("heading", { name: "Your exam report." })).toBeVisible();
});

test("Part 3 Practice stays in Part 3 and has no overall band", async ({ page }) => {
  await installBrowserFixtures(page);
  await signUp(page);
  await startSetup(page, "Practice Mode");
  await page.getByLabel("Part 1", { exact: true }).uncheck();
  await page.getByLabel("Part 3", { exact: true }).check();
  await page.getByLabel("Part 3 topic").selectOption("useful_object");
  await page.getByRole("button", { name: "Start Practice" }).click();
  await answer(page, "My name is Alex Morgan.");
  await answer(page, "I come from Cairo.");
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("Part 3");
  await answer(page);
  await expect(page.getByRole("heading", { name: "Your exam report." })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Download PDF" })).toBeVisible();
  await expect(page.getByText(/Practice feedback · Part 3/)).toBeVisible();
  await expect(page.getByText("overall", { exact: true })).toHaveCount(0);
  const noOverallPdf = await page.pdf({ format: "A4", printBackground: true });
  expect(noOverallPdf.toString("latin1")).toContain("/Type /Page");
  await expect(page.locator(".transcript-line.user")).not.toContainText("PART 1");
});

test("Part 1 Practice selects a topic and completes only Part 1", async ({ page }) => {
  await installBrowserFixtures(page);
  await signUp(page);
  await startSetup(page, "Practice Mode");
  await page.getByLabel("Part 1 topic").selectOption("free_time");
  await expect(page.getByLabel("Part 1 topic")).toHaveValue("free_time");
  await page.getByRole("button", { name: "Start Practice" }).click();
  await answer(page, "Alex Morgan");
  await expect(page.getByText(/What is the name of the place you come from\?/)).toBeVisible();
  await answer(page, "I come from Cairo.");
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("Part 1");
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("1 of 1");
  const id = await activeExamId(page);
  const active = await page.request.get(`http://127.0.0.1:8100/api/conversations/${id}`);
  const session = await active.json();
  expect(session.exam_config.parts).toEqual([1]);
  expect(session.exam_config.topics["1"]).toBe("free_time");
  await answer(page);
  await expect(page.getByRole("heading", { name: "Your exam report." })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(/Practice feedback · Part 1/)).toBeVisible();
  await expect(page.locator(".score-grid .score-card span").filter({ hasText: /^overall$/i })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Exam progress" })).toHaveCount(0);
  const report = await page.request.get(`http://127.0.0.1:8100/api/ielts/${id}/report`);
  const result = await report.json();
  expect(result.parts).toEqual([1]);
  expect(result.answers.every((entry: { part: number }) => entry.part === 1)).toBeTruthy();
});

test("Part 2 Practice catches up expired deadlines and completes without other parts", async ({ page }) => {
  await installBrowserFixtures(page);
  await signUp(page);
  await startSetup(page, "Practice Mode");
  await page.getByLabel("Part 1", { exact: true }).uncheck();
  await page.getByLabel("Part 2", { exact: true }).check();
  await page.getByLabel("Part 2 cue card").selectOption("useful_object");
  await page.getByRole("button", { name: "Start Practice" }).click();
  await answer(page, "Alex Morgan");
  await answer(page, "I come from Cairo.");
  await expect(page.getByRole("heading", { name: "Task card" })).toBeVisible();
  await expect(page.getByRole("timer")).toContainText("Preparation");
  const id = await activeExamId(page);
  const savedCard = await page.locator(".exam-cue-card").innerText();

  await page.goto("about:blank");
  const expiredPreparation = await page.request.post(`http://127.0.0.1:8100/__e2e/expire-deadline/${id}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  expect(expiredPreparation.ok()).toBeTruthy();
  await page.goto("/");
  await expect(page.locator(".exam-cue-card")).toContainText(savedCard.split("\n")[1]);
  await expect(page.getByRole("timer")).toContainText("Speaking");
  await expect(page.getByRole("button", { name: "Finish speaking early" })).toBeEnabled({ timeout: 10_000 });
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("Part 2");

  await answer(page);
  await page.goto("about:blank");
  const expiredSpeaking = await page.request.post(`http://127.0.0.1:8100/__e2e/expire-deadline/${id}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  expect(expiredSpeaking.ok()).toBeTruthy();
  const expiredState = await page.request.get(`http://127.0.0.1:8100/__e2e/progress/${id}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  expect((await expiredState.json()).deadline_at).toBeLessThan(Date.now() / 1_000);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Your exam report." })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(/Practice feedback · Part 2/)).toBeVisible();
  await expect(page.locator(".score-grid .score-card span").filter({ hasText: /^overall$/i })).toHaveCount(0);
  const progress = await page.request.get(`http://127.0.0.1:8100/__e2e/progress/${id}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  const savedProgress = await progress.json();
  expect(savedProgress.state).toBe("FINISHED");
  expect(savedProgress.completed).toBe(true);
  expect(savedProgress.evaluation_count).toBe(1);
  const reportResponse = await page.request.get(`http://127.0.0.1:8100/api/ielts/${id}/report`);
  const report = await reportResponse.json();
  expect(report.parts).toEqual([2]);
  expect(report.answers.every((entry: { part: number }) => entry.part === 2)).toBeTruthy();
  const confirmedProgress = await page.request.get(`http://127.0.0.1:8100/__e2e/progress/${id}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  expect((await confirmedProgress.json()).evaluation_count).toBe(1);
});

test("Coach exercise starts from saved feedback and records practice without IELTS UI", async ({ page }) => {
  await installBrowserFixtures(page);
  await signUp(page);
  await startSetup(page, "Practice Mode");
  await page.getByLabel("Part 1", { exact: true }).uncheck();
  await page.getByLabel("Part 2", { exact: true }).check();
  await page.getByLabel("Part 2 cue card").selectOption("useful_object");
  await page.getByRole("button", { name: "Start Practice" }).click();
  await answer(page, "Alex Morgan");
  await answer(page, "I come from Cairo.");
  await expect(page.getByRole("timer")).toContainText("Preparation");
  const id = await activeExamId(page);
  await page.goto("about:blank");
  const expiredPreparation = await page.request.post(`http://127.0.0.1:8100/__e2e/expire-deadline/${id}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  expect(expiredPreparation.ok()).toBeTruthy();
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Finish speaking early" })).toBeEnabled({ timeout: 10_000 });
  await answer(page, "I use a small notebook every day because it helps me organize important tasks, remember new ideas, and plan my work carefully.");
  await page.getByRole("button", { name: "Finish speaking early" }).click();
  await expect(page.getByRole("heading", { name: "Your exam report." })).toBeVisible({ timeout: 30_000 });

  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("button", { name: "Evaluation" }).click();
  await expect(page.getByRole("heading", { name: "Your practice feedback." })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Coach exercises" })).toBeVisible();
  await expect(page.getByText("Compare two places, products, or experiences using precise adjectives")).toBeVisible();
  const createPractice = page.waitForResponse((response) => response.url().includes("/api/evaluations/") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Start practice" }).click();
  const practice = await (await createPractice).json();
  await expect(page.getByRole("heading", { name: "Stay curious." })).toBeVisible();
  await expect(page.getByText("Compare two places, products, or experiences using precise adjectives")).toBeVisible();
  await expect(page.getByRole("region", { name: "Exam progress" })).toHaveCount(0);
  await expect(page.getByRole("timer")).toHaveCount(0);
  await answer(page, "I would compare the library and the park because the library is peaceful while the park is lively.");
  await page.getByRole("button", { name: "End session" }).click();
  await expect(page.getByRole("heading", { name: "Your practice feedback." })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Practice comparison" })).toBeVisible();
  await expect(page.getByText(/Vocabulary improved from/)).toBeVisible();
  await expect(page.getByRole("region", { name: "Exam progress" })).toHaveCount(0);
  const savedAttemptResponse = await page.request.get(`http://127.0.0.1:8100/api/practice/${practice.id}`);
  const savedAttempt = await savedAttemptResponse.json();
  expect(savedAttempt.transcript).toContain("I would compare the library and the park");
});

test("Full Mock speaking deadline advances to Part 3 once", async ({ page }) => {
  await installBrowserFixtures(page);
  await signUp(page);
  await startSetup(page, "Full Mock Test");
  await page.getByRole("button", { name: "Start Full Mock" }).click();
  await answer(page, "Alex Morgan");
  await answer(page, "I come from Cairo.");
  await answer(page);
  await expect(page.getByRole("heading", { name: "Task card" })).toBeVisible();
  await expect(page.getByRole("timer")).toContainText("Preparation");
  const id = await activeExamId(page);
  await page.goto("about:blank");
  const expiredPreparation = await page.request.post(`http://127.0.0.1:8100/__e2e/expire-deadline/${id}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  expect(expiredPreparation.ok(), await expiredPreparation.text()).toBeTruthy();
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Finish speaking early" })).toBeEnabled({ timeout: 10_000 });
  await answer(page);
  await page.goto("about:blank");
  const expiredSpeaking = await page.request.post(`http://127.0.0.1:8100/__e2e/expire-deadline/${id}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  expect(expiredSpeaking.ok()).toBeTruthy();
  await page.goto("/");
  await expect(page.getByRole("region", { name: "Exam progress" })).toContainText("Part 3");
  await expect(page.getByRole("heading", { name: "Your exam report." })).toHaveCount(0);
  const currentQuestion = await page.locator(".transcript-line.assistant").last().locator("p").innerText();
  expect(currentQuestion).not.toContain("Now, please speak about the topic.");
  await answer(page);
  await expect(page.getByRole("heading", { name: "Your exam report." })).toBeVisible({ timeout: 30_000 });
  const progress = await page.request.get(`http://127.0.0.1:8100/__e2e/progress/${id}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  const finalState = await progress.json();
  expect(finalState.state).toBe("FINISHED");
  expect(finalState.completed).toBe(true);
  expect(finalState.answer_count).toBe(5);
  expect(finalState.evaluation_count).toBe(1);
});

test("IELTS keeps recording through upload disconnect and recovers without duplicate answers", async ({ page }) => {
  await installBrowserFixtures(page);
  await signUp(page);
  await startSetup(page, "Practice Mode");
  await page.getByRole("button", { name: "Start Practice" }).click();

  const answerText = "I like reading because it helps me learn new ideas.";
  await page.evaluate((value) => (window as Window & { __e2eSetAnswer?: (text: string) => void }).__e2eSetAnswer?.(value), answerText);
  const speak = page.getByRole("button", { name: "Speak", exact: true });
  await expect(speak).toBeEnabled({ timeout: 20_000 });
  await speak.click();
  await expect(page.getByRole("button", { name: "Finish & respond" })).toBeVisible();
  await expect.poll(() => page.evaluate(() => {
    const events = (window as Window & { __e2eClientMessages?: Array<{ type: string }> }).__e2eClientMessages ?? [];
    return events.some((event) => event.type === "binary_audio");
  })).toBeTruthy();

  await page.evaluate(() => (window as Window & { __e2eSockets?: WebSocket[] }).__e2eSockets?.at(-1)?.close());
  await expect(page.locator('.session-meta span[aria-live="polite"]')).toContainText("Connection lost", { timeout: 10_000 });
  await expect(page.getByRole("button", { name: "Finish & respond" })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Finish & respond" }).click();
  const retry = page.getByRole("button", { name: "Retry saved answer upload" });
  await expect(retry).toBeVisible();
  await expect(retry).toBeEnabled({ timeout: 20_000 });
  await retry.click();

  await expect(page.locator(".transcript-line.user")).toHaveCount(1, { timeout: 20_000 });
  await expect(page.locator(".transcript-line.user").first()).toContainText(answerText);
  const id = await activeExamId(page);
  const progress = await page.request.get(`http://127.0.0.1:8100/__e2e/progress/${id}`, {
    headers: { "X-E2E-Control": "local-e2e-control-token-only" },
  });
  expect((await progress.json()).answer_count).toBe(1);
});

test("microphone denial is surfaced without accepting a candidate answer", async ({ page }) => {
  await installBrowserFixtures(page, true);
  await signUp(page);
  await startSetup(page, "Full Mock Test");
  await page.getByRole("button", { name: "Start Full Mock" }).click();
  await page.getByRole("button", { name: "Speak" }).click();
  await expect(page.locator(".conversation-controls").getByText("Microphone access is unavailable. Check permission, then press Speak to retry.")).toBeVisible({ timeout: 10_000 });
  await expect(page.locator(".transcript-line.user")).toHaveCount(0);
});

test("General Conversation remains on its own browser flow", async ({ page }) => {
  await installBrowserFixtures(page);
  await signUp(page);
  await page.getByRole("button", { name: "General conversation" }).first().click();
  await expect(page.getByRole("heading", { name: "Stay curious." })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Your conversation will unfold here.")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Stay curious." })).toBeVisible({ timeout: 30_000 });
  await answer(page);
  await expect(page.getByText("This is a deterministic response for the isolated browser test.")).toBeVisible();
  await page.clock.install({ time: new Date() });
  await page.clock.fastForward(20 * 60 * 1000);
  await expect(page.getByRole("heading", { name: "Stay curious." })).toHaveCount(0, { timeout: 15_000 });
  const saved = await page.evaluate(async () => {
    const response = await fetch("http://127.0.0.1:8100/api/conversations", { credentials: "include" });
    return (await response.json())[0] as { ended_at: string | null; duration_seconds: number };
  });
  expect(saved.ended_at).not.toBeNull();
  expect(saved.duration_seconds).toBeLessThanOrEqual(1200);
});
