use std::collections::BTreeMap;
use std::ffi::OsString;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use tracing::Level;
use tracing_subscriber::filter::Targets;
use tracing_subscriber::prelude::*;

use tendril::api::{self, AllowedLogins};
use tendril::dispatch::{self, Dispatcher};
use tendril::domain::{AgentName, ProfileName, RepoName};
use tendril::mcp;
use tendril::store::Store;
use tendril::trellis::Trellis;

const USAGE: &str = "usage: tendril serve --db <path> --listen 127.0.0.1:<port> --allow-login <login>... \
     [--mcp-listen <addr>:<port>] \
     [--trellis <command> [--principal <name>] [--repo <name>=<url>]... [--max-sprouts <n>] \
     [--sprout-profile <profile>]]";

struct Serve {
    db: PathBuf,
    listen: SocketAddr,
    allowed: AllowedLogins,
    /// Where the Trellis gateway reaches Tendril's MCP server: the host's
    /// `tr-mcp` address. Unlike `listen`, it need not be loopback, because
    /// Trellis attaches nothing but the gateway to `tr-mcp` (ADR 0039).
    mcp_listen: Option<SocketAddr>,
    /// The `trellis` command and the dispatcher's settings. Without
    /// `--trellis`, Tendril runs no sprouts.
    dispatch: Option<(Trellis, dispatch::Config)>,
}

#[tokio::main]
async fn main() -> ExitCode {
    // rmcp logs the start and end of every request at INFO.
    let filter = Targets::new()
        .with_default(Level::INFO)
        .with_target("rmcp", Level::WARN);
    tracing_subscriber::registry()
        .with(tracing_subscriber::fmt::layer())
        .with(filter)
        .init();
    let args: Vec<String> = std::env::args().skip(1).collect();
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    let serve = match parse_args(&args) {
        Ok(serve) => serve,
        Err(message) => {
            eprintln!("{message}\n{USAGE}");
            return ExitCode::from(2);
        }
    };
    match run(serve).await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            tracing::error!("{error}");
            ExitCode::FAILURE
        }
    }
}

fn parse_args(args: &[&str]) -> Result<Serve, String> {
    let ["serve", flags @ ..] = args else {
        return Err("expected the serve command".to_owned());
    };
    let (mut db, mut listen, mut logins, mut mcp_listen) = (None, None, Vec::new(), None);
    let (mut trellis, mut principal, mut repos, mut max_runs) = (None, None, BTreeMap::new(), None);
    let mut sprout_profile = None;
    for pair in flags.chunks(2) {
        match pair {
            ["--db", path] => db = Some(PathBuf::from(path)),
            ["--listen", addr] => {
                let addr: SocketAddr = addr.parse().map_err(|e| format!("--listen {addr}: {e}"))?;
                if !addr.ip().is_loopback() {
                    return Err(format!(
                        "--listen {addr}: Tendril trusts the Tailscale-User-Login header, so it \
                         listens on loopback only, where only tailscale serve can reach it"
                    ));
                }
                listen = Some(addr);
            }
            ["--mcp-listen", addr] => {
                let addr: SocketAddr = addr
                    .parse()
                    .map_err(|e| format!("--mcp-listen {addr}: {e}"))?;
                if addr.ip().is_unspecified() {
                    return Err(format!(
                        "--mcp-listen {addr}: anyone who reaches it can name any agent, so give \
                         the host's tr-mcp address, which only the Trellis gateway reaches"
                    ));
                }
                mcp_listen = Some(addr);
            }
            ["--allow-login", login] => logins.push((*login).to_owned()),
            ["--trellis", command] => {
                let words: Vec<OsString> = command.split_whitespace().map(OsString::from).collect();
                if words.is_empty() {
                    return Err("--trellis: give the command, such as \
                         'sudo -n -u trellis /usr/local/bin/trellis'"
                        .to_owned());
                }
                trellis = Some(Trellis::new(words));
            }
            ["--principal", name] => {
                principal = Some(
                    AgentName::try_from((*name).to_owned())
                        .map_err(|e| format!("--principal: {e}"))?,
                );
            }
            ["--repo", pair] => {
                let (name, url) = pair
                    .split_once('=')
                    .ok_or_else(|| format!("--repo {pair}: expected <name>=<url>"))?;
                let name = RepoName::try_from(name.to_owned())
                    .map_err(|e| format!("--repo {pair}: {e}"))?;
                repos.insert(name, url.to_owned());
            }
            ["--sprout-profile", name] => {
                sprout_profile = Some(
                    ProfileName::try_from((*name).to_owned())
                        .map_err(|e| format!("--sprout-profile: {e}"))?,
                );
            }
            ["--max-sprouts", n] => {
                max_runs = Some(
                    n.parse::<usize>()
                        .ok()
                        .filter(|n| *n > 0)
                        .ok_or_else(|| format!("--max-sprouts {n}: expected a positive number"))?,
                );
            }
            _ => return Err(format!("unexpected arguments {pair:?}")),
        }
    }
    let dispatch = match trellis {
        Some(trellis) => Some((
            trellis,
            dispatch::Config {
                principal: match principal {
                    Some(name) => name,
                    None => AgentName::try_from("td".to_owned()).expect("td is a valid name"),
                },
                repos,
                max_runs: max_runs.unwrap_or(2),
                sprout_profile: sprout_profile.unwrap_or_else(|| {
                    ProfileName::try_from("sprout".to_owned()).expect("sprout is a valid name")
                }),
                poll: Duration::from_secs(5),
            },
        )),
        None if principal.is_some()
            || !repos.is_empty()
            || max_runs.is_some()
            || sprout_profile.is_some() =>
        {
            return Err(
                "--principal, --repo, --max-sprouts and --sprout-profile need --trellis".to_owned(),
            );
        }
        None => None,
    };
    Ok(Serve {
        db: db.ok_or("missing --db")?,
        listen: listen.ok_or("missing --listen")?,
        allowed: AllowedLogins::new(logins).map_err(|e| e.to_string())?,
        mcp_listen,
        dispatch,
    })
}

async fn run(serve: Serve) -> Result<(), Box<dyn std::error::Error>> {
    let store = Store::open(&serve.db).await?;
    if let Some((trellis, config)) = serve.dispatch {
        tracing::info!(
            "dispatching as {} with at most {} sprouts",
            config.principal,
            config.max_runs
        );
        tokio::spawn(Dispatcher::new(store.clone(), trellis, config).run());
    }
    let listener = tokio::net::TcpListener::bind(serve.listen).await?;
    tracing::info!("operator UI and API on {}", listener.local_addr()?);
    let operator = axum::serve(listener, api::router(store.clone(), serve.allowed));
    let Some(mcp_listen) = serve.mcp_listen else {
        operator.await?;
        return Ok(());
    };
    let mcp_listener = tokio::net::TcpListener::bind(mcp_listen).await?;
    let mcp_addr = mcp_listener.local_addr()?;
    tracing::info!("agent MCP server on {mcp_addr}");
    let agents = axum::serve(mcp_listener, mcp::router(store, mcp_addr));
    tokio::try_join!(operator.into_future(), agents.into_future())?;
    Ok(())
}
