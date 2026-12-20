import type { GoalState, TaskStateKind } from "../api";
import { goalStateLook, TASK_STATE_COLORS } from "../states";

export function Dot({ color }: { color: string }) {
  return (
    <span aria-hidden className="inline-block size-2 shrink-0 rounded-full" style={{ backgroundColor: color }} />
  );
}

function Badge({ color, label }: { color: string; label: string }) {
  return (
    <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-line px-2 py-px text-xs font-medium whitespace-nowrap">
      <Dot color={color} />
      {label}
    </span>
  );
}

export function TaskStateBadge({ kind }: { kind: TaskStateKind }) {
  return <Badge color={TASK_STATE_COLORS[kind]} label={kind} />;
}

export function GoalStateBadge({ state }: { state: GoalState }) {
  const { color, label } = goalStateLook(state);
  return <Badge color={color} label={label} />;
}
