//! JSON-lines bridge to the Python SQLDB engine.
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::Mutex;

pub struct DbBridge {
    child: Child,
    stdin: Mutex<ChildStdin>,
    stdout: Mutex<BufReader<ChildStdout>>,
}

impl DbBridge {
    pub fn spawn(python: &Path, project_root: &Path, data_dir: &Path) -> Result<Self, String> {
        let mut cmd = Command::new(python);
        cmd.arg("-u")
            .arg("-m")
            .arg("sqldb.rpc")
            .arg(data_dir)
            .current_dir(project_root)
            .env(
                "PYTHONPATH",
                format!(
                    "{}{}",
                    project_root.display(),
                    std::env::var("PYTHONPATH")
                        .map(|p| format!(":{}", p))
                        .unwrap_or_default()
                ),
            )
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit());

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("failed to start Python RPC: {e}"))?;
        let stdin = child
            .stdin
            .take()
            .ok_or_else(|| "missing stdin".to_string())?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| "missing stdout".to_string())?;

        let bridge = Self {
            child,
            stdin: Mutex::new(stdin),
            stdout: Mutex::new(BufReader::new(stdout)),
        };
        // health check
        let pong = bridge.request(json!({"cmd": "ping"}))?;
        if pong.get("ok") != Some(&Value::Bool(true)) {
            return Err(format!("RPC ping failed: {pong}"));
        }
        Ok(bridge)
    }

    pub fn request(&self, body: Value) -> Result<Value, String> {
        let line = serde_json::to_string(&body).map_err(|e| e.to_string())?;
        {
            let mut stdin = self
                .stdin
                .lock()
                .map_err(|_| "stdin lock poisoned".to_string())?;
            writeln!(stdin, "{line}").map_err(|e| format!("write RPC: {e}"))?;
            stdin.flush().map_err(|e| format!("flush RPC: {e}"))?;
        }
        let mut stdout = self
            .stdout
            .lock()
            .map_err(|_| "stdout lock poisoned".to_string())?;
        let mut resp_line = String::new();
        stdout
            .read_line(&mut resp_line)
            .map_err(|e| format!("read RPC: {e}"))?;
        if resp_line.is_empty() {
            return Err("RPC process closed".into());
        }
        serde_json::from_str(resp_line.trim()).map_err(|e| format!("bad RPC json: {e}"))
    }

    pub fn execute(&self, sql: &str, session: Option<&str>) -> Result<Value, String> {
        let mut body = json!({"cmd": "execute", "sql": sql});
        if let Some(s) = session {
            body["session"] = json!(s);
        }
        self.request(body)
    }

    pub fn tables(&self, session: Option<&str>) -> Result<Value, String> {
        let mut body = json!({"cmd": "tables"});
        if let Some(s) = session {
            body["session"] = json!(s);
        }
        self.request(body)
    }

    pub fn login(&self, username: &str, password: &str) -> Result<Value, String> {
        self.request(json!({"cmd": "login", "username": username, "password": password}))
    }

    pub fn logout(&self, session: Option<&str>) -> Result<Value, String> {
        let mut body = json!({"cmd": "logout"});
        if let Some(s) = session {
            body["session"] = json!(s);
        }
        self.request(body)
    }

    pub fn whoami(&self, session: Option<&str>) -> Result<Value, String> {
        let mut body = json!({"cmd": "whoami"});
        if let Some(s) = session {
            body["session"] = json!(s);
        }
        self.request(body)
    }
}

impl Drop for DbBridge {
    fn drop(&mut self) {
        let _ = self.request(json!({"cmd": "close"}));
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

pub fn resolve_python() -> PathBuf {
    if let Ok(p) = std::env::var("SQLDB_PYTHON") {
        return PathBuf::from(p);
    }
    // Prefer project venv
    let candidates = [
        PathBuf::from("../.venv/bin/python"),
        PathBuf::from(".venv/bin/python"),
        PathBuf::from("python3"),
        PathBuf::from("python"),
    ];
    for c in candidates {
        if c.as_os_str() == "python3" || c.as_os_str() == "python" {
            return c;
        }
        if c.exists() {
            return c;
        }
    }
    PathBuf::from("python3")
}
