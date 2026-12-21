use std::collections::BTreeMap;
use std::fmt;
use std::str::FromStr;

use jiff::Timestamp;
use serde::{Deserialize, Serialize};
use ts_rs::TS;

macro_rules! id_type {
    ($name:ident, $prefix:literal, $ts:literal) => {
        #[derive(
            Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize, TS,
        )]
        #[serde(try_from = "String", into = "String")]
        #[ts(type = $ts)]
        pub struct $name(pub i64);

        impl fmt::Display for $name {
            fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                write!(f, concat!($prefix, "-{}"), self.0)
            }
        }

        impl FromStr for $name {
            type Err = InvalidId;

            fn from_str(s: &str) -> Result<Self, InvalidId> {
                s.strip_prefix(concat!($prefix, "-"))
                    .filter(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
                    .and_then(|n| n.parse().ok())
                    .map(Self)
                    .ok_or_else(|| InvalidId(s.to_owned()))
            }
        }

        impl TryFrom<String> for $name {
            type Error = InvalidId;

            fn try_from(s: String) -> Result<Self, InvalidId> {
                s.parse()
            }
        }

        impl From<$name> for String {
            fn from(id: $name) -> String {
                id.to_string()
            }
        }
    };
}

id_type!(GoalId, "G", "`G-${number}`");
id_type!(TaskId, "T", "`T-${number}`");

#[derive(Debug, thiserror::Error)]
#[error("invalid id {0:?}")]
pub struct InvalidId(String);

macro_rules! name_type {
    ($name:ident) => {
        #[derive(
            Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize, TS,
        )]
        #[serde(try_from = "String", into = "String")]
        #[ts(type = "string")]
        pub struct $name(String);

        impl $name {
            pub fn as_str(&self) -> &str {
                &self.0
            }
        }

        impl fmt::Display for $name {
            fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str(&self.0)
            }
        }

        impl TryFrom<String> for $name {
            type Error = InvalidName;

            fn try_from(s: String) -> Result<Self, InvalidName> {
                if is_valid_name(&s) {
                    Ok(Self(s))
                } else {
                    Err(InvalidName(s))
                }
            }
        }

        impl FromStr for $name {
            type Err = InvalidName;

            fn from_str(s: &str) -> Result<Self, InvalidName> {
                Self::try_from(s.to_owned())
            }
        }

        impl From<$name> for String {
            fn from(name: $name) -> String {
                name.0
            }
        }
    };
}

name_type!(AgentName);
name_type!(ProfileName);
name_type!(RepoName);

#[derive(Debug, thiserror::Error)]
#[error("invalid name {0:?}: names match ^[a-z0-9][a-z0-9-]{{0,62}}$")]
pub struct InvalidName(String);

fn is_valid_name(s: &str) -> bool {
    let alnum = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit();
    let mut bytes = s.bytes();
    match bytes.next() {
        Some(first) => alnum(first) && s.len() <= 63 && bytes.all(|b| alnum(b) || b == b'-'),
        None => false,
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(transparent)]
pub struct RunId(pub String);

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(try_from = "String", into = "String")]
#[ts(type = "string")]
pub struct NonBlank(String);

impl TryFrom<String> for NonBlank {
    type Error = BlankText;

    fn try_from(s: String) -> Result<Self, BlankText> {
        if s.trim().is_empty() {
            Err(BlankText)
        } else {
            Ok(NonBlank(s))
        }
    }
}

impl From<NonBlank> for String {
    fn from(text: NonBlank) -> String {
        text.0
    }
}

#[derive(Debug, thiserror::Error)]
#[error("text must not be empty or blank")]
pub struct BlankText;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, TS)]
pub struct Goal {
    pub id: GoalId,
    pub title: String,
    pub charter: String,
    pub journal: String,
    pub gardener_profile: ProfileName,
    pub gardener: Option<AgentName>,
    pub schedule: Option<String>,
    pub state: GoalState,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(tag = "kind")]
pub enum GoalState {
    Active,
    Paused,
    Closed { outcome: GoalOutcome },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, TS)]
pub enum GoalOutcome {
    Achieved,
    Abandoned,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, TS)]
#[serde(tag = "kind", deny_unknown_fields)]
pub enum GoalCommand {
    Pause,
    Resume,
    Close { outcome: GoalOutcome },
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, TS)]
pub struct Task {
    pub id: TaskId,
    pub goal: GoalId,
    pub title: String,
    pub brief: String,
    pub profile: ProfileName,
    pub repo: Option<RepoName>,
    pub blocked_by: Vec<TaskId>,
    pub discovered_from: Option<TaskId>,
    pub state: TaskState,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(tag = "kind")]
pub enum TaskState {
    Proposed,
    Open,
    Running { agent: AgentName, run: RunId },
    Waiting { on: Party, question: String },
    Review { branch: String, pr: Option<String> },
    Done { outcome: String },
    Failed { reason: String },
    Cancelled,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, TS, schemars::JsonSchema)]
pub enum Party {
    Operator,
    Gardener,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, TS)]
#[serde(tag = "kind", deny_unknown_fields)]
pub enum TaskCommand {
    Accept,
    Claim {
        agent: AgentName,
        run: RunId,
    },
    Ask {
        on: Party,
        question: String,
    },
    Answer {
        answer: NonBlank,
    },
    /// Sends a task in review back to work, with what to change.
    Reject {
        comment: NonBlank,
    },
    SubmitForReview {
        branch: String,
        pr: Option<String>,
    },
    Finish {
        outcome: String,
    },
    Fail {
        reason: String,
    },
    Cancel,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, TS)]
#[serde(deny_unknown_fields)]
#[ts(optional_fields)]
pub struct NewGoal {
    pub title: String,
    pub charter: String,
    pub gardener_profile: ProfileName,
    pub schedule: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, TS)]
#[serde(deny_unknown_fields)]
#[ts(optional_fields)]
pub struct NewTask {
    pub goal: GoalId,
    pub title: String,
    pub brief: String,
    pub profile: ProfileName,
    pub repo: Option<RepoName>,
    #[serde(default)]
    #[ts(as = "Option<Vec<TaskId>>", optional)]
    pub blocked_by: Vec<TaskId>,
    pub discovered_from: Option<TaskId>,
    #[serde(default)]
    #[ts(as = "Option<bool>", optional)]
    pub proposed: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, TS)]
#[serde(into = "String")]
#[ts(type = "GoalId | TaskId")]
pub enum ItemRef {
    Goal(GoalId),
    Task(TaskId),
}

impl fmt::Display for ItemRef {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ItemRef::Goal(id) => id.fmt(f),
            ItemRef::Task(id) => id.fmt(f),
        }
    }
}

impl FromStr for ItemRef {
    type Err = InvalidId;

    fn from_str(s: &str) -> Result<Self, InvalidId> {
        s.parse()
            .map(ItemRef::Goal)
            .or_else(|_| s.parse().map(ItemRef::Task))
    }
}

impl From<ItemRef> for String {
    fn from(item: ItemRef) -> String {
        item.to_string()
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, TS)]
#[serde(into = "String")]
#[ts(type = "\"operator\" | \"tendril\" | `agent:${string}`")]
pub enum Actor {
    Operator,
    Agent(AgentName),
    Tendril,
}

impl fmt::Display for Actor {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Actor::Operator => f.write_str("operator"),
            Actor::Agent(name) => write!(f, "agent:{name}"),
            Actor::Tendril => f.write_str("tendril"),
        }
    }
}

impl FromStr for Actor {
    type Err = InvalidActor;

    fn from_str(s: &str) -> Result<Self, InvalidActor> {
        match s {
            "operator" => Ok(Actor::Operator),
            "tendril" => Ok(Actor::Tendril),
            _ => s
                .strip_prefix("agent:")
                .and_then(|name| name.parse().ok())
                .map(Actor::Agent)
                .ok_or_else(|| InvalidActor(s.to_owned())),
        }
    }
}

impl From<Actor> for String {
    fn from(actor: Actor) -> String {
        actor.to_string()
    }
}

#[derive(Debug, thiserror::Error)]
#[error("invalid actor {0:?}")]
pub struct InvalidActor(String);

/// What an agent is to Tendril, worked out from its name on every call.
/// A gardener is the agent named in a goal's `gardener`. A sprout is the
/// agent named in a `Running` task. The unique indexes in migration 0003
/// keep each name to one goal and one running task.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Caller {
    Gardener {
        agent: AgentName,
        goal: GoalId,
    },
    Sprout {
        agent: AgentName,
        task: TaskId,
        goal: GoalId,
    },
}

impl Caller {
    pub fn agent(&self) -> &AgentName {
        match self {
            Caller::Gardener { agent, .. } | Caller::Sprout { agent, .. } => agent,
        }
    }

    pub fn goal(&self) -> GoalId {
        match self {
            Caller::Gardener { goal, .. } | Caller::Sprout { goal, .. } => *goal,
        }
    }

    pub fn actor(&self) -> Actor {
        Actor::Agent(self.agent().clone())
    }
}

/// Where the dispatcher is with one sprout. Each stage is reached only after
/// the step before it is done in Trellis, so a restart resumes from here.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, TS)]
pub enum RunStage {
    /// The task is `Running` with this run. The sprout may not exist yet.
    Claimed,
    /// The sprout exists, and the run is started or about to be.
    Spawned,
    /// The run ended and its outcome is on the task.
    Settled,
    /// The sprout is gone.
    Destroyed,
}

impl RunStage {
    pub fn as_str(self) -> &'static str {
        match self {
            RunStage::Claimed => "Claimed",
            RunStage::Spawned => "Spawned",
            RunStage::Settled => "Settled",
            RunStage::Destroyed => "Destroyed",
        }
    }
}

impl FromStr for RunStage {
    type Err = InvalidStage;

    fn from_str(s: &str) -> Result<Self, InvalidStage> {
        match s {
            "Claimed" => Ok(RunStage::Claimed),
            "Spawned" => Ok(RunStage::Spawned),
            "Settled" => Ok(RunStage::Settled),
            "Destroyed" => Ok(RunStage::Destroyed),
            _ => Err(InvalidStage(s.to_owned())),
        }
    }
}

#[derive(Debug, thiserror::Error)]
#[error("invalid run stage {0:?}")]
pub struct InvalidStage(String);

/// One sprout's run of a task: `gardener` spawned `sprout`, which runs as
/// `id` in Trellis.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, TS)]
pub struct RunRecord {
    pub id: RunId,
    pub task: TaskId,
    pub goal: GoalId,
    pub gardener: AgentName,
    pub sprout: AgentName,
    pub stage: RunStage,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, TS)]
pub enum WakeStage {
    /// The wake's digest is fixed and its run is started or about to be.
    Started,
    /// The gardener's run ended.
    Settled,
}

impl WakeStage {
    pub fn as_str(self) -> &'static str {
        match self {
            WakeStage::Started => "Started",
            WakeStage::Settled => "Settled",
        }
    }
}

impl FromStr for WakeStage {
    type Err = InvalidStage;

    fn from_str(s: &str) -> Result<Self, InvalidStage> {
        match s {
            "Started" => Ok(WakeStage::Started),
            "Settled" => Ok(WakeStage::Settled),
            _ => Err(InvalidStage(s.to_owned())),
        }
    }
}

/// One time Tendril woke a goal's gardener, to read the goal's events in
/// `(after_seq, through_seq]`. It runs as `id` in Trellis.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, TS)]
pub struct WakeRecord {
    pub id: RunId,
    pub goal: GoalId,
    pub gardener: AgentName,
    #[ts(type = "number")]
    pub after_seq: i64,
    #[ts(type = "number")]
    pub through_seq: i64,
    #[ts(type = "string")]
    pub started_at: Timestamp,
    pub stage: WakeStage,
    /// Whether the gardener finished cleanly, once the wake has settled.
    pub ok: Option<bool>,
    /// How the run ended, once it has.
    pub outcome: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, TS)]
pub struct RunLine {
    #[ts(type = "number")]
    pub line: i64,
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, TS)]
pub struct Comment {
    pub id: i64,
    pub item: ItemRef,
    pub actor: Actor,
    pub body: String,
    #[ts(type = "string")]
    pub at: Timestamp,
}

#[derive(Debug, Clone, PartialEq, Serialize, TS)]
pub struct Event {
    pub seq: i64,
    #[ts(type = "string")]
    pub at: Timestamp,
    pub actor: Actor,
    pub item: ItemRef,
    pub kind: String,
    #[ts(type = "unknown")]
    pub data: serde_json::Value,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, TS)]
pub struct GoalSummary {
    #[serde(flatten)]
    pub goal: Goal,
    /// Kinds with no tasks are left out.
    pub task_counts: BTreeMap<TaskStateKind, u32>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, TS)]
pub struct InboxItem {
    #[serde(flatten)]
    pub task: Task,
    pub goal_title: String,
    /// When the task's latest event happened.
    #[ts(type = "string")]
    pub changed_at: Timestamp,
}

#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{command} is not allowed in state {state}")]
pub struct TransitionError {
    pub state: &'static str,
    pub command: &'static str,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize, TS)]
pub enum TaskStateKind {
    Proposed,
    Open,
    Running,
    Waiting,
    Review,
    Done,
    Failed,
    Cancelled,
}

impl TaskStateKind {
    pub fn as_str(self) -> &'static str {
        match self {
            TaskStateKind::Proposed => "Proposed",
            TaskStateKind::Open => "Open",
            TaskStateKind::Running => "Running",
            TaskStateKind::Waiting => "Waiting",
            TaskStateKind::Review => "Review",
            TaskStateKind::Done => "Done",
            TaskStateKind::Failed => "Failed",
            TaskStateKind::Cancelled => "Cancelled",
        }
    }
}

impl TaskState {
    pub fn kind(&self) -> TaskStateKind {
        match self {
            TaskState::Proposed => TaskStateKind::Proposed,
            TaskState::Open => TaskStateKind::Open,
            TaskState::Running { .. } => TaskStateKind::Running,
            TaskState::Waiting { .. } => TaskStateKind::Waiting,
            TaskState::Review { .. } => TaskStateKind::Review,
            TaskState::Done { .. } => TaskStateKind::Done,
            TaskState::Failed { .. } => TaskStateKind::Failed,
            TaskState::Cancelled => TaskStateKind::Cancelled,
        }
    }
}

impl TaskCommand {
    pub fn kind(&self) -> &'static str {
        match self {
            TaskCommand::Accept => "Accept",
            TaskCommand::Claim { .. } => "Claim",
            TaskCommand::Ask { .. } => "Ask",
            TaskCommand::Answer { .. } => "Answer",
            TaskCommand::Reject { .. } => "Reject",
            TaskCommand::SubmitForReview { .. } => "SubmitForReview",
            TaskCommand::Finish { .. } => "Finish",
            TaskCommand::Fail { .. } => "Fail",
            TaskCommand::Cancel => "Cancel",
        }
    }
}

impl GoalState {
    pub fn kind(&self) -> &'static str {
        match self {
            GoalState::Active => "Active",
            GoalState::Paused => "Paused",
            GoalState::Closed { .. } => "Closed",
        }
    }
}

impl GoalCommand {
    pub fn kind(&self) -> &'static str {
        match self {
            GoalCommand::Pause => "Pause",
            GoalCommand::Resume => "Resume",
            GoalCommand::Close { .. } => "Close",
        }
    }
}

pub fn apply_task(state: &TaskState, cmd: TaskCommand) -> Result<TaskState, TransitionError> {
    use TaskCommand as C;
    use TaskState as S;
    match (state, cmd) {
        (S::Proposed, C::Accept) => Ok(S::Open),
        (S::Open, C::Claim { agent, run }) => Ok(S::Running { agent, run }),
        (S::Running { .. }, C::Ask { on, question }) => Ok(S::Waiting { on, question }),
        (S::Waiting { .. }, C::Answer { .. }) => Ok(S::Open),
        (S::Review { .. }, C::Reject { .. }) => Ok(S::Open),
        (S::Running { .. }, C::SubmitForReview { branch, pr }) => Ok(S::Review { branch, pr }),
        (S::Running { .. } | S::Review { .. }, C::Finish { outcome }) => Ok(S::Done { outcome }),
        (S::Running { .. }, C::Fail { reason }) => Ok(S::Failed { reason }),
        (
            S::Proposed | S::Open | S::Running { .. } | S::Waiting { .. } | S::Review { .. },
            C::Cancel,
        ) => Ok(S::Cancelled),
        (state, cmd) => Err(TransitionError {
            state: state.kind().as_str(),
            command: cmd.kind(),
        }),
    }
}

pub fn apply_goal(state: &GoalState, cmd: GoalCommand) -> Result<GoalState, TransitionError> {
    use GoalCommand as C;
    use GoalState as S;
    match (state, cmd) {
        (S::Active, C::Pause) => Ok(S::Paused),
        (S::Paused, C::Resume) => Ok(S::Active),
        (S::Active | S::Paused, C::Close { outcome }) => Ok(S::Closed { outcome }),
        (state, cmd) => Err(TransitionError {
            state: state.kind(),
            command: cmd.kind(),
        }),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn agent() -> AgentName {
        AgentName::try_from("sprout-1".to_owned()).unwrap()
    }

    fn running() -> TaskState {
        TaskState::Running {
            agent: agent(),
            run: RunId("r1".into()),
        }
    }

    fn claim() -> TaskCommand {
        TaskCommand::Claim {
            agent: agent(),
            run: RunId("r1".into()),
        }
    }

    fn waiting() -> TaskState {
        TaskState::Waiting {
            on: Party::Gardener,
            question: "which repo?".into(),
        }
    }

    fn ask() -> TaskCommand {
        TaskCommand::Ask {
            on: Party::Gardener,
            question: "which repo?".into(),
        }
    }

    fn answer() -> TaskCommand {
        TaskCommand::Answer {
            answer: NonBlank::try_from("tendril".to_owned()).unwrap(),
        }
    }

    fn reject() -> TaskCommand {
        TaskCommand::Reject {
            comment: NonBlank::try_from("use a flag".to_owned()).unwrap(),
        }
    }

    fn review() -> TaskState {
        TaskState::Review {
            branch: "fix".into(),
            pr: None,
        }
    }

    fn submit() -> TaskCommand {
        TaskCommand::SubmitForReview {
            branch: "fix".into(),
            pr: None,
        }
    }

    fn done() -> TaskState {
        TaskState::Done {
            outcome: "ok".into(),
        }
    }

    fn finish() -> TaskCommand {
        TaskCommand::Finish {
            outcome: "ok".into(),
        }
    }

    fn failed() -> TaskState {
        TaskState::Failed {
            reason: "broke".into(),
        }
    }

    fn fail() -> TaskCommand {
        TaskCommand::Fail {
            reason: "broke".into(),
        }
    }

    #[test]
    fn legal_task_transitions() {
        use TaskCommand as C;
        use TaskState as S;
        let rows = [
            (S::Proposed, C::Accept, S::Open),
            (S::Open, claim(), running()),
            (running(), ask(), waiting()),
            (waiting(), answer(), S::Open),
            (review(), reject(), S::Open),
            (running(), submit(), review()),
            (running(), finish(), done()),
            (review(), finish(), done()),
            (running(), fail(), failed()),
            (S::Proposed, C::Cancel, S::Cancelled),
            (S::Open, C::Cancel, S::Cancelled),
            (running(), C::Cancel, S::Cancelled),
            (waiting(), C::Cancel, S::Cancelled),
            (review(), C::Cancel, S::Cancelled),
        ];
        for (state, cmd, expected) in rows {
            let label = format!("{state:?} + {cmd:?}");
            assert_eq!(apply_task(&state, cmd), Ok(expected), "{label}");
        }
    }

    #[test]
    fn illegal_task_transitions_name_state_and_command() {
        use TaskCommand as C;
        use TaskState as S;
        let rows = [
            (S::Proposed, claim(), "Proposed", "Claim"),
            (S::Open, C::Accept, "Open", "Accept"),
            (S::Open, finish(), "Open", "Finish"),
            (running(), claim(), "Running", "Claim"),
            (running(), answer(), "Running", "Answer"),
            (running(), reject(), "Running", "Reject"),
            (waiting(), claim(), "Waiting", "Claim"),
            (review(), fail(), "Review", "Fail"),
            (review(), submit(), "Review", "SubmitForReview"),
            (done(), C::Cancel, "Done", "Cancel"),
            (done(), finish(), "Done", "Finish"),
            (failed(), C::Cancel, "Failed", "Cancel"),
            (S::Cancelled, C::Cancel, "Cancelled", "Cancel"),
            (S::Cancelled, C::Accept, "Cancelled", "Accept"),
        ];
        for (state, cmd, state_name, command_name) in rows {
            let label = format!("{state:?} + {cmd:?}");
            assert_eq!(
                apply_task(&state, cmd),
                Err(TransitionError {
                    state: state_name,
                    command: command_name,
                }),
                "{label}"
            );
        }
    }

    #[test]
    fn goal_transitions() {
        use GoalCommand as C;
        use GoalState as S;
        let closed = S::Closed {
            outcome: GoalOutcome::Achieved,
        };
        let close = || C::Close {
            outcome: GoalOutcome::Achieved,
        };
        assert_eq!(apply_goal(&S::Active, C::Pause), Ok(S::Paused));
        assert_eq!(apply_goal(&S::Paused, C::Resume), Ok(S::Active));
        assert_eq!(apply_goal(&S::Active, close()), Ok(closed.clone()));
        assert_eq!(apply_goal(&S::Paused, close()), Ok(closed.clone()));
        for (state, cmd) in [
            (S::Active, C::Resume),
            (S::Paused, C::Pause),
            (closed.clone(), C::Resume),
            (closed.clone(), close()),
        ] {
            assert!(apply_goal(&state, cmd).is_err());
        }
    }

    #[test]
    fn names_follow_the_pattern() {
        for ok in ["a", "sprout-1", "0", &"a".repeat(63)] {
            assert!(ProfileName::try_from(ok.to_owned()).is_ok(), "{ok}");
        }
        for bad in ["", "-a", "A", "a_b", "a b", &"a".repeat(64)] {
            assert!(ProfileName::try_from(bad.to_owned()).is_err(), "{bad}");
        }
    }

    #[test]
    fn ids_round_trip_through_their_display_form() {
        assert_eq!("G-12".parse::<GoalId>().unwrap(), GoalId(12));
        assert_eq!(TaskId(345).to_string(), "T-345");
        for bad in ["12", "T-12", "G-", "G--1", "G-+1", "g-12"] {
            assert!(bad.parse::<GoalId>().is_err(), "{bad}");
        }
        assert_eq!("T-3".parse::<ItemRef>().unwrap(), ItemRef::Task(TaskId(3)));
    }
}
