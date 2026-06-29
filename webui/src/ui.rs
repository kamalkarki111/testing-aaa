//! Entire browser UI rendered server-side in Rust (HTML + CSS, no separate frontend app).
use html_escape::encode_safe;
use serde_json::Value;

fn css() -> &'static str {
    r#"
:root {
  --bg: #0f1419;
  --panel: #1a2332;
  --panel2: #243044;
  --border: #2d3a4f;
  --text: #e7ecf3;
  --muted: #8b9bb4;
  --accent: #3d9cf0;
  --accent2: #5b8def;
  --ok: #3dd68c;
  --err: #f07178;
  --warn: #ffcc66;
  --mono: "JetBrains Mono", "Fira Code", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  --sans: "Segoe UI", system-ui, -apple-system, sans-serif;
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; height: 100%; }
body {
  font-family: var(--sans);
  background: radial-gradient(1200px 600px at 10% -10%, #1b2a44 0%, var(--bg) 55%);
  color: var(--text);
  min-height: 100vh;
}
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
.wrap { display: grid; grid-template-columns: 280px 1fr; min-height: 100vh; }
@media (max-width: 900px) { .wrap { grid-template-columns: 1fr; } }
.sidebar {
  background: linear-gradient(180deg, var(--panel) 0%, #141c28 100%);
  border-right: 1px solid var(--border);
  padding: 1.1rem 1rem 2rem;
  overflow: auto;
}
.brand { display: flex; align-items: center; gap: .7rem; margin-bottom: 1.2rem; }
.logo {
  width: 36px; height: 36px; border-radius: 10px;
  background: linear-gradient(135deg, var(--accent), #7c5cff);
  display: grid; place-items: center; font-weight: 800; color: white; font-size: .9rem;
}
.brand h1 { font-size: 1.05rem; margin: 0; letter-spacing: .02em; }
.brand p { margin: 0; color: var(--muted); font-size: .75rem; }
.meta { font-size: .78rem; color: var(--muted); margin-bottom: 1rem; line-height: 1.4; }
.section-title {
  font-size: .72rem; text-transform: uppercase; letter-spacing: .08em;
  color: var(--muted); margin: 1rem 0 .5rem;
}
.table-card {
  background: var(--panel2);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: .65rem .75rem;
  margin-bottom: .55rem;
}
.table-card h3 { margin: 0 0 .35rem; font-size: .92rem; }
.col { font-family: var(--mono); font-size: .72rem; color: var(--muted); display: flex; justify-content: space-between; gap: .5rem; padding: .12rem 0; }
.col .pk { color: var(--warn); font-size: .65rem; }
.main { padding: 1.2rem 1.4rem 2.5rem; display: flex; flex-direction: column; gap: 1rem; }
.toolbar { display: flex; flex-wrap: wrap; gap: .6rem; align-items: center; justify-content: space-between; }
.toolbar h2 { margin: 0; font-size: 1.15rem; font-weight: 650; }
.actions { display: flex; gap: .5rem; flex-wrap: wrap; }
button, .btn {
  appearance: none; border: 1px solid var(--border); background: var(--panel2);
  color: var(--text); border-radius: 8px; padding: .55rem .9rem; font-weight: 600;
  cursor: pointer; font-size: .88rem;
}
button.primary, .btn.primary {
  background: linear-gradient(135deg, var(--accent), var(--accent2));
  border-color: transparent; color: white;
}
button:hover, .btn:hover { filter: brightness(1.08); }
button.ghost { background: transparent; }
.editor-wrap {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 14px;
  overflow: hidden;
  box-shadow: 0 10px 40px rgba(0,0,0,.25);
}
.editor-bar {
  display: flex; justify-content: space-between; align-items: center;
  padding: .55rem .85rem; border-bottom: 1px solid var(--border);
  background: #162033; font-size: .8rem; color: var(--muted);
}
textarea#sql {
  width: 100%; min-height: 180px; resize: vertical; border: 0; outline: none;
  background: #0d1520; color: #d6e2f5; font-family: var(--mono); font-size: .92rem;
  line-height: 1.45; padding: 1rem 1rem 1.2rem;
}
.chips { display: flex; flex-wrap: wrap; gap: .4rem; margin-top: .2rem; }
.chip {
  font-size: .72rem; padding: .28rem .55rem; border-radius: 999px;
  background: #1c2a40; border: 1px solid var(--border); color: var(--muted);
  cursor: pointer; font-family: var(--mono);
}
.chip:hover { color: var(--text); border-color: var(--accent); }
.panel {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 14px;
  overflow: hidden;
}
.panel-h {
  padding: .7rem 1rem; border-bottom: 1px solid var(--border);
  display: flex; justify-content: space-between; align-items: center;
  background: #162033;
}
.panel-h h3 { margin: 0; font-size: .95rem; }
.badge {
  font-size: .72rem; padding: .2rem .5rem; border-radius: 999px;
  background: #1f3a2c; color: var(--ok); border: 1px solid #2f5a42;
}
.badge.err { background: #3a1f24; color: var(--err); border-color: #5a2f38; }
.table-scroll { overflow: auto; max-height: 55vh; }
table.results { width: 100%; border-collapse: collapse; font-size: .86rem; }
table.results th, table.results td {
  padding: .55rem .7rem; border-bottom: 1px solid var(--border);
  text-align: left; white-space: nowrap;
}
table.results th {
  position: sticky; top: 0; background: #1a273a; color: var(--muted);
  font-weight: 600; font-size: .75rem; text-transform: uppercase; letter-spacing: .04em;
}
table.results tr:hover td { background: rgba(61,156,240,.06); }
table.results td.null { color: var(--muted); font-style: italic; }
.msg { padding: 1rem; color: var(--muted); font-family: var(--mono); font-size: .85rem; }
.errbox {
  margin: 0; padding: 1rem; color: #ffd0d4; background: #2a1518;
  font-family: var(--mono); font-size: .82rem; white-space: pre-wrap;
}
.plan {
  margin: 0; padding: 1rem; background: #0d1520; color: #9fd0ff;
  font-family: var(--mono); font-size: .78rem; white-space: pre-wrap; overflow: auto;
}
.footer { color: var(--muted); font-size: .75rem; margin-top: .5rem; }
"#
}

fn examples() -> &'static [(&'static str, &'static str)] {
    &[
        ("tables", "SELECT name FROM (SELECT 1) x /* use sidebar */"),
        (
            "select",
            "SELECT * FROM customers LIMIT 20;",
        ),
        (
            "join",
            "SELECT o.order_id, c.name, o.amount\nFROM orders o\nJOIN customers c ON o.customer_id = c.id\nORDER BY o.order_id;",
        ),
        (
            "subquery",
            "SELECT * FROM orders\nWHERE customer_id IN (\n  SELECT id FROM customers WHERE country = 'DE'\n)\nORDER BY order_id;",
        ),
        ("explain", "EXPLAIN SELECT * FROM orders WHERE order_id = 10;"),
        ("begin", "BEGIN;"),
        ("commit", "COMMIT;"),
    ]
}

pub struct PageModel<'a> {
    pub data_dir: &'a str,
    pub host_port: &'a str,
    pub sql: &'a str,
    pub tables_html: String,
    pub result_html: String,
    pub flash: Option<(bool, String)>,
    pub username: &'a str,
    pub role: &'a str,
}

pub fn render_page(m: &PageModel<'_>) -> String {
    let mut chips = String::new();
    for (label, sql) in examples() {
        let safe = encode_safe(sql);
        chips.push_str(&format!(
            r#"<button type="button" class="chip" onclick="document.getElementById('sql').value=this.dataset.sql" data-sql="{safe}">{label}</button>"#
        ));
    }

    let flash = match &m.flash {
        Some((ok, msg)) => {
            let cls = if *ok { "badge" } else { "badge err" };
            format!(
                r#"<span class="{cls}">{}</span>"#,
                encode_safe(msg)
            )
        }
        None => String::new(),
    };

    let user = encode_safe(m.username);
    let role = encode_safe(m.role);
    format!(
        r#"<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>SQLDB Studio</title>
<style>{css}</style>
</head>
<body>
<div class="wrap">
  <aside class="sidebar">
    <div class="brand">
      <div class="logo">S</div>
      <div>
        <h1>SQLDB Studio</h1>
        <p>B+Tree · MVCC · WAL · Planner</p>
      </div>
    </div>
    <div class="meta">
      <div><strong>Endpoint</strong><br/>{host}</div>
      <div style="margin-top:.45rem"><strong>Database</strong><br/><code>{db}</code></div>
      <div style="margin-top:.45rem"><strong>User</strong><br/>{user} <span class="badge">{role}</span></div>
    </div>
    <div class="section-title">Schema</div>
    {tables}
    <div class="section-title">Quick SQL</div>
    <div class="chips">{chips}</div>
  </aside>
  <main class="main">
    <div class="toolbar">
      <h2>Query workbench</h2>
      <div class="actions">{flash}
        <form method="get" action="/" style="display:inline">
          <button type="submit" class="ghost">Refresh schema</button>
        </form>
        <form method="post" action="/logout" style="display:inline">
          <button type="submit" class="ghost">Logout</button>
        </form>
      </div>
    </div>
    <form method="post" action="/query" class="editor-wrap">
      <div class="editor-bar">
        <span>SQL · server-rendered UI (Rust) · Ctrl/Cmd+Enter to run</span>
        <button type="submit" class="primary">Run query</button>
      </div>
      <textarea id="sql" name="sql" spellcheck="false" placeholder="SELECT * FROM ...">{sql}</textarea>
    </form>
    {result}
    <div class="footer">SQLDB web UI — HTML generated entirely by the Rust server (axum). Engine: Python SQLDB via JSON-RPC.</div>
  </main>
</div>
<script>
document.addEventListener('keydown', function(e) {{
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {{
    e.preventDefault();
    document.querySelector('form.editor-wrap').submit();
  }}
}});
</script>
</body>
</html>"#,
        css = css(),
        host = encode_safe(m.host_port),
        db = encode_safe(m.data_dir),
        tables = m.tables_html,
        chips = chips,
        flash = flash,
        sql = encode_safe(m.sql),
        result = m.result_html,
    )
}

pub fn render_tables(tables: &Value) -> String {
    let Some(arr) = tables.get("tables").and_then(|t| t.as_array()) else {
        return r#"<div class="msg">No tables yet. Create one with SQL.</div>"#.into();
    };
    if arr.is_empty() {
        return r#"<div class="msg">No tables yet. Try:<br/><code>CREATE TABLE t (id INT PRIMARY KEY, name TEXT);</code></div>"#.into();
    }
    let mut out = String::new();
    for t in arr {
        let name = t.get("name").and_then(|v| v.as_str()).unwrap_or("?");
        out.push_str(r#"<div class="table-card">"#);
        out.push_str(&format!("<h3>{}</h3>", encode_safe(name)));
        if let Some(cols) = t.get("columns").and_then(|c| c.as_array()) {
            for c in cols {
                let cn = c.get("name").and_then(|v| v.as_str()).unwrap_or("?");
                let ty = c.get("type").and_then(|v| v.as_str()).unwrap_or("?");
                let pk = c.get("primary_key").and_then(|v| v.as_bool()).unwrap_or(false);
                let pk_badge = if pk { r#"<span class="pk">PK</span>"# } else { "" };
                out.push_str(&format!(
                    r#"<div class="col"><span>{}</span><span>{} {}</span></div>"#,
                    encode_safe(cn),
                    encode_safe(ty),
                    pk_badge
                ));
            }
        }
        if let Some(fks) = t.get("foreign_keys").and_then(|f| f.as_array()) {
            for fk in fks {
                let ref_t = fk.get("ref_table").and_then(|v| v.as_str()).unwrap_or("?");
                out.push_str(&format!(
                    r#"<div class="col"><span style="color:#7eb6ff">FK → {}</span></div>"#,
                    encode_safe(ref_t)
                ));
            }
        }
        out.push_str("</div>");
    }
    out
}

pub fn render_result(resp: &Value, sql: &str) -> String {
    if resp.get("ok") != Some(&Value::Bool(true)) {
        let err = resp
            .get("error")
            .and_then(|v| v.as_str())
            .unwrap_or("unknown error");
        return format!(
            r#"<section class="panel"><div class="panel-h"><h3>Error</h3><span class="badge err">failed</span></div><pre class="errbox">{}</pre></section>"#,
            encode_safe(err)
        );
    }

    let message = resp.get("message").and_then(|v| v.as_str()).unwrap_or("");
    let columns = resp
        .get("columns")
        .and_then(|c| c.as_array())
        .cloned()
        .unwrap_or_default();
    let rows = resp
        .get("rows")
        .and_then(|r| r.as_array())
        .cloned()
        .unwrap_or_default();
    let plan = resp.get("plan").and_then(|p| p.as_str());

    let mut body = String::new();
    if !columns.is_empty() {
        body.push_str(r#"<div class="table-scroll"><table class="results"><thead><tr>"#);
        for c in &columns {
            let name = c.as_str().unwrap_or("?");
            body.push_str(&format!("<th>{}</th>", encode_safe(name)));
        }
        body.push_str("</tr></thead><tbody>");
        for row in &rows {
            body.push_str("<tr>");
            if let Some(cells) = row.as_array() {
                for cell in cells {
                    if cell.is_null() {
                        body.push_str(r#"<td class="null">NULL</td>"#);
                    } else {
                        let s = match cell {
                            Value::String(s) => s.clone(),
                            other => other.to_string(),
                        };
                        body.push_str(&format!("<td>{}</td>", encode_safe(&s)));
                    }
                }
            }
            body.push_str("</tr>");
        }
        body.push_str("</tbody></table></div>");
        body.push_str(&format!(
            r#"<div class="msg">{} row(s)</div>"#,
            rows.len()
        ));
    } else if !message.is_empty() {
        body.push_str(&format!(
            r#"<div class="msg">{}</div>"#,
            encode_safe(message)
        ));
    } else {
        body.push_str(r#"<div class="msg">OK</div>"#);
    }

    let mut plan_html = String::new();
    if let Some(p) = plan {
        if sql.trim().to_uppercase().starts_with("EXPLAIN") || p.contains("SemiJoin") || p.contains("SeqScan") || p.contains("HashJoin") {
            // show plan panel for EXPLAIN or when present on selects
        }
        if sql.trim().to_uppercase().starts_with("EXPLAIN") {
            plan_html = format!(
                r#"<section class="panel" style="margin-top:1rem"><div class="panel-h"><h3>Query plan</h3></div><pre class="plan">{}</pre></section>"#,
                encode_safe(p)
            );
        }
    }

    format!(
        r#"<section class="panel"><div class="panel-h"><h3>Result</h3><span class="badge">ok</span></div>{body}</section>{plan}"#,
        body = body,
        plan = plan_html
    )
}

pub fn empty_result() -> String {
    r#"<section class="panel"><div class="panel-h"><h3>Result</h3></div><div class="msg">Run a query to see results here.</div></section>"#.into()
}


pub fn render_login(error: Option<&str>) -> String {
    let err = match error {
        Some(e) => format!(r#"<pre class="errbox">{}</pre>"#, encode_safe(e)),
        None => String::new(),
    };
    format!(
        r#"<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>SQLDB Login</title><style>{css}</style></head>
<body style="display:grid;place-items:center;min-height:100vh">
<div class="panel" style="width:min(420px,92vw)">
  <div class="panel-h"><h3>Sign in to SQLDB Studio</h3></div>
  <form method="post" action="/login" style="padding:1.2rem;display:flex;flex-direction:column;gap:.75rem">
    <label>Username<br/><input name="username" required autofocus
      style="width:100%;padding:.55rem;border-radius:8px;border:1px solid var(--border);background:#0d1520;color:var(--text)"
      value="admin"/></label>
    <label>Password<br/><input name="password" type="password" required
      style="width:100%;padding:.55rem;border-radius:8px;border:1px solid var(--border);background:#0d1520;color:var(--text)"
      value=""/></label>
    <button type="submit" class="primary">Login</button>
    {err}
    <div class="msg">Default bootstrap user: <code>admin</code> / <code>admin</code> (Argon2 hashed). Roles: admin, write, read.</div>
  </form>
</div>
</body></html>"#,
        css = css(),
        err = err,
    )
}
