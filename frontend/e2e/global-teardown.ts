import { readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve, sep } from "node:path";

export default async function globalTeardown() {
  const target = process.env.E2E_TEMP_DIR;
  const root = resolve(tmpdir());
  if (!target) return;
  const absolute = resolve(target);
  if (!absolute.startsWith(`${root}${sep}`) || !absolute.includes("ielts-browser-e2e-")) {
    throw new Error("Refusing to remove an E2E directory outside the generated temp area");
  }
  for (const name of ["frontend.pid", "backend.pid"]) {
    try {
      const pid = Number(readFileSync(join(absolute, name), "ascii"));
      if (Number.isSafeInteger(pid) && pid > 0 && pid !== process.pid) process.kill(pid);
    } catch (error) {
      if (!(error instanceof Error) || !("code" in error) || !["ENOENT", "ESRCH"].includes(String(error.code))) throw error;
    }
  }
  for (let attempt = 0; attempt < 5; attempt += 1) {
    try {
      rmSync(absolute, { recursive: true, force: true });
      return;
    } catch (error) {
      if (!(error instanceof Error) || !("code" in error) || !["EPERM", "EBUSY"].includes(String(error.code))) throw error;
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
  }
  throw new Error("Could not clean the isolated E2E temporary database after stopping its test servers");
}
