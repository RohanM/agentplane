use std::net::SocketAddr;
use std::path::PathBuf;
use std::process::ExitCode;

use tendril::api::{self, AllowedLogins};
use tendril::store::Store;

const USAGE: &str =
    "usage: tendril serve --db <path> --listen 127.0.0.1:<port> --allow-login <login>...";

struct Serve {
    db: PathBuf,
    listen: SocketAddr,
    allowed: AllowedLogins,
}

#[tokio::main]
async fn main() -> ExitCode {
    tracing_subscriber::fmt::init();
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
    let (mut db, mut listen, mut logins) = (None, None, Vec::new());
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
            ["--allow-login", login] => logins.push((*login).to_owned()),
            _ => return Err(format!("unexpected arguments {pair:?}")),
        }
    }
    Ok(Serve {
        db: db.ok_or("missing --db")?,
        listen: listen.ok_or("missing --listen")?,
        allowed: AllowedLogins::new(logins).map_err(|e| e.to_string())?,
    })
}

async fn run(serve: Serve) -> Result<(), Box<dyn std::error::Error>> {
    let store = Store::open(&serve.db).await?;
    let listener = tokio::net::TcpListener::bind(serve.listen).await?;
    tracing::info!("listening on {}", listener.local_addr()?);
    axum::serve(listener, api::router(store, serve.allowed)).await?;
    Ok(())
}
