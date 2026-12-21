import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const root = resolve(import.meta.dirname, "../..");
const binary = process.env.TENDRIL_BIN ?? join(root, "target/debug/tendril");
const ui = join(root, "web/dist/index.html");
export const login = "e2e@example.com";

/**
 * Starts the real `tendril serve` on a fresh database and a free port, and
 * hands its URL to the tests in TENDRIL_URL. It builds nothing.
 */
export default async function startTendril() {
  for (const [path, build] of [
    [binary, "cargo build"],
    [ui, "pnpm build"],
  ]) {
    if (!existsSync(path!)) throw new Error(`${path} is missing. Run \`${build}\` first.`);
  }
  const dir = mkdtempSync(join(tmpdir(), "tendril-e2e-"));
  const url = `http://127.0.0.1:${await freePort()}`;
  const server = spawn(binary, ["serve", "--db", join(dir, "tendril.db"), "--listen", url.slice("http://".length), "--allow-login", login], {
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  server.stdout.on("data", (chunk: Buffer) => (output += chunk.toString()));
  server.stderr.on("data", (chunk: Buffer) => (output += chunk.toString()));

  const deadline = Date.now() + 10_000;
  while (true) {
    if (server.exitCode !== null) throw new Error(`tendril serve exited early:\n${output}`);
    const ready = await fetch(`${url}/api/goals`, { headers: { "Tailscale-User-Login": login } }).then(
      (response) => response.ok,
      () => false,
    );
    if (ready) break;
    if (Date.now() > deadline) throw new Error(`tendril serve did not answer within 10 s:\n${output}`);
    await new Promise((done) => setTimeout(done, 100));
  }
  process.env.TENDRIL_URL = url;

  return async () => {
    server.kill();
    rmSync(dir, { recursive: true, force: true });
  };
}

function freePort(): Promise<number> {
  return new Promise((done, fail) => {
    const probe = createServer();
    probe.once("error", fail);
    probe.listen(0, "127.0.0.1", () => {
      const address = probe.address();
      probe.close(() => (typeof address === "object" && address ? done(address.port) : fail(new Error("no port"))));
    });
  });
}
