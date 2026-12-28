use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use tauri::{Manager, RunEvent};

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

const LOOPBACK_HOST: &str = "127.0.0.1";

struct BackendProcess {
    child: Arc<Mutex<Option<Child>>>,
}

impl BackendProcess {
    fn terminate(&self) {
        if let Ok(mut guard) = self.child.lock() {
            if let Some(mut child) = guard.take() {
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}

fn find_repo_root() -> Option<PathBuf> {
    if let Ok(explicit) = std::env::var("ONMYOJI_ROOT") {
        let candidate = PathBuf::from(explicit);
        if candidate.join("scripts").join("gui.py").is_file() {
            return Some(candidate);
        }
    }

    let mut seeds = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        seeds.push(cwd);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            seeds.push(parent.to_path_buf());
        }
    }

    for seed in seeds {
        for ancestor in seed.ancestors() {
            if ancestor.join("scripts").join("gui.py").is_file() {
                return Some(ancestor.to_path_buf());
            }
        }
    }
    None
}

fn find_python(repo_root: &Path) -> PathBuf {
    if let Ok(explicit) = std::env::var("ONMYOJI_PYTHON") {
        let candidate = PathBuf::from(explicit);
        if candidate.is_file() {
            return candidate;
        }
    }

    #[cfg(target_os = "windows")]
    let venv_python = repo_root.join(".venv").join("Scripts").join("python.exe");
    #[cfg(not(target_os = "windows"))]
    let venv_python = repo_root.join(".venv").join("bin").join("python");

    if venv_python.is_file() {
        return venv_python;
    }

    #[cfg(target_os = "windows")]
    return PathBuf::from("python");
    #[cfg(not(target_os = "windows"))]
    return PathBuf::from("python3");
}

fn pick_available_port() -> Result<u16, String> {
    if let Ok(raw) = std::env::var("ONMYOJI_PORT") {
        if let Ok(port) = raw.parse::<u16>() {
            if port > 0 {
                return Ok(port);
            }
        }
    }
    let bind_addr = format!("{LOOPBACK_HOST}:0");
    let listener =
        TcpListener::bind(&bind_addr).map_err(|e| format!("无法分配本地端口：{e}"))?;
    let port = listener
        .local_addr()
        .map_err(|e| format!("无法获取监听端口：{e}"))?
        .port();
    Ok(port)
}

fn spawn_gui_backend(port: u16) -> Result<Child, String> {
    let repo_root = find_repo_root().ok_or_else(|| {
        "未找到 scripts/gui.py。请在项目目录运行，或设置环境变量 ONMYOJI_ROOT 指向仓库根目录。"
            .to_string()
    })?;
    let python = find_python(&repo_root);
    let script = repo_root.join("scripts").join("gui.py");
    let enable_remote = matches!(
        std::env::var("ONMYOJI_REMOTE").as_deref(),
        Ok("1" | "true" | "TRUE" | "yes")
    );

    let mut cmd = Command::new(&python);
    cmd.current_dir(&repo_root)
        .arg(&script)
        .arg("--port")
        .arg(port.to_string())
        .arg("--no-open")
        .stdin(Stdio::null())
        .stdout(Stdio::inherit())
        .stderr(Stdio::inherit());

    if enable_remote {
        cmd.arg("--remote");
    } else {
        cmd.arg("--host").arg(LOOPBACK_HOST);
    }

    #[cfg(target_os = "windows")]
    {
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    cmd.spawn()
        .map_err(|e| format!("启动 Python 后端失败（{}）：{}", python.display(), e))
}

fn check_health(port: u16) -> bool {
    let addr = format!("{LOOPBACK_HOST}:{port}");
    let Ok(sock_addr) = addr.parse() else {
        return false;
    };
    let Ok(mut stream) = TcpStream::connect_timeout(&sock_addr, Duration::from_millis(250)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(250)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(250)));
    let req = format!(
        "GET /api/health HTTP/1.1\r\nHost: {LOOPBACK_HOST}:{port}\r\nConnection: close\r\n\r\n"
    );
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 128];
    let Ok(n) = stream.read(&mut buf) else {
        return false;
    };
    let head = String::from_utf8_lossy(&buf[..n]);
    head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")
}

fn report_boot_error(app: &tauri::AppHandle, message: &str) {
    if let Some(window) = app.get_webview_window("main") {
        let escaped = serde_json::to_string(message).unwrap_or_else(|_| "\"启动失败\"".into());
        let script = format!("window.__showBootError && window.__showBootError({escaped});");
        let _ = window.eval(&script);
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let child_holder: Arc<Mutex<Option<Child>>> = Arc::new(Mutex::new(None));
    let state = BackendProcess {
        child: Arc::clone(&child_holder),
    };

    let app = tauri::Builder::default()
        .manage(state)
        .setup(move |app| {
            let app_handle = app.handle().clone();
            let holder = Arc::clone(&child_holder);

            thread::spawn(move || {
                let port = match pick_available_port() {
                    Ok(p) => p,
                    Err(err) => {
                        report_boot_error(&app_handle, &err);
                        return;
                    }
                };

                let child = match spawn_gui_backend(port) {
                    Ok(c) => c,
                    Err(err) => {
                        report_boot_error(&app_handle, &err);
                        return;
                    }
                };

                if let Ok(mut guard) = holder.lock() {
                    *guard = Some(child);
                }

                let deadline = Instant::now() + Duration::from_secs(15);
                let mut ready = false;
                while Instant::now() < deadline {
                    if check_health(port) {
                        ready = true;
                        break;
                    }
                    if let Ok(mut guard) = holder.lock() {
                        if let Some(ref mut proc) = *guard {
                            if let Ok(Some(status)) = proc.try_wait() {
                                report_boot_error(
                                    &app_handle,
                                    &format!("Python 后端提前退出（状态码：{status}）。"),
                                );
                                return;
                            }
                        }
                    }
                    thread::sleep(Duration::from_millis(120));
                }

                if !ready {
                    report_boot_error(
                        &app_handle,
                        "等待本地托管服务响应超时（15 秒），请检查 Python 依赖或终端日志。",
                    );
                    return;
                }

                if let Some(window) = app_handle.get_webview_window("main") {
                    let target = format!("{}://{LOOPBACK_HOST}:{port}/", "http");
                    if let Ok(url) = url::Url::parse(&target) {
                        let _ = window.navigate(url);
                    }
                }
            });

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("构建阴阳师桌面端失败");

    app.run(|app_handle, event| {
        if matches!(event, RunEvent::Exit) {
            app_handle.state::<BackendProcess>().terminate();
        }
    });
}
