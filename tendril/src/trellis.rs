//! Drives Trellis through its `trellis` command, always with `--as`, so
//! Trellis checks every grant (ADRs 0040 to 0042 in Trellis). Tendril never
//! repeats a check. Every argument here is a parsed name or id, so nothing an
//! agent wrote reaches the command line.

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::process::Stdio;

use serde::Deserialize;
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdout, Command};
use tokio::task::JoinHandle;

use crate::domain::{AgentName, ProfileName, RepoName, RunId};

/// How a run ended, from `trellis run --id`'s exit code (ADR 0042).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RunEnd {
    /// pi exited 0. The model call may still have failed: the last assistant
    /// `message_end` says.
    Exited,
    /// pi failed, or the run was cancelled. The `trellis_exit` line says which.
    Ended,
    /// The runner is gone with no exit record, as after a container restart.
    Lost,
}

#[derive(Debug, thiserror::Error)]
pub enum TrellisError {
    #[error("trellis refused: {0}")]
    Refused(String),
    #[error("trellis failed with exit code {code:?}: {stderr}")]
    Failed { code: Option<i32>, stderr: String },
    #[error("trellis printed {0:?}, not an agent name")]
    BadName(String),
    #[error("trellis status printed JSON Tendril cannot read: {0}")]
    BadStatus(#[from] serde_json::Error),
    #[error("running trellis: {0}")]
    Io(#[from] std::io::Error),
}

pub type Result<T, E = TrellisError> = std::result::Result<T, E>;

/// A tag key and value, already checked against Trellis's patterns.
pub struct Tag<'a>(pub &'a str, pub &'a str);

/// Refused, exit 3, as Trellis's `refuse` uses.
const REFUSED: i32 = 3;

#[derive(Debug, Clone)]
pub struct Trellis {
    command: Vec<OsString>,
}

impl Trellis {
    /// `command` is the program and the arguments before `--as`, such as
    /// `sudo -n -u trellis /usr/local/sbin/trellis`.
    pub fn new(command: Vec<OsString>) -> Trellis {
        assert!(!command.is_empty(), "the trellis command needs a program");
        Trellis { command }
    }

    fn command(&self, caller: &AgentName, args: &[&str]) -> Command {
        let mut command = Command::new(&self.command[0]);
        command
            .args(&self.command[1..])
            .arg("--as")
            .arg(caller.as_str())
            .args(args)
            .kill_on_drop(true);
        command
    }

    /// Spawns `<caller>-<suffix>` from `profile`, owned by `caller`, and
    /// returns the new agent's name, which Trellis prints alone on stdout.
    pub async fn spawn(
        &self,
        caller: &AgentName,
        profile: &ProfileName,
        suffix: &str,
        tags: &[Tag<'_>],
    ) -> Result<AgentName> {
        let mut args = vec!["spawn", profile.as_str(), suffix];
        for Tag(key, value) in tags {
            args.extend(["--tag", key, value]);
        }
        let stdout = self.output(caller, &args).await?;
        let name = stdout.trim().to_owned();
        AgentName::try_from(name.clone()).map_err(|_| TrellisError::BadName(name))
    }

    /// The agents `caller` may see, each with whether its spawn finished.
    /// A half-made agent is listed with `false` (`trellis status --json`,
    /// schema 1). Names Tendril cannot parse are left out.
    pub async fn status(&self, caller: &AgentName) -> Result<BTreeMap<AgentName, bool>> {
        #[derive(Deserialize)]
        struct Status {
            agents: Vec<Agent>,
        }
        #[derive(Deserialize)]
        struct Agent {
            name: String,
            complete: bool,
        }
        let stdout = self.output(caller, &["status", "--json"]).await?;
        let status: Status = serde_json::from_str(&stdout)?;
        Ok(status
            .agents
            .into_iter()
            .filter_map(|a| Some((AgentName::try_from(a.name).ok()?, a.complete)))
            .collect())
    }

    pub async fn destroy(&self, caller: &AgentName, agent: &AgentName) -> Result<()> {
        self.output(caller, &["destroy", agent.as_str()]).await?;
        Ok(())
    }

    pub async fn cancel(&self, caller: &AgentName, agent: &AgentName, run: &RunId) -> Result<()> {
        self.output(caller, &["run", agent.as_str(), "--id", &run.0, "--cancel"])
            .await?;
        Ok(())
    }

    /// Starts run `run` on `agent` with `task` as its prompt, or reattaches
    /// to it if it has started, and reads its log from line `from`.
    pub async fn run(
        &self,
        caller: &AgentName,
        agent: &AgentName,
        run: &RunId,
        from: u64,
        repo: Option<&RepoName>,
        task: &str,
    ) -> Result<Run> {
        let from_text = from.to_string();
        let mut args = vec!["run", agent.as_str(), "--json", "--id", &run.0];
        if from > 1 {
            args.extend(["--from", &from_text]);
        }
        if let Some(repo) = repo {
            args.extend(["--in", repo.as_str()]);
        }
        let mut child = self
            .command(caller, &args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()?;
        let mut stdin = child.stdin.take().expect("stdin is piped");
        // Written from its own task: on a reattach Trellis prints the log and
        // never reads stdin, so writing a large prompt before reading stdout
        // would block both sides. A broken pipe means Trellis didn't want it.
        let task = task.to_owned();
        tokio::spawn(async move {
            let _ = stdin.write_all(task.as_bytes()).await;
        });
        let stdout = child.stdout.take().expect("stdout is piped");
        let stderr = collect(child.stderr.take().expect("stderr is piped"));
        Ok(Run {
            child,
            stdout: BufReader::new(stdout),
            next: from,
            stderr,
        })
    }

    async fn output(&self, caller: &AgentName, args: &[&str]) -> Result<String> {
        let output = self
            .command(caller, args)
            .stdin(Stdio::null())
            .output()
            .await?;
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
        match output.status.code() {
            Some(0) => Ok(String::from_utf8_lossy(&output.stdout).into_owned()),
            Some(REFUSED) => Err(TrellisError::Refused(stderr)),
            code => Err(TrellisError::Failed { code, stderr }),
        }
    }
}

fn collect(mut stream: impl tokio::io::AsyncRead + Unpin + Send + 'static) -> JoinHandle<String> {
    tokio::spawn(async move {
        let mut bytes = Vec::new();
        let _ = stream.read_to_end(&mut bytes).await;
        String::from_utf8_lossy(&bytes).trim().to_owned()
    })
}

/// A run being read. Every line is untrusted agent output.
pub struct Run {
    child: Child,
    stdout: BufReader<ChildStdout>,
    next: u64,
    stderr: JoinHandle<String>,
}

impl Run {
    /// The next log line and its number, counted from 1 over the whole run,
    /// so a reader that stops can pass the next number as `from`.
    pub async fn next_line(&mut self) -> Result<Option<(u64, String)>> {
        let mut bytes = Vec::new();
        self.stdout.read_until(b'\n', &mut bytes).await?;
        // A last line with no newline was cut off when trellis stopped. It is
        // not a line yet: a reattach from its number reads it whole.
        if bytes.pop() != Some(b'\n') {
            return Ok(None);
        }
        if bytes.last() == Some(&b'\r') {
            bytes.pop();
        }
        let number = self.next;
        self.next += 1;
        Ok(Some((number, String::from_utf8_lossy(&bytes).into_owned())))
    }

    /// Waits for `trellis run` to exit, after the last line.
    pub async fn finish(mut self) -> Result<RunEnd> {
        let status = self.child.wait().await?;
        let stderr = self.stderr.await.unwrap_or_default();
        match status.code() {
            Some(0) => Ok(RunEnd::Exited),
            Some(5) => Ok(RunEnd::Ended),
            Some(4) => Ok(RunEnd::Lost),
            Some(REFUSED) => Err(TrellisError::Refused(stderr)),
            code => Err(TrellisError::Failed { code, stderr }),
        }
    }
}
