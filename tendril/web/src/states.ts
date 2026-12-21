import type { GoalState, TaskStateKind } from "./api";

/** The one colour for each task state kind, in badges and graph nodes alike. */
export const TASK_STATE_COLORS: Record<TaskStateKind, string> = {
  Proposed: "light-dark(#7c3aed, #a78bfa)",
  Open: "light-dark(#64748b, #94a3b8)",
  Running: "light-dark(#2563eb, #60a5fa)",
  Waiting: "light-dark(#d97706, #fbbf24)",
  Review: "light-dark(#0891b2, #22d3ee)",
  Done: "light-dark(#16a34a, #4ade80)",
  Failed: "light-dark(#dc2626, #f87171)",
  Cancelled: "light-dark(#a1a1aa, #71717a)",
};

export const TASK_STATE_KINDS = Object.keys(TASK_STATE_COLORS) as TaskStateKind[];

export function goalStateLook(state: GoalState): { label: string; color: string } {
  switch (state.kind) {
    case "Active":
      return { label: "Active", color: TASK_STATE_COLORS.Running };
    case "Paused":
      return { label: "Paused", color: TASK_STATE_COLORS.Waiting };
    case "Closed":
      return state.outcome === "Achieved"
        ? { label: "Achieved", color: TASK_STATE_COLORS.Done }
        : { label: "Abandoned", color: TASK_STATE_COLORS.Cancelled };
  }
}
