use axum::http::{Uri, header};
use axum::response::{Html, IntoResponse, Response};
use rust_embed::RustEmbed;

/// `build.rs` creates `web/dist/` when it is missing, so a checkout without
/// Node still builds, with no files embedded.
#[derive(RustEmbed)]
#[folder = "web/dist/"]
struct Assets;

const NOT_BUILT: &str = "<!doctype html>
<meta charset=\"utf-8\">
<title>Tendril</title>
<p>The Tendril UI is not built. Run <code>pnpm install &amp;&amp; pnpm build</code> in
<code>web/</code>, then rebuild <code>tendril</code>. The API is served under
<code>/api</code>.</p>
";

/// Serves a file from the built UI, and `index.html` for any other path so
/// the client-side router can handle it.
pub async fn serve(uri: Uri) -> Response {
    let path = uri.path().trim_start_matches('/');
    if let Some(file) = Assets::get(path).filter(|_| !path.is_empty()) {
        // Vite puts a content hash in every file name under assets/.
        let cache = if path.starts_with("assets/") {
            "public, max-age=31536000, immutable"
        } else {
            "no-cache"
        };
        let headers = [
            (header::CONTENT_TYPE, file.metadata.mimetype().to_owned()),
            (header::CACHE_CONTROL, cache.to_owned()),
        ];
        return (headers, file.data).into_response();
    }
    match Assets::get("index.html") {
        Some(index) => ([(header::CACHE_CONTROL, "no-cache")], Html(index.data)).into_response(),
        None => Html(NOT_BUILT).into_response(),
    }
}
