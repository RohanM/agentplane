import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { lazy, Suspense } from "react";
import type { GoalId } from "../api";
import { CommentForm, GoalActions } from "../components/Actions";
import { Comments } from "../components/Comments";
import { Transcripts, wakeRun } from "../components/Transcript";
import { GoalStateBadge } from "../components/StateBadge";
import { Code, Muted, Pending, Prose, Section, useTitle } from "../components/ui";
import { goalQuery } from "../queries";

// React Flow and dagre are most of the bundle, and only this page draws a graph.
const TaskGraph = lazy(() => import("../components/TaskGraph"));

export function GoalPage({ id }: { id: GoalId }) {
  const { data: goal, error } = useQuery(goalQuery(id));
  useTitle(goal ? `${goal.id} ${goal.title}` : id);
  if (!goal) return <Pending error={error} />;
  return (
    <>
      <nav className="mb-2 text-xs text-muted">
        <Link to="/goals" className="hover:text-ink">
          Goals
        </Link>
        <span className="px-1.5">/</span>
        <span className="font-mono">{goal.id}</span>
      </nav>
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold">{goal.title}</h1>
        <GoalStateBadge state={goal.state} />
        <div className="ml-auto">
          <GoalActions goal={goal.id} kind={goal.state.kind} />
        </div>
      </div>
      <p className="mt-2 text-xs text-muted">
        Gardener {goal.gardener ? <Code>{goal.gardener}</Code> : "none yet"}
        <span className="px-1.5">·</span>
        profile <Code>{goal.gardener_profile}</Code>
        {goal.schedule && (
          <>
            <span className="px-1.5">·</span>
            wakes <Code>{goal.schedule}</Code>
          </>
        )}
      </p>

      <div className="mt-8">
        <Section title="Tasks" count={goal.tasks.length}>
          {goal.tasks.length === 0 ? (
            <Muted>No tasks yet.</Muted>
          ) : (
            <Suspense fallback={<div className="h-40 rounded-lg border border-line bg-surface" />}>
              <TaskGraph tasks={goal.tasks} />
            </Suspense>
          )}
        </Section>
      </div>

      <div className="mt-8 grid gap-x-12 gap-y-8 lg:grid-cols-2">
        <div>
          <Section title="Charter">
            <Prose text={goal.charter} />
          </Section>
          <Section title="Journal">
            <Prose text={goal.journal} empty="The gardener has not written anything yet." />
          </Section>
          <Section title="Gardener" count={goal.wakes.length}>
            <Transcripts runs={goal.wakes.map(wakeRun)} empty="The gardener has not woken yet." />
          </Section>
        </div>
        <div>
          <Section title="Comments" count={goal.comments.length}>
            <Comments comments={goal.comments} />
            <CommentForm item={goal.id} />
          </Section>
        </div>
      </div>
    </>
  );
}
