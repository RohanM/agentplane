import type { TaskState } from "../api";
import { safeHttpUrl } from "../format";
import { Code, Prose } from "./ui";

export function StateDetails({ state }: { state: TaskState }) {
  switch (state.kind) {
    case "Running":
      return (
        <p className="text-muted">
          <Code>{state.agent}</Code> is on it, run <Code>{state.run}</Code>
        </p>
      );
    case "Waiting":
      return (
        <div>
          <p className="text-muted">Asks {state.on === "Operator" ? "you" : "the gardener"}:</p>
          <blockquote className="mt-1 border-l-2 border-line pl-3">
            <Prose text={state.question} />
          </blockquote>
        </div>
      );
    case "Review":
      return (
        <p className="text-muted">
          Branch <Code>{state.branch}</Code>
          <span className="px-1.5">·</span>
          {state.pr === null ? "no pull request yet" : <PullRequest url={state.pr} />}
        </p>
      );
    case "Done":
      return <Prose text={state.outcome} />;
    case "Failed":
      return <Prose text={state.reason} />;
    case "Proposed":
    case "Open":
    case "Cancelled":
      return null;
  }
}

function PullRequest({ url }: { url: string }) {
  const href = safeHttpUrl(url);
  if (!href) return <Code>{url}</Code>;
  return (
    <a href={href} target="_blank" rel="noreferrer" className="text-accent hover:underline">
      pull request
    </a>
  );
}
