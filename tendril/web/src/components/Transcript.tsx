import { useEffect, useMemo, useRef, useState } from "react";
import type { AgentName, RunId, RunLine, RunRecord, WakeRecord } from "../api";
import { get } from "../queries";
import { Muted } from "./ui";

const PAGE = 1000;
const POLL_MS = 1000;
const MAX_OUTPUT = 4000;

/**
 * A run's log, read from Tendril as it grows. Run lines are not events, so
 * this polls while the run is live and fetches once more when it settles.
 */
function useRunLines(run: RunId, live: boolean): RunLine[] {
  const [lines, setLines] = useState<RunLine[]>([]);
  // The last line read. Its owner is keyed by run, so it never changes run.
  const after = useRef(0);

  useEffect(() => {
    let stopped = false;
    const fetchNew = async () => {
      for (;;) {
        const page = await get<RunLine[]>(`/runs/${run}/lines?after=${after.current}&limit=${PAGE}`);
        if (stopped || page.length === 0) return;
        after.current = page[page.length - 1]!.line;
        setLines((before) => before.concat(page));
        if (page.length < PAGE) return;
      }
    };
    void (async () => {
      do {
        await fetchNew().catch(() => undefined);
        if (!live) return;
        await new Promise((done) => setTimeout(done, POLL_MS));
      } while (!stopped);
    })();
    return () => {
      stopped = true;
    };
  }, [run, live]);

  return lines;
}

type Entry =
  | { kind: "prompt"; text: string }
  | { kind: "assistant"; text: string; tools: { name: string; args: string }[] }
  | { kind: "tool"; name: string; error: boolean; output: string }
  | { kind: "exit"; code: number; cancelled: boolean };

type Json = Record<string, unknown>;

const isObject = (value: unknown): value is Json => typeof value === "object" && value !== null;
const text = (value: unknown) => (typeof value === "string" ? value : "");

function texts(content: unknown): string {
  if (!Array.isArray(content)) return "";
  return content
    .filter((part): part is Json => isObject(part) && part.type === "text")
    .map((part) => text(part.text))
    .join("\n");
}

function clip(value: string): string {
  return value.length > MAX_OUTPUT ? `${value.slice(0, MAX_OUTPUT)}\n… ${value.length - MAX_OUTPUT} more characters` : value;
}

/** One pi line as something to show, or null for the lines only a live view would use. */
function entry(line: string): Entry | null {
  let event: unknown;
  try {
    event = JSON.parse(line);
  } catch {
    return null;
  }
  if (!isObject(event)) return null;
  if (event.type === "message_end" && isObject(event.message)) {
    const message = event.message;
    if (message.role === "user") return { kind: "prompt", text: texts(message.content) };
    if (message.role !== "assistant") return null;
    const tools = (Array.isArray(message.content) ? message.content : [])
      .filter((part): part is Json => isObject(part) && part.type === "toolCall")
      .map((part) => ({ name: text(part.name), args: clip(JSON.stringify(part.arguments ?? {})) }));
    const error = text(message.errorMessage);
    return { kind: "assistant", text: [texts(message.content), error].filter(Boolean).join("\n"), tools };
  }
  if (event.type === "tool_execution_end") {
    const result = isObject(event.result) ? texts(event.result.content) : "";
    return { kind: "tool", name: text(event.toolName), error: event.isError === true, output: clip(result) };
  }
  if (event.type === "trellis_exit") {
    return { kind: "exit", code: typeof event.code === "number" ? event.code : -1, cancelled: event.cancelled === true };
  }
  return null;
}

/** One run of an agent in Trellis: a sprout on a task, or a gardener's wake. */
type AgentRun = { id: RunId; agent: AgentName; stage: string; live: boolean; note: string | null };

export const sproutRun = (run: RunRecord): AgentRun => ({
  id: run.id,
  agent: run.sprout,
  stage: run.stage,
  live: run.stage === "Claimed" || run.stage === "Spawned",
  note: null,
});

export const wakeRun = (wake: WakeRecord): AgentRun => ({
  id: wake.id,
  agent: wake.gardener,
  stage: wake.stage === "Started" ? "Running" : "Ended",
  live: wake.stage === "Started",
  note: wake.outcome,
});

/** Runs, newest first, and the chosen run's transcript. */
export function Transcripts({ runs, empty }: { runs: AgentRun[]; empty: string }) {
  const [chosen, choose] = useState<RunId | null>(null);
  const run = runs.find((r) => r.id === chosen) ?? runs[0];
  if (!run) return <Muted>{empty}</Muted>;
  return (
    <>
      {runs.length > 1 && (
        <div className="mb-3 flex flex-wrap gap-2 text-xs">
          {runs.map((r) => (
            <button
              key={r.id}
              type="button"
              onClick={() => choose(r.id)}
              aria-pressed={r.id === run.id}
              className="rounded border border-line px-2 py-0.5 font-mono aria-pressed:bg-surface aria-pressed:text-ink text-muted"
            >
              {r.id}
            </button>
          ))}
        </div>
      )}
      <Transcript key={run.id} run={run} />
    </>
  );
}

function Transcript({ run }: { run: AgentRun }) {
  const lines = useRunLines(run.id, run.live);
  const entries = useMemo(
    () => lines.map((l) => ({ line: l.line, entry: entry(l.text) })).filter((e) => e.entry !== null),
    [lines],
  );
  return (
    <div aria-label={`Transcript of ${run.id}`} role="log" className="space-y-3 text-sm">
      <p className="text-xs text-muted">
        <span className="font-mono">{run.agent}</span> · {run.id} · {run.stage}
      </p>
      {entries.length === 0 && (
        <Muted>{run.live ? "Waiting for the agent…" : (run.note ?? "Nothing was logged.")}</Muted>
      )}
      {entries.map(({ line, entry }) => (
        <EntryView key={line} entry={entry!} />
      ))}
      {run.live && entries.length > 0 && <Muted>Running…</Muted>}
    </div>
  );
}

const pre = "max-h-64 overflow-auto rounded bg-surface px-3 py-2 font-mono text-xs break-words whitespace-pre-wrap";

/** Agent output, shown as text: never as HTML, and with no images to load. */
function EntryView({ entry }: { entry: Entry }) {
  switch (entry.kind) {
    case "prompt":
      return (
        <details>
          <summary className="cursor-pointer text-xs text-muted">Prompt</summary>
          <pre className={pre}>{entry.text}</pre>
        </details>
      );
    case "assistant":
      return (
        <div>
          {entry.text && <p className="leading-relaxed break-words whitespace-pre-wrap">{entry.text}</p>}
          {entry.tools.map((tool, i) => (
            <p key={i} className="mt-1 font-mono text-xs text-muted break-all">
              → {tool.name} {tool.args}
            </p>
          ))}
        </div>
      );
    case "tool":
      return (
        <div>
          <p className={`font-mono text-xs ${entry.error ? "text-red-600" : "text-muted"}`}>
            {entry.name} {entry.error ? "failed" : "returned"}
          </p>
          {entry.output && <pre className={pre}>{entry.output}</pre>}
        </div>
      );
    case "exit":
      return (
        <p className="text-xs text-muted">
          {entry.cancelled ? "Cancelled." : entry.code === 0 ? "pi exited." : `pi exited with code ${entry.code}.`}
        </p>
      );
  }
}
