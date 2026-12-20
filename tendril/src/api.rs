use axum::extract::rejection::{JsonRejection, PathRejection, QueryRejection};
use axum::extract::{FromRequest, FromRequestParts, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};

use crate::domain::{
    Actor, Comment, Event, Goal, GoalCommand, GoalId, ItemRef, NewGoal, NewTask, Task, TaskCommand,
    TaskId,
};
use crate::store::{Store, StoreError};

pub fn router(store: Store) -> Router {
    Router::new()
        .route("/api/goals", post(create_goal).get(goals))
        .route("/api/goals/{id}", get(goal))
        .route("/api/goals/{id}/commands", post(goal_command))
        .route("/api/goals/{id}/comments", post(goal_comment))
        .route("/api/tasks", post(create_task))
        .route("/api/tasks/{id}", get(task))
        .route("/api/tasks/{id}/commands", post(task_command))
        .route("/api/tasks/{id}/comments", post(task_comment))
        .route("/api/ready", get(ready))
        .route("/api/events", get(events))
        .with_state(store)
}

#[derive(Debug, thiserror::Error)]
pub enum ApiError {
    #[error("{0}")]
    BadRequest(String),
    #[error(transparent)]
    Store(#[from] StoreError),
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        use StoreError as S;
        let status = match &self {
            ApiError::BadRequest(_)
            | ApiError::Store(S::UnknownReference(_) | S::ForeignBlocker { .. }) => {
                StatusCode::BAD_REQUEST
            }
            ApiError::Store(S::NotFound(_)) => StatusCode::NOT_FOUND,
            ApiError::Store(S::Transition(_) | S::NotReady(_) | S::GoalClosed(_)) => {
                StatusCode::CONFLICT
            }
            ApiError::Store(S::Db(_) | S::Migrate(_)) => StatusCode::INTERNAL_SERVER_ERROR,
        };
        let message = if status.is_server_error() {
            tracing::error!(error = %self, "request failed");
            "internal error".to_owned()
        } else {
            self.to_string()
        };
        (status, Json(serde_json::json!({ "error": message }))).into_response()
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

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct NewComment {
    body: String,
}

#[derive(Serialize)]
struct GoalDetail {
    #[serde(flatten)]
    goal: Goal,
    tasks: Vec<Task>,
    comments: Vec<Comment>,
}

#[derive(Serialize)]
struct TaskDetail {
    #[serde(flatten)]
    task: Task,
    comments: Vec<Comment>,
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

async fn goals(State(store): State<Store>) -> Reply<Vec<Goal>> {
    Ok(Json(store.goals().await?))
}

async fn goal(State(store): State<Store>, Path(id): Path<GoalId>) -> Reply<GoalDetail> {
    let goal = store.goal(id).await?;
    let tasks = store.goal_tasks(id).await?;
    let comments = store.comments(ItemRef::Goal(id)).await?;
    Ok(Json(GoalDetail {
        goal,
        tasks,
        comments,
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
    Ok(Json(TaskDetail { task, comments }))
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

async fn events(State(store): State<Store>, Query(query): Query<EventsQuery>) -> Reply<Vec<Event>> {
    if !EVENT_LIMITS.contains(&query.limit) {
        return Err(ApiError::BadRequest(format!(
            "limit must be between {} and {}, got {}",
            EVENT_LIMITS.start(),
            EVENT_LIMITS.end(),
            query.limit
        )));
    }
    Ok(Json(store.events_after(query.after, query.limit).await?))
}
