import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { GoalSummary } from "../api";
import { Dot, GoalStateBadge } from "../components/StateBadge";
import { Pending, useTitle } from "../components/ui";
import { goalsQuery } from "../queries";
import { TASK_STATE_COLORS, TASK_STATE_KINDS } from "../states";

export function GoalsPage() {
  useTitle("Goals");
  const { data: goals, error } = useQuery(goalsQuery);
  return (
    <>
      <h1 className="mb-6 text-xl font-semibold">Goals</h1>
      {!goals ? (
        <Pending error={error} />
      ) : goals.length === 0 ? (
        <div className="rounded-lg border border-dashed border-line px-6 py-12 text-center">
          <p className="font-medium">No goals yet.</p>
        </div>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-line">
          <table className="w-full text-left">
            <thead className="border-b border-line bg-surface text-xs text-muted">
              <tr>
                <th className="px-4 py-2 font-medium">Goal</th>
                <th className="px-4 py-2 font-medium">State</th>
                <th className="px-4 py-2 font-medium">Gardener</th>
                <th className="px-4 py-2 font-medium">Tasks</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {goals.map((goal) => (
                <tr key={goal.id} className="align-top">
                  <td className="px-4 py-3">
                    <div className="flex gap-3">
                      <span className="w-10 shrink-0 font-mono text-xs leading-5 text-muted">{goal.id}</span>
                      <Link to="/goals/$id" params={{ id: goal.id }} className="font-medium hover:text-accent">
                        {goal.title}
                      </Link>
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    <GoalStateBadge state={goal.state} />
                  </td>
                  <td className="px-4 py-3 whitespace-nowrap">
                    {goal.gardener ? (
                      <span className="font-mono text-xs leading-5">{goal.gardener}</span>
                    ) : (
                      <span className="text-muted">None yet</span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    <TaskCounts counts={goal.task_counts} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function TaskCounts({ counts }: { counts: GoalSummary["task_counts"] }) {
  const present = TASK_STATE_KINDS.filter((kind) => (counts[kind] ?? 0) > 0);
  if (present.length === 0) return <span className="text-muted">No tasks</span>;
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs leading-5">
      {present.map((kind) => (
        <span key={kind} className="inline-flex items-center gap-1.5 whitespace-nowrap">
          <Dot color={TASK_STATE_COLORS[kind]} />
          <span className="tabular-nums">{counts[kind]}</span>
          <span className="text-muted">{kind}</span>
        </span>
      ))}
    </div>
  );
}
