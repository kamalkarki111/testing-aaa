//! SQLDB Studio — Rust server-side web UI on localhost (with auth sessions).
mod rpc;
mod ui;

use axum::extract::State;
use axum::http::{header, HeaderMap, HeaderValue, StatusCode};
use axum::response::{Html, IntoResponse, Redirect, Response};
use axum::routing::{get, post};
use axum::{Form, Router};
use clap::Parser;
use rpc::{resolve_python, DbBridge};
use serde::Deserialize;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;
use tracing_subscriber::EnvFilter;
use ui::{empty_result, render_login, render_page, render_result, render_tables, PageModel};

struct AppState {
    db: DbBridge,
    data_dir: String,
    host_port: String,
}

#[derive(Parser, Debug)]
#[command(name = "sqldb-webui", about = "SQLDB browser UI (Rust server-side)")]
struct Args {
    #[arg(long, default_value = "../webui_db")]
    db: PathBuf,
    #[arg(long, default_value = "127.0.0.1")]
    host: String,
    #[arg(long, short = 'p', default_value_t = 8787)]
    port: u16,
    #[arg(long, default_value = "..")]
    project_root: PathBuf,
    #[arg(long)]
    python: Option<PathBuf>,
}

#[derive(Deserialize)]
struct QueryForm {
    sql: String,
}

#[derive(Deserialize)]
struct LoginForm {
    username: String,
    password: String,
}

fn session_from_headers(headers: &HeaderMap) -> Option<String> {
    let cookie = headers.get(header::COOKIE)?.to_str().ok()?;
    for part in cookie.split(';') {
        let part = part.trim();
        if let Some(v) = part.strip_prefix("sqldb_session=") {
            if !v.is_empty() {
                return Some(v.to_string());
            }
        }
    }
    None
}

fn set_session_cookie(session: &str) -> HeaderValue {
    HeaderValue::from_str(&format!(
        "sqldb_session={session}; Path=/; HttpOnly; SameSite=Lax"
    ))
    .unwrap()
}

fn clear_session_cookie() -> HeaderValue {
    HeaderValue::from_static("sqldb_session=; Path=/; HttpOnly; Max-Age=0")
}

async fn index(State(st): State<Arc<AppState>>, headers: HeaderMap) -> Response {
    let session = session_from_headers(&headers);
    let who = st
        .db
        .whoami(session.as_deref())
        .unwrap_or_else(|e| serde_json::json!({"ok": false, "error": e}));
    let authed = who.get("authenticated") == Some(&serde_json::Value::Bool(true));
    if !authed {
        return Html(render_login(None)).into_response();
    }
    let user = who.get("username").and_then(|v| v.as_str()).unwrap_or("");
    let role = who.get("role").and_then(|v| v.as_str()).unwrap_or("");
    let tables = st
        .db
        .tables(session.as_deref())
        .unwrap_or_else(|e| serde_json::json!({"ok": false, "error": e}));
    let html = render_page(&PageModel {
        data_dir: &st.data_dir,
        host_port: &st.host_port,
        sql: "SELECT 1 AS ready;",
        tables_html: if tables.get("ok") == Some(&serde_json::Value::Bool(true)) {
            render_tables(&tables)
        } else {
            format!(
                r#"<div class="msg">Schema error: {}</div>"#,
                html_escape::encode_safe(
                    tables
                        .get("error")
                        .and_then(|v| v.as_str())
                        .unwrap_or("unknown")
                )
            )
        },
        result_html: empty_result(),
        flash: None,
        username: user,
        role,
    });
    Html(html).into_response()
}

async fn login_post(State(st): State<Arc<AppState>>, Form(form): Form<LoginForm>) -> Response {
    match st.db.login(&form.username, &form.password) {
        Ok(v) if v.get("ok") == Some(&serde_json::Value::Bool(true)) => {
            let sid = v.get("session").and_then(|s| s.as_str()).unwrap_or("");
            let mut res = Redirect::to("/").into_response();
            if !sid.is_empty() {
                res.headers_mut()
                    .insert(header::SET_COOKIE, set_session_cookie(sid));
            }
            res
        }
        Ok(v) => {
            let err = v
                .get("error")
                .and_then(|e| e.as_str())
                .unwrap_or("login failed");
            Html(render_login(Some(err))).into_response()
        }
        Err(e) => Html(render_login(Some(&e))).into_response(),
    }
}

async fn logout(State(st): State<Arc<AppState>>, headers: HeaderMap) -> Response {
    let session = session_from_headers(&headers);
    let _ = st.db.logout(session.as_deref());
    let mut res = Redirect::to("/").into_response();
    res.headers_mut()
        .insert(header::SET_COOKIE, clear_session_cookie());
    res
}

async fn query(
    State(st): State<Arc<AppState>>,
    headers: HeaderMap,
    Form(form): Form<QueryForm>,
) -> Response {
    let session = session_from_headers(&headers);
    let who = st
        .db
        .whoami(session.as_deref())
        .unwrap_or_else(|e| serde_json::json!({"ok": false, "error": e}));
    if who.get("authenticated") != Some(&serde_json::Value::Bool(true)) {
        return Html(render_login(Some("Please log in"))).into_response();
    }
    let user = who.get("username").and_then(|v| v.as_str()).unwrap_or("");
    let role = who.get("role").and_then(|v| v.as_str()).unwrap_or("");
    let sql = form.sql;
    let tables = st
        .db
        .tables(session.as_deref())
        .unwrap_or_else(|e| serde_json::json!({"ok": false, "error": e}));
    let resp = match st.db.execute(&sql, session.as_deref()) {
        Ok(v) => v,
        Err(e) => serde_json::json!({"ok": false, "error": e}),
    };
    let ok = resp.get("ok") == Some(&serde_json::Value::Bool(true));
    let flash = if ok {
        let n = resp
            .get("rows")
            .and_then(|r| r.as_array())
            .map(|a| a.len())
            .unwrap_or(0);
        let msg = resp
            .get("message")
            .and_then(|m| m.as_str())
            .filter(|s| !s.is_empty())
            .map(|s| s.to_string())
            .unwrap_or_else(|| format!("{n} row(s)"));
        Some((true, msg))
    } else {
        Some((
            false,
            resp.get("error")
                .and_then(|e| e.as_str())
                .unwrap_or("error")
                .to_string(),
        ))
    };

    let html = render_page(&PageModel {
        data_dir: &st.data_dir,
        host_port: &st.host_port,
        sql: &sql,
        tables_html: if tables.get("ok") == Some(&serde_json::Value::Bool(true)) {
            render_tables(&tables)
        } else {
            String::new()
        },
        result_html: render_result(&resp, &sql),
        flash,
        username: user,
        role,
    });
    Html(html).into_response()
}

async fn health(State(st): State<Arc<AppState>>) -> impl IntoResponse {
    match st.db.request(serde_json::json!({"cmd": "ping"})) {
        Ok(v) => (StatusCode::OK, axum::Json(v)),
        Err(e) => (
            StatusCode::SERVICE_UNAVAILABLE,
            axum::Json(serde_json::json!({"ok": false, "error": e})),
        ),
    }
}

#[tokio::main]
async fn main() {
    tracing_subscriber::fmt()
        .with_env_filter(EnvFilter::from_default_env().add_directive("info".parse().unwrap()))
        .init();

    let args = Args::parse();
    let project_root = args
        .project_root
        .canonicalize()
        .unwrap_or(args.project_root.clone());
    let data_dir = if args.db.is_absolute() {
        args.db.clone()
    } else {
        project_root.join(&args.db)
    };
    std::fs::create_dir_all(&data_dir).expect("create db dir");

    let python = args.python.unwrap_or_else(|| {
        let mut p = resolve_python();
        let from_root = project_root.join(".venv/bin/python");
        if from_root.exists() {
            p = from_root;
        }
        p
    });

    let db = DbBridge::spawn(&python, &project_root, &data_dir).unwrap_or_else(|e| {
        eprintln!("Failed to start database bridge: {e}");
        std::process::exit(1);
    });

    let host_port = format!("{}:{}", args.host, args.port);
    let state = Arc::new(AppState {
        db,
        data_dir: data_dir.display().to_string(),
        host_port: host_port.clone(),
    });

    let app = Router::new()
        .route("/", get(index))
        .route("/login", post(login_post))
        .route("/logout", post(logout))
        .route("/query", post(query))
        .route("/health", get(health))
        .route("/favicon.ico", get(|| async { Redirect::to("/") }))
        .with_state(state);

    let addr: SocketAddr = host_port.parse().expect("invalid host:port");
    println!("SQLDB Studio → http://{addr}");
    println!("Default login: admin / admin (change password after first login)");
    println!("Database dir: {}", data_dir.display());

    let listener = tokio::net::TcpListener::bind(addr)
        .await
        .expect("bind failed");
    axum::serve(listener, app).await.expect("server error");
}
