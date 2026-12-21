import { queryOptions } from "@tanstack/react-query";
import type {
  ErrorBody,
  GoalDetail,
  GoalId,
  GoalSummary,
  InboxItem,
  ItemRef,
  TaskDetail,
  TaskId,
} from "./api";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function get<T>(path: string): Promise<T> {
  const response = await fetch(`/api${path}`);
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as ErrorBody | null;
    throw new ApiError(response.status, body?.error ?? response.statusText);
  }
  return (await response.json()) as T;
}

/** Sends a write. The live feed refetches what it changed. */
export async function post<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const error = (await response.json().catch(() => null)) as ErrorBody | null;
    throw new ApiError(response.status, error?.error ?? response.statusText);
  }
  return (await response.json()) as T;
}

export const keys = {
  inbox: ["inbox"],
  /** Every goal query starts with this key, the list and each goal page. */
  goals: ["goals"],
  goal: (id: GoalId) => ["goals", id],
  task: (id: TaskId) => ["tasks", id],
} as const;

export const inboxQuery = queryOptions({
  queryKey: keys.inbox,
  queryFn: () => get<InboxItem[]>("/inbox"),
});

export const goalsQuery = queryOptions({
  queryKey: keys.goals,
  queryFn: () => get<GoalSummary[]>("/goals"),
});

export const goalQuery = (id: GoalId) =>
  queryOptions({
    queryKey: keys.goal(id),
    queryFn: () => get<GoalDetail>(`/goals/${id}`),
  });

export const taskQuery = (id: TaskId) =>
  queryOptions({
    queryKey: keys.task(id),
    queryFn: () => get<TaskDetail>(`/tasks/${id}`),
  });

export function isTaskId(item: ItemRef): item is TaskId {
  return item.startsWith("T-");
}

const GOAL_ID = /^G-[0-9]+$/;
const TASK_ID = /^T-[0-9]+$/;

export function parseGoalId(text: string): GoalId | null {
  return GOAL_ID.test(text) ? (text as GoalId) : null;
}

export function parseTaskId(text: string): TaskId | null {
  return TASK_ID.test(text) ? (text as TaskId) : null;
}
