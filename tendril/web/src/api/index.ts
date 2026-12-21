// Generated from the Rust types by ts-rs. Do not edit.
// Regenerate with `UPDATE_BINDINGS=1 cargo test bindings`.

export type GoalId = `G-${number}`;

export type TaskId = `T-${number}`;

export type ItemRef = GoalId | TaskId;

export type AgentName = string;

export type ProfileName = string;

export type RepoName = string;

export type RunId = string;

export type RunStage = "Claimed" | "Spawned" | "Settled" | "Destroyed";

export type RunRecord = { id: RunId, task: TaskId, goal: GoalId, gardener: AgentName, sprout: AgentName, stage: RunStage, };

export type RunLine = { line: number, text: string, };

export type WakeStage = "Started" | "Settled";

export type WakeRecord = { id: RunId, goal: GoalId, gardener: AgentName, after_seq: number, through_seq: number, started_at: string, stage: WakeStage, 
/**
 * Whether the gardener finished cleanly, once the wake has settled.
 */
ok: boolean | null, 
/**
 * How the run ended, once it has.
 */
outcome: string | null, };

export type NonBlank = string;

export type Actor = "operator" | "tendril" | `agent:${string}`;

export type Goal = { id: GoalId, title: string, charter: string, journal: string, gardener_profile: ProfileName, gardener: AgentName | null, schedule: string | null, state: GoalState, };

export type GoalState = { "kind": "Active" } | { "kind": "Paused" } | { "kind": "Closed", outcome: GoalOutcome, };

export type GoalOutcome = "Achieved" | "Abandoned";

export type GoalSummary = { 
/**
 * Kinds with no tasks are left out.
 */
task_counts: { [key in TaskStateKind]?: number }, id: GoalId, title: string, charter: string, journal: string, gardener_profile: ProfileName, gardener: AgentName | null, schedule: string | null, state: GoalState, };

export type GoalDetail = { tasks: Array<Task>, comments: Array<Comment>, 
/**
 * The gardener's wakes, newest first.
 */
wakes: Array<WakeRecord>, id: GoalId, title: string, charter: string, journal: string, gardener_profile: ProfileName, gardener: AgentName | null, schedule: string | null, state: GoalState, };

export type Task = { id: TaskId, goal: GoalId, title: string, brief: string, profile: ProfileName, repo: RepoName | null, blocked_by: Array<TaskId>, discovered_from: TaskId | null, state: TaskState, };

export type TaskState = { "kind": "Proposed" } | { "kind": "Open" } | { "kind": "Running", agent: AgentName, run: RunId, } | { "kind": "Waiting", on: Party, question: string, } | { "kind": "Review", branch: string, pr: string | null, } | { "kind": "Done", outcome: string, } | { "kind": "Failed", reason: string, } | { "kind": "Cancelled" };

export type TaskStateKind = "Proposed" | "Open" | "Running" | "Waiting" | "Review" | "Done" | "Failed" | "Cancelled";

export type Party = "Operator" | "Gardener";

export type TaskDetail = { comments: Array<Comment>, events: Array<Event>, 
/**
 * Newest first.
 */
runs: Array<RunRecord>, id: TaskId, goal: GoalId, title: string, brief: string, profile: ProfileName, repo: RepoName | null, blocked_by: Array<TaskId>, discovered_from: TaskId | null, state: TaskState, };

export type InboxItem = { goal_title: string, 
/**
 * When the task's latest event happened.
 */
changed_at: string, id: TaskId, goal: GoalId, title: string, brief: string, profile: ProfileName, repo: RepoName | null, blocked_by: Array<TaskId>, discovered_from: TaskId | null, state: TaskState, };

export type Comment = { id: number, item: ItemRef, actor: Actor, body: string, at: string, };

export type Event = { seq: number, at: string, actor: Actor, item: ItemRef, kind: string, data: unknown, };

export type NewGoal = { title: string, charter: string, gardener_profile: ProfileName, schedule?: string, };

export type NewTask = { goal: GoalId, title: string, brief: string, profile: ProfileName, repo?: RepoName, blocked_by?: Array<TaskId>, discovered_from?: TaskId, proposed?: boolean, };

export type NewComment = { body: string, };

export type GoalCommand = { "kind": "Pause" } | { "kind": "Resume" } | { "kind": "Close", outcome: GoalOutcome, };

export type TaskCommand = { "kind": "Accept" } | { "kind": "Claim", agent: AgentName, run: RunId, } | { "kind": "Ask", on: Party, question: string, } | { "kind": "Answer", answer: NonBlank, } | { "kind": "Reject", comment: NonBlank, } | { "kind": "SubmitForReview", branch: string, pr: string | null, } | { "kind": "Finish", outcome: string, } | { "kind": "Fail", reason: string, } | { "kind": "Cancel" };

export type ErrorBody = { error: string, };
