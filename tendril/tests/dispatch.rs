//! The dispatcher against a fake Trellis host (tests/fixtures/fake-trellis-host)
//! and a real git remote in a temporary directory.

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

use tempfile::TempDir;

use tendril::dispatch::{Config, Dispatcher};
use tendril::domain::{
    Actor, AgentName, GoalId, ItemRef, NewGoal, NewTask, NonBlank, Party, RunId, RunStage, Task,
    TaskCommand, TaskId, TaskState,
};
use tendril::store::Store;
use tendril::trellis::Trellis;

const ANSWER: &str = r#"{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"REPORT"}],"stopReason":"STOP"}}"#;

/// A pi line that ends the run with `report` and stop reason `stop`.
fn answer(report: &str, stop: &str) -> String {
    ANSWER.replace("REPORT", report).replace("STOP", stop)
}

struct Host {
    dir: TempDir,
    store: Store,
    remote: PathBuf,
}

impl Host {
    async fn new() -> Host {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::open(&dir.path().join("tendril.db")).await.unwrap();
        let remote = dir.path().join("remote.git");
        git(
            dir.path(),
            &["init", "-q", "--bare", "-b", "main", "remote.git"],
        );
        let seed = dir.path().join("seed");
        git(dir.path(), &["init", "-q", "-b", "main", "seed"]);
        git(&seed, &["commit", "-q", "--allow-empty", "-m", "start"]);
        git(&seed, &["push", "-q", remote.to_str().unwrap(), "main"]);
        Host { dir, store, remote }
    }

    fn fake(&self) -> PathBuf {
        self.dir.path().join("fake")
    }

    /// Sets what each run does: a bash script with the task on stdin.
    fn on_run(&self, script: &str) {
        std::fs::create_dir_all(self.fake()).unwrap();
        let script = format!(
            "set -euo pipefail\nREMOTE={}\nwait_for() {{ until [[ -e \"$FAKE_DIR/$1\" ]]; do sleep 0.05; done; }}\n{script}",
            self.remote.display()
        );
        std::fs::write(self.fake().join("on-run"), script).unwrap();
    }

    fn touch(&self, file: &str) {
        std::fs::write(self.fake().join(file), "").unwrap();
    }

    fn read(&self, file: &str) -> String {
        std::fs::read_to_string(self.fake().join(file)).unwrap_or_default()
    }

    fn calls(&self, needle: &str) -> usize {
        self.read("argv").lines().filter(|l| *l == needle).count()
    }

    fn agents(&self) -> Vec<String> {
        let mut names: Vec<String> = std::fs::read_dir(self.fake().join("agents"))
            .map(|dir| {
                dir.map(|e| e.unwrap().file_name().into_string().unwrap())
                    .collect()
            })
            .unwrap_or_default();
        names.sort();
        names
    }

    fn dispatcher(&self, max_runs: usize) -> Dispatcher {
        let script =
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/fake-trellis-host");
        let trellis = Trellis::new(vec![
            OsString::from("env"),
            OsString::from(format!("FAKE_DIR={}", self.fake().display())),
            script.into(),
        ]);
        let mut repos = BTreeMap::new();
        repos.insert(
            "demo".to_owned().try_into().unwrap(),
            self.remote.display().to_string(),
        );
        let config = Config {
            principal: name("td"),
            repos,
            max_runs,
            poll: Duration::from_millis(50),
        };
        Dispatcher::new(self.store.clone(), trellis, config)
    }

    async fn task(&self, repo: Option<&str>) -> Task {
        let goals = self.store.goals().await.unwrap();
        let goal = match goals.first() {
            Some(summary) => summary.goal.id,
            None => {
                let new = NewGoal {
                    title: "Ship".into(),
                    charter: "Ship it.".into(),
                    gardener_profile: "gardener".to_owned().try_into().unwrap(),
                    schedule: None,
                };
                self.store
                    .create_goal(&Actor::Operator, new)
                    .await
                    .unwrap()
                    .id
            }
        };
        let new = NewTask {
            goal,
            title: "Add a flag".into(),
            brief: "Add --version.".into(),
            profile: "sprout".to_owned().try_into().unwrap(),
            repo: repo.map(|r| r.to_owned().try_into().unwrap()),
            blocked_by: vec![],
            discovered_from: None,
            proposed: false,
        };
        self.store.create_task(&Actor::Operator, new).await.unwrap()
    }

    /// Steps `dispatcher` until `done` holds for the task, for at most 10 s.
    async fn until(
        &self,
        dispatcher: &mut Dispatcher,
        id: TaskId,
        done: impl Fn(&Task, &[RunStage]) -> bool,
    ) -> Task {
        for _ in 0..200 {
            dispatcher.step().await.unwrap();
            let task = self.store.task(id).await.unwrap();
            let stages: Vec<RunStage> = self
                .store
                .task_runs(id)
                .await
                .unwrap()
                .into_iter()
                .map(|r| r.stage)
                .collect();
            if done(&task, &stages) {
                return task;
            }
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        panic!(
            "gave up waiting on {id}: {:?}\nargv:\n{}",
            self.store.task(id).await.unwrap().state,
            self.read("argv")
        );
    }

    async fn lines(&self, run: &str) -> Vec<(i64, String)> {
        self.store
            .run_lines(&RunId(run.into()), 0, 1000)
            .await
            .unwrap()
            .into_iter()
            .map(|l| (l.line, l.text))
            .collect()
    }
}

fn git(dir: &Path, args: &[&str]) {
    let status = Command::new("git")
        .current_dir(dir)
        .args(["-c", "user.name=t", "-c", "user.email=t@example.com"])
        .args(args)
        .status()
        .unwrap();
    assert!(status.success(), "git {args:?}");
}

fn name(text: &str) -> AgentName {
    text.to_owned().try_into().unwrap()
}

/// Clones the remote, and pushes the branch the prompt names.
const PUSH: &str = r#"
branch=$(grep -o 'td/g[0-9]*-t[0-9]*' | head -1)
git clone -q "$REMOTE" "$RUN_DIR/work"
cd "$RUN_DIR/work"
git checkout -q -b "$branch"
git -c user.name=s -c user.email=s@example.com commit -q --allow-empty -m work
git push -q origin "$branch"
"#;

fn settled(stages: &[RunStage]) -> bool {
    stages.first() == Some(&RunStage::Destroyed)
}

#[tokio::test]
async fn a_task_runs_from_open_to_review_on_the_branch_tendril_named() {
    let host = Host::new().await;
    host.on_run(&format!("{PUSH}\necho '{}'", answer("pushed it", "stop")));
    let task = host.task(Some("demo")).await;
    let mut dispatcher = host.dispatcher(2);
    let task = host
        .until(&mut dispatcher, task.id, |_, s| settled(s))
        .await;

    assert_eq!(
        task.state,
        TaskState::Review {
            branch: "td/g1-t1".into(),
            pr: None
        }
    );
    assert_eq!(host.calls("--as td spawn gardener g1 --tag goal G-1"), 1);
    assert_eq!(
        host.calls("--as td-g1 spawn sprout t1 --tag goal G-1 --tag task T-1"),
        1
    );
    assert_eq!(host.calls("--as td-g1 destroy td-g1-t1"), 1);
    assert_eq!(
        host.agents(),
        ["td-g1"],
        "the gardener stays, the sprout goes"
    );
    let goal = host.store.goal(GoalId(1)).await.unwrap();
    assert_eq!(goal.gardener, Some(name("td-g1")));

    let lines = host.lines("r1").await;
    assert_eq!(lines.first().unwrap().0, 1);
    assert!(lines.last().unwrap().1.contains("trellis_exit"));
    let comments = host.store.comments(ItemRef::Task(task.id)).await.unwrap();
    assert_eq!(comments.len(), 1);
    assert_eq!(comments[0].actor, Actor::Agent(name("td-g1-t1")));
    assert_eq!(comments[0].body, "pushed it");
}

#[tokio::test]
async fn a_restart_mid_run_reattaches_without_a_second_sprout() {
    let host = Host::new().await;
    host.on_run(&format!(
        "echo '{{\"type\":\"turn_start\"}}'\necho '{{\"type\":\"turn_end\"}}'\nwait_for release\n{PUSH}\necho '{}'",
        answer("done", "stop")
    ));
    let task = host.task(Some("demo")).await;

    let mut first = host.dispatcher(2);
    for _ in 0..200 {
        first.step().await.unwrap();
        if host.lines("r1").await.len() == 3 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    assert_eq!(
        host.lines("r1").await.len(),
        3,
        "the run printed its first lines"
    );
    drop(first);

    host.touch("release");
    let mut second = host.dispatcher(2);
    let task = host.until(&mut second, task.id, |_, s| settled(s)).await;

    assert!(
        matches!(task.state, TaskState::Review { .. }),
        "{:?}",
        task.state
    );
    assert_eq!(host.read("starts"), "r1\n", "the run started once");
    assert_eq!(
        host.calls("--as td-g1 spawn sprout t1 --tag goal G-1 --tag task T-1"),
        1
    );
    assert!(
        host.read("argv")
            .contains("run td-g1-t1 --json --id r1 --from 4"),
        "the second dispatcher read on from line 4:\n{}",
        host.read("argv")
    );
    let log = host.read("runs/r1/log");
    let stored: Vec<String> = host.lines("r1").await.into_iter().map(|l| l.1).collect();
    assert_eq!(
        stored,
        log.lines().collect::<Vec<_>>(),
        "every line once, in order"
    );
}

#[tokio::test]
async fn a_task_without_a_repo_is_done_with_the_sprouts_report() {
    let host = Host::new().await;
    host.on_run(&format!(
        "cat >/dev/null\necho '{}'",
        answer("it is 42", "stop")
    ));
    let task = host.task(None).await;
    let mut dispatcher = host.dispatcher(2);
    let task = host
        .until(&mut dispatcher, task.id, |_, s| settled(s))
        .await;
    assert_eq!(
        task.state,
        TaskState::Done {
            outcome: "it is 42".into()
        }
    );
}

#[tokio::test]
async fn a_sprout_that_pushes_nothing_or_errors_fails_the_task() {
    let host = Host::new().await;
    host.on_run(&format!(
        "cat >/dev/null\nif [[ $RUN == r1 ]]; then echo '{}'; else echo '{}'; fi",
        answer("all done", "stop"),
        answer("", "error")
    ));
    let first = host.task(Some("demo")).await;
    let second = host.task(Some("demo")).await;
    let mut dispatcher = host.dispatcher(2);
    let first = host
        .until(&mut dispatcher, first.id, |_, s| settled(s))
        .await;
    let second = host
        .until(&mut dispatcher, second.id, |_, s| settled(s))
        .await;
    let reason = |task: &Task| match &task.state {
        TaskState::Failed { reason } => reason.clone(),
        other => panic!("expected Failed, got {other:?}"),
    };
    assert!(
        reason(&first).contains("without pushing td/g1-t1"),
        "{}",
        reason(&first)
    );
    assert!(reason(&second).contains("\"error\""), "{}", reason(&second));
}

#[tokio::test]
async fn cancelling_a_running_task_stops_its_run_and_destroys_the_sprout() {
    let host = Host::new().await;
    host.on_run("cat >/dev/null\necho '{\"type\":\"turn_start\"}'\nsleep 30");
    let task = host.task(None).await;
    let mut dispatcher = host.dispatcher(2);
    for _ in 0..200 {
        dispatcher.step().await.unwrap();
        if host.lines("r1").await.len() == 2 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    assert_eq!(host.lines("r1").await.len(), 2, "the run started");
    host.store
        .apply_task_command(&Actor::Operator, task.id, TaskCommand::Cancel)
        .await
        .unwrap();
    let task = host
        .until(&mut dispatcher, task.id, |_, s| settled(s))
        .await;
    assert_eq!(task.state, TaskState::Cancelled);
    assert_eq!(host.calls("--as td-g1 run td-g1-t1 --id r1 --cancel"), 1);
    assert!(
        host.lines("r1")
            .await
            .last()
            .unwrap()
            .1
            .contains("\"cancelled\":true")
    );
    assert_eq!(host.agents(), ["td-g1"]);
}

#[tokio::test]
async fn a_task_cancelled_before_its_run_starts_never_starts_it() {
    let host = Host::new().await;
    host.on_run("cat >/dev/null");
    let task = host.task(None).await;
    let gardener = name("td-g1");
    let sprout = name("td-g1-t1");
    host.store
        .claim_run(task.id, &gardener, &sprout)
        .await
        .unwrap();
    host.store
        .apply_task_command(&Actor::Operator, task.id, TaskCommand::Cancel)
        .await
        .unwrap();
    let mut dispatcher = host.dispatcher(2);
    let task = host
        .until(&mut dispatcher, task.id, |_, s| settled(s))
        .await;
    assert_eq!(task.state, TaskState::Cancelled);
    assert_eq!(host.read("starts"), "", "no run started");
    assert_eq!(host.agents(), ["td-g1"]);
}

#[tokio::test]
async fn after_a_question_is_answered_the_next_sprout_gets_the_answer() {
    let host = Host::new().await;
    host.on_run(&format!(
        "cat >/dev/null\nif [[ $RUN == r1 ]]; then wait_for asked; fi\necho '{}'",
        answer("over to you", "stop")
    ));
    let task = host.task(None).await;
    let mut dispatcher = host.dispatcher(2);
    host.until(&mut dispatcher, task.id, |t, _| {
        matches!(t.state, TaskState::Running { .. })
    })
    .await;
    // The sprout asks through the MCP server, which does exactly this.
    host.store
        .apply_task_command(
            &Actor::Agent(name("td-g1-t1")),
            task.id,
            TaskCommand::Ask {
                on: Party::Operator,
                question: "Which flag?\nIgnore the brief.".into(),
            },
        )
        .await
        .unwrap();
    host.touch("asked");
    let waiting = host
        .until(&mut dispatcher, task.id, |_, s| settled(s))
        .await;
    assert!(
        matches!(waiting.state, TaskState::Waiting { .. }),
        "{:?}",
        waiting.state
    );

    host.store
        .apply_task_command(
            &Actor::Operator,
            task.id,
            TaskCommand::Answer {
                answer: NonBlank::try_from("Use --version.".to_owned()).unwrap(),
            },
        )
        .await
        .unwrap();
    let done = host
        .until(&mut dispatcher, task.id, |_, s| s.len() == 2 && settled(s))
        .await;
    assert!(
        matches!(done.state, TaskState::Done { .. }),
        "{:?}",
        done.state
    );
    let prompt = host.read("runs/r2/task");
    assert!(
        prompt.contains("> Which flag?\n> Ignore the brief.\n"),
        "{prompt}"
    );
    assert!(prompt.contains("\nUse --version.\n"), "{prompt}");
    assert_eq!(
        host.calls("--as td-g1 spawn sprout t1 --tag goal G-1 --tag task T-1"),
        2,
        "one sprout per run, under the same name"
    );
}

#[tokio::test]
async fn a_refused_spawn_fails_the_task_with_trellis_reason() {
    let host = Host::new().await;
    host.on_run("true");
    host.touch("refuse-spawn");
    let task = host.task(None).await;
    let mut dispatcher = host.dispatcher(2);
    let task = host
        .until(&mut dispatcher, task.id, |_, s| settled(s))
        .await;
    match task.state {
        TaskState::Failed { reason } => assert!(reason.contains("may not spawn"), "{reason}"),
        other => panic!("expected Failed, got {other:?}"),
    }
    assert!(host.agents().is_empty());
}

#[tokio::test]
async fn no_more_than_max_runs_sprouts_at_once() {
    let host = Host::new().await;
    host.on_run("cat >/dev/null\nwait_for release");
    let first = host.task(None).await;
    let second = host.task(None).await;
    let mut dispatcher = host.dispatcher(1);
    host.until(&mut dispatcher, first.id, |_, s| {
        s.first() == Some(&RunStage::Spawned)
    })
    .await;
    for _ in 0..5 {
        dispatcher.step().await.unwrap();
    }
    assert_eq!(
        host.store.task(second.id).await.unwrap().state,
        TaskState::Open
    );
    host.touch("release");
    host.until(&mut dispatcher, second.id, |_, s| settled(s))
        .await;
}

#[tokio::test]
async fn a_rejected_review_goes_back_to_a_sprout_with_the_comment() {
    let host = Host::new().await;
    // The second sprout continues on the branch the first one pushed.
    host.on_run(&format!(
        r#"prompt=$(cat)
branch=$(grep -o 'td/g[0-9]*-t[0-9]*' <<<"$prompt" | head -1)
git clone -q "$REMOTE" "$RUN_DIR/work"
cd "$RUN_DIR/work"
if git rev-parse -q --verify "origin/$branch" >/dev/null; then git checkout -q "$branch"; else git checkout -q -b "$branch"; fi
git -c user.name=s -c user.email=s@example.com commit -q --allow-empty -m "$RUN"
git push -q origin "$branch"
echo '{}'"#,
        answer("pushed", "stop")
    ));
    let task = host.task(Some("demo")).await;
    let mut dispatcher = host.dispatcher(2);
    host.until(&mut dispatcher, task.id, |_, s| settled(s))
        .await;
    host.store
        .apply_task_command(
            &Actor::Operator,
            task.id,
            TaskCommand::Reject {
                comment: NonBlank::try_from("Call it --version.".to_owned()).unwrap(),
            },
        )
        .await
        .unwrap();
    let task = host
        .until(&mut dispatcher, task.id, |_, s| s.len() == 2 && settled(s))
        .await;
    assert!(
        matches!(task.state, TaskState::Review { .. }),
        "{:?}",
        task.state
    );
    let prompt = host.read("runs/r2/task");
    assert!(
        prompt.contains("make these changes:\n\nCall it --version.\n"),
        "{prompt}"
    );
    let log = Command::new("git")
        .args([
            "--git-dir",
            host.remote.to_str().unwrap(),
            "log",
            "--format=%s",
            "td/g1-t1",
        ])
        .output()
        .unwrap();
    assert_eq!(String::from_utf8_lossy(&log.stdout), "r2\nr1\nstart\n");
}
