# Frontend

The Next.js App Router client for general English conversations, IELTS Speaking, reports, history, progress, account settings, and voice controls. The main application experience is implemented in `app/page.tsx`.

## Audio and service connection

The browser requests microphone permission and connects to the FastAPI service using the configured HTTP and WebSocket URLs. General and coach-practice audio uses browser PCM capture and Web Audio playback for the Gemini Live path. IELTS answers are recorded and uploaded through the conversation WebSocket; examiner PCM chunks are sequence-checked and scheduled incrementally through the Web Audio API. When IELTS examiner audio reports a failure, the client can speak the displayed prompt with browser speech synthesis.

Authentication uses the backend's HTTP-only cookie. Provider keys belong only in the backend environment and must not be added to `NEXT_PUBLIC_` variables.

## Commands

From this directory:

```powershell
npm ci
Copy-Item .env.example .env.local
npm run dev
```

Available scripts are `npm run dev`, `npm run build`, `npm run start`, `npm run lint` (TypeScript check), `npm test -- --run` (Vitest), and `npm run test:e2e` (Playwright). Configure `NEXT_PUBLIC_API_URL` and `NEXT_PUBLIC_WS_URL` in `.env.local`; production builds require HTTPS and WSS URLs. See the root [README](../README.md) for backend setup and the full configuration reference.
