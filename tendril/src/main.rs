use std::net::SocketAddr;
use std::path::PathBuf;
use std::process::ExitCode;

use tendril::api;
use tendril::store::Store;

const USAGE: &str = "usage: tendril serve --db <path> --listen 127.0.0.1:<port>";

struct Serve {
    db: PathBuf,
    listen: SocketAddr,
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
    let (mut db, mut listen) = (None, None);
    for pair in flags.chunks(2) {
        match pair {
            ["--db", path] => db = Some(PathBuf::from(path)),
            ["--listen", addr] => {
                let addr: SocketAddr = addr.parse().map_err(|e| format!("--listen {addr}: {e}"))?;
                if !addr.ip().is_loopback() {
                    return Err(format!(
                        "--listen {addr}: Tendril has no login, so it listens on loopback only \
                         and tailscale serve exposes it"
                    ));
                }
                listen = Some(addr);
            }
            _ => return Err(format!("unexpected arguments {pair:?}")),
        }
    }
    Ok(Serve {
        db: db.ok_or("missing --db")?,
        listen: listen.ok_or("missing --listen")?,
    })
}

async fn run(serve: Serve) -> Result<(), Box<dyn std::error::Error>> {
    let store = Store::open(&serve.db).await?;
    let listener = tokio::net::TcpListener::bind(serve.listen).await?;
    tracing::info!("listening on {}", listener.local_addr()?);
    axum::serve(listener, api::router(store)).await?;
    Ok(())
}
