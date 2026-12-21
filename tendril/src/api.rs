use std::collections::BTreeSet;
use std::sync::Arc;
use std::time::Duration;

use axum::extract::rejection::{JsonRejection, PathRejection, QueryRejection};
use axum::extract::{FromRequest, FromRequestParts, Request, State};
use axum::http::{HeaderMap, StatusCode};
use axum::middleware::{self, Next};
use axum::response::sse::{self, KeepAlive, Sse};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use futures_util::Stream;
use futures_util::stream;
use serde::{Deserialize, Serialize};
use tokio::sync::watch;
use ts_rs::TS;

use crate::domain::{
    Actor, Comment, Event, Goal, GoalCommand, GoalId, GoalSummary, InboxItem, ItemRef, NewGoal,
    NewTask, RunId, RunLine, RunRecord, Task, TaskCommand, TaskId, WakeRecord,
};
use crate::store::{Store, StoreError};
use crate::web;

/// The logins `tailscale serve` may name in `Tailscale-User-Login`. Never
/// empty, so a server always has someone it lets in and nobody else.
#[derive(Debug, Clone)]
pub struct AllowedLogins(Arc<BTreeSet<String>>);

#[derive(Debug, thiserror::Error)]
#[error("at least one --allow-login is required")]
pub struct NoLogins;

impl AllowedLogins {
    pub fn new(logins: impl IntoIterator<Item = String>) -> Result<AllowedLogins, NoLogins> {
        let logins: BTreeSet<String> = logins.into_iter().collect();
        if logins.is_empty() {
            return Err(NoLogins);
        }
        Ok(AllowedLogins(Arc::new(logins)))
    }
}

pub const LOGIN_HEADER: &str = "tailscale-user-login";

/// Tendril trusts this header because it listens on loopback alone, where
/// only `tailscale serve` reaches it, and `tailscale serve` replaces any
/// copy a client sends.
async fn require_login(
    State(allowed): State<AllowedLogins>,
    request: Request,
    next: Next,
) -> Response {
    let login = request.headers().get(LOGIN_HEADER).map(|v| v.to_str());
    match login {
        Some(Ok(login)) if allowed.0.contains(login) => next.run(request).await,
        Some(Ok(login)) => {
            ApiError::Forbidden(format!("login {login:?} is not allowed")).into_response()
        }
        Some(Err(_)) => {
            ApiError::Forbidden(format!("{LOGIN_HEADER} is not valid text")).into_response()
        }
        None => ApiError::Forbidden(format!(
            "no {LOGIN_HEADER} header; reach Tendril through tailscale serve"
        ))
        .into_response(),
    }
}

pub fn router(store: Store, allowed: AllowedLogins) -> Router {
    let api = Router::new()
        .route("/goals", post(create_goal).get(goals))
        .route("/goals/{id}", get(goal))
        .route("/goals/{id}/commands", post(goal_command))
        .route("/goals/{id}/comments", post(goal_comment))
        .route("/tasks", post(create_task))
        .route("/tasks/{id}", get(task))
        .route("/tasks/{id}/commands", post(task_command))
        .route("/tasks/{id}/comments", post(task_comment))
        .route("/runs/{run}/lines", get(run_lines))
        .route("/ready", get(ready))
        .route("/inbox", get(inbox))
        .route("/events", get(events))
        .route("/stream", get(stream))
        .fallback(no_route)
        .with_state(store);
    Router::new()
        .nest("/api", api)
        .fallback(web::serve)
        .layer(middleware::from_fn_with_state(allowed, require_login))
}

#[derive(Debug, thiserror::Error)]
pub enum ApiError {
    #[error("{0}")]
    BadRequest(String),
    #[error("{0}")]
    Forbidden(String),
    #[error("no such API route")]
    NoRoute,
    #[error(transparent)]
    Store(#[from] StoreError),
}

#[derive(Serialize, TS)]
pub(crate) struct ErrorBody {
    error: String,
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        use StoreError as S;
        let status = match &self {
            ApiError::BadRequest(_)
            | ApiError::Store(
                S::UnknownReference(_) | S::ForeignBlocker { .. } | S::BadSchedule(_) | S::BadTitle,
            ) => StatusCode::BAD_REQUEST,
            ApiError::Forbidden(_) => StatusCode::FORBIDDEN,
            ApiError::NoRoute | ApiError::Store(S::NotFound(_) | S::NoRun(_)) => {
                StatusCode::NOT_FOUND
            }
            ApiError::Store(
                S::Transition(_) | S::NotReady(_) | S::GoalClosed(_) | S::AgentBusy(_),
            ) => StatusCode::CONFLICT,
            ApiError::Store(S::Db(_) | S::Migrate(_)) => StatusCode::INTERNAL_SERVER_ERROR,
        };
        let message = if status.is_server_error() {
            tracing::error!(error = %self, "request failed");
            "internal error".to_owned()
        } else {
            self.to_string()
        };
        (status, Json(ErrorBody { error: message })).into_response()
    }
}

impl From<JsonRejection> for ApiError {
    fn from(rejection: JsonRejection) -> ApiError {
        ApiError::BadRequest(rejection.body_text())
    }
}

impl From<PathRejection> for ApiError {
    fn from(rejection: PathRejection) -> ApiError {
        ApiError::BadRequest(rejection.body_text())
    }
}

impl From<QueryRejection> for ApiError {
    fn from(rejection: QueryRejection) -> ApiError {
        ApiError::BadRequest(rejection.body_text())
    }
}

#[derive(FromRequest)]
#[from_request(via(axum::Json), rejection(ApiError))]
struct Body<T>(T);

#[derive(FromRequestParts)]
#[from_request(via(axum::extract::Path), rejection(ApiError))]
struct Path<T>(T);

#[derive(FromRequestParts)]
#[from_request(via(axum::extract::Query), rejection(ApiError))]
struct Query<T>(T);

type Reply<T> = Result<Json<T>, ApiError>;
type Created<T> = Result<(StatusCode, Json<T>), ApiError>;

#[derive(Deserialize, TS)]
#[serde(deny_unknown_fields)]
pub(crate) struct NewComment {
    body: String,
}

#[derive(Serialize, TS)]
pub(crate) struct GoalDetail {
    #[serde(flatten)]
    goal: Goal,
    tasks: Vec<Task>,
    comments: Vec<Comment>,
    /// The gardener's wakes, newest first.
    wakes: Vec<WakeRecord>,
}

#[derive(Serialize, TS)]
pub(crate) struct TaskDetail {
    #[serde(flatten)]
    task: Task,
    comments: Vec<Comment>,
    events: Vec<Event>,
    /// Newest first.
    runs: Vec<RunRecord>,
}

const EVENT_LIMITS: std::ops::RangeInclusive<i64> = 1..=1000;

#[derive(Deserialize)]
struct EventsQuery {
    #[serde(default)]
    after: i64,
    #[serde(default = "default_event_limit")]
    limit: i64,
}

fn default_event_limit() -> i64 {
    200
}

async fn create_goal(State(store): State<Store>, Body(new): Body<NewGoal>) -> Created<Goal> {
    let goal = store.create_goal(&Actor::Operator, new).await?;
    Ok((StatusCode::CREATED, Json(goal)))
}

async fn goals(State(store): State<Store>) -> Reply<Vec<GoalSummary>> {
    Ok(Json(store.goals().await?))
}

async fn goal(State(store): State<Store>, Path(id): Path<GoalId>) -> Reply<GoalDetail> {
    let goal = store.goal(id).await?;
    let tasks = store.goal_tasks(id).await?;
    let comments = store.comments(ItemRef::Goal(id)).await?;
    let wakes = store.goal_wakes(id).await?;
    Ok(Json(GoalDetail {
        goal,
        tasks,
        comments,
        wakes,
    }))
}

async fn goal_command(
    State(store): State<Store>,
    Path(id): Path<GoalId>,
    Body(cmd): Body<GoalCommand>,
) -> Reply<Goal> {
    Ok(Json(
        store.apply_goal_command(&Actor::Operator, id, cmd).await?,
    ))
}

async fn goal_comment(
    State(store): State<Store>,
    Path(id): Path<GoalId>,
    Body(new): Body<NewComment>,
) -> Created<Comment> {
    let comment = store
        .add_comment(&Actor::Operator, ItemRef::Goal(id), new.body)
        .await?;
    Ok((StatusCode::CREATED, Json(comment)))
}

async fn create_task(State(store): State<Store>, Body(new): Body<NewTask>) -> Created<Task> {
    let task = store.create_task(&Actor::Operator, new).await?;
    Ok((StatusCode::CREATED, Json(task)))
}

async fn task(State(store): State<Store>, Path(id): Path<TaskId>) -> Reply<TaskDetail> {
    let task = store.task(id).await?;
    let comments = store.comments(ItemRef::Task(id)).await?;
    let events = store.item_events(ItemRef::Task(id)).await?;
    let runs = store.task_runs(id).await?;
    Ok(Json(TaskDetail {
        task,
        comments,
        events,
        runs,
    }))
}

async fn task_command(
    State(store): State<Store>,
    Path(id): Path<TaskId>,
    Body(cmd): Body<TaskCommand>,
) -> Reply<Task> {
    Ok(Json(
        store.apply_task_command(&Actor::Operator, id, cmd).await?,
    ))
}

async fn task_comment(
    State(store): State<Store>,
    Path(id): Path<TaskId>,
    Body(new): Body<NewComment>,
) -> Created<Comment> {
    let comment = store
        .add_comment(&Actor::Operator, ItemRef::Task(id), new.body)
        .await?;
    Ok((StatusCode::CREATED, Json(comment)))
}

async fn ready(State(store): State<Store>) -> Reply<Vec<Task>> {
    Ok(Json(store.ready().await?))
}

async fn inbox(State(store): State<Store>) -> Reply<Vec<InboxItem>> {
    Ok(Json(store.inbox().await?))
}

/// A run's log lines after `after`, as Trellis printed them. Every line is
/// untrusted agent output: the UI shows it as text.
async fn run_lines(
    State(store): State<Store>,
    Path(run): Path<String>,
    Query(query): Query<EventsQuery>,
) -> Reply<Vec<RunLine>> {
    check_limit(query.limit)?;
    Ok(Json(
        store
            .run_lines(&RunId(run), query.after, query.limit)
            .await?,
    ))
}

fn check_limit(limit: i64) -> Result<(), ApiError> {
    if EVENT_LIMITS.contains(&limit) {
        return Ok(());
    }
    Err(ApiError::BadRequest(format!(
        "limit must be between {} and {}, got {limit}",
        EVENT_LIMITS.start(),
        EVENT_LIMITS.end(),
    )))
}

async fn events(State(store): State<Store>, Query(query): Query<EventsQuery>) -> Reply<Vec<Event>> {
    check_limit(query.limit)?;
    Ok(Json(store.events_after(query.after, query.limit).await?))
}

#[derive(Deserialize)]
struct StreamQuery {
    after: Option<i64>,
}

const STREAM_PAGE: i64 = 100;

/// Sends every event after a starting seq, then each new one as it commits.
/// The start is `Last-Event-ID`, which a browser sends when it reconnects,
/// then `?after=`, then the latest event, so a fresh client gets only news.
async fn stream(
    State(store): State<Store>,
    headers: HeaderMap,
    Query(query): Query<StreamQuery>,
) -> Result<Sse<impl Stream<Item = Result<sse::Event, axum::Error>>>, ApiError> {
    // Subscribe before reading the start, so a commit in between still wakes
    // the stream.
    let committed = store.subscribe();
    let last_event_id = headers
        .get("last-event-id")
        .map(|value| {
            value
                .to_str()
                .ok()
                .and_then(|text| text.parse().ok())
                .ok_or_else(|| ApiError::BadRequest("Last-Event-ID must be an event seq".into()))
        })
        .transpose()?;
    let after = match last_event_id.or(query.after) {
        Some(seq) => seq,
        None => store.last_seq().await?,
    };
    let feed = Feed {
        store,
        committed,
        after,
        pending: Vec::new().into_iter(),
    };
    let events = stream::unfold(feed, |mut feed| async move {
        loop {
            if let Some(event) = feed.pending.next() {
                feed.after = event.seq;
                let message = sse::Event::default()
                    .id(event.seq.to_string())
                    .json_data(&event);
                return Some((message, feed));
            }
            feed.committed.borrow_and_update();
            match feed.store.events_after(feed.after, STREAM_PAGE).await {
                Ok(events) if events.is_empty() => feed.committed.changed().await.ok()?,
                Ok(events) => feed.pending = events.into_iter(),
                Err(error) => {
                    tracing::error!(%error, "event stream read failed");
                    return None;
                }
            }
        }
    });
    Ok(Sse::new(events).keep_alive(KeepAlive::new().interval(Duration::from_secs(15))))
}

struct Feed {
    store: Store,
    committed: watch::Receiver<()>,
    after: i64,
    pending: std::vec::IntoIter<Event>,
}

async fn no_route() -> ApiError {
    ApiError::NoRoute
}
