use axum::Router;
use axum::body::Body;
use axum::http::{Method, Request, StatusCode};
use http_body_util::BodyExt;
use serde_json::{Value, json};
use tempfile::TempDir;
use tower::ServiceExt;

use tendril::api;
use tendril::store::Store;

struct App {
    router: Router,
    _dir: TempDir,
}

impl App {
    async fn new() -> App {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::open(&dir.path().join("tendril.db")).await.unwrap();
        App {
            router: api::router(store),
            _dir: dir,
        }
    }

    async fn send(&self, method: Method, uri: &str, body: Option<String>) -> (StatusCode, Value) {
        let request = Request::builder().method(method).uri(uri);
        let request = match body {
            Some(body) => request
                .header("content-type", "application/json")
                .body(Body::from(body)),
            None => request.body(Body::empty()),
        }
        .unwrap();
        let response = self.router.clone().oneshot(request).await.unwrap();
        let status = response.status();
        let bytes = response.into_body().collect().await.unwrap().to_bytes();
        (status, serde_json::from_slice(&bytes).unwrap())
    }

    async fn get(&self, uri: &str) -> (StatusCode, Value) {
        self.send(Method::GET, uri, None).await
    }

    async fn post(&self, uri: &str, body: Value) -> (StatusCode, Value) {
        self.send(Method::POST, uri, Some(body.to_string())).await
    }

    async fn create_goal(&self) -> String {
        let (status, goal) = self
            .post(
                "/api/goals",
                json!({
                    "title": "Ship the tracker",
                    "charter": "The tracker core passes its tests.",
                    "gardener_profile": "gardener",
                }),
            )
            .await;
        assert_eq!(status, StatusCode::CREATED, "{goal}");
        goal["id"].as_str().unwrap().to_owned()
    }

    async fn create_task(&self, goal: &str, fields: Value) -> String {
        let mut body = task_body(goal);
        body.as_object_mut()
            .unwrap()
            .extend(fields.as_object().unwrap().clone());
        let (status, task) = self.post("/api/tasks", body).await;
        assert_eq!(status, StatusCode::CREATED, "{task}");
        task["id"].as_str().unwrap().to_owned()
    }

    async fn command(&self, task: &str, cmd: Value) -> StatusCode {
        self.post(&format!("/api/tasks/{task}/commands"), cmd)
            .await
            .0
    }

    async fn task_state(&self, task: &str) -> String {
        let (status, task) = self.get(&format!("/api/tasks/{task}")).await;
        assert_eq!(status, StatusCode::OK);
        task["state"]["kind"].as_str().unwrap().to_owned()
    }

    async fn ready(&self) -> Vec<String> {
        let (status, tasks) = self.get("/api/ready").await;
        assert_eq!(status, StatusCode::OK);
        ids(&tasks)
    }

    async fn events_after(&self, seq: i64) -> Vec<Value> {
        let (status, events) = self.get(&format!("/api/events?after={seq}")).await;
        assert_eq!(status, StatusCode::OK);
        events.as_array().unwrap().clone()
    }

    async fn last_seq(&self) -> i64 {
        let events = self.events_after(0).await;
        events.last().map_or(0, |e| e["seq"].as_i64().unwrap())
    }
}

fn task_body(goal: &str) -> Value {
    json!({ "goal": goal, "title": "A task", "brief": "Do the thing.", "profile": "sprout" })
}

fn ids(items: &Value) -> Vec<String> {
    items
        .as_array()
        .unwrap()
        .iter()
        .map(|item| item["id"].as_str().unwrap().to_owned())
        .collect()
}

fn claim(agent: &str) -> Value {
    json!({ "kind": "Claim", "agent": agent, "run": format!("run-{agent}") })
}

#[tokio::test]
async fn ready_set_follows_blockers_through_a_goal() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let t1 = app.create_task(&goal, json!({})).await;
    let t2 = app.create_task(&goal, json!({ "blocked_by": [t1] })).await;
    let t3 = app.create_task(&goal, json!({ "blocked_by": [t1] })).await;

    assert_eq!(app.ready().await, [t1.as_str()]);

    assert_eq!(app.command(&t1, claim("sprout-1")).await, StatusCode::OK);
    assert_eq!(app.ready().await, Vec::<String>::new());
    assert_eq!(
        app.command(&t2, claim("sprout-2")).await,
        StatusCode::CONFLICT
    );

    let finish = json!({ "kind": "Finish", "outcome": "merged" });
    assert_eq!(app.command(&t1, finish).await, StatusCode::OK);
    assert_eq!(app.ready().await, [t2.as_str(), t3.as_str()]);

    let (status, detail) = app.get(&format!("/api/goals/{goal}")).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(ids(&detail["tasks"]), [t1, t2, t3]);
    assert_eq!(detail["tasks"][1]["blocked_by"], json!(["T-1"]));
}

#[tokio::test]
async fn tasks_are_ready_only_while_their_goal_is_active() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let task = app.create_task(&goal, json!({})).await;
    let other_goal = app.create_goal().await;
    let other = app.create_task(&other_goal, json!({})).await;
    let commands = format!("/api/goals/{goal}/commands");

    app.post(&commands, json!({ "kind": "Pause" })).await;
    assert_eq!(app.ready().await, [other.as_str()]);
    assert_eq!(
        app.command(&task, claim("sprout-1")).await,
        StatusCode::CONFLICT
    );

    app.post(&commands, json!({ "kind": "Resume" })).await;
    assert_eq!(app.ready().await, [task.as_str(), other.as_str()]);

    app.post(
        &commands,
        json!({ "kind": "Close", "outcome": "Abandoned" }),
    )
    .await;
    assert_eq!(app.ready().await, [other.as_str()]);
}

#[tokio::test]
async fn a_closed_goal_takes_no_new_tasks_and_a_paused_goal_does() {
    let app = App::new().await;
    let closed = app.create_goal().await;
    let kept = app.create_task(&closed, json!({})).await;
    app.post(
        &format!("/api/goals/{closed}/commands"),
        json!({ "kind": "Close", "outcome": "Achieved" }),
    )
    .await;
    let seq = app.last_seq().await;

    let (status, body) = app.post("/api/tasks", task_body(&closed)).await;
    assert_eq!(status, StatusCode::CONFLICT, "{body}");
    assert_eq!(app.events_after(seq).await, Vec::<Value>::new());
    let (_, detail) = app.get(&format!("/api/goals/{closed}")).await;
    assert_eq!(ids(&detail["tasks"]), [kept.as_str()]);
    assert_eq!(app.task_state(&kept).await, "Open");

    let paused = app.create_goal().await;
    app.post(
        &format!("/api/goals/{paused}/commands"),
        json!({ "kind": "Pause" }),
    )
    .await;
    let task = app.create_task(&paused, json!({})).await;
    assert_eq!(app.task_state(&task).await, "Open");
    assert_eq!(app.ready().await, Vec::<String>::new());
}

#[tokio::test]
async fn a_closed_goal_accepts_no_proposed_task() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let task = app.create_task(&goal, json!({ "proposed": true })).await;
    app.post(
        &format!("/api/goals/{goal}/commands"),
        json!({ "kind": "Close", "outcome": "Abandoned" }),
    )
    .await;
    let seq = app.last_seq().await;

    assert_eq!(
        app.command(&task, json!({ "kind": "Accept" })).await,
        StatusCode::CONFLICT
    );
    assert_eq!(app.events_after(seq).await, Vec::<Value>::new());
    assert_eq!(app.task_state(&task).await, "Proposed");
}

#[tokio::test]
async fn a_blocker_from_another_goal_is_a_bad_request() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let other_goal = app.create_goal().await;
    let foreign = app.create_task(&other_goal, json!({})).await;
    let seq = app.last_seq().await;

    let mut body = task_body(&goal);
    body["blocked_by"] = json!([foreign]);
    let (status, body) = app.post("/api/tasks", body).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{body}");
    assert_eq!(app.events_after(seq).await, Vec::<Value>::new());
    let (_, detail) = app.get(&format!("/api/goals/{goal}")).await;
    assert_eq!(ids(&detail["tasks"]), Vec::<String>::new());
}

#[tokio::test]
async fn only_one_of_two_concurrent_claims_wins() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let task = app.create_task(&goal, json!({})).await;

    let (a, b) = tokio::join!(
        app.command(&task, claim("sprout-a")),
        app.command(&task, claim("sprout-b"))
    );
    let mut statuses = [a, b];
    statuses.sort();
    assert_eq!(statuses, [StatusCode::OK, StatusCode::CONFLICT]);

    assert_eq!(
        app.command(&task, claim("sprout-c")).await,
        StatusCode::CONFLICT
    );
    let claims = app
        .events_after(0)
        .await
        .into_iter()
        .filter(|e| e["kind"] == "Claim")
        .count();
    assert_eq!(claims, 1);
}

#[tokio::test]
async fn invalid_transition_is_a_conflict_and_appends_no_event() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let task = app.create_task(&goal, json!({})).await;
    let seq = app.last_seq().await;

    let finish = json!({ "kind": "Finish", "outcome": "skipped the work" });
    assert_eq!(app.command(&task, finish).await, StatusCode::CONFLICT);

    assert_eq!(app.events_after(seq).await, Vec::<Value>::new());
    assert_eq!(app.task_state(&task).await, "Open");
}

#[tokio::test]
async fn proposed_task_is_not_ready_until_accepted() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let task = app.create_task(&goal, json!({ "proposed": true })).await;

    assert_eq!(app.task_state(&task).await, "Proposed");
    assert_eq!(app.ready().await, Vec::<String>::new());
    assert_eq!(
        app.command(&task, claim("sprout-1")).await,
        StatusCode::CONFLICT
    );

    assert_eq!(
        app.command(&task, json!({ "kind": "Accept" })).await,
        StatusCode::OK
    );
    assert_eq!(app.ready().await, [task]);
}

#[tokio::test]
async fn events_after_a_seq_are_only_the_later_events_in_order() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let task = app.create_task(&goal, json!({})).await;
    let goal_created = app.events_after(0).await[0]["seq"].as_i64().unwrap();
    let (status, _) = app
        .post(
            &format!("/api/tasks/{task}/comments"),
            json!({ "body": "On it." }),
        )
        .await;
    assert_eq!(status, StatusCode::CREATED);

    let events = app.events_after(goal_created).await;
    let summary: Vec<_> = events
        .iter()
        .map(|e| (e["item"].as_str().unwrap(), e["kind"].as_str().unwrap()))
        .collect();
    assert_eq!(
        summary,
        [(task.as_str(), "Created"), (task.as_str(), "Commented")]
    );
    let seqs: Vec<i64> = events.iter().map(|e| e["seq"].as_i64().unwrap()).collect();
    assert!(seqs[0] > goal_created && seqs[1] > seqs[0], "{seqs:?}");
    assert!(events.iter().all(|e| e["actor"] == "operator"));
}

#[tokio::test]
async fn the_event_feed_is_paged_by_limit_in_seq_order() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    for i in 0..204 {
        let comments = format!("/api/goals/{goal}/comments");
        let (status, _) = app
            .post(&comments, json!({ "body": format!("note {i}") }))
            .await;
        assert_eq!(status, StatusCode::CREATED);
    }
    let seqs = |events: &Value| -> Vec<i64> {
        let events = events.as_array().unwrap();
        events.iter().map(|e| e["seq"].as_i64().unwrap()).collect()
    };

    let (status, first) = app.get("/api/events").await;
    assert_eq!(status, StatusCode::OK);
    let first = seqs(&first);
    assert_eq!(first.len(), 200);
    assert!(first.is_sorted() && first[0] > 0, "{first:?}");

    let (_, rest) = app
        .get(&format!("/api/events?after={}&limit=1000", first[199]))
        .await;
    let rest = seqs(&rest);
    assert_eq!(rest.len(), 5);
    assert!(rest.is_sorted() && rest[0] > first[199], "{rest:?}");

    let (_, page) = app
        .get(&format!("/api/events?after={}&limit=2", first[9]))
        .await;
    assert_eq!(seqs(&page), first[10..12]);

    for limit in ["0", "1001", "-1", "x"] {
        let (status, body) = app.get(&format!("/api/events?limit={limit}")).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "limit={limit}: {body}");
    }
}

#[tokio::test]
async fn comments_are_listed_on_their_item_and_change_no_state() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let task = app.create_task(&goal, json!({})).await;

    let (status, _) = app
        .post(
            &format!("/api/goals/{goal}/comments"),
            json!({ "body": "Start with the schema." }),
        )
        .await;
    assert_eq!(status, StatusCode::CREATED);
    let (status, _) = app
        .post(
            &format!("/api/tasks/{task}/comments"),
            json!({ "body": "Use WAL." }),
        )
        .await;
    assert_eq!(status, StatusCode::CREATED);

    let (_, goal_detail) = app.get(&format!("/api/goals/{goal}")).await;
    let (_, task_detail) = app.get(&format!("/api/tasks/{task}")).await;
    assert_eq!(goal_detail["comments"][0]["body"], "Start with the schema.");
    assert_eq!(goal_detail["comments"].as_array().unwrap().len(), 1);
    assert_eq!(task_detail["comments"][0]["body"], "Use WAL.");
    assert_eq!(task_detail["comments"][0]["actor"], "operator");
    assert_eq!(task_detail["state"]["kind"], "Open");
}

#[tokio::test]
async fn an_answer_reopens_the_task_and_is_saved_as_a_comment() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let task = app.create_task(&goal, json!({})).await;
    app.command(&task, claim("sprout-1")).await;
    let ask = json!({ "kind": "Ask", "on": "Operator", "question": "Which repo?" });
    assert_eq!(app.command(&task, ask).await, StatusCode::OK);
    let seq = app.last_seq().await;

    for bad in [
        json!({ "kind": "Answer" }),
        json!({ "kind": "Answer", "answer": "" }),
        json!({ "kind": "Answer", "answer": " \n\t" }),
    ] {
        assert_eq!(app.command(&task, bad).await, StatusCode::BAD_REQUEST);
    }
    assert_eq!(app.task_state(&task).await, "Waiting");

    let answer = json!({ "kind": "Answer", "answer": "Use tendril." });
    assert_eq!(app.command(&task, answer).await, StatusCode::OK);

    let (_, detail) = app.get(&format!("/api/tasks/{task}")).await;
    assert_eq!(detail["state"]["kind"], "Open");
    let comments = detail["comments"].as_array().unwrap();
    assert_eq!(comments.len(), 1);
    assert_eq!(comments[0]["body"], "Use tendril.");
    assert_eq!(comments[0]["actor"], "operator");
    let kinds: Vec<_> = app
        .events_after(seq)
        .await
        .iter()
        .map(|e| (e["item"].as_str().unwrap().to_owned(), e["kind"].clone()))
        .collect();
    assert_eq!(
        kinds,
        [
            (task.clone(), json!("Answer")),
            (task.clone(), json!("Commented"))
        ]
    );
}

#[tokio::test]
async fn goal_commands_move_the_goal_through_its_states() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let commands = format!("/api/goals/{goal}/commands");

    let (status, body) = app.post(&commands, json!({ "kind": "Pause" })).await;
    assert_eq!(
        (status, &body["state"]),
        (StatusCode::OK, &json!({ "kind": "Paused" }))
    );
    let (status, _) = app.post(&commands, json!({ "kind": "Pause" })).await;
    assert_eq!(status, StatusCode::CONFLICT);

    let close = json!({ "kind": "Close", "outcome": "Achieved" });
    let (status, body) = app.post(&commands, close.clone()).await;
    assert_eq!(
        (status, &body["state"]),
        (
            StatusCode::OK,
            &json!({ "kind": "Closed", "outcome": "Achieved" })
        )
    );
    let (status, _) = app.post(&commands, close).await;
    assert_eq!(status, StatusCode::CONFLICT);
}

#[tokio::test]
async fn bad_requests_and_unknown_ids_get_their_status_codes() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let task = app.create_task(&goal, json!({})).await;
    let body_with = |extra: Value| {
        let mut body = task_body(&goal);
        body.as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        body
    };
    let mut goalless = body_with(json!({}));
    goalless.as_object_mut().unwrap().remove("goal");

    let cases = [
        (app.get("/api/tasks/T-999").await, StatusCode::NOT_FOUND),
        (app.get("/api/goals/G-999").await, StatusCode::NOT_FOUND),
        (app.get("/api/goals/12").await, StatusCode::BAD_REQUEST),
        (app.get("/api/goals/T-1").await, StatusCode::BAD_REQUEST),
        (
            app.get("/api/events?after=x").await,
            StatusCode::BAD_REQUEST,
        ),
        (
            app.post("/api/tasks", body_with(json!({ "profile": "Not A Name" })))
                .await,
            StatusCode::BAD_REQUEST,
        ),
        (
            app.post("/api/tasks", body_with(json!({ "blocked_by": ["T-999"] })))
                .await,
            StatusCode::BAD_REQUEST,
        ),
        (
            app.post("/api/tasks", body_with(json!({ "goal": "G-999" })))
                .await,
            StatusCode::BAD_REQUEST,
        ),
        (
            app.post("/api/tasks", goalless).await,
            StatusCode::BAD_REQUEST,
        ),
        (
            app.post("/api/tasks", body_with(json!({ "priority": 1 })))
                .await,
            StatusCode::BAD_REQUEST,
        ),
        (
            app.send(Method::POST, "/api/tasks", Some("{not json".to_owned()))
                .await,
            StatusCode::BAD_REQUEST,
        ),
        (
            app.post(
                &format!("/api/tasks/{task}/commands"),
                json!({ "kind": "Explode" }),
            )
            .await,
            StatusCode::BAD_REQUEST,
        ),
        (
            app.post("/api/tasks/T-999/commands", json!({ "kind": "Cancel" }))
                .await,
            StatusCode::NOT_FOUND,
        ),
        (
            app.post("/api/goals/G-999/comments", json!({ "body": "hi" }))
                .await,
            StatusCode::NOT_FOUND,
        ),
    ];
    for (i, ((status, body), expected)) in cases.into_iter().enumerate() {
        assert_eq!(status, expected, "case {i}: {body}");
        assert!(body["error"].is_string(), "case {i}: {body}");
    }
}
