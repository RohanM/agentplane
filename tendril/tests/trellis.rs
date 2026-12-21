use std::ffi::OsString;
use std::path::PathBuf;

use tempfile::TempDir;

use tendril::domain::{AgentName, RunId};
use tendril::trellis::{RunEnd, Tag, Trellis, TrellisError};

struct Fake {
    dir: TempDir,
    trellis: Trellis,
}

impl Fake {
    fn new() -> Fake {
        let dir = tempfile::tempdir().unwrap();
        let script = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/fake-trellis");
        let trellis = Trellis::new(vec![
            OsString::from("env"),
            OsString::from(format!("FAKE_DIR={}", dir.path().display())),
            script.into(),
        ]);
        Fake { dir, trellis }
    }

    fn set(&self, file: &str, text: &str) {
        std::fs::write(self.dir.path().join(file), text).unwrap();
    }

    fn read(&self, file: &str) -> String {
        std::fs::read_to_string(self.dir.path().join(file)).unwrap()
    }
}

fn name(text: &str) -> AgentName {
    text.to_owned().try_into().unwrap()
}

#[tokio::test]
async fn spawn_passes_tags_and_returns_the_name_trellis_printed() {
    let fake = Fake::new();
    let agent = fake
        .trellis
        .spawn(
            &name("td-g12"),
            &"sprout".to_owned().try_into().unwrap(),
            "t345",
            &[Tag("goal", "G-12"), Tag("task", "T-345")],
        )
        .await
        .unwrap();
    assert_eq!(agent, name("td-g12-t345"));
    assert_eq!(
        fake.read("argv"),
        "--as td-g12 spawn sprout t345 --tag goal G-12 --tag task T-345\n"
    );
}

#[tokio::test]
async fn a_refusal_is_its_own_error_with_trellis_reason() {
    let fake = Fake::new();
    fake.set("mode", "refuse");
    let error = fake
        .trellis
        .destroy(&name("td-g1"), &name("td-g2-t1"))
        .await
        .unwrap_err();
    match error {
        TrellisError::Refused(reason) => {
            assert!(reason.contains("td-g1 may not destroy"), "{reason}")
        }
        other => panic!("expected a refusal, got {other:?}"),
    }
}

#[tokio::test]
async fn a_run_sends_the_task_and_numbers_every_line() {
    let fake = Fake::new();
    let mut run = fake
        .trellis
        .run(
            &name("td-g1"),
            &name("td-g1-t2"),
            &RunId("r1".into()),
            1,
            Some(&"trellis".to_owned().try_into().unwrap()),
            "Do the task.",
        )
        .await
        .unwrap();
    let mut lines = Vec::new();
    while let Some(line) = run.next_line().await.unwrap() {
        lines.push(line);
    }
    assert_eq!(run.finish().await.unwrap(), RunEnd::Exited);
    assert_eq!(
        lines,
        (1..=4)
            .map(|n| (n, format!("{{\"line\":{n}}}")))
            .collect::<Vec<_>>()
    );
    assert_eq!(fake.read("stdin"), "Do the task.");
    assert_eq!(
        fake.read("argv"),
        "--as td-g1 run td-g1-t2 --json --id r1 --in trellis\n"
    );
}

#[tokio::test]
async fn a_reattached_run_numbers_lines_from_where_it_resumed() {
    let fake = Fake::new();
    let mut run = fake
        .trellis
        .run(
            &name("td-g1"),
            &name("td-g1-t2"),
            &RunId("r1".into()),
            3,
            None,
            "",
        )
        .await
        .unwrap();
    assert_eq!(
        run.next_line().await.unwrap(),
        Some((3, "{\"line\":3}".into()))
    );
    assert_eq!(
        run.next_line().await.unwrap(),
        Some((4, "{\"line\":4}".into()))
    );
    assert_eq!(run.next_line().await.unwrap(), None);
    run.finish().await.unwrap();
    assert_eq!(
        fake.read("argv"),
        "--as td-g1 run td-g1-t2 --json --id r1 --from 3\n"
    );
}

#[tokio::test]
async fn exit_codes_name_how_the_run_ended() {
    for (code, end) in [
        ("5", Ok(RunEnd::Ended)),
        ("4", Ok(RunEnd::Lost)),
        ("1", Err(())),
    ] {
        let fake = Fake::new();
        fake.set("exit", code);
        let mut run = fake
            .trellis
            .run(
                &name("td-g1"),
                &name("td-g1-t2"),
                &RunId("r1".into()),
                1,
                None,
                "task",
            )
            .await
            .unwrap();
        while run.next_line().await.unwrap().is_some() {}
        let got = run.finish().await;
        match (got, end) {
            (Ok(got), Ok(end)) => assert_eq!(got, end, "exit {code}"),
            (
                Err(TrellisError::Failed {
                    code: Some(1),
                    stderr,
                }),
                Err(()),
            ) => {
                assert_eq!(stderr, "run warning")
            }
            (got, _) => panic!("exit {code}: got {got:?}"),
        }
    }
}

#[tokio::test]
async fn cancel_names_the_run() {
    let fake = Fake::new();
    fake.trellis
        .cancel(&name("td"), &name("td-g1"), &RunId("w7".into()))
        .await
        .unwrap();
    assert_eq!(fake.read("argv"), "--as td run td-g1 --id w7 --cancel\n");
}

#[tokio::test]
async fn a_cut_off_last_line_is_not_a_line() {
    let fake = Fake::new();
    fake.set("cut", "");
    let mut run = fake
        .trellis
        .run(
            &name("td-g1"),
            &name("td-g1-t2"),
            &RunId("r1".into()),
            1,
            None,
            "x",
        )
        .await
        .unwrap();
    let mut numbers = Vec::new();
    while let Some((n, _)) = run.next_line().await.unwrap() {
        numbers.push(n);
    }
    assert_eq!(numbers, [1, 2, 3, 4], "line 5 is read whole on a reattach");
}

#[tokio::test]
async fn a_reattach_that_never_reads_a_large_prompt_does_not_hang() {
    let fake = Fake::new();
    fake.set("noread", "");
    let prompt = "p".repeat(4 << 20);
    let read = async {
        let mut run = fake
            .trellis
            .run(
                &name("td-g1"),
                &name("td-g1-t2"),
                &RunId("r1".into()),
                7,
                None,
                &prompt,
            )
            .await
            .unwrap();
        let mut count = 0;
        while run.next_line().await.unwrap().is_some() {
            count += 1;
        }
        count
    };
    let count = tokio::time::timeout(std::time::Duration::from_secs(20), read)
        .await
        .expect("reading the replayed log must not wait on stdin");
    assert_eq!(count, 20000);
}
