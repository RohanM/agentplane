use std::path::Path;
use std::str::FromStr;

use jiff::Timestamp;
use serde::Serialize;
use sqlx::sqlite::{
    SqliteConnectOptions, SqliteConnection, SqliteExecutor, SqliteJournalMode, SqlitePool,
    SqliteRow,
};
use sqlx::types::Json;
use sqlx::{FromRow, Row, Sqlite, Transaction};
use tokio::sync::watch;

use crate::domain::{
    Actor, AgentName, Caller, Comment, Event, Goal, GoalCommand, GoalId, GoalState, GoalSummary,
    InboxItem, ItemRef, NewGoal, NewTask, RunId, RunLine, RunRecord, RunStage, Task, TaskCommand,
    TaskId, TaskState, TransitionError, WakeRecord, WakeStage, apply_goal, apply_task,
};

#[derive(Debug, thiserror::Error)]
pub enum StoreError {
    #[error("{0} not found")]
    NotFound(ItemRef),
    #[error("{0} does not exist")]
    UnknownReference(ItemRef),
    #[error(transparent)]
    Transition(#[from] TransitionError),
    #[error("{0} has a blocker that is not Done")]
    NotReady(TaskId),
    #[error("{0} is closed and takes no new tasks")]
    GoalClosed(GoalId),
    #[error("blocker {blocker} belongs to {goal}, not to the task's goal")]
    ForeignBlocker { blocker: TaskId, goal: GoalId },
    #[error("agent {0} already gardens a goal or runs a task")]
    AgentBusy(AgentName),
    #[error("no run {0:?}")]
    NoRun(RunId),
    #[error("schedule {0:?} is not a number and a unit (m, h, d or w), such as 6h")]
    BadSchedule(String),
    #[error("a title is one line of text, with no newlines or control characters")]
    BadTitle,
    #[error(transparent)]
    Db(#[from] sqlx::Error),
    #[error(transparent)]
    Migrate(#[from] sqlx::migrate::MigrateError),
}

pub type Result<T, E = StoreError> = std::result::Result<T, E>;

#[derive(Clone)]
pub struct Store {
    pool: SqlitePool,
    /// Ticks after every commit. It carries no data: a listener reads the
    /// events table for whatever it has not seen, so it cannot miss an event
    /// by falling behind the channel.
    committed: watch::Sender<()>,
}

macro_rules! select_tasks {
    ($tail:literal) => {
        select_tasks!("", $tail)
    };
    ($columns:literal, $tail:literal) => {
        concat!(
            "SELECT t.*",
            $columns,
            ", (SELECT json_group_array(blocker_id) FROM ",
            "(SELECT blocker_id FROM task_blockers WHERE task_id = t.id ORDER BY blocker_id)) ",
            "AS blocked_by FROM tasks t ",
            $tail
        )
    };
}

impl Store {
    pub async fn open(path: &Path) -> Result<Store> {
        let options = SqliteConnectOptions::new()
            .filename(path)
            .create_if_missing(true)
            .journal_mode(SqliteJournalMode::Wal)
            .foreign_keys(true);
        let pool = SqlitePool::connect_with(options).await?;
        sqlx::migrate!().run(&pool).await?;
        let (committed, _) = watch::channel(());
        Ok(Store { pool, committed })
    }

    pub fn subscribe(&self) -> watch::Receiver<()> {
        self.committed.subscribe()
    }

    async fn commit(&self, tx: Transaction<'static, Sqlite>) -> Result<()> {
        tx.commit().await?;
        self.committed.send_replace(());
        Ok(())
    }

    /// Every write takes SQLite's write lock at BEGIN. A claim's readiness
    /// check and its update then run with no other writer in between, and a
    /// transaction never fails halfway through upgrading a read lock.
    async fn begin(&self) -> Result<Transaction<'static, Sqlite>> {
        Ok(self.pool.begin_with("BEGIN IMMEDIATE").await?)
    }

    pub async fn create_goal(&self, actor: &Actor, new: NewGoal) -> Result<Goal> {
        check_title(&new.title)?;
        if let Some(schedule) = &new.schedule
            && crate::garden::parse_schedule(schedule).is_none()
        {
            return Err(StoreError::BadSchedule(schedule.clone()));
        }
        let mut tx = self.begin().await?;
        let id = sqlx::query_scalar(
            "INSERT INTO goals (title, charter, gardener_profile, schedule, state) \
             VALUES (?, ?, ?, ?, ?) RETURNING id",
        )
        .bind(&new.title)
        .bind(&new.charter)
        .bind(new.gardener_profile.as_str())
        .bind(&new.schedule)
        .bind(Json(GoalState::Active))
        .fetch_one(&mut *tx)
        .await?;
        let goal = fetch_goal(&mut *tx, GoalId(id)).await?;
        record(&mut tx, actor, ItemRef::Goal(goal.id), "Created", &goal).await?;
        self.commit(tx).await?;
        Ok(goal)
    }

    pub async fn goals(&self) -> Result<Vec<GoalSummary>> {
        Ok(sqlx::query_as(
            "SELECT g.*, (SELECT json_group_object(state_kind, n) FROM \
             (SELECT state_kind, COUNT(*) AS n FROM tasks WHERE goal_id = g.id GROUP BY state_kind)) \
             AS task_counts FROM goals g ORDER BY g.id",
        )
        .fetch_all(&self.pool)
        .await?)
    }

    pub async fn goal(&self, id: GoalId) -> Result<Goal> {
        fetch_goal(&self.pool, id).await
    }

    pub async fn goal_tasks(&self, id: GoalId) -> Result<Vec<Task>> {
        Ok(
            sqlx::query_as(select_tasks!("WHERE t.goal_id = ? ORDER BY t.id"))
                .bind(id.0)
                .fetch_all(&self.pool)
                .await?,
        )
    }

    pub async fn apply_goal_command(
        &self,
        actor: &Actor,
        id: GoalId,
        cmd: GoalCommand,
    ) -> Result<Goal> {
        let mut tx = self.begin().await?;
        let goal = fetch_goal(&mut *tx, id).await?;
        let kind = cmd.kind();
        let state = apply_goal(&goal.state, cmd)?;
        sqlx::query("UPDATE goals SET state = ? WHERE id = ?")
            .bind(Json(&state))
            .bind(id.0)
            .execute(&mut *tx)
            .await?;
        record(&mut tx, actor, ItemRef::Goal(id), kind, &state).await?;
        self.commit(tx).await?;
        Ok(Goal { state, ..goal })
    }

    /// Names the agent that holds a goal. Tendril calls this when it spawns
    /// the gardener, so it is not on the operator's API.
    pub async fn assign_gardener(
        &self,
        actor: &Actor,
        id: GoalId,
        agent: AgentName,
    ) -> Result<Goal> {
        let mut tx = self.begin().await?;
        let goal = fetch_goal(&mut *tx, id).await?;
        sqlx::query("UPDATE goals SET gardener = ? WHERE id = ?")
            .bind(agent.as_str())
            .bind(id.0)
            .execute(&mut *tx)
            .await
            .map_err(|e| match e {
                sqlx::Error::Database(db) if db.is_unique_violation() => {
                    StoreError::AgentBusy(agent.clone())
                }
                e => e.into(),
            })?;
        record(
            &mut tx,
            actor,
            ItemRef::Goal(id),
            "GardenerAssigned",
            &agent,
        )
        .await?;
        self.commit(tx).await?;
        Ok(Goal {
            gardener: Some(agent),
            ..goal
        })
    }

    /// Clears a goal's gardener once Trellis no longer has it.
    pub async fn release_gardener(&self, id: GoalId) -> Result<()> {
        let mut tx = self.begin().await?;
        let goal = fetch_goal(&mut *tx, id).await?;
        sqlx::query("UPDATE goals SET gardener = NULL WHERE id = ?")
            .bind(id.0)
            .execute(&mut *tx)
            .await?;
        record_event(
            &mut tx,
            ItemRef::Goal(id),
            "GardenerDestroyed",
            &goal.gardener,
        )
        .await?;
        self.commit(tx).await
    }

    pub async fn set_journal(&self, actor: &Actor, id: GoalId, journal: String) -> Result<Goal> {
        let mut tx = self.begin().await?;
        let goal = fetch_goal(&mut *tx, id).await?;
        sqlx::query("UPDATE goals SET journal = ? WHERE id = ?")
            .bind(&journal)
            .bind(id.0)
            .execute(&mut *tx)
            .await?;
        record(
            &mut tx,
            actor,
            ItemRef::Goal(id),
            "JournalUpdated",
            &journal,
        )
        .await?;
        self.commit(tx).await?;
        Ok(Goal { journal, ..goal })
    }

    /// What `agent` is right now, or `None` when it neither gardens an open
    /// goal nor runs a task. A closed goal's gardener has nothing left to do.
    pub async fn caller(&self, agent: &AgentName) -> Result<Option<Caller>> {
        let goal: Option<i64> = sqlx::query_scalar(
            "SELECT id FROM goals WHERE gardener = ? AND state_kind != 'Closed'",
        )
        .bind(agent.as_str())
        .fetch_optional(&self.pool)
        .await?;
        if let Some(goal) = goal {
            return Ok(Some(Caller::Gardener {
                agent: agent.clone(),
                goal: GoalId(goal),
            }));
        }
        let task: Option<(i64, i64)> = sqlx::query_as(
            "SELECT id, goal_id FROM tasks WHERE state_kind = 'Running' AND state ->> '$.agent' = ?",
        )
        .bind(agent.as_str())
        .fetch_optional(&self.pool)
        .await?;
        Ok(task.map(|(task, goal)| Caller::Sprout {
            agent: agent.clone(),
            task: TaskId(task),
            goal: GoalId(goal),
        }))
    }

    pub async fn create_task(&self, actor: &Actor, new: NewTask) -> Result<Task> {
        check_title(&new.title)?;
        let mut tx = self.begin().await?;
        let goal = match fetch_goal(&mut *tx, new.goal).await {
            Err(StoreError::NotFound(item)) => Err(StoreError::UnknownReference(item)),
            found => found,
        }?;
        if let GoalState::Closed { .. } = goal.state {
            return Err(StoreError::GoalClosed(goal.id));
        }
        for &blocker in &new.blocked_by {
            let goal = sqlx::query_scalar("SELECT goal_id FROM tasks WHERE id = ?")
                .bind(blocker.0)
                .fetch_optional(&mut *tx)
                .await?
                .map(GoalId)
                .ok_or(StoreError::UnknownReference(ItemRef::Task(blocker)))?;
            if goal != new.goal {
                return Err(StoreError::ForeignBlocker { blocker, goal });
            }
        }
        if let Some(id) = new.discovered_from
            && !exists(&mut *tx, ItemRef::Task(id)).await?
        {
            return Err(StoreError::UnknownReference(ItemRef::Task(id)));
        }
        let state = if new.proposed {
            TaskState::Proposed
        } else {
            TaskState::Open
        };
        let id = sqlx::query_scalar(
            "INSERT INTO tasks (goal_id, title, brief, profile, repo, discovered_from, state) \
             VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
        )
        .bind(new.goal.0)
        .bind(&new.title)
        .bind(&new.brief)
        .bind(new.profile.as_str())
        .bind(new.repo.as_ref().map(|r| r.as_str()))
        .bind(new.discovered_from.map(|t| t.0))
        .bind(Json(state))
        .fetch_one(&mut *tx)
        .await?;
        // Blockers are written only here, when the task is created, and each
        // one names a task that already exists. Every edge points at an older
        // task, so the blocker graph cannot contain a cycle.
        for blocker in &new.blocked_by {
            sqlx::query("INSERT OR IGNORE INTO task_blockers (task_id, blocker_id) VALUES (?, ?)")
                .bind(id)
                .bind(blocker.0)
                .execute(&mut *tx)
                .await?;
        }
        let task = fetch_task(&mut *tx, TaskId(id)).await?;
        record(&mut tx, actor, ItemRef::Task(task.id), "Created", &task).await?;
        self.commit(tx).await?;
        Ok(task)
    }

    pub async fn task(&self, id: TaskId) -> Result<Task> {
        fetch_task(&self.pool, id).await
    }

    pub async fn apply_task_command(
        &self,
        actor: &Actor,
        id: TaskId,
        cmd: TaskCommand,
    ) -> Result<Task> {
        let mut tx = self.begin().await?;
        let task = fetch_task(&mut *tx, id).await?;
        let kind = cmd.kind();
        let claim = matches!(cmd, TaskCommand::Claim { .. });
        let accept = matches!(cmd, TaskCommand::Accept);
        // An answer or a rejection is also a comment, so the thread reads in order.
        let comment = match &cmd {
            TaskCommand::Answer { answer } => Some(String::from(answer.clone())),
            TaskCommand::Reject { comment } => Some(String::from(comment.clone())),
            _ => None,
        };
        let state = apply_task(&task.state, cmd)?;
        if claim && !is_ready(&mut *tx, id).await? {
            return Err(StoreError::NotReady(id));
        }
        if accept && let GoalState::Closed { .. } = fetch_goal(&mut *tx, task.goal).await?.state {
            return Err(StoreError::GoalClosed(task.goal));
        }
        sqlx::query("UPDATE tasks SET state = ? WHERE id = ?")
            .bind(Json(&state))
            .bind(id.0)
            .execute(&mut *tx)
            .await
            .map_err(|e| busy_if_taken(e, &state))?;
        record(&mut tx, actor, ItemRef::Task(id), kind, &state).await?;
        if let Some(body) = comment {
            insert_comment(&mut tx, actor, ItemRef::Task(id), body).await?;
        }
        self.commit(tx).await?;
        Ok(Task { state, ..task })
    }

    /// Ready tasks with no sprout still on them, oldest first. A task whose
    /// last sprout is not destroyed yet waits, so two never share a name.
    pub async fn dispatchable(&self) -> Result<Vec<Task>> {
        Ok(sqlx::query_as(select_tasks!(
            "WHERE t.id IN (SELECT id FROM ready_tasks) \
             AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.task_id = t.id AND r.stage != 'Destroyed') \
             ORDER BY t.id"
        ))
        .fetch_all(&self.pool)
        .await?)
    }

    /// Claims `task` for a new run by `sprout`, which `gardener` will spawn,
    /// and records the run. Both happen or neither does.
    pub async fn claim_run(
        &self,
        task: TaskId,
        gardener: &AgentName,
        sprout: &AgentName,
    ) -> Result<RunRecord> {
        let mut tx = self.begin().await?;
        let key: i64 = sqlx::query_scalar(
            "INSERT INTO runs (task_id, gardener, sprout, stage) VALUES (?, ?, ?, ?) RETURNING id",
        )
        .bind(task.0)
        .bind(gardener.as_str())
        .bind(sprout.as_str())
        .bind(RunStage::Claimed.as_str())
        .fetch_one(&mut *tx)
        .await?;
        let run = run_id(key);
        let current = fetch_task(&mut *tx, task).await?;
        let state = apply_task(
            &current.state,
            TaskCommand::Claim {
                agent: sprout.clone(),
                run: run.clone(),
            },
        )?;
        if !is_ready(&mut *tx, task).await? {
            return Err(StoreError::NotReady(task));
        }
        sqlx::query("UPDATE tasks SET state = ? WHERE id = ?")
            .bind(Json(&state))
            .bind(task.0)
            .execute(&mut *tx)
            .await
            .map_err(|e| busy_if_taken(e, &state))?;
        record(
            &mut tx,
            &Actor::Tendril,
            ItemRef::Task(task),
            "Claim",
            &state,
        )
        .await?;
        let record = fetch_run(&mut *tx, key).await?;
        self.commit(tx).await?;
        Ok(record)
    }

    /// Every run whose sprout may still exist, oldest first.
    pub async fn live_runs(&self) -> Result<Vec<RunRecord>> {
        Ok(sqlx::query_as(
            "SELECT r.*, t.goal_id FROM runs r JOIN tasks t ON t.id = r.task_id \
             WHERE r.stage != 'Destroyed' ORDER BY r.id",
        )
        .fetch_all(&self.pool)
        .await?)
    }

    /// Moves a run on to `stage`, recording it on the run's task.
    pub async fn set_run_stage(&self, run: &RunId, stage: RunStage) -> Result<()> {
        let mut tx = self.begin().await?;
        let record = fetch_run(&mut *tx, run_key(run)).await?;
        set_stage(&mut tx, &record, stage).await?;
        self.commit(tx).await
    }

    /// Ends a run: applies `cmd` to its task if the task is still running
    /// this run, adds `report` as the sprout's comment, and marks the run
    /// settled. The task may have moved on (the sprout asked a question, or
    /// the operator cancelled it); then only the report and the stage change.
    pub async fn settle_run(
        &self,
        run: &RunId,
        cmd: TaskCommand,
        report: Option<String>,
    ) -> Result<()> {
        let mut tx = self.begin().await?;
        let record = fetch_run(&mut *tx, run_key(run)).await?;
        let task = fetch_task(&mut *tx, record.task).await?;
        let item = ItemRef::Task(record.task);
        if let Some(body) = report.filter(|b| !b.trim().is_empty()) {
            insert_comment(&mut tx, &Actor::Agent(record.sprout.clone()), item, body).await?;
        }
        if matches!(&task.state, TaskState::Running { run: r, .. } if r == run) {
            let kind = cmd.kind();
            let state = apply_task(&task.state, cmd)?;
            sqlx::query("UPDATE tasks SET state = ? WHERE id = ?")
                .bind(Json(&state))
                .bind(record.task.0)
                .execute(&mut *tx)
                .await?;
            record_event(&mut tx, item, kind, &state).await?;
        }
        set_stage(&mut tx, &record, RunStage::Settled).await?;
        self.commit(tx).await
    }

    /// The task branch's commit before the run started: `None` until it is
    /// recorded, then `Some(None)` when the branch did not exist.
    pub async fn run_base(&self, run: &RunId) -> Result<Option<Option<String>>> {
        let base: Option<String> = sqlx::query_scalar("SELECT base FROM runs WHERE id = ?")
            .bind(run_key(run))
            .fetch_optional(&self.pool)
            .await?
            .flatten();
        Ok(base.map(|b| Some(b).filter(|b| !b.is_empty())))
    }

    pub async fn set_run_base(&self, run: &RunId, head: Option<&str>) -> Result<()> {
        sqlx::query("UPDATE runs SET base = ? WHERE id = ?")
            .bind(head.unwrap_or(""))
            .bind(run_key(run))
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    /// Stores line `line` of a run's log. A line already stored is kept, so
    /// a reattach that repeats lines changes nothing. It does not tick the
    /// event feed: run lines are not events.
    pub async fn add_run_line(&self, run: &RunId, line: u64, text: &str) -> Result<()> {
        sqlx::query("INSERT OR IGNORE INTO run_lines (run, line, text) VALUES (?, ?, ?)")
            .bind(&run.0)
            .bind(line as i64)
            .bind(text)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    /// The number of the first line not stored yet.
    pub async fn next_run_line(&self, run: &RunId) -> Result<u64> {
        let last: i64 =
            sqlx::query_scalar("SELECT COALESCE(MAX(line), 0) FROM run_lines WHERE run = ?")
                .bind(&run.0)
                .fetch_one(&self.pool)
                .await?;
        Ok(last as u64 + 1)
    }

    pub async fn run_lines(&self, run: &RunId, after: i64, limit: i64) -> Result<Vec<RunLine>> {
        Ok(sqlx::query_as(
            "SELECT line, text FROM run_lines WHERE run = ? AND line > ? ORDER BY line LIMIT ?",
        )
        .bind(&run.0)
        .bind(after)
        .bind(limit)
        .fetch_all(&self.pool)
        .await?)
    }

    /// The last `limit` stored lines that start with `prefix`, newest first.
    pub async fn last_run_lines(
        &self,
        run: &RunId,
        prefix: &str,
        limit: i64,
    ) -> Result<Vec<String>> {
        Ok(sqlx::query_scalar(
            "SELECT text FROM run_lines WHERE run = ? AND substr(text, 1, length(?)) = ? \
             ORDER BY line DESC LIMIT ?",
        )
        .bind(&run.0)
        .bind(prefix)
        .bind(prefix)
        .bind(limit)
        .fetch_all(&self.pool)
        .await?)
    }

    /// The task's runs, newest first.
    pub async fn task_runs(&self, task: TaskId) -> Result<Vec<RunRecord>> {
        Ok(sqlx::query_as(
            "SELECT r.*, t.goal_id FROM runs r JOIN tasks t ON t.id = r.task_id \
             WHERE r.task_id = ? ORDER BY r.id DESC",
        )
        .bind(task.0)
        .fetch_all(&self.pool)
        .await?)
    }

    /// The goal's events in `(after, through]` that wake its gardener, oldest
    /// first. What the gardener did itself never wakes it.
    pub async fn wake_events(
        &self,
        goal: GoalId,
        gardener: &AgentName,
        after: i64,
        through: i64,
    ) -> Result<Vec<Event>> {
        Ok(sqlx::query_as(
            "SELECT * FROM events WHERE seq > ? AND seq <= ? AND actor != ? AND ( \
               (item = ? AND (kind IN ('Created', 'Resume') \
                 OR (kind = 'Commented' AND actor = 'operator'))) \
               OR (item IN (SELECT 'T-' || id FROM tasks WHERE goal_id = ?) \
                 AND (kind IN ('Created', 'Ask', 'SubmitForReview', 'Finish', 'Fail', 'Cancel') \
                   OR (kind = 'Commented' AND actor = 'operator')))) \
             ORDER BY seq",
        )
        .bind(after)
        .bind(through)
        .bind(Actor::Agent(gardener.clone()).to_string())
        .bind(ItemRef::Goal(goal).to_string())
        .bind(goal.0)
        .fetch_all(&self.pool)
        .await?)
    }

    /// Fixes a wake's digest as `(after, through]` and records it. At most one
    /// wake per goal is started at a time.
    pub async fn start_wake(
        &self,
        goal: GoalId,
        gardener: &AgentName,
        after: i64,
        through: i64,
    ) -> Result<WakeRecord> {
        let mut tx = self.begin().await?;
        let key: i64 = sqlx::query_scalar(
            "INSERT INTO wakes (goal_id, gardener, after_seq, through_seq, started_at, stage) \
             VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
        )
        .bind(goal.0)
        .bind(gardener.as_str())
        .bind(after)
        .bind(through)
        .bind(Timestamp::now().to_string())
        .bind(WakeStage::Started.as_str())
        .fetch_one(&mut *tx)
        .await?;
        let wake = fetch_wake(&mut *tx, key).await?;
        record_event(&mut tx, ItemRef::Goal(goal), "GardenerWoken", &wake.id).await?;
        self.commit(tx).await?;
        Ok(wake)
    }

    /// Ends a wake with `outcome`, a sentence for the operator.
    pub async fn settle_wake(&self, wake: &RunId, ok: bool, outcome: String) -> Result<()> {
        let mut tx = self.begin().await?;
        let record = fetch_wake(&mut *tx, wake_key(wake)).await?;
        sqlx::query("UPDATE wakes SET stage = ?, ok = ?, outcome = ? WHERE id = ?")
            .bind(WakeStage::Settled.as_str())
            .bind(ok)
            .bind(&outcome)
            .bind(wake_key(wake))
            .execute(&mut *tx)
            .await?;
        let kind = if ok { "WakeEnded" } else { "WakeFailed" };
        record_event(&mut tx, ItemRef::Goal(record.goal), kind, &outcome).await?;
        self.commit(tx).await
    }

    pub async fn live_wakes(&self) -> Result<Vec<WakeRecord>> {
        Ok(
            sqlx::query_as("SELECT * FROM wakes WHERE stage = 'Started' ORDER BY id")
                .fetch_all(&self.pool)
                .await?,
        )
    }

    /// The goal's wakes, newest first.
    pub async fn goal_wakes(&self, goal: GoalId) -> Result<Vec<WakeRecord>> {
        Ok(
            sqlx::query_as("SELECT * FROM wakes WHERE goal_id = ? ORDER BY id DESC")
                .bind(goal.0)
                .fetch_all(&self.pool)
                .await?,
        )
    }

    pub async fn ready(&self) -> Result<Vec<Task>> {
        Ok(sqlx::query_as(select_tasks!(
            "WHERE t.id IN (SELECT id FROM ready_tasks) ORDER BY t.id"
        ))
        .fetch_all(&self.pool)
        .await?)
    }

    pub async fn inbox(&self) -> Result<Vec<InboxItem>> {
        Ok(sqlx::query_as(select_tasks!(
            ", g.title AS goal_title, e.at AS changed_at",
            "JOIN goals g ON g.id = t.goal_id \
             JOIN events e ON e.seq = (SELECT MAX(seq) FROM events WHERE item = 'T-' || t.id) \
             WHERE t.state_kind IN ('Review', 'Failed') \
             OR (t.state_kind = 'Waiting' AND t.state ->> '$.on' = 'Operator') \
             ORDER BY e.seq DESC"
        ))
        .fetch_all(&self.pool)
        .await?)
    }

    pub async fn add_comment(&self, actor: &Actor, item: ItemRef, body: String) -> Result<Comment> {
        let mut tx = self.begin().await?;
        if !exists(&mut *tx, item).await? {
            return Err(StoreError::NotFound(item));
        }
        let comment = insert_comment(&mut tx, actor, item, body).await?;
        self.commit(tx).await?;
        Ok(comment)
    }

    pub async fn comments(&self, item: ItemRef) -> Result<Vec<Comment>> {
        Ok(
            sqlx::query_as("SELECT * FROM comments WHERE item = ? ORDER BY id")
                .bind(item.to_string())
                .fetch_all(&self.pool)
                .await?,
        )
    }

    pub async fn item_events(&self, item: ItemRef) -> Result<Vec<Event>> {
        Ok(
            sqlx::query_as("SELECT * FROM events WHERE item = ? ORDER BY seq")
                .bind(item.to_string())
                .fetch_all(&self.pool)
                .await?,
        )
    }

    pub async fn last_seq(&self) -> Result<i64> {
        Ok(
            sqlx::query_scalar("SELECT COALESCE(MAX(seq), 0) FROM events")
                .fetch_one(&self.pool)
                .await?,
        )
    }

    pub async fn events_after(&self, seq: i64, limit: i64) -> Result<Vec<Event>> {
        Ok(
            sqlx::query_as("SELECT * FROM events WHERE seq > ? ORDER BY seq LIMIT ?")
                .bind(seq)
                .bind(limit)
                .fetch_all(&self.pool)
                .await?,
        )
    }
}

/// Titles go into agents' prompts unquoted, in task lists and digests, so a
/// title can't carry a line of its own.
fn check_title(title: &str) -> Result<()> {
    if title.chars().any(char::is_control) {
        return Err(StoreError::BadTitle);
    }
    Ok(())
}

fn busy_if_taken(error: sqlx::Error, state: &TaskState) -> StoreError {
    match (error, state) {
        (sqlx::Error::Database(db), TaskState::Running { agent, .. })
            if db.is_unique_violation() =>
        {
            StoreError::AgentBusy(agent.clone())
        }
        (error, _) => error.into(),
    }
}

/// Trellis run ids match `^[0-9a-z]{1,32}$`. Tendril's are `r` and the row id.
fn run_id(key: i64) -> RunId {
    RunId(format!("r{key}"))
}

fn run_key(run: &RunId) -> i64 {
    run.0
        .strip_prefix('r')
        .and_then(|n| n.parse().ok())
        .unwrap_or(-1)
}

fn wake_key(wake: &RunId) -> i64 {
    wake.0
        .strip_prefix('w')
        .and_then(|n| n.parse().ok())
        .unwrap_or(-1)
}

async fn fetch_wake(db: impl SqliteExecutor<'_>, key: i64) -> Result<WakeRecord> {
    sqlx::query_as("SELECT * FROM wakes WHERE id = ?")
        .bind(key)
        .fetch_optional(db)
        .await?
        .ok_or(StoreError::NoRun(RunId(format!("w{key}"))))
}

async fn fetch_run(db: impl SqliteExecutor<'_>, key: i64) -> Result<RunRecord> {
    sqlx::query_as(
        "SELECT r.*, t.goal_id FROM runs r JOIN tasks t ON t.id = r.task_id WHERE r.id = ?",
    )
    .bind(key)
    .fetch_optional(db)
    .await?
    .ok_or(StoreError::NoRun(run_id(key)))
}

async fn set_stage(conn: &mut SqliteConnection, run: &RunRecord, stage: RunStage) -> Result<()> {
    sqlx::query("UPDATE runs SET stage = ? WHERE id = ?")
        .bind(stage.as_str())
        .bind(run_key(&run.id))
        .execute(&mut *conn)
        .await?;
    #[derive(Serialize)]
    struct Stage<'a> {
        run: &'a RunId,
        sprout: &'a AgentName,
    }
    let data = Stage {
        run: &run.id,
        sprout: &run.sprout,
    };
    record_event(conn, ItemRef::Task(run.task), stage_event(stage), &data).await
}

fn stage_event(stage: RunStage) -> &'static str {
    match stage {
        RunStage::Claimed => "RunClaimed",
        RunStage::Spawned => "SproutSpawned",
        RunStage::Settled => "RunSettled",
        RunStage::Destroyed => "SproutDestroyed",
    }
}

async fn record_event(
    conn: &mut SqliteConnection,
    item: ItemRef,
    kind: &str,
    data: &impl Serialize,
) -> Result<()> {
    record(conn, &Actor::Tendril, item, kind, data).await
}

async fn fetch_goal(db: impl SqliteExecutor<'_>, id: GoalId) -> Result<Goal> {
    sqlx::query_as("SELECT * FROM goals WHERE id = ?")
        .bind(id.0)
        .fetch_optional(db)
        .await?
        .ok_or(StoreError::NotFound(ItemRef::Goal(id)))
}

async fn fetch_task(db: impl SqliteExecutor<'_>, id: TaskId) -> Result<Task> {
    sqlx::query_as(select_tasks!("WHERE t.id = ?"))
        .bind(id.0)
        .fetch_optional(db)
        .await?
        .ok_or(StoreError::NotFound(ItemRef::Task(id)))
}

async fn exists(db: impl SqliteExecutor<'_>, item: ItemRef) -> Result<bool> {
    let query = match item {
        ItemRef::Goal(id) => {
            sqlx::query_scalar("SELECT EXISTS (SELECT 1 FROM goals WHERE id = ?)").bind(id.0)
        }
        ItemRef::Task(id) => {
            sqlx::query_scalar("SELECT EXISTS (SELECT 1 FROM tasks WHERE id = ?)").bind(id.0)
        }
    };
    Ok(query.fetch_one(db).await?)
}

async fn is_ready(db: impl SqliteExecutor<'_>, id: TaskId) -> Result<bool> {
    Ok(
        sqlx::query_scalar("SELECT EXISTS (SELECT 1 FROM ready_tasks WHERE id = ?)")
            .bind(id.0)
            .fetch_one(db)
            .await?,
    )
}

async fn insert_comment(
    conn: &mut SqliteConnection,
    actor: &Actor,
    item: ItemRef,
    body: String,
) -> Result<Comment> {
    let at = Timestamp::now();
    let id = sqlx::query_scalar(
        "INSERT INTO comments (item, actor, body, at) VALUES (?, ?, ?, ?) RETURNING id",
    )
    .bind(item.to_string())
    .bind(actor.to_string())
    .bind(&body)
    .bind(at.to_string())
    .fetch_one(&mut *conn)
    .await?;
    let comment = Comment {
        id,
        item,
        actor: actor.clone(),
        body,
        at,
    };
    record(conn, actor, item, "Commented", &comment).await?;
    Ok(comment)
}

async fn record(
    conn: &mut SqliteConnection,
    actor: &Actor,
    item: ItemRef,
    kind: &str,
    data: &impl Serialize,
) -> Result<()> {
    sqlx::query("INSERT INTO events (at, actor, item, kind, data) VALUES (?, ?, ?, ?, ?)")
        .bind(Timestamp::now().to_string())
        .bind(actor.to_string())
        .bind(item.to_string())
        .bind(kind)
        .bind(Json(data))
        .execute(conn)
        .await?;
    Ok(())
}

fn parse<T>(row: &SqliteRow, column: &str) -> sqlx::Result<T>
where
    T: FromStr,
    T::Err: std::error::Error + Send + Sync + 'static,
{
    let text: String = row.try_get(column)?;
    decoded(column, text.parse())
}

fn parse_opt<T>(row: &SqliteRow, column: &str) -> sqlx::Result<Option<T>>
where
    T: FromStr,
    T::Err: std::error::Error + Send + Sync + 'static,
{
    let text: Option<String> = row.try_get(column)?;
    decoded(column, text.map(|t| t.parse()).transpose())
}

fn decoded<T, E>(column: &str, parsed: Result<T, E>) -> sqlx::Result<T>
where
    E: std::error::Error + Send + Sync + 'static,
{
    parsed.map_err(|e| sqlx::Error::ColumnDecode {
        index: column.to_owned(),
        source: Box::new(e),
    })
}

impl FromRow<'_, SqliteRow> for Goal {
    fn from_row(row: &SqliteRow) -> sqlx::Result<Goal> {
        Ok(Goal {
            id: GoalId(row.try_get("id")?),
            title: row.try_get("title")?,
            charter: row.try_get("charter")?,
            journal: row.try_get("journal")?,
            gardener_profile: parse(row, "gardener_profile")?,
            gardener: parse_opt(row, "gardener")?,
            schedule: row.try_get("schedule")?,
            state: row.try_get::<Json<GoalState>, _>("state")?.0,
        })
    }
}

impl FromRow<'_, SqliteRow> for Task {
    fn from_row(row: &SqliteRow) -> sqlx::Result<Task> {
        let blocked_by: Json<Vec<i64>> = row.try_get("blocked_by")?;
        Ok(Task {
            id: TaskId(row.try_get("id")?),
            goal: GoalId(row.try_get("goal_id")?),
            title: row.try_get("title")?,
            brief: row.try_get("brief")?,
            profile: parse(row, "profile")?,
            repo: parse_opt(row, "repo")?,
            blocked_by: blocked_by.0.into_iter().map(TaskId).collect(),
            discovered_from: row
                .try_get::<Option<i64>, _>("discovered_from")?
                .map(TaskId),
            state: row.try_get::<Json<TaskState>, _>("state")?.0,
        })
    }
}

impl FromRow<'_, SqliteRow> for GoalSummary {
    fn from_row(row: &SqliteRow) -> sqlx::Result<GoalSummary> {
        Ok(GoalSummary {
            goal: Goal::from_row(row)?,
            task_counts: row.try_get::<Json<_>, _>("task_counts")?.0,
        })
    }
}

impl FromRow<'_, SqliteRow> for InboxItem {
    fn from_row(row: &SqliteRow) -> sqlx::Result<InboxItem> {
        Ok(InboxItem {
            task: Task::from_row(row)?,
            goal_title: row.try_get("goal_title")?,
            changed_at: parse(row, "changed_at")?,
        })
    }
}

impl FromRow<'_, SqliteRow> for RunRecord {
    fn from_row(row: &SqliteRow) -> sqlx::Result<RunRecord> {
        Ok(RunRecord {
            id: run_id(row.try_get("id")?),
            task: TaskId(row.try_get("task_id")?),
            goal: GoalId(row.try_get("goal_id")?),
            gardener: parse(row, "gardener")?,
            sprout: parse(row, "sprout")?,
            stage: parse(row, "stage")?,
        })
    }
}

impl FromRow<'_, SqliteRow> for WakeRecord {
    fn from_row(row: &SqliteRow) -> sqlx::Result<WakeRecord> {
        Ok(WakeRecord {
            id: RunId(format!("w{}", row.try_get::<i64, _>("id")?)),
            goal: GoalId(row.try_get("goal_id")?),
            gardener: parse(row, "gardener")?,
            after_seq: row.try_get("after_seq")?,
            through_seq: row.try_get("through_seq")?,
            started_at: parse(row, "started_at")?,
            stage: parse(row, "stage")?,
            ok: row.try_get("ok")?,
            outcome: row.try_get("outcome")?,
        })
    }
}

impl FromRow<'_, SqliteRow> for RunLine {
    fn from_row(row: &SqliteRow) -> sqlx::Result<RunLine> {
        Ok(RunLine {
            line: row.try_get("line")?,
            text: row.try_get("text")?,
        })
    }
}

impl FromRow<'_, SqliteRow> for Comment {
    fn from_row(row: &SqliteRow) -> sqlx::Result<Comment> {
        Ok(Comment {
            id: row.try_get("id")?,
            item: parse(row, "item")?,
            actor: parse(row, "actor")?,
            body: row.try_get("body")?,
            at: parse(row, "at")?,
        })
    }
}

impl FromRow<'_, SqliteRow> for Event {
    fn from_row(row: &SqliteRow) -> sqlx::Result<Event> {
        Ok(Event {
            seq: row.try_get("seq")?,
            at: parse(row, "at")?,
            actor: parse(row, "actor")?,
            item: parse(row, "item")?,
            kind: row.try_get("kind")?,
            data: row.try_get::<Json<serde_json::Value>, _>("data")?.0,
        })
    }
}
