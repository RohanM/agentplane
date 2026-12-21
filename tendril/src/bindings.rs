use std::path::Path;

use ts_rs::{Config, TS};

use crate::api::{ErrorBody, GoalDetail, NewComment, TaskDetail};
use crate::domain::{
    Actor, AgentName, Comment, Event, Goal, GoalCommand, GoalId, GoalOutcome, GoalState,
    GoalSummary, InboxItem, ItemRef, NewGoal, NewTask, NonBlank, Party, ProfileName, RepoName,
    RunId, RunLine, RunRecord, RunStage, Task, TaskCommand, TaskId, TaskState, TaskStateKind,
    WakeRecord, WakeStage,
};

const PATH: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/web/src/api/index.ts");

macro_rules! declarations {
    ($cfg:expr, $($ty:ty),* $(,)?) => {
        [$(format!("export {}", <$ty as TS>::decl($cfg))),*]
    };
}

fn typescript() -> String {
    let cfg = Config::new().with_large_int("number");
    let decls = declarations!(
        &cfg,
        GoalId,
        TaskId,
        ItemRef,
        AgentName,
        ProfileName,
        RepoName,
        RunId,
        RunStage,
        RunRecord,
        RunLine,
        WakeStage,
        WakeRecord,
        NonBlank,
        Actor,
        Goal,
        GoalState,
        GoalOutcome,
        GoalSummary,
        GoalDetail,
        Task,
        TaskState,
        TaskStateKind,
        Party,
        TaskDetail,
        InboxItem,
        Comment,
        Event,
        NewGoal,
        NewTask,
        NewComment,
        GoalCommand,
        TaskCommand,
        ErrorBody,
    );
    let header = "// Generated from the Rust types by ts-rs. Do not edit.\n\
                  // Regenerate with `UPDATE_BINDINGS=1 cargo test bindings`.\n";
    format!("{header}\n{}\n", decls.join("\n\n"))
}

#[test]
fn bindings_match_the_rust_types() {
    let fresh = typescript();
    if std::env::var_os("UPDATE_BINDINGS").is_some() {
        std::fs::write(PATH, &fresh).unwrap();
        return;
    }
    let committed = std::fs::read_to_string(Path::new(PATH)).unwrap_or_default();
    assert!(
        committed == fresh,
        "{PATH} is stale. Run `UPDATE_BINDINGS=1 cargo test bindings` and commit it."
    );
}
