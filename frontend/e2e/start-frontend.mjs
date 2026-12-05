import { spawn } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join } from "node:path";

const tempDir = process.env.E2E_TEMP_DIR;
if (!tempDir?.includes("ielts-browser-e2e-")) throw new Error("The isolated E2E directory is required");

const child = spawn(process.execPath, ["node_modules/next/dist/bin/next", "dev", "--hostname", "127.0.0.1", "--port", "3100"], {
  cwd: process.cwd(),
  env: process.env,
  stdio: "inherit",
});
if (!child.pid) throw new Error("Could not start the isolated Next.js server");
writeFileSync(join(tempDir, "frontend.pid"), String(child.pid), "ascii");
child.on("exit", (code) => { process.exitCode = code ?? 1; });
const signals = ["SIGINT", "SIGTERM"];
for (const signal of signals) process.on(signal, () => child.kill(signal));
