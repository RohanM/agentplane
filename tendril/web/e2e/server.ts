import { spawn } from "node:child_process";
import { copyFileSync, existsSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const root = resolve(import.meta.dirname, "../..");
const binary = process.env.TENDRIL_BIN ?? join(root, "target/debug/tendril");
const ui = join(root, "web/dist/index.html");
export const login = "e2e@example.com";

/**
 * Starts two real `tendril serve`s, each on a fresh database and a free port.
 * TENDRIL_URL runs no sprouts. TENDRIL_DISPATCH_URL dispatches to the fake
 * Trellis host in tests/fixtures, whose sprouts run e2e/fake-run.sh and whose
 * gardeners run e2e/fake-wake.sh, which calls Tendril's MCP server as the
 * gateway would. It builds nothing.
 */
export default async function startTendrils() {
  for (const [path, build] of [
    [binary, "cargo build"],
    [ui, "pnpm build"],
  ]) {
    if (!existsSync(path!)) throw new Error(`${path} is missing. Run \`${build}\` first.`);
  }
  const plain = await startTendril([]);
  const fake = mkdtempSync(join(tmpdir(), "tendril-e2e-fake-"));
  copyFileSync(join(root, "web/e2e/fake-run.sh"), join(fake, "on-run"));
  copyFileSync(join(root, "web/e2e/fake-wake.sh"), join(fake, "on-wake"));
  const mcp = `127.0.0.1:${await freePort()}`;
  const trellis = `env FAKE_DIR=${fake} TENDRIL_MCP=http://${mcp}/mcp ${join(root, "tests/fixtures/fake-trellis-host")}`;
  const dispatching = await startTendril(["--trellis", trellis, "--mcp-listen", mcp]);
  process.env.TENDRIL_URL = plain.url;
  process.env.TENDRIL_DISPATCH_URL = dispatching.url;

  return async () => {
    await plain.stop();
    await dispatching.stop();
    rmSync(fake, { recursive: true, force: true });
  };
}

async function startTendril(extra: string[]) {
  const dir = mkdtempSync(join(tmpdir(), "tendril-e2e-"));
  const url = `http://127.0.0.1:${await freePort()}`;
  const args = ["serve", "--db", join(dir, "tendril.db"), "--listen", url.slice("http://".length), "--allow-login", login];
  const server = spawn(binary, [...args, ...extra], {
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

  return {
    url,
    stop: async () => {
      server.kill();
      rmSync(dir, { recursive: true, force: true });
    },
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
