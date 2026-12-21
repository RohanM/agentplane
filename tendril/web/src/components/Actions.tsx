import { useMutation } from "@tanstack/react-query";
import { useId, useState, type FormEvent, type ReactNode } from "react";
import type { Comment, GoalCommand, GoalId, ItemRef, NewComment, Task, TaskCommand } from "../api";
import { post } from "../queries";

const button =
  "rounded-md border border-line px-3 py-1 text-sm font-medium hover:bg-surface disabled:opacity-50";
const primary =
  "rounded-md bg-accent px-3 py-1 text-sm font-medium text-white hover:opacity-90 disabled:opacity-50";

/** A write and its error. The live feed refetches the page once it lands. */
function useSend<B>(path: string) {
  return useMutation({ mutationFn: (body: B) => post<unknown>(path, body) });
}

function Failure({ error }: { error: Error | null }) {
  if (!error) return null;
  return (
    <p role="alert" className="text-xs text-red-600">
      {error.message}
    </p>
  );
}

/** A text box and a button that sends what was typed, then clears. */
function TextForm({
  label,
  submit,
  pending,
  onSend,
  extra,
}: {
  label: string;
  submit: string;
  pending: boolean;
  onSend: (text: string) => Promise<unknown>;
  extra?: ReactNode;
}) {
  const id = useId();
  const [text, setText] = useState("");
  const send = (event: FormEvent) => {
    event.preventDefault();
    if (text.trim() === "") return;
    void onSend(text).then(() => setText(""), () => undefined);
  };
  return (
    <form onSubmit={send} className="space-y-2">
      <label htmlFor={id} className="sr-only">
        {label}
      </label>
      <textarea
        id={id}
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder={label}
        rows={3}
        className="w-full rounded-md border border-line bg-canvas px-3 py-2 text-sm"
      />
      <div className="flex flex-wrap gap-2">
        <button type="submit" disabled={pending || text.trim() === ""} className={primary}>
          {submit}
        </button>
        {extra}
      </div>
    </form>
  );
}

/** What the operator can do to a task in its current state. */
export function TaskActions({ task, cancel = false }: { task: Task; cancel?: boolean }) {
  const send = useSend<TaskCommand>(`/tasks/${task.id}/commands`);
  const run = (cmd: TaskCommand) => send.mutateAsync(cmd);
  const state = task.state;
  const cancellable = cancel && ["Proposed", "Open", "Running", "Waiting", "Review"].includes(state.kind);
  const cancelButton = cancellable && (
    <button type="button" className={button} disabled={send.isPending} onClick={() => send.mutate({ kind: "Cancel" })}>
      Cancel task
    </button>
  );

  let body: ReactNode = null;
  if (state.kind === "Waiting" && state.on === "Operator") {
    body = (
      <TextForm
        label="Your answer"
        submit="Send answer"
        pending={send.isPending}
        onSend={(answer) => run({ kind: "Answer", answer })}
        extra={cancelButton}
      />
    );
  } else if (state.kind === "Review") {
    body = (
      <TextForm
        label="What should change"
        submit="Send back"
        pending={send.isPending}
        onSend={(comment) => run({ kind: "Reject", comment })}
        extra={
          <>
            <button
              type="button"
              className={button}
              disabled={send.isPending}
              onClick={() => send.mutate({ kind: "Finish", outcome: `Approved: ${state.branch}` })}
            >
              Approve
            </button>
            {cancelButton}
          </>
        }
      />
    );
  } else if (state.kind === "Proposed") {
    body = (
      <div className="flex gap-2">
        <button type="button" className={primary} disabled={send.isPending} onClick={() => send.mutate({ kind: "Accept" })}>
          Accept
        </button>
        <button type="button" className={button} disabled={send.isPending} onClick={() => send.mutate({ kind: "Cancel" })}>
          Decline
        </button>
      </div>
    );
  } else if (cancellable) {
    body = <div>{cancelButton}</div>;
  }
  if (!body) return null;
  return (
    <div className="space-y-2">
      {body}
      <Failure error={send.error} />
    </div>
  );
}

export function CommentForm({ item }: { item: ItemRef }) {
  const path = item.startsWith("G-") ? `/goals/${item}/comments` : `/tasks/${item}/comments`;
  const send = useMutation({ mutationFn: (body: NewComment) => post<Comment>(path, body) });
  return (
    <div className="mt-4 space-y-2">
      <TextForm
        label="Write a comment"
        submit="Comment"
        pending={send.isPending}
        onSend={(body) => send.mutateAsync({ body })}
      />
      <Failure error={send.error} />
    </div>
  );
}

export function GoalActions({ goal, kind }: { goal: GoalId; kind: string }) {
  const send = useSend<GoalCommand>(`/goals/${goal}/commands`);
  if (kind === "Closed") return null;
  const act = (label: string, cmd: GoalCommand) => (
    <button key={label} type="button" className={button} disabled={send.isPending} onClick={() => send.mutate(cmd)}>
      {label}
    </button>
  );
  return (
    <div className="flex flex-wrap items-center gap-2">
      {kind === "Active" ? act("Pause", { kind: "Pause" }) : act("Resume", { kind: "Resume" })}
      {act("Close as achieved", { kind: "Close", outcome: "Achieved" })}
      {act("Abandon", { kind: "Close", outcome: "Abandoned" })}
      <Failure error={send.error} />
    </div>
  );
}
