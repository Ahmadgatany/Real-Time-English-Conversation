import { expect, type Page } from "@playwright/test";

export async function installBrowserFixtures(page: Page, microphoneDenied = false) {
  await page.addInitScript((denied) => {
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: () => denied
          ? Promise.reject(new DOMException("Permission denied", "NotAllowedError"))
          : Promise.resolve(new MediaStream()),
      },
    });
    const sockets: WebSocket[] = [];
    const NativeSocket = window.WebSocket;
    window.WebSocket = new Proxy(NativeSocket, {
      construct(target, args) {
        const socket = Reflect.construct(target, args) as WebSocket;
        sockets.push(socket);
        const global = window as Window & { __e2eSockets?: WebSocket[]; __e2eMessages?: unknown[]; __e2eClientMessages?: Array<{ type: string }> };
        global.__e2eSockets = sockets;
        global.__e2eMessages ??= [];
        global.__e2eClientMessages ??= [];
        const nativeSend = socket.send.bind(socket);
        const instrumentedSocket = socket as unknown as { send: (data: string | ArrayBuffer) => void };
        instrumentedSocket.send = (data) => {
          if (typeof data === "string") {
            try { global.__e2eClientMessages?.push(JSON.parse(data)); } catch { /* test instrumentation only */ }
          } else global.__e2eClientMessages?.push({ type: "binary_audio" });
          nativeSend(data);
        };
        socket.addEventListener("message", (event) => {
          if (typeof event.data === "string") {
            try { global.__e2eMessages?.push(JSON.parse(event.data)); } catch { /* test instrumentation only */ }
          } else global.__e2eMessages?.push({ type: "binary_audio" });
        });
        return socket;
      },
    });
    (window as Window & { __e2eSetAnswer?: (text: string) => void }).__e2eSetAnswer = (text) => {
      (window as Window & { __e2eAnswerText?: string }).__e2eAnswerText = text;
    };
    if (!window.speechSynthesis) {
      Object.defineProperty(window, "speechSynthesis", { value: { cancel() {}, speak(item: SpeechSynthesisUtterance) { queueMicrotask(() => item.onend?.(new Event("end") as SpeechSynthesisEvent)); } } });
    } else {
      window.speechSynthesis.cancel = () => undefined;
      window.speechSynthesis.speak = (item) => {
        const target = window as Window & { __e2eBrowserSpeechCount?: number };
        target.__e2eBrowserSpeechCount = (target.__e2eBrowserSpeechCount ?? 0) + 1;
        queueMicrotask(() => item.onend?.(new Event("end") as SpeechSynthesisEvent));
      };
    }
    class FakeMediaRecorder {
      static isTypeSupported() { return true; }
      state: "inactive" | "recording" = "inactive";
      remainingText = "";
      mimeType: string;
      ondataavailable: ((event: BlobEvent) => void) | null = null;
      onstop: (() => void) | null = null;
      onerror: ((event: Event) => void) | null = null;
      constructor(_stream: MediaStream, options?: MediaRecorderOptions) { this.mimeType = options?.mimeType ?? "audio/webm"; }
      start() {
        this.state = "recording";
        const answer = (window as Window & { __e2eAnswerText?: string }).__e2eAnswerText ?? "I enjoy learning English because it helps me connect with people, understand new cultures, and build confidence at work.";
        const splitAt = Math.ceil(answer.length / 2);
        this.remainingText = answer.slice(splitAt);
        queueMicrotask(() => this.ondataavailable?.({ data: new Blob([answer.slice(0, splitAt)], { type: this.mimeType }) } as BlobEvent));
      }
      stop() {
        this.state = "inactive";
        const answer = this.remainingText || ((window as Window & { __e2eAnswerText?: string }).__e2eAnswerText ?? "I enjoy learning English because it helps me connect with people, understand new cultures, and build confidence at work.");
        queueMicrotask(() => {
          this.ondataavailable?.({ data: new Blob([answer], { type: this.mimeType }) } as BlobEvent);
          this.onstop?.();
        });
      }
    }
    Object.defineProperty(window, "MediaRecorder", { configurable: true, value: FakeMediaRecorder });
  }, microphoneDenied);
}

export async function signUp(page: Page) {
  await page.goto("/");
  await page.getByPlaceholder("Your name").fill("Browser Candidate");
  await page.getByPlaceholder("Email address").fill(`browser-${Date.now()}-${Math.random().toString(16).slice(2)}@example.com`);
  await page.getByPlaceholder("Password (8+ characters)").fill("browser-e2e-password");
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("button", { name: "IELTS Speaking" })).toBeVisible();
}

export async function startSetup(page: Page, mode: "Full Mock Test" | "Practice Mode") {
  await page.getByRole("button", { name: "IELTS Speaking" }).click();
  await expect(page.getByRole("heading", { name: "Choose your session." })).toBeVisible();
  await page.getByRole("button", { name: mode }).click();
}

export async function answer(page: Page, text = "I enjoy learning English because it helps me connect with people, understand new cultures, and build confidence at work.") {
  const currentUserTurns = await page.locator(".transcript-line.user").count();
  let examId: string | null = null;
  let expectedAnswerCount: number | null = null;
  if (await page.getByRole("region", { name: "Exam progress" }).count()) {
    examId = await activeExamId(page);
    const response = await page.request.get(`http://127.0.0.1:8100/__e2e/progress/${examId}`, {
      headers: { "X-E2E-Control": "local-e2e-control-token-only" },
    });
    expectedAnswerCount = (await response.json()).answer_count + 1;
  }
  await page.evaluate((value) => (window as Window & { __e2eSetAnswer?: (candidate: string) => void }).__e2eSetAnswer?.(value), text);
  const speak = page.getByRole("button", { name: "Speak", exact: true });
  await expect(speak).toBeEnabled({ timeout: 20_000 });
  await speak.click();
  await expect(page.getByRole("button", { name: "Finish & respond" })).toBeVisible();
  if (examId) {
    await expect.poll(() => page.evaluate(() => {
      const events = (window as Window & { __e2eClientMessages?: Array<{ type: string }> }).__e2eClientMessages ?? [];
      const recordingStart = events.reduce((found, event, index) => event.type === "audio_start" ? index : found, -1);
      const recordingEvents = events.slice(recordingStart + 1);
      return recordingStart >= 0 && recordingEvents.some((event) => event.type === "binary_audio") && !recordingEvents.some((event) => event.type === "audio_end");
    })).toBeTruthy();
  }
  await page.getByRole("button", { name: "Finish & respond" }).click();
  await expect(page.locator(".transcript-line.user")).toHaveCount(currentUserTurns + 1, { timeout: 20_000 });
  if (examId && expectedAnswerCount !== null) {
    await expect.poll(async () => {
      const response = await page.request.get(`http://127.0.0.1:8100/__e2e/progress/${examId}`, {
        headers: { "X-E2E-Control": "local-e2e-control-token-only" },
      });
      return (await response.json()).answer_count;
    }, { timeout: 20_000 }).toBe(expectedAnswerCount);
  }
}

export async function activeExamId(page: Page): Promise<string> {
  return page.evaluate(async () => {
    const response = await fetch("http://127.0.0.1:8100/api/conversations/active-ielts", { credentials: "include" });
    const body = await response.json();
    return body.id as string;
  });
}
