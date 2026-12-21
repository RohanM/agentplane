import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { Event, Task, TaskDetail, TaskId, TaskStateKind } from "../api";
import { CommentForm, TaskActions } from "../components/Actions";
import { ActorName, Comments } from "../components/Comments";
import { TaskStateBadge } from "../components/StateBadge";
import { StateDetails } from "../components/StateDetails";
import { sproutRun, Transcripts } from "../components/Transcript";
import { Code, Muted, Pending, Prose, Section, useTitle } from "../components/ui";
import { fullTime, timeAgo, useNow } from "../format";
import { goalQuery, taskQuery } from "../queries";
import { TASK_STATE_COLORS } from "../states";

export function TaskPage({ id }: { id: TaskId }) {
  const { data: task, error } = useQuery(taskQuery(id));
  useTitle(task ? `${task.id} ${task.title}` : id);
  if (!task) return <Pending error={error} />;
  return <TaskView task={task} />;
}

function TaskView({ task }: { task: TaskDetail }) {
  // Blockers share the task's goal, so the goal's task list names them all.
  const { data: goal } = useQuery(goalQuery(task.goal));
  const byId = new Map(goal?.tasks.map((t) => [t.id, t]));
  const blockers = task.blocked_by.map((id) => byId.get(id) ?? id);
  const blocks = goal?.tasks.filter((t) => t.blocked_by.includes(task.id)) ?? [];
  const details = <StateDetails state={task.state} />;

  return (
    <>
      <nav className="mb-2 flex min-w-0 text-xs text-muted">
        <Link to="/goals/$id" params={{ id: task.goal }} className="truncate hover:text-ink">
          {goal?.title ?? task.goal}
        </Link>
        <span className="px-1.5">/</span>
        <span className="font-mono">{task.id}</span>
      </nav>
      <h1 className="text-xl font-semibold">{task.title}</h1>

      <div className="mt-4 flex flex-col gap-2 rounded-lg border border-line bg-surface px-4 py-3 sm:flex-row sm:items-start sm:gap-4">
        <TaskStateBadge kind={task.state.kind} />
        <div className="min-w-0 flex-1 space-y-3">
          {details}
          <TaskActions task={task} cancel />
        </div>
      </div>

      <div className="mt-8 grid gap-x-12 gap-y-8 lg:grid-cols-[minmax(0,1fr)_16rem]">
        <div>
          <Section title="Brief">
            <Prose text={task.brief} />
          </Section>
          <Section title="Transcript">
            <Transcripts runs={task.runs.map(sproutRun)} empty="No sprout has run this task yet." />
          </Section>
          <Section title="Comments" count={task.comments.length}>
            <Comments comments={task.comments} />
            <CommentForm item={task.id} />
          </Section>
          <Section title="Events" count={task.events.length}>
            <Events events={task.events} />
          </Section>
        </div>
        <aside>
          <Section title="Details">
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2 text-xs">
              <dt className="text-muted">Profile</dt>
              <dd>
                <Code>{task.profile}</Code>
              </dd>
              <dt className="text-muted">Repo</dt>
              <dd>{task.repo ? <Code>{task.repo}</Code> : <span className="text-muted">None</span>}</dd>
              {task.discovered_from && (
                <>
                  <dt className="text-muted">Found in</dt>
                  <dd>
                    <TaskLink task={task.discovered_from} />
                  </dd>
                </>
              )}
            </dl>
          </Section>
          <Section title="Blocked by" count={blockers.length}>
            <TaskList tasks={blockers} empty="Nothing." />
          </Section>
          <Section title="Blocks" count={blocks.length}>
            <TaskList tasks={blocks} empty="Nothing." />
          </Section>
        </aside>
      </div>
    </>
  );
}

function TaskList({ tasks, empty }: { tasks: (Task | TaskId)[]; empty: string }) {
  if (tasks.length === 0) return <Muted>{empty}</Muted>;
  return (
    <ul className="space-y-2">
      {tasks.map((task) => (
        <li key={typeof task === "string" ? task : task.id}>
          <TaskLink task={task} />
        </li>
      ))}
    </ul>
  );
}

function TaskLink({ task }: { task: Task | TaskId }) {
  if (typeof task === "string") {
    return (
      <Link to="/tasks/$id" params={{ id: task }} className="font-mono text-xs hover:text-accent">
        {task}
      </Link>
    );
  }
  return (
    <Link to="/tasks/$id" params={{ id: task.id }} className="group flex items-start gap-2">
      <span
        aria-hidden
        className="mt-1.5 size-2 shrink-0 rounded-full"
        style={{ backgroundColor: TASK_STATE_COLORS[task.state.kind] }}
      />
      <span className="min-w-0">
        <span className="block break-words group-hover:text-accent">{task.title}</span>
        <span className="font-mono text-xs text-muted">
          {task.id} · {task.state.kind}
        </span>
      </span>
    </Link>
  );
}

const EVENT_VERBS: Record<string, string> = {
  Created: "created the task",
  Commented: "commented",
  Accept: "accepted it",
  Claim: "claimed it",
  Ask: "asked a question",
  Answer: "answered",
  SubmitForReview: "submitted it for review",
  Finish: "finished it",
  Fail: "marked it failed",
  Cancel: "cancelled it",
  Reject: "sent it back",
  SproutSpawned: "spawned the sprout",
  RunSettled: "recorded the run's outcome",
  SproutDestroyed: "destroyed the sprout",
};

function Events({ events }: { events: Event[] }) {
  const now = useNow();
  return (
    <ol className="relative space-y-3 border-l border-line pl-4">
      {events.map((event) => {
        const state = resultingState(event);
        return (
          <li key={event.seq} className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            <ActorName actor={event.actor} />
            <span>{EVENT_VERBS[event.kind] ?? event.kind}</span>
            {state && <TaskStateBadge kind={state} />}
            <time dateTime={event.at} title={fullTime(event.at)} className="text-muted">
              {timeAgo(event.at, now)}
            </time>
            <span className="ml-auto font-mono text-muted">#{event.seq}</span>
          </li>
        );
      })}
    </ol>
  );
}

/** The state an event left its task in: a created task's state, or a command's new state. */
function resultingState(event: Event): TaskStateKind | null {
  if (event.kind === "Commented") return null;
  const state = event.kind === "Created" ? field(event.data, "state") : event.data;
  const kind = field(state, "kind");
  return typeof kind === "string" && kind in TASK_STATE_COLORS ? (kind as TaskStateKind) : null;
}

function field(value: unknown, key: string): unknown {
  return typeof value === "object" && value !== null ? (value as Record<string, unknown>)[key] : undefined;
}
