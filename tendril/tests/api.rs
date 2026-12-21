use std::time::Duration;

use axum::Router;
use axum::body::Body;
use axum::http::{HeaderMap, Method, Request, StatusCode, header};
use http_body_util::BodyExt;
use serde_json::{Value, json};
use tempfile::TempDir;
use tower::ServiceExt;

use tendril::api::{self, AllowedLogins};
use tendril::store::Store;

const OPERATOR: &str = "operator@example.com";

struct App {
    router: Router,
    _dir: TempDir,
}

impl App {
    async fn new() -> App {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::open(&dir.path().join("tendril.db")).await.unwrap();
        App {
            router: api::router(store, AllowedLogins::new([OPERATOR.to_owned()]).unwrap()),
            _dir: dir,
        }
    }

    async fn send(&self, method: Method, uri: &str, body: Option<String>) -> (StatusCode, Value) {
        let request = Request::builder()
            .method(method)
            .uri(uri)
            .header("tailscale-user-login", OPERATOR);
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

    async fn raw(&self, uri: &str) -> (StatusCode, HeaderMap, Vec<u8>) {
        self.raw_as(uri, Some(OPERATOR)).await
    }

    async fn raw_as(&self, uri: &str, login: Option<&str>) -> (StatusCode, HeaderMap, Vec<u8>) {
        let mut request = Request::get(uri);
        if let Some(login) = login {
            request = request.header("tailscale-user-login", login);
        }
        let request = request.body(Body::empty()).unwrap();
        let response = self.router.clone().oneshot(request).await.unwrap();
        let (parts, body) = response.into_parts();
        let bytes = body.collect().await.unwrap().to_bytes();
        (parts.status, parts.headers, bytes.to_vec())
    }

    async fn stream(&self, uri: &str, last_event_id: Option<&str>) -> (StatusCode, EventStream) {
        let mut request = Request::get(uri).header("tailscale-user-login", OPERATOR);
        if let Some(id) = last_event_id {
            request = request.header("last-event-id", id);
        }
        let request = request.body(Body::empty()).unwrap();
        let response = self.router.clone().oneshot(request).await.unwrap();
        let status = response.status();
        let stream = EventStream {
            body: response.into_body(),
            buffer: String::new(),
        };
        (status, stream)
    }

    async fn comment(&self, item: &str, body: &str) {
        let kind = if item.starts_with('G') {
            "goals"
        } else {
            "tasks"
        };
        let uri = format!("/api/{kind}/{item}/comments");
        let (status, reply) = self.post(&uri, json!({ "body": body })).await;
        assert_eq!(status, StatusCode::CREATED, "{reply}");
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

struct EventStream {
    body: Body,
    buffer: String,
}

impl EventStream {
    /// The next message's `id` field and parsed `data` field.
    async fn next(&mut self) -> (i64, Value) {
        loop {
            if let Some(end) = self.buffer.find("\n\n") {
                let message: String = self.buffer.drain(..end + 2).collect();
                let field = |name: &str| {
                    message
                        .lines()
                        .find_map(|line| line.strip_prefix(name))
                        .map(str::trim_start)
                };
                if let (Some(id), Some(data)) = (field("id:"), field("data:")) {
                    return (id.parse().unwrap(), serde_json::from_str(data).unwrap());
                }
                continue;
            }
            let frame = tokio::time::timeout(Duration::from_secs(5), self.body.frame())
                .await
                .expect("no stream message within 5 s")
                .expect("stream ended")
                .unwrap();
            if let Ok(bytes) = frame.into_data() {
                self.buffer.push_str(std::str::from_utf8(&bytes).unwrap());
            }
        }
    }
}

/// Runs `write` once `read` has had time to drain the stream and wait for the
/// next commit, so `read` sees the write only if the commit wakes the stream.
async fn while_waiting<T>(read: impl Future<Output = T>, write: impl Future<Output = ()>) -> T {
    let (value, ()) = tokio::join!(read, async {
        tokio::time::sleep(Duration::from_millis(100)).await;
        write.await;
    });
    value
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

#[tokio::test]
async fn the_goal_list_counts_each_goals_tasks_by_state() {
    let app = App::new().await;
    let busy = app.create_goal().await;
    let t1 = app.create_task(&busy, json!({})).await;
    app.create_task(&busy, json!({ "blocked_by": [t1] })).await;
    app.create_task(&busy, json!({ "proposed": true })).await;
    app.command(&t1, claim("sprout-1")).await;
    let idle = app.create_goal().await;

    let (status, goals) = app.get("/api/goals").await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(ids(&goals), [busy, idle]);
    assert_eq!(goals[0]["title"], "Ship the tracker");
    assert_eq!(goals[0]["state"], json!({ "kind": "Active" }));
    assert_eq!(
        goals[0]["task_counts"],
        json!({ "Open": 1, "Proposed": 1, "Running": 1 })
    );
    assert_eq!(goals[1]["task_counts"], json!({}));
}

#[tokio::test]
async fn the_inbox_holds_what_needs_the_operator_newest_change_first() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let mut running = Vec::new();
    for i in 0..5 {
        let task = app.create_task(&goal, json!({})).await;
        assert_eq!(
            app.command(&task, claim(&format!("sprout-{i}"))).await,
            StatusCode::OK
        );
        running.push(task);
    }
    let [failed, question, for_gardener, review, done] = &running[..] else {
        unreachable!()
    };
    app.create_task(&goal, json!({})).await;
    let commands = [
        (failed, json!({ "kind": "Fail", "reason": "tests broke" })),
        (
            question,
            json!({ "kind": "Ask", "on": "Operator", "question": "Which repo?" }),
        ),
        (
            for_gardener,
            json!({ "kind": "Ask", "on": "Gardener", "question": "Why?" }),
        ),
        (
            review,
            json!({ "kind": "SubmitForReview", "branch": "fix", "pr": null }),
        ),
        (done, json!({ "kind": "Finish", "outcome": "merged" })),
    ];
    for (task, cmd) in commands {
        assert_eq!(app.command(task, cmd).await, StatusCode::OK);
    }

    let (status, inbox) = app.get("/api/inbox").await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(ids(&inbox), [review, question, failed].map(String::as_str));
    for item in inbox.as_array().unwrap() {
        assert_eq!(item["goal"], goal.as_str());
        assert_eq!(item["goal_title"], "Ship the tracker");
        assert!(item["changed_at"].is_string(), "{item}");
    }
    assert_eq!(inbox[1]["state"]["question"], "Which repo?");
}

#[tokio::test]
async fn a_task_lists_its_own_events_in_order() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let task = app.create_task(&goal, json!({})).await;
    let other = app.create_task(&goal, json!({})).await;
    app.command(&task, claim("sprout-1")).await;
    app.comment(&other, "Not this one.").await;
    app.comment(&task, "Halfway.").await;

    let (_, detail) = app.get(&format!("/api/tasks/{task}")).await;
    let events = detail["events"].as_array().unwrap();
    let kinds: Vec<_> = events.iter().map(|e| e["kind"].as_str().unwrap()).collect();
    assert_eq!(kinds, ["Created", "Claim", "Commented"]);
    assert!(events.iter().all(|e| e["item"] == task.as_str()));
}

#[tokio::test]
async fn the_stream_replays_after_a_start_then_sends_new_events() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let task = app.create_task(&goal, json!({})).await;
    let events = app.events_after(0).await;
    let [goal_created, task_created] = [0, 1].map(|i| events[i]["seq"].as_i64().unwrap());

    let (status, mut stream) = app.stream("/api/stream?after=0", None).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(stream.next().await.0, goal_created);
    let (id, event) = stream.next().await;
    assert_eq!(id, task_created);
    assert_eq!(event["seq"], task_created);
    assert_eq!(
        (&event["item"], &event["kind"]),
        (&json!(task), &json!("Created"))
    );

    let claimed = async {
        assert_eq!(app.command(&task, claim("sprout-1")).await, StatusCode::OK);
    };
    let (id, event) = while_waiting(stream.next(), claimed).await;
    assert!(id > task_created);
    assert_eq!(event["kind"], "Claim");
    assert_eq!(event["data"]["kind"], "Running");

    let reconnect = goal_created.to_string();
    let (_, mut resumed) = app.stream("/api/stream?after=0", Some(&reconnect)).await;
    assert_eq!(resumed.next().await.0, task_created);
}

#[tokio::test]
async fn the_stream_starts_from_now_when_given_no_start() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let (_, mut stream) = app.stream("/api/stream", None).await;

    let (_, event) = while_waiting(stream.next(), app.comment(&goal, "Start here.")).await;
    assert_eq!(
        (&event["item"], &event["kind"]),
        (&json!(goal), &json!("Commented"))
    );
}

#[tokio::test]
async fn a_stream_that_falls_behind_catches_up_in_order_then_stays_live() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let (_, mut stream) = app.stream("/api/stream", None).await;
    let start = app.last_seq().await;
    for i in 0..250 {
        app.comment(&goal, &format!("note {i}")).await;
    }

    let mut seqs = Vec::new();
    for _ in 0..250 {
        seqs.push(stream.next().await.0);
    }
    assert_eq!(seqs, (start + 1..=start + 250).collect::<Vec<_>>());

    let (id, _) = while_waiting(stream.next(), app.comment(&goal, "live")).await;
    assert_eq!(id, start + 251);
}

#[tokio::test]
async fn a_bad_last_event_id_is_a_bad_request() {
    let app = App::new().await;
    let (status, _) = app.stream("/api/stream", Some("seven")).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
}

#[tokio::test]
async fn other_paths_serve_the_ui_and_unknown_api_paths_are_json_404s() {
    let app = App::new().await;
    for path in ["/", "/goals/G-1", "/tasks/T-9"] {
        let (status, headers, body) = app.raw(path).await;
        assert_eq!(status, StatusCode::OK, "{path}");
        let content_type = headers[header::CONTENT_TYPE].to_str().unwrap();
        assert!(
            content_type.starts_with("text/html"),
            "{path}: {content_type}"
        );
        assert!(
            String::from_utf8(body).unwrap().contains("<title>"),
            "{path}"
        );
    }
    for path in ["/api", "/api/nope", "/api/goals/G-1/nope"] {
        let (status, body) = app.get(path).await;
        assert_eq!(status, StatusCode::NOT_FOUND, "{path}");
        assert!(body["error"].is_string(), "{path}: {body}");
    }
}

#[tokio::test]
async fn only_an_allowed_login_reaches_the_api_and_the_ui() {
    let app = App::new().await;
    for uri in ["/api/goals", "/", "/goals/G-1"] {
        let (status, _, _) = app.raw_as(uri, Some(OPERATOR)).await;
        assert_eq!(status, StatusCode::OK, "{uri} as the operator");

        for login in [Some("intruder@example.com"), None] {
            let (status, headers, body) = app.raw_as(uri, login).await;
            assert_eq!(status, StatusCode::FORBIDDEN, "{uri} as {login:?}");
            assert_eq!(headers[header::CONTENT_TYPE], "application/json");
            let body: Value = serde_json::from_slice(&body).unwrap();
            assert!(body["error"].is_string(), "{body}");
        }
    }
}

#[tokio::test]
async fn a_refused_request_changes_nothing() {
    let app = App::new().await;
    let request = Request::post("/api/goals")
        .header("tailscale-user-login", "intruder@example.com")
        .header("content-type", "application/json")
        .body(Body::from(
            json!({"title": "t", "charter": "c", "gardener_profile": "gardener"}).to_string(),
        ))
        .unwrap();
    let response = app.router.clone().oneshot(request).await.unwrap();
    assert_eq!(response.status(), StatusCode::FORBIDDEN);
    let (_, goals) = app.get("/api/goals").await;
    assert_eq!(goals, json!([]));
}

#[tokio::test]
async fn an_agent_runs_one_task_at_a_time() {
    let app = App::new().await;
    let goal = app.create_goal().await;
    let t1 = app.create_task(&goal, json!({})).await;
    let t2 = app.create_task(&goal, json!({})).await;
    let claim = |run: &str| json!({"kind": "Claim", "agent": "sprout-1", "run": run});
    assert_eq!(app.command(&t1, claim("r1")).await, StatusCode::OK);
    let (status, reply) = app
        .post(&format!("/api/tasks/{t2}/commands"), claim("r2"))
        .await;
    assert_eq!(status, StatusCode::CONFLICT, "{reply}");
    assert_eq!(app.task_state(&t2).await, "Open");

    assert_eq!(
        app.command(&t1, json!({"kind": "Finish", "outcome": "ok"}))
            .await,
        StatusCode::OK
    );
    assert_eq!(app.command(&t2, claim("r2")).await, StatusCode::OK);
}

/// A page on another site can make the browser send a form post, with the
/// operator's Tailscale login added on the way in. A form cannot send
/// application/json without a CORS preflight, which Tendril never answers,
/// so refusing every other body is what stops it.
#[tokio::test]
async fn a_write_without_a_json_body_is_refused() {
    let app = App::new().await;
    for content_type in [
        "text/plain",
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
    ] {
        let request = Request::post("/api/goals")
            .header("tailscale-user-login", OPERATOR)
            .header("content-type", content_type)
            .body(Body::from(
                json!({"title": "t", "charter": "c", "gardener_profile": "gardener"}).to_string(),
            ))
            .unwrap();
        let response = app.router.clone().oneshot(request).await.unwrap();
        assert!(response.status().is_client_error(), "{content_type}");
    }
    let (_, goals) = app.get("/api/goals").await;
    assert_eq!(goals, json!([]));
}
