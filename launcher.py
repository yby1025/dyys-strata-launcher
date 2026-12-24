#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Strata Launcher - a local control panel for the GitHub source build of Strata.

Pages: model, GPU selection, parameters, log, and the Strata web UI itself
(embedded as an iframe sub-page).

Standard library only. Serves on http://127.0.0.1:9100.
"""

import copy
import atexit
import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UI = {}          # 桌面窗口句柄等运行期对象（"选择目录"要拿它弹原生对话框）
from urllib.parse import urlparse, parse_qs, quote
import urllib.parse

BASE = os.path.dirname(os.path.abspath(__file__))
# 解释器收尾阶段 __main__ 的全局会被清掉，派补扫助手要用的路径先抓在模块常量里
_SELF = os.path.abspath(__file__)
_PYEXE = sys.executable
WEB = os.path.join(BASE, "web")
PROFILES = os.path.join(BASE, "profiles")
RUNTIME = os.path.join(BASE, "runtime")

CFG_PATH = os.path.join(BASE, "config.json")


def load_cfg():
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cfg(cfg):
    try:
        tmp = CFG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, CFG_PATH)      # 原子替换：写一半被杀也留不下半个 config.json
    except OSError as exc:
        log("config.json write failed: %r" % (exc,))


CFG = load_cfg()
ENGINE_HOST = os.path.join(BASE, "engine_host")   # serve/ 所在，也是 server.py 的工作目录
ENGINE_DIR = os.path.join(BASE, "engine")         # strata.exe 所在
PYTHON = os.path.join(BASE, "python", "python.exe")
SERVER = os.path.join(ENGINE_HOST, "serve", "server.py")
STRATA = BASE
def pkg_rel(p):
    """包内绝对路径 → 相对 BASE（档案/配置存相对，整包搬走不失效）；包外保持绝对。"""
    if not isinstance(p, str) or not p or not os.path.isabs(p):
        return p
    try:
        r = os.path.relpath(p, BASE)
    except ValueError:                      # 跨盘符
        return p
    return p if r.startswith("..") else r


def pkg_abs(p):
    """相对路径 → 包根；绝对路径已失效时按包内子目录锚点试着搬回当前包根。"""
    if not isinstance(p, str) or not p:
        return p
    if not os.path.isabs(p):
        return os.path.join(BASE, p)
    if os.path.exists(p):
        return p
    low = p.replace("/", "\\").lower()
    if not low.endswith("\\"):
        low += "\\"          # 路径本身是目录（如 ...\engine_host）时也能命中锚点
    for anchor in ("\\engine_host\\", "\\engine\\", "\\data\\", "\\runtime\\", "\\profiles\\", "\\python\\"):
        for pos in (low.find(anchor), low.rfind(anchor)):
            if pos >= 0:
                cand = os.path.join(BASE, p[pos + 1:])
                if os.path.exists(cand):
                    return cand
    return p


MODELS = pkg_abs(CFG.get("models_dir") or os.path.join(BASE, "models"))
EXPERT_PROFILE = pkg_abs(CFG.get("expert_profile") or os.path.join(BASE, "data", "expert-profile.bin"))
PRESETS = os.path.join(BASE, "presets.json")

PORT = int(os.environ.get("STRATA_LAUNCHER_PORT", "9100"))
# 只发 127.0.0.1：server 绑的是 IPv4，而 localhost 在 Windows 上常常先解析到 ::1，
# 浏览器拿到 refused 就报“无法访问”。
URL = "http://127.0.0.1:%d/" % PORT
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}   # 只服务本机页面（挡 DNS-rebinding）
PID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")      # 档案 id 白名单（挡路径穿越）
WIN_W, WIN_H = 1920, 1680   # pixel caps; initial frame fits the work area, then user-resizable
NO_WINDOW = 0x08000000
RUN_LOG = os.path.join(RUNTIME, "current.log")       # 引擎输出流：界面日志面板读它，每次启动模型清空
LAUNCH_LOG = os.path.join(RUNTIME, "launcher.log")   # 启动器自身诊断：只追加，不随模型启动被清掉
SRV = None                                           # 本进程绑定的 UI server；建窗失败后 browser() 靠它续命

os.makedirs(RUNTIME, exist_ok=True)


def log(msg):
    line = time.strftime("[%H:%M:%S] ") + msg
    with open(LAUNCH_LOG, "a", encoding="utf-8", errors="replace") as f:
        f.write(line + "\n")


def gpu_list():
    try:
        out = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=index,name,memory.total,memory.used,pcie.link.width.current,pcie.link.gen.max",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW)
        cards = []
        for line in out.stdout.strip().splitlines():
            p = [x.strip() for x in line.split(",")]
            if len(p) < 6:
                continue
            cards.append({
                "index": int(p[0]),
                "name": p[1],
                "mem_total": int(float(p[2])),
                "mem_used": int(float(p[3])),
                "link_width": p[4],
                "gen": p[5],
            })
        return cards
    except Exception as exc:  # nvidia-smi missing / failed
        log("nvidia-smi failed: %r" % (exc,))
        return []


def _rebase_arg(a):
    """args 里的路径元素：相对 → 包根；绝对但失效 → 锚点重定位。非路径值原样。"""
    if not isinstance(a, str) or a.startswith("--"):
        return a
    if os.path.isabs(a):
        return pkg_abs(a)
    if ("\\" in a or "/" in a) and os.path.exists(os.path.join(BASE, a)):
        return os.path.join(BASE, a)
    return a


def _rebase_profile(prof):
    """读档案时把相对路径解析回当前包根（便携包换位置后依然能启动）。"""
    tmpl = prof.get("template") or {}
    for key in ("exe", "cwd", "tokenizer", "log", "own_gguf_dir", "qwen4_mtp"):
        if tmpl.get(key):
            tmpl[key] = pkg_abs(tmpl[key])
    if isinstance(tmpl.get("args"), list):
        tmpl["args"] = [_rebase_arg(a) for a in tmpl["args"]]
    vis = tmpl.get("vision")
    if isinstance(vis, dict):
        for key in ("exe", "mmproj", "model"):
            if vis.get(key):
                vis[key] = pkg_abs(vis[key])
    return prof


def _portable_template(tmpl):
    """写档案前：包内路径一律转相对，随包迁移；包外（模型目录）保持绝对。"""
    for key in ("exe", "cwd", "tokenizer", "log", "own_gguf_dir", "qwen4_mtp"):
        if tmpl.get(key):
            tmpl[key] = pkg_rel(tmpl[key])
    if isinstance(tmpl.get("args"), list):
        tmpl["args"] = [pkg_rel(a) if isinstance(a, str) and not a.startswith("--") else a
                        for a in tmpl["args"]]
    vis = tmpl.get("vision")
    if isinstance(vis, dict):
        for key in ("exe", "mmproj", "model"):
            if vis.get(key):
                vis[key] = pkg_rel(vis[key])
    return tmpl


def load_profiles():
    profiles = []
    if not os.path.isdir(PROFILES):
        return profiles
    for name in sorted(os.listdir(PROFILES)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(PROFILES, name), encoding="utf-8") as f:
                profiles.append(_rebase_profile(json.load(f)))
        except Exception as exc:
            log("bad profile %s: %r" % (name, exc))
    return profiles


def load_presets():
    """Saved presets; empty until the user saves one."""
    if not os.path.exists(PRESETS):
        save_presets([])
        return []
    try:
        with open(PRESETS, encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("presets") if isinstance(data, dict) else data
        return list(items or [])
    except Exception as exc:
        log("bad presets.json: %r" % (exc,))
        return []


def save_presets(presets):
    tmp = PRESETS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"presets": presets}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PRESETS)


def strip_flag(args, flag):
    out, i = [], 0
    while i < len(args):
        if args[i] == flag:
            i += 1
            if i < len(args) and not str(args[i]).startswith("--"):
                i += 1
            continue
        out.append(args[i])
        i += 1
    return out


def build_config(profile, gpus, knobs, layer_split, port):
    cfg = copy.deepcopy(profile["template"])
    args = list(cfg.get("args", []))
    for knob in profile.get("knobs", []):
        key = knob["key"]
        value = knobs.get(key, knob.get("value"))
        if knob.get("target") == "config":
            cfg[key] = value
            continue
        flag = knob["flag"]
        args = strip_flag(args, flag)
        if value is None or value == "":
            continue
        args += [flag, str(value)]

    args = strip_flag(args, "--layer-split")
    if len(gpus) > 1:
        args += ["--layer-split", (layer_split or "auto")]

    cfg["args"] = args
    cfg.pop("args_written", None)
    cfg.pop("state_epoch", None)
    cfg["gpu"] = gpus if len(gpus) > 1 else gpus[0]
    cfg["gpu_order"] = "as_given"
    cfg["gpus_asked"] = True
    cfg["gpu_cards"] = {str(c["index"]): c["name"] for c in gpu_list()}
    cfg["port"] = int(port)
    cfg["open_browser"] = False
    return cfg


def http_ok(port, path="/health", timeout=1.5):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def health_model(port, timeout=1.5):
    """端口上服务自报的模型名（/health 的 model 字段）；拿不到返回 None。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=timeout) as r:
            if r.status != 200:
                return None
            return (json.loads(r.read().decode("utf-8", "replace")) or {}).get("model")
    except Exception:
        return None


def _loopback_origin(value):
    """Origin/Referer 必须指向本启动器（回环名 + 本端口）；rebinding 的域名过不了。"""
    try:
        u = urlparse(value)
        return (u.scheme in ("http", "https")
                and (u.hostname or "").lower() in LOOPBACK_HOSTS
                and (u.port or PORT) == PORT)
    except ValueError:
        return False


def port_busy(port):
    s = socket.socket()
    s.settimeout(0.1)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def _listening_map():
    """One netstat pass -> {local port: owning pid} for LISTENING TCP sockets.

    Authoritative without connecting: on machines where loopback SYNs to closed
    ports are dropped (a connect-probe then waits out its full timeout), reading
    the listener table costs one subprocess instead of seconds per profile.
    """
    try:
        # netstat prints in the OEM/ANSI codepage on a Chinese Windows, so read bytes.
        raw = subprocess.run(["netstat", "-ano", "-p", "TCP"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=15,
                             creationflags=NO_WINDOW).stdout or b""
        out = raw.decode("mbcs", "replace")
    except Exception:
        return {}
    m = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP" or parts[3].upper() != "LISTENING":
            continue
        try:
            m[int(parts[1].rsplit(":", 1)[1])] = int(parts[-1])
        except (ValueError, IndexError):
            continue
    return m


def listening_pid(port):
    """PID holding a local TCP listening port (netstat, no admin needed)."""
    return _listening_map().get(port)


class State:
    def __init__(self):
        self.lock = threading.RLock()
        self.state = "idle"          # idle | updating | starting | running | stopping
        self.pid = None
        self.port = None
        self.profile_id = None
        self.model_name = None
        self.started_at = None
        self.message = "未运行"
        self.proc = None
        self.log_offset = 0

    def snapshot(self):
        with self.lock:
            return {
                "state": self.state,
                "pid": self.pid,
                "port": self.port,
                "profile_id": self.profile_id,
                "model_name": self.model_name,
                "started_at": self.started_at,
                "uptime": (time.time() - self.started_at) if self.started_at else 0,
                "message": self.message,
                "log_offset": self.log_offset,
            }


S = State()


def adopt_running():
    """After a launcher restart, pick up a server that is already listening on a known port."""
    lm = _listening_map()
    if not lm:
        return False
    for prof in load_profiles():
        tmpl = prof.get("template") or {}
        port = int(tmpl.get("port") or 0)
        if not port or port not in lm:
            continue
        # 只接管确认是这份档案的服务：/health 自报模型名必须对得上，
        # 别的模型（或别的程序）占着同端口时宁可不管，也不贴错标签。
        want = tmpl.get("model_name") or prof.get("id")
        if health_model(port, timeout=1.0) != want:
            continue
        pid = lm[port]
        with S.lock:
            S.state = "running"
            S.port = port
            S.pid = pid
            S.profile_id = prof.get("id")
            S.model_name = "%s %s" % (prof.get("name"), prof.get("quant", ""))
            S.started_at = time.time()
            S.message = "运行中"
        log("adopted an already running server: %s on port %d (pid %s)"
            % (prof.get("id"), port, pid))
        return True
    return False


def run_update():
    log("---- 引擎更新检查（只读签名 feed，不自动下载） ----")
    try:
        _s = upd_check(timeout=60)
        _rows = _s.get("shapes") or []
        _newer = [r for r in _rows if r.get("status") != "current"]
        _names = "、".join("%s %s" % (r.get("title") or r.get("shape"), r.get("installed") or "-") for r in _rows) or "没有形状引擎"
        if _newer:
            log("  有新版引擎：%s（停止模型后点左下「检查更新」升级）" % "、".join(
                "%s %s→%s" % (r.get("title") or r.get("shape"), r.get("installed") or "无", r.get("offered")) for r in _newer))
        else:
            log("  引擎已是最新（%s）" % _names)
    except Exception as _exc:
        log("  更新检查失败（继续启动）：%r" % (_exc,))


def start_flow(cfg, cfg_path, check_update, port):
    with S.lock:
        S.state = "updating" if check_update else "starting"
        S.message = "检查更新中" if check_update else "加载中"

    if check_update:
        run_update()

    log("---- starting server.py  port=%d  config=%s ----" % (port, cfg_path))
    with S.lock:
        S.state = "starting"
        S.message = "加载模型"

    out = open(RUN_LOG, "a", encoding="utf-8", errors="replace")
    try:
        try:
            proc = subprocess.Popen(
                [PYTHON, "-m", "serve.server", "--engine", "strata", "--config", cfg_path, "--port", str(port)],
                cwd=cfg.get("cwd", ENGINE_HOST),
                # 子进程管道输出必须按 UTF-8，否则中文 Windows 下是 GBK，而 /api/log 按 UTF-8 解 → 乱码
                env=dict(os.environ, LOCALAPPDATA=os.path.join(BASE, "data", "appdata"),
                         PYTHONIOENCODING="utf-8", PYTHONUTF8="1"),
                stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                creationflags=NO_WINDOW | 0x00000200)  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        except Exception as exc:
            # daemon 线程里抛异常只会静默死掉，state 会永远卡在 starting/updating
            with S.lock:
                S.state = "idle"
                S.message = "启动失败：%s" % exc
                S.pid = None
                S.proc = None
                S.started_at = None
            log("server spawn failed: %r" % (exc,))
            return
    finally:
        out.close()   # 子进程已拿到句柄副本；父进程这份不关，每次启动泄漏一个

    with S.lock:
        S.proc = proc
        S.pid = proc.pid
        S.port = port
        S.started_at = time.time()

    deadline = time.time() + 900
    while time.time() < deadline:
        if proc.poll() is not None:
            with S.lock:
                S.state = "idle"
                S.message = "进程退出 (code %s)" % proc.returncode
                S.pid = None
                S.proc = None
                S.started_at = None
            log("server exited with code %s" % proc.returncode)
            return
        if http_ok(port):
            with S.lock:
                S.state = "running"
                S.message = "运行中"
            log("---- server ready on http://localhost:%d ----" % port)
            return
        time.sleep(2)

    # 超时不能只改状态：进程还在后台吃显存加载，界面却显示"未运行"，再点启动会双开，
    # 且 idle 状态下停止按钮够不着它。强杀整树并清空运行期字段。
    log("start timed out after 900s; killing pid %s" % proc.pid)
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True, creationflags=NO_WINDOW, timeout=30)
    except Exception as exc:
        log("timeout kill failed: %r" % (exc,))
    try:
        proc.wait(timeout=10)
    except Exception:
        pass
    with S.lock:
        S.state = "idle"
        S.message = "启动超时（加载进程已终止）"
        S.pid = None
        S.proc = None
        S.port = None
        S.started_at = None


def do_stop():
    with S.lock:
        proc, pid = S.proc, S.pid
        S.state = "stopping"
        S.message = "停止中"
    if pid:
        log("---- stopping pid %s ----" % pid)
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, creationflags=NO_WINDOW, timeout=30)
        except Exception as exc:
            log("taskkill failed: %r" % (exc,))
    if proc:
        try:
            proc.wait(timeout=20)
        except Exception:
            pass
    time.sleep(1)
    with S.lock:
        S.state = "idle"
        S.pid = None
        S.proc = None
        S.port = None
        S.started_at = None
        S.message = "未运行"
    log("---- stopped ----")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        pass

    # ---------- helpers ----------
    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, ctype):
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def guard(self, api=False):
        """只服务本机启动器页面：Host 必须是回环名（挡 DNS-rebinding）；
        API 请求再验 Origin/Referer，并拒绝表单类 Content-Type（挡跨站 CSRF）。"""
        host = (self.headers.get("Host") or "").strip()
        if host:
            try:
                u = urlparse("http://" + host)
                hn, hp = (u.hostname or "").lower(), u.port
            except ValueError:
                hn, hp = "", None
            if hn not in LOOPBACK_HOSTS or (hp is not None and hp != PORT):
                return False
        if api:
            src = self.headers.get("Origin") or self.headers.get("Referer")
            if src and not _loopback_origin(src):
                return False
            ct = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ct in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
                return False
        return True

    # ---------- routes ----------
    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        if not self.guard(api=p.startswith("/api/")):
            return self.send_json({"ok": False, "error": "拒绝访问：来源不是本机启动器"}, 403)
        if p in ("/", "/index.html"):
            # Stamp the saved theme into <html> so the very first paint is already right;
            # WebView2's localStorage cannot be trusted to survive a relaunch.
            try:
                with open(os.path.join(WEB, "index.html"), "r", encoding="utf-8") as f:
                    page = f.read()
                page = page.replace('<html lang="zh-CN">',
                                    '<html lang="zh-CN" data-theme="%s">' % ui_get_theme(), 1)
                body = page.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(body)
                return
            except OSError:
                return self.send_file(os.path.join(WEB, "index.html"), "text/html; charset=utf-8")
        if p == "/app.css":
            return self.send_file(os.path.join(WEB, "app.css"), "text/css; charset=utf-8")
        if p == "/app.js":
            return self.send_file(os.path.join(WEB, "app.js"), "application/javascript; charset=utf-8")
        if p == "/addmodel.js":
            return self.send_file(os.path.join(WEB, "addmodel.js"), "application/javascript; charset=utf-8")
        if p == "/author.png":
            return self.send_file(os.path.join(WEB, "author.png"), "image/png")
        if p == "/api/setup/scan":
            qs = parse_qs(u.query or "")
            job = SCAN_JOBS.get((qs.get("id") or [""])[0])
            if job is None:
                return self.send_json({"state": "gone"}, 404)
            return self.send_json(scan_snapshot(job))
        if p == "/api/setup/prepare":
            qs = parse_qs(u.query or "")
            job = PREP_JOBS.get((qs.get("id") or [""])[0])
            if job is None:
                return self.send_json({"state": "gone"}, 404)
            return self.send_json(prepare_snapshot(job))
        if p == "/api/upd/status":
            with UPD_LOCK:
                return self.send_json({"ok": True, "state": UPD["state"], "percent": UPD["percent"],
                                       "message": UPD["message"], "lines": UPD["lines"],
                                       "result": UPD["result"], "summary": UPD["summary"],
                                       "check": {"state": UPD_CHK["state"], "error": UPD_CHK["error"],
                                                 "elapsed": int(time.time() - UPD_CHK["started"]) if UPD_CHK["started"] else 0},
                                       "at": UPD["at"]})
        if p == "/api/catalog":
            qs = parse_qs(u.query or "")
            job = CATALOG_JOBS.get((qs.get("id") or [""])[0])
            if job is None:
                return self.send_json({"state": "gone"}, 404)
            return self.send_json(catalog_snapshot(job))
        if p == "/api/dl":
            qs = parse_qs(u.query or "")
            job = DL_JOBS.get((qs.get("id") or [""])[0])
            if job is None:
                return self.send_json({"state": "gone"}, 404)
            return self.send_json(dl_snapshot(job))
        if p == "/api/state":
            profiles = []
            for pr in load_profiles():
                item = {k: pr.get(k) for k in
                        ("id", "name", "quant", "note", "size_gb", "tags",
                         "gpu_default", "layer_split_default", "knobs", "adapt")}
                item["port"] = (pr.get("template") or {}).get("port")
                profiles.append(item)
            return self.send_json({
                "profiles": profiles,
                "presets": load_presets(),
                "gpus": gpu_list(),
                "status": S.snapshot(),
                "theme": ui_get_theme(),
                "setup": setup_state(),
                "paths": {"strata": STRATA, "terminal": ENGINE_HOST, "config_dir": ENGINE_HOST,
                          "launcher": BASE, "engine": ENGINE_DIR, "models": MODELS},
                "dl_dir": load_cfg().get("dl_dir") or "",
            })
        if p == "/api/theme":
            q = parse_qs(u.query)
            theme = ui_set_theme((q.get("t") or ["dark"])[0])
            log("theme: %s" % theme)
            return self.send_json({"ok": True, "theme": theme})
        if p == "/api/status":
            snap = S.snapshot()
            snap["gpus"] = gpu_list()
            snap["health"] = bool(snap["port"]) and http_ok(snap["port"])
            return self.send_json(snap)
        if p == "/api/log":
            q = parse_qs(u.query)
            off = int((q.get("offset") or ["0"])[0] or 0)
            try:
                size = os.path.getsize(RUN_LOG)
                if off > size:
                    off = 0
                with open(RUN_LOG, "rb") as f:
                    f.seek(off)
                    data = f.read(400000)
                with S.lock:
                    S.log_offset = off + len(data)
                return self.send_json({"text": data.decode("utf-8", "replace"),
                                       "offset": off + len(data), "size": size})
            except OSError:
                return self.send_json({"text": "", "offset": 0, "size": 0})
        self.send_error(404)

    def do_POST(self):
        if not self.guard(api=True):
            return self.send_json({"ok": False, "error": "拒绝访问：来源不是本机启动器"}, 403)
        u = urlparse(self.path)
        p = u.path
        if p == "/api/setup/scan":
            # 起一个后台扫描任务，立刻返回：大目录（几十万文件）不该把界面卡在“扫描中”
            req = self.body()
            root = (req.get("models_dir") or MODELS or "").strip()
            job = scan_start(root)
            log("setup: scan job %s started on %s" % (job["id"], root))
            return self.send_json({"ok": True, "job": job["id"], "root": root})

        if p == "/api/setup/scan/cancel":
            req = self.body()
            job = SCAN_JOBS.get(str(req.get("job") or ""))
            if job:
                job["cancel"] = True
            return self.send_json({"ok": True})

        if p == "/api/setup/prepare":
            req = self.body()
            try:
                job = prepare_start((req.get("path") or "").strip())
            except Exception as exc:                           # noqa: BLE001
                return self.send_json({"ok": False, "error": str(exc)}, 400)
            log("setup: prepare job %s started on %s" % (job["id"], job["path"]))
            return self.send_json({"ok": True, "job": job["id"], "out": job["out"]})

        if p == "/api/setup/prepare/cancel":
            req = self.body()
            job = PREP_JOBS.get(str(req.get("job") or ""))
            if job:
                job["cancel"] = True
                proc = job.get("proc")
                if proc is not None:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
            return self.send_json({"ok": True})

        if p == "/api/catalog":
            job = catalog_start()
            log("catalog: job %s started" % job["id"])
            return self.send_json({"ok": True, "job": job["id"]})

        if p == "/api/dl":
            req = self.body()
            try:
                job = dl_start(req)
            except ValueError as exc:
                return self.send_json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:
                log("dl: start failed: %r" % (exc,))
                return self.send_json({"ok": False, "error": "下载没起来：%s" % exc}, 500)
            if job["state"] == "done":
                return self.send_json({"ok": True, "job": "", "state": "done", "note": job["note"]})
            log("dl: job %s started %s -> %s" % (job["id"], job["file"], job["dest"]))
            return self.send_json({"ok": True, "job": job["id"]})

        if p == "/api/dl/cancel":
            req = self.body()
            job = DL_JOBS.get(str(req.get("job") or ""))
            if job:
                job["cancel"] = True
                resp = job.get("resp")
                if resp is not None:
                    try:
                        resp.close()          # 立刻把阻塞中的 read 打断
                    except Exception:
                        pass
            return self.send_json({"ok": True})

        if p == "/api/setup/pick-dir":
            req = self.body()
            try:
                path = pick_dir((req.get("initial") or "").strip() or MODELS,
                                (req.get("desc") or "").strip() or None)
            except Exception as exc:
                log("setup: pick-dir failed: %r" % (exc,))
                return self.send_json({"ok": False, "error": "打开选目录对话框失败：%s" % exc}, 500)
            log("setup: pick-dir -> %r" % (path,))
            return self.send_json({"ok": True, "path": path or ""})

        if p == "/api/setup/profile":
            req = self.body()
            try:
                prof = make_profile(req)
            except Exception as exc:
                log("setup: profile failed: %r" % (exc,))
                return self.send_json({"ok": False, "error": str(exc)}, 400)
            return self.send_json({"ok": True, "profile": prof["id"], "path": prof["path"],
                                   "adapt": prof.get("adapt")})

        if p == "/api/models/adapt":
            req = self.body()
            pid = str(req.get("id") or "").strip()
            if not pid or not PID_RE.fullmatch(pid):
                return self.send_json({"ok": False, "error": "档案 id 不合法"}, 400)
            ppath = os.path.join(PROFILES, pid + ".json")
            if not os.path.isfile(ppath):
                return self.send_json({"ok": False, "error": "找不到档案：%s" % pid}, 404)
            with open(ppath, encoding="utf-8") as f:
                prof = json.load(f)
            tmpl = prof.get("template") or {}
            args = list(tmpl.get("args") or [])
            # 模型目录以 own_gguf_dir 为准：Qwen4 档案的 --pack/--native 指向包内
            # prepared 产物，dirname 不是模型目录，拿它当旧根会把产物路径改坏
            old = (tmpl.get("own_gguf_dir") or "").strip()
            if not old:
                for i, a in enumerate(args):
                    if a in ("--pack", "--native") and i + 1 < len(args):
                        v = args[i + 1]
                        old = os.path.dirname(v) if a == "--native" else os.path.dirname(v.rstrip("\\/"))
                        break
            new = (req.get("path") or "").strip()
            if new and os.path.isdir(new) and old and os.path.normcase(new) != os.path.normcase(pkg_abs(old)):
                # 模型目录搬过家：args 里的旧根整体替换到新根
                args = [a.replace(old, new) if isinstance(a, str) else a for a in args]
                tmpl["args"] = args
                log("adapt: %s model dir moved %s -> %s" % (pid, old, new))
                old = new
            pdir = new or pkg_abs(old)
            if not pdir or not os.path.isdir(pdir):
                return self.send_json({"ok": False, "error": "模型目录不存在（搬走了？）：%s；可在请求里带 path 指定新位置" % (pdir or "未知")}, 400)
            with S.lock:
                busy = S.state != "idle" and S.profile_id == pid
            if busy:
                return self.send_json({"ok": False, "error": "这个模型正在运行，先停止再重适配"}, 409)
            try:
                rep = adapt_model(pdir, pid, force=bool(req.get("force")))
            except Exception as exc:
                log("adapt failed (%s): %r" % (pid, exc))
                return self.send_json({"ok": False, "error": str(exc)}, 500)
            if rep.get("tokenizer"):
                tmpl["tokenizer"] = rep["tokenizer"]
            if rep.get("expert_profile"):
                if "--expert-profile" in args:
                    args[args.index("--expert-profile") + 1] = rep["expert_profile"]
                else:
                    args += ["--expert-profile", rep["expert_profile"]]
            tmpl["args"] = args
            prof["template"] = _portable_template(tmpl)
            prof["adapt"] = rep
            with open(ppath, "w", encoding="utf-8") as f:
                json.dump(prof, f, ensure_ascii=False, indent=1)
            log("adapt: rewrote profile %s" % pid)
            return self.send_json({"ok": True, "id": pid, "adapt": rep})

        if p == "/api/profile/delete":
            req = self.body()
            pid = str(req.get("id") or "").strip()
            if not pid or not PID_RE.fullmatch(pid):
                return self.send_json({"ok": False, "error": "档案 id 不合法（只允许小写字母、数字、连字符）"}, 400)
            with S.lock:
                busy = S.state != "idle" and S.profile_id == pid
                now = S.state
            if busy:
                return self.send_json({"ok": False, "error": "这个模型正在运行（%s），先点停止再删" % now}, 409)
            path = os.path.join(PROFILES, pid + ".json")
            if not os.path.exists(path):
                return self.send_json({"ok": False, "error": "找不到档案文件：%s" % pid}, 404)
            try:
                os.remove(path)
                shutil.rmtree(os.path.join(BASE, "data", "tok", pid), ignore_errors=True)
            except OSError as exc:
                log("profile delete failed (%s): %r" % (pid, exc))
                return self.send_json({"ok": False, "error": "删不掉：%s" % exc}, 500)
            log("profile deleted: %s" % pid)
            return self.send_json({"ok": True, "id": pid})

        if p == "/api/start":
            req = self.body()
            # 先在锁里占坑再往下做校验：两个请求同时进来时只有一个能继续，否则会拉起两个引擎。
            with S.lock:
                st = S.state
                claimed = st == "idle"
                if claimed:
                    S.state = "starting"
                    S.message = "准备启动"
            done = False
            try:
                if not claimed:
                    # Switching from one model to another: close the running one first instead
                    # of refusing, otherwise "启动" on a preset fails whenever anything else runs.
                    if st not in ("running", "starting"):
                        return self.send_json({"ok": False, "error": "正在切换状态，稍等一下"}, 409)
                    log("---- switching model: stopping the running one first ----")
                    do_stop()
                    for _ in range(120):
                        with S.lock:
                            if S.state == "idle":
                                break
                        time.sleep(0.5)
                    else:
                        return self.send_json({"ok": False, "error": "旧模型没能停掉"}, 500)
                    with S.lock:                 # 停完重新占坑，别让中间的 idle 被别人抢走
                        if S.state != "idle":
                            return self.send_json({"ok": False, "error": "别的请求正在启动，稍等一下"}, 409)
                        S.state = "starting"
                        S.message = "准备启动"
                pid_ = req.get("profile_id")
                profile = next((x for x in load_profiles() if x.get("id") == pid_), None)
                if not profile:
                    return self.send_json({"ok": False, "error": "未知模型配置"}, 400)
                try:
                    gpus = [int(g) for g in (req.get("gpus") or profile.get("gpu_default") or [])]
                    port = int(req.get("port") or profile["template"].get("port") or 8080)
                except (TypeError, ValueError):
                    return self.send_json({"ok": False, "error": "显卡序号或端口不对"}, 400)
                if not gpus:
                    return self.send_json({"ok": False, "error": "至少选一张显卡"}, 400)
                if port_busy(port):
                    # 端口上已有服务：先验明正身（/health 自报模型名 == 这份档案），
                    # 是同一模型才接管；不是就拒绝，绝不把别的模型贴成本档案。
                    if http_ok(port):
                        want = (profile.get("template") or {}).get("model_name") or profile["id"]
                        live = health_model(port)
                        if live != want:
                            return self.send_json({"ok": False, "error": "端口 %d 上跑的是另一个模型（%s），不是 %s；先停掉它或换个端口" % (port, live or "身份不明", want)}, 409)
                        lpid = listening_pid(port)
                        with S.lock:
                            S.state = "running"
                            S.port = port
                            S.pid = lpid
                            S.profile_id = profile["id"]
                            S.model_name = "%s %s" % (profile["name"], profile.get("quant", ""))
                            S.started_at = time.time()
                            S.message = "运行中"
                        log("port %d already serving %s (pid %s) - adopted"
                            % (port, profile["id"], lpid))
                        done = True
                        return self.send_json({"ok": True, "port": port, "adopted": True})
                    return self.send_json({"ok": False, "error": "端口 %d 已被别的程序占用" % port}, 409)

                cfg = build_config(profile, gpus, req.get("knobs") or {},
                                   req.get("layer_split"), port)
                cfg_path = os.path.join(RUNTIME, "config-%s.json" % profile["id"])
                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=1)

                with open(RUN_LOG, "w", encoding="utf-8") as f:
                    f.write("")
                with S.lock:
                    S.log_offset = 0
                    S.profile_id = profile["id"]
                    S.model_name = "%s %s" % (profile["name"], profile.get("quant", ""))
                    S.port = port
                    S.state = "updating"
                    S.message = "准备启动"
                threading.Thread(target=start_flow, daemon=True,
                                 args=(cfg, cfg_path, bool(req.get("check_update")), port)).start()
                done = True
                return self.send_json({"ok": True, "port": port, "config": cfg_path})
            finally:
                if not done:                 # 中途任何早退都把占坑退回去
                    with S.lock:
                        if S.state in ("starting", "updating") and S.pid is None:
                            S.state = "idle"
                            S.message = "未运行"
        if p == "/api/presets":
            req = self.body()
            action = (req.get("action") or "save").lower()
            items = load_presets()
            if action == "delete":
                pid = req.get("id")
                if not pid:
                    return self.send_json({"ok": False, "error": "缺少 id"}, 400)
                items = [x for x in items if x.get("id") != pid]
                save_presets(items)
                log("preset deleted: %s" % pid)
                return self.send_json({"ok": True, "presets": items})
            if action != "save":
                return self.send_json({"ok": False, "error": "未知操作"}, 400)

            name = (req.get("name") or "").strip()
            if not name:
                return self.send_json({"ok": False, "error": "预设需要一个名字"}, 400)
            profile_id = req.get("profile_id")
            profile = next((x for x in load_profiles() if x.get("id") == profile_id), None)
            if not profile:
                return self.send_json({"ok": False, "error": "未知模型配置"}, 400)
            gpus = [int(g) for g in (req.get("gpus") or [])]
            if not gpus:
                return self.send_json({"ok": False, "error": "预设至少要有一张显卡"}, 400)
            try:
                port = int(req.get("port") or profile["template"].get("port") or 8080)
            except (TypeError, ValueError):
                return self.send_json({"ok": False, "error": "端口不对"}, 400)

            item = {
                "id": req.get("id") or ("preset-%s" % time.strftime("%Y%m%d%H%M%S")),
                "name": name,
                "profile_id": profile_id,
                "gpus": gpus,
                "port": port,
                "layer_split": req.get("layer_split") or "",
                "knobs": req.get("knobs") or {},
                "note": (req.get("note") or "").strip(),
                "saved_at": time.strftime("%Y-%m-%d %H:%M"),
            }
            items = [x for x in items if x.get("id") != item["id"]] + [item]
            save_presets(items)
            log("preset saved: %s (%s)" % (name, item["id"]))
            return self.send_json({"ok": True, "presets": items, "preset": item})

        if p == "/api/upd/check":
            upd_cached()
            started = upd_check_start()
            return self.send_json({"ok": True, "started": started, "summary": UPD["summary"]})

        if p == "/api/upd/feed":
            req = self.body()
            url = (req.get("url") or "").strip()
            cfg = load_cfg()
            if url:
                cfg["update_feed"] = url
            else:
                cfg.pop("update_feed", None)
            save_cfg(cfg)
            log("update feed set to %r" % (url or "(默认 GitHub)"))
            return self.send_json({"ok": True, "url": url})

        if p == "/api/upd/run":
            with S.lock:
                busy = S.state != "idle"
                now = S.state
            if busy:
                return self.send_json({"ok": False, "error": "模型正在运行（%s），先点停止再更新引擎" % now}, 409)
            with UPD_LOCK:
                if UPD["state"] == "running":
                    return self.send_json({"ok": False, "error": "已经在更新了"}, 409)
                UPD.update({"state": "running", "percent": 0, "message": "读取更新源…",
                            "lines": [], "result": None})
            threading.Thread(target=upd_flow, daemon=True).start()
            return self.send_json({"ok": True})

        if p == "/api/stop":
            with S.lock:
                running = S.state != "idle"
            if not running:
                return self.send_json({"ok": True, "note": "本来就没有运行"})
            threading.Thread(target=do_stop, daemon=True).start()
            return self.send_json({"ok": True})
        if p == "/api/clear-log":
            with S.lock:
                running = S.state != "idle"
                if running:
                    # 子进程还握着写句柄：在位截断后它仍按旧偏移写，文件中部会留一片 NUL。
                    # 运行中只把读取游标推到末尾（等于清屏），文件本身不动。
                    S.log_offset = os.path.getsize(RUN_LOG) if os.path.isfile(RUN_LOG) else 0
            if running:
                return self.send_json({"ok": True,
                                       "note": "模型在运行：已清屏，日志文件仍在追加（没有截断，避免写坏）"})
            try:
                with open(RUN_LOG, "w", encoding="utf-8") as f:
                    f.truncate(0)
            except OSError as exc:
                return self.send_json({"ok": False, "error": "清空日志失败：%s" % exc}, 500)
            with S.lock:
                S.log_offset = 0
            return self.send_json({"ok": True})
        if p == "/api/open-log":
            try:
                os.startfile(RUNTIME)
            except Exception as exc:
                return self.send_json({"ok": False, "error": str(exc)}, 500)
            return self.send_json({"ok": True})
        self.send_error(404)


def _confirm(text, title="东岳游隼-Strata-快速启动器"):
    try:
        import ctypes
        MB_YESNO, MB_ICONQUESTION, MB_TOPMOST = 0x04, 0x20, 0x40000
        return ctypes.windll.user32.MessageBoxW(
            None, text, title, MB_YESNO | MB_ICONQUESTION | MB_TOPMOST) == 6
    except Exception as exc:
        # Confirmation dialogs that can't be shown are treated as "not confirmed": better to keep the window open
        # than to silently stop a running model by mistake.
        log("confirm dialog failed (%r); treating as not confirmed" % (exc,))
        return False


def _work_area():
    """Physical screen size plus the display scale.

    The process declares per-monitor DPI awareness, so GetSystemMetrics already reports
    real pixels; the scale is only needed by the page, which has to shrink its own CSS
    box because WebView2 hands it a viewport measured in pixels while rasterising at the
    display scale.
    """
    try:
        import ctypes
        u = ctypes.windll.user32
        aw, ah = int(u.GetSystemMetrics(0)), int(u.GetSystemMetrics(1))
        try:
            hdc = u.GetDC(0)
            dpi = int(ctypes.windll.gdi32.GetDeviceCaps(hdc, 88))  # LOGPIXELSX
            u.ReleaseDC(0, hdc)
        except Exception:
            dpi = 96
        if dpi in (0, 96):
            # A DPI-unaware process is lied to by GetDeviceCaps; the user's real setting
            # lives in the registry, and pywebview still scales by it.
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                    r"Control Panel\Desktop\WindowMetrics") as k:
                    dpi = int(winreg.QueryValueEx(k, "AppliedDPI")[0])
            except Exception:
                pass
        scale = dpi / 96.0 if dpi else 1.0
        if scale <= 0:
            scale = 1.0
        return aw, ah, scale
    except Exception:
        return 1920, 1080, 1.0


def _set_titlebar_dark(dark):
    """Match the native caption bar to the page theme (DWMWA_USE_IMMERSIVE_DARK_MODE)."""
    try:
        import ctypes
        u = ctypes.windll.user32
        dwm = ctypes.windll.dwmapi
        hwnd = u.FindWindowW(None, "东岳游隼-Strata-快速启动器")
        if not hwnd:
            return False
        val = ctypes.c_int(1 if dark else 0)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
        # force a non-client repaint so the new colour shows immediately
        u.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0027)
        return True
    except Exception:
        return False


def ui_set_theme(theme):
    theme = "light" if theme == "light" else "dark"
    try:
        with open(os.path.join(RUNTIME, "ui.json"), "w", encoding="utf-8") as f:
            json.dump({"theme": theme}, f)
    except OSError:
        pass
    _set_titlebar_dark(theme != "light")
    return theme


def ui_get_theme():
    try:
        with open(os.path.join(RUNTIME, "ui.json"), "r", encoding="utf-8") as f:
            return "light" if json.load(f).get("theme") == "light" else "dark"
    except Exception:
        return "dark"


def _decorate_window(title, icon_path):
    """Dark title bar, our icon, and a native resize so the WebView2 surface matches the frame."""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    dwm = ctypes.windll.dwmapi
    for _ in range(120):
        found = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd, _lp, _found=found):
            buf = ctypes.create_unicode_buffer(256)
            u.GetWindowTextW(hwnd, buf, 256)
            if buf.value == title:
                _found.append(hwnd)
            return True

        u.EnumWindows(WNDENUMPROC(cb), 0)
        if found:
            hwnd = found[0]
            try:
                on = ctypes.c_int(1 if ui_get_theme() != "light" else 0)
                dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), ctypes.sizeof(on))
            except Exception:
                pass
            try:
                IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x10, 0x40
                hicon = u.LoadImageW(None, icon_path, IMAGE_ICON, 0, 0,
                                     LR_LOADFROMFILE | LR_DEFAULTSIZE)
                if hicon:
                    u.SendMessageW(hwnd, 0x0080, 1, hicon)   # WM_SETICON, ICON_BIG
                    u.SendMessageW(hwnd, 0x0080, 0, hicon)   # ICON_SMALL
            except Exception:
                pass
            return
        time.sleep(0.1)


SCAN_JOBS = {}           # 扫描任务表：id -> job，前端轮询进度用
SCAN_SECONDS = 120       # 一次扫描最多跑多久（慢盘/超大目录不无限等）
SCAN_DIRS = 40000        # 最多看多少个目录
SCAN_DEPTH = 3           # 从给的根往下最多钻 3 层
SCAN_SKIP = {"$recycle.bin", "system volume information", "windows", "node_modules",
             ".git", "__pycache__", "appdata", "temp", ".venv", "site-packages"}

# Qwen4 prepare：产物一律写包内 data\prepared\<目录名>\，换机器带着包走，
# 没带产物就在新机器上对分片 gguf 重跑一次（工具已随包：engine_host\tools）。
PREP_ROOT = os.path.join(BASE, "data", "prepared")
PREP_JOBS = {}           # id -> job；同一时刻只跑一个 prepare（写 24 GB，别并发）
TOOLS_DIR = os.path.join(ENGINE_HOST, "tools")


def setup_state():
    cfg = load_cfg()
    return {
        "done": bool(cfg.get("done")),
        "models_dir": MODELS,
        "expert_profile": EXPERT_PROFILE,
        "expert_profile_ok": os.path.exists(EXPERT_PROFILE),
        "python_ok": os.path.exists(PYTHON),
        "engine_ok": os.path.exists(os.path.join(ENGINE_DIR, "strata.exe")),
        "port": PORT,
    }


# ---------------------------------------------------------------- 引擎一键更新
# 走包里自带的那套官方更新器（engine_host/strata_cli + strata_control.updater）：
# 读 GitHub Release 上带签名的 strata-feed.json，下载、验签、验每个文件的 SHA-256、
# 试启动一次（--version），通过了才把新引擎放到旧版旁边，旧版留着可回滚。
# 我们只负责：把它的 jsonl 进度折成界面能用的一行，以及别让它碰 Control / app。
UPD = {"state": "idle", "percent": 0, "message": "", "lines": [], "result": None,
       "summary": None, "at": ""}
UPD_LOCK = threading.Lock()
UPD_CLI = "import sys; from strata_cli.cli import main; sys.exit(main(sys.argv[1:]))"


def upd_env():
    """便携版的子进程环境：C 盘零写入，且 forbid-acquire 一律清掉（更新本来就要联网）。"""
    env = dict(os.environ)
    env["LOCALAPPDATA"] = os.path.join(BASE, "data", "appdata")
    env["TEMP"] = env["TMP"] = os.path.join(BASE, "data", "temp")
    env["PYTHONPATH"] = ENGINE_HOST
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    for k in ("STRATA_NO_ACQUIRE", "STRATA_UPDATE_TRUSTED_KEYS"):
        env.pop(k, None)
    return env


def upd_cmd(mode, extra):
    cmd = [PYTHON, "-c", UPD_CLI, "update", "--components-dir", ENGINE_DIR, "--output", mode]
    feed = (load_cfg().get("update_feed") or os.environ.get("STRATA_UPDATE_FEED") or "").strip()
    if feed:
        cmd += ["--feed", feed]
    return cmd + list(extra)


def _upd_child_pids():
    """找出"用本包 python 跑更新器"的进程：命令行含 strata_cli.cli 且带 update 子命令。
    只认本包 python\\ 目录下的解释器，同机别的便携包的更新器不误杀。
    启动器被外杀时子进程不会连带死（孤儿持 update.lock → 红字"another update is
    already running"），靠命令行签名在启动/退出时清扫，不依赖父子关系。"""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" | "
          "Select-Object ProcessId,CommandLine,ExecutablePath | ConvertTo-Json -Compress")
    shell = (shutil.which("powershell") or shutil.which("pwsh")
             or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                             "System32", "WindowsPowerShell", "v1.0", "powershell.exe"))
    try:
        out = subprocess.run([shell, "-NoProfile", "-Command", ps],
                             capture_output=True, timeout=30,
                             creationflags=0x08000000).stdout.decode("utf-8", "replace")
        rows = json.loads(out or "[]")
    except Exception:                                            # noqa: BLE001
        return []
    if isinstance(rows, dict):
        rows = [rows]
    mine = os.path.join(BASE, "python") + os.sep
    hit = []
    for r in rows:
        exe = r.get("ExecutablePath") or ""
        cmd = r.get("CommandLine") or ""
        if exe.startswith(mine) and "strata_cli.cli" in cmd and " update " in cmd + " ":
            try:
                hit.append(int(r.get("ProcessId")))
            except (TypeError, ValueError):
                pass
    return hit


def sweep_upd_children(reason):
    """启动时清上一轮留下的孤儿更新子进程；退出时清自己派生的（atexit 挂接）。"""
    for pid in _upd_child_pids():
        if pid == os.getpid():
            continue
        try:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True,
                           timeout=15, creationflags=0x08000000)
            log("update: swept updater child pid=%d (%s)" % (pid, reason))
        except Exception:                                        # noqa: BLE001
            pass


def upd_summary(report):
    eng = report.get("engine") or {}
    offered = eng.get("offered") or {}
    shapes = []
    for row in report.get("shape_engines") or []:
        shapes.append({"shape": row.get("shape"), "title": row.get("title") or row.get("shape"),
                       "installed": row.get("installed"), "offered": row.get("offered"),
                       "status": row.get("status"), "bytes": row.get("download_bytes") or 0,
                       "note": row.get("note") or ""})
    feed = report.get("feed") or {}
    return {"feed": {"sequence": feed.get("sequence"), "generated_at": feed.get("generated_at") or "",
                     "source": feed.get("source") or ""},
            "engine": {"installed": eng.get("installed"), "offered": offered.get("version"),
                       "status": eng.get("status"), "bytes": eng.get("download_bytes") or 0},
            "shapes": shapes,
            "control": {"installed": (report.get("control") or {}).get("installed"),
                        "offered": (report.get("control") or {}).get("offered")},
            "app": {"offered": (report.get("app") or {}).get("offered")},
            "at": time.strftime("%Y-%m-%d %H:%M")}


def upd_check(timeout=180):
    """读一次签名 feed，返回界面要的那几个字段。不下载任何东西。"""
    p = subprocess.run(upd_cmd("json", ["--check"]), cwd=ENGINE_HOST, env=upd_env(),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout, creationflags=0x08000000)
    text = (p.stdout or b"").decode("utf-8", "replace").strip()
    line = text.splitlines()[-1] if text else ""
    try:
        report = json.loads(line)
    except ValueError:
        err = (p.stderr or b"").decode("utf-8", "replace").strip() or text or "更新检查没有输出"
        raise RuntimeError(upd_cn(err.splitlines()[-1][:300]))
    if not report.get("ok"):
        raise RuntimeError(upd_cn((report.get("error") or {}).get("message") or "更新检查失败"))
    return upd_summary(report)


UPD_CACHE = os.path.join(BASE, "data", "upd-cache.json")


def upd_load_cache():
    try:
        with open(UPD_CACHE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:                                   # noqa: BLE001 - 没有缓存就是没有
        return None


def upd_save_cache(summary):
    try:
        with open(UPD_CACHE, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def upd_cached():
    """上次成功检查的结果（磁盘上留一份，重启后也能先说个大概）。"""
    if UPD["summary"] is None:
        UPD["summary"] = upd_load_cache()
        if UPD["summary"]:
            UPD["at"] = UPD["summary"].get("at") or ""
    return UPD["summary"]


# 检查是个后台任务：github 慢的时候要等 30 多秒，不能把界面卡在一个等待中的请求上
UPD_CHK = {"state": "idle", "error": "", "started": 0.0}


def upd_check_start():
    with UPD_LOCK:
        if UPD_CHK["state"] == "running":
            return False
        UPD_CHK.update({"state": "running", "error": "", "started": time.time()})
    threading.Thread(target=upd_check_job, daemon=True).start()
    return True


def upd_check_job():
    try:
        summary = upd_check()
        UPD["summary"] = summary
        UPD["at"] = summary["at"]
        upd_save_cache(summary)
        with UPD_LOCK:
            UPD_CHK.update({"state": "done", "error": ""})
        log("update check: feed #%s %s" % (summary["feed"]["sequence"], summary["at"]))
    except Exception as exc:                            # noqa: BLE001
        log("update check failed: %r" % (exc,))
        with UPD_LOCK:
            UPD_CHK.update({"state": "error", "error": upd_cn_error(exc)})


def upd_push(msg):
    UPD["message"] = msg
    UPD["lines"] = (UPD["lines"] + [msg])[-40:]


UPD_CN = (("Reading the signed update feed", "读取签名更新源"),
          ("Reading the update feed", "读取更新源"),
          ("Test-starting the engine for ", "试启动引擎 "),
          ("Testing the package", "试运行安装包"),
          ("Checking the package", "校验安装包"),
          ("Downloading ", "下载 "),
          ("the engine for ", "引擎 "),
          ("Waiting for", "等待"),
          ("Stopping the model", "停止模型"),
          ("Starting the model", "启动模型"))


def upd_cn(text):
    out = str(text or "")
    for a, b in UPD_CN:
        out = out.replace(a, b)
    return out


def upd_cn_error(text):
    """把更新器最常见的几句英文错误折成中文；不认识的原文照旧给出。"""
    msg = str(text or "").strip()
    low = msg.lower()
    if "did not answer within" in low or "no internet" in low or "could not be reached" in low:
        return "连不上 github.com（超时）：检查网络或代理后点「重新检查」；已装的引擎不受影响。"
    if "signature" in low or ("key" in low and "trusted" in low):
        return "更新源的签名没通过（这条 feed 不是官方的，或本机的信任钥匙对不上），已拒绝。"
    if "older than the one already accepted" in low:
        return "更新源比你上次接受的那份还旧（像是被回放），已拒绝。"
    if "free space" in low or "no space" in low:
        return "磁盘空间不够放下新引擎了。"
    return msg


def upd_event(ev):
    kind = ev.get("event")
    if kind == "progress":
        pct = int(ev.get("percent") or 0)
        UPD["percent"] = pct
        total = ev.get("total") or 0
        done = ev.get("done") or 0
        label = upd_cn(ev.get("label") or "引擎")
        if total:
            upd_push("下载 %s：%d%%（%d / %d MB）" % (label, pct, done // 1000000, total // 1000000))
        else:
            upd_push("下载 %s：%d%%" % (label, pct))
    elif kind == "phase":
        if ev.get("message"):
            msg = upd_cn(ev["message"])
            if msg != (UPD["lines"] or [""])[-1]:
                upd_push(msg)
    elif kind == "waiting":
        upd_push(upd_cn(ev.get("message") or ""))


def upd_words(final):
    rows = []
    for r in (final or {}).get("results") or []:
        name = r.get("title") or r.get("shape") or r.get("component") or "引擎"
        st = r.get("status")
        if st == "current":
            rows.append("%s：已是最新（%s）" % (name, r.get("installed_before") or r.get("installed_after") or "-"))
        elif st in ("updated", "installed"):
            rows.append("%s：%s → %s，已通过试启动" % (name, r.get("installed_before") or "无",
                                                        r.get("installed_after") or "?"))
        elif st == "failed":
            rows.append("%s：失败 —— %s" % (name, r.get("error") or "原因不明"))
        else:
            rows.append("%s：%s" % (name, r.get("note") or st or "没变化"))
    return rows


def upd_flow():
    watchdog = None
    try:
        cmd = upd_cmd("jsonl", ["--no-control", "--yes"])
        log("update: %s" % " ".join(cmd[2:]))
        p = subprocess.Popen(cmd, cwd=ENGINE_HOST, env=upd_env(), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             creationflags=0x08000000)
        # 网络挂起时 readline 会永久阻塞，状态卡死在"已经在更新了"。看门狗 30 分钟兜底强杀。
        timed_out = []

        def _watchdog():
            if p.poll() is None:
                timed_out.append(True)
                try:
                    p.kill()
                except OSError:
                    pass
        watchdog = threading.Timer(1800, _watchdog)
        watchdog.daemon = True
        watchdog.start()
        final = None
        for raw in iter(p.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if "results" in ev:
                final = ev
            else:
                upd_event(ev)
        code = p.wait()
        watchdog.cancel()
        UPD["percent"] = 100
        UPD["result"] = {"ok": code == 0, "code": code, "rows": upd_words(final)}
        if code == 0:
            UPD["state"] = "done"
            UPD["message"] = "更新完成"
        else:
            UPD["state"] = "failed"
            UPD["message"] = ("更新超时（30 分钟无进展），已终止；旧引擎没动" if timed_out
                              else "更新失败（退出码 %d），旧引擎没动" % code)
        for row in UPD["result"]["rows"]:
            UPD["lines"] = (UPD["lines"] + [row])[-40:]
        try:
            UPD["summary"] = upd_check()
        except Exception:                                       # noqa: BLE001 - 只是刷新面板，失败不影响结论
            pass
        log("update finished: exit=%d %s" % (code, " / ".join(UPD["result"]["rows"])))
    except Exception as exc:                                    # noqa: BLE001
        if watchdog is not None:
            watchdog.cancel()
        UPD["state"] = "failed"
        UPD["message"] = "更新失败：%s" % exc
        UPD["result"] = {"ok": False, "code": -1, "rows": [str(exc)]}
        log("update failed: %r" % (exc,))


def scan_models(root, job=None):
    """找“像模型”的目录：有 pack/，或者直接躺着 *.gguf / *.strata。

    迭代式而不是 os.walk，图的是能随时停：目录太大时按时间/目录数上限收尾，
    并把进度写进 job，界面据此显示“已查看 N 个目录”。命中后不再往下钻。
    """
    out = []
    root = os.path.abspath(os.path.expandvars(os.path.expanduser(root or "")))
    if not root or not os.path.isdir(root):
        return out, "notdir"
    stack, visited, t0 = [(root, 0)], 0, time.time()
    note = None
    while stack:
        if job is not None and job.get("cancel"):
            note = "cancelled"
            break
        if time.time() - t0 > SCAN_SECONDS or visited > SCAN_DIRS:
            note = "truncated"
            break
        dirpath, depth = stack.pop()
        visited += 1
        try:
            with os.scandir(dirpath) as it:
                entries = list(it)
        except OSError:
            continue
        files, subdirs = [], []
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    subdirs.append(e)
                else:
                    files.append(e.name)
            except OSError:
                continue
        names = {e.name.lower() for e in subdirs}
        hit = ("pack" in names) or any(f.lower().endswith((".gguf", ".strata")) for f in files)
        if hit:
            ggufs = [f for f in files if f.lower().endswith(".gguf")]
            stratas = [f for f in files if f.lower().endswith(".strata")]
            shards = [f for f in ggufs if re.search(r"-\d{5}-of-\d{5}\.gguf$", f, re.I)]
            has_pack = "pack" in names
            size, capped = dir_size(dirpath)
            needs = (not has_pack) and (not stratas) and len(shards) > 0
            prep = prepared_info(dirpath) if needs else None
            q4 = qwen4_shards(dirpath) if needs and not prep else None
            out.append({
                "path": dirpath,
                "name": os.path.basename(dirpath),
                "has_pack": has_pack,
                "ggufs": ggufs[:12],
                "stratas": stratas[:6],
                "shards": len(shards),
                # 分片 gguf 不能直接喂引擎：包内已备好三件套就直接可加；
                # 是 Qwen4 且没备好 → 给「准备模型」按钮（产物写 data\prepared\）
                "needs_prepare": needs and not prep,
                "prepared": bool(prep),
                "can_prepare": bool(q4),
                "size_gb": round(size / 1e9, 2),
                "size_capped": capped,
            })
        elif depth < SCAN_DEPTH:
            for e in subdirs:
                if e.name.lower() in SCAN_SKIP or is_link(e.path):
                    continue
                stack.append((e.path, depth + 1))
        if job is not None:
            job["visited"] = visited
            job["found"] = len(out)
            job["at"] = dirpath
    out.sort(key=lambda x: -x["size_gb"])
    return out, note


def is_link(path):
    """符号链接 / 目录联接点：跟进去容易绕圈，直接跳过。"""
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return True
    return bool(getattr(st, "st_file_attributes", 0) & 0x400) or os.path.islink(path)


def dir_size(path, budget_files=4000, budget_seconds=1.0):
    """数大小，但在预算内数：一个 100 GB 的模型有几千个分片时，不为了显示精确值卡住扫描。"""
    total, n, t0 = 0, 0, time.time()
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    if n >= budget_files or time.time() - t0 > budget_seconds:
                        return total, True
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if is_link(e.path):
                                continue
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                            n += 1
                    except OSError:
                        pass
        except OSError:
            continue
    return total, False


def scan_start(root):
    """后台跑一次扫描，返回 job；前端拿 id 轮询进度。"""
    job = {"id": "%d" % int(time.time() * 1000), "root": root, "state": "running",
           "visited": 0, "found": 0, "at": "", "cancel": False,
           "candidates": [], "note": None, "error": None,
           "t0": time.time(), "elapsed": 0.0}
    SCAN_JOBS[job["id"]] = job
    for old_id in [k for k, v in SCAN_JOBS.items() if v["state"] == "done"][:-5]:
        SCAN_JOBS.pop(old_id, None)

    def run():
        try:
            cands, note = scan_models(root, job)
            job["candidates"] = cands
            job["note"] = note
            if note == "notdir":
                job["error"] = "这个路径不存在，或者不是目录：%s" % (root or "(空)")
        except Exception as exc:                                   # noqa: BLE001
            job["error"] = "%s: %s" % (type(exc).__name__, exc)
            log("setup: scan crashed: %r" % (exc,))
        finally:
            job["state"] = "done"
            job["elapsed"] = round(time.time() - job["t0"], 1)
            log("setup: scan %s done in %ss, %d dirs, %d candidate(s), note=%s"
                % (job["id"], job["elapsed"], job["visited"], len(job["candidates"]), job["note"]))

    threading.Thread(target=run, daemon=True).start()
    return job


def scan_snapshot(job):
    snap = {"state": job["state"], "visited": job["visited"], "found": job["found"],
            "at": job["at"], "elapsed": round(time.time() - job["t0"], 1),
            "error": job["error"], "note": job["note"], "root": job["root"]}
    if job["state"] == "done":
        snap["candidates"] = job["candidates"]
        snap["elapsed"] = job["elapsed"]
    return snap


def prep_tag(pdir):
    return re.sub(r"[^a-z0-9]+", "-", os.path.basename(os.path.normpath(pdir)).lower()).strip("-") or "model"


def prep_paths(pdir):
    root = os.path.join(PREP_ROOT, prep_tag(pdir))
    return {"root": root,
            "trunk": os.path.join(root, "trunk40.gguf"),
            "profile": os.path.join(root, "expert-profile-40x256.bin"),
            "pack": os.path.join(root, "pack")}


def prepared_info(pdir):
    """包内已备好的三件套 + pack tokenizer；缺一样都算没备好。"""
    p = prep_paths(pdir)
    if (os.path.isfile(p["trunk"]) and os.path.isfile(p["profile"])
            and os.path.isfile(os.path.join(p["pack"], "index.txt"))
            and os.path.isfile(os.path.join(p["pack"], "tokenizer", "vocab.json"))):
        return p
    return None


def qwen4_shards(pdir):
    """Qwen4 分片目录 → (shard1, shard2)。读 shard1 的 gguf 头确认 arch=qwen4exp，
    不是 Qwen4 的分片（别的家族）返回 None，不给 prepare 按钮。"""
    try:
        files = os.listdir(pdir)
    except OSError:
        return None
    shards = sorted(f for f in files if re.search(r"-\d{5}-of-\d{5}\.gguf$", f, re.I))
    if len(shards) < 2:
        return None
    s1 = os.path.join(pdir, shards[0])
    try:
        if TOOLS_DIR not in sys.path:
            sys.path.insert(0, TOOLS_DIR)
        from gguf_reader import GGUFFile
        import pathlib
        arch = GGUFFile(pathlib.Path(s1)).metadata.get("general.architecture")
    except Exception:                                            # noqa: BLE001
        return None
    if arch != "qwen4exp":
        return None
    return s1, os.path.join(pdir, shards[1])


def prepare_start(pdir):
    """后台跑官方 prepare 链：split → iq_pack → 专家表 + tokenizer。产物进包内。"""
    if any(j["state"] == "running" for j in PREP_JOBS.values()):
        raise ValueError("已经有一个准备任务在跑，等它完成或先取消")
    pair = qwen4_shards(pdir)
    if not pair:
        raise ValueError("这不是 Qwen4 的分片 gguf 目录（要两个 -0000N-of-0000M 分片，arch=qwen4exp）")
    if prepared_info(pdir):
        raise ValueError("这个模型已经备好了，直接点候选卡添加即可")
    p = prep_paths(pdir)
    need_gb = (os.path.getsize(pair[0]) + os.path.getsize(pair[1])) / 1e9 + 2
    free_gb = shutil.disk_usage(os.path.splitdrive(PREP_ROOT)[0] + "\\").free / 1e9
    if free_gb < need_gb:
        raise ValueError("磁盘空间不够：约需 %.0f GB，%s 只剩 %.0f GB" % (need_gb, PREP_ROOT[:2], free_gb))
    os.makedirs(p["root"], exist_ok=True)
    job = {"id": "%d" % int(time.time() * 1000), "path": pdir, "out": p["root"],
           "state": "running", "step": "切主干视图", "lines": [], "cancel": False,
           "proc": None, "error": None, "t0": time.time(), "elapsed": 0.0}
    PREP_JOBS[job["id"]] = job
    for old in [k for k, v in PREP_JOBS.items() if v["state"] != "running"][:-3]:
        PREP_JOBS.pop(old, None)

    def say(line):
        job["lines"] = (job["lines"] + [line])[-120:]

    def run_step(step, argv):
        job["step"] = step
        say("── %s ──" % step)
        env = dict(os.environ)
        env["PYTHONPATH"] = ENGINE_HOST
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.Popen(argv, cwd=ENGINE_HOST, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors="replace",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        job["proc"] = proc
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                say(line)
            if job["cancel"]:
                proc.terminate()
                break
        proc.wait()
        job["proc"] = None
        if job["cancel"]:
            raise RuntimeError("已取消")
        if proc.returncode != 0:
            raise RuntimeError("%s 失败（exit %s）：%s" % (step, proc.returncode, " / ".join(job["lines"][-3:])))

    def run():
        try:
            run_step("切主干视图（trunk40.gguf，约 24 GB）",
                     [PYTHON, os.path.join(TOOLS_DIR, "qwen4_split_gguf.py"),
                      "--gguf", pair[0], "--out", p["trunk"]])
            run_step("压专家包（pack/）",
                     [PYTHON, os.path.join(TOOLS_DIR, "iq_pack.py"),
                      "--gguf", p["trunk"], "--out", p["pack"], "--compat-bf16"])
            job["step"] = "专家表 + tokenizer"
            code = (
                "import sys, json, time\n"
                "sys.path.insert(0, r'%s'); sys.path.insert(0, r'%s')\n"
                "from strata_control import qwen4_family\n"
                "import strata_tokenizer\n"
                "qwen4_family.write_uniform_profile(r'%s')\n"
                "strata_tokenizer.extract(r'%s', r'%s')\n"
                "open(r'%s', 'w').write(json.dumps({'tool': 'qwen4_split_gguf', 'version': 1, 'at': time.strftime('%%Y-%%m-%%dT%%H:%%M:%%S')}))\n"
                "print('expert profile + tokenizer done')\n"
            ) % (ENGINE_HOST, TOOLS_DIR, p["profile"], pair[0], p["pack"],
                 p["trunk"] + ".prepared.json")
            run_step("专家表 + tokenizer", [PYTHON, "-c", code])
            if not prepared_info(pdir):
                raise RuntimeError("产物不齐，prepare 没有完整结束（看日志）")
            say("全部完成，产物在 %s" % p["root"])
        except Exception as exc:                                 # noqa: BLE001
            job["error"] = str(exc)
            log("setup: prepare failed: %s" % exc)
        finally:
            job["state"] = "done"
            job["elapsed"] = round(time.time() - job["t0"], 1)
            log("setup: prepare %s done in %ss, error=%s" % (job["id"], job["elapsed"], job["error"]))

    threading.Thread(target=run, daemon=True).start()
    return job


def prepare_snapshot(job):
    return {"state": job["state"], "step": job["step"], "lines": job["lines"][-10:],
            "error": job["error"], "out": job["out"], "cancelled": bool(job.get("cancel")),
            "elapsed": round(time.time() - job["t0"], 1) if job["state"] == "running" else job["elapsed"]}


# ---------------------------------------------------------------- 获取模型（目录 + 下载）
CATALOG_JOBS = {}
DL_JOBS = {}
HF_HOSTS = ["https://huggingface.co", "https://hf-mirror.com"]
UA_HTTP = "DYYS-Strata-Launcher"
REPO_RE = re.compile(r"^[\w.\-]+/[\w.\-]+$")

# 官方打包组织：strata-engine 下的仓库就是引擎能直接吃的 .strata 包
CATALOG_AUTHORS = ("strata-engine",)
# 想要更多来源：config.json 里写 "catalog_authors": ["strata-engine", "某人"]，
# 或 "catalog_repos": ["unsloth/Qwen4-35B-A3B-GGUF"] 直接点名仓库。
PAYLOAD_EXT = (".strata", ".gguf", ".safetensors", ".part-aa", ".part-ab", ".part-ac",
               ".part-ad", ".part-ae", ".json", ".jinja", ".model")
JUNK_DIRS = ("assets/", "images/", "docs/")


class _Cancelled(Exception):
    pass


HF_STATE = {"best": None, "dead": set()}


def hf_hosts():
    """站点顺序：config 里指定的 > 上次能用的 > 官方站 > 镜像站；试不通的本次会话先跳过。"""
    cfg = load_cfg()
    ep = (cfg.get("hf_endpoint") or "").strip().rstrip("/")
    order, seen = [], set()
    for h in [ep] + [HF_STATE["best"]] + HF_HOSTS:
        if h and h not in seen:
            seen.add(h)
            order.append(h)
    alive = [h for h in order if h not in HF_STATE["dead"]]
    return alive or order


def _brief(exc, limit=140):
    s = "%s: %s" % (type(exc).__name__, exc)
    return s if len(s) <= limit else s[:limit] + "…"


def hf_json(path, timeout=9):
    """按顺序试各站点，返回 (json, base)；成功的站点记下来，下次先用它。"""
    last = None
    for base in hf_hosts():
        try:
            req = urllib.request.Request(base + path,
                                        headers={"User-Agent": UA_HTTP, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                HF_STATE["best"] = base
                return json.loads(r.read().decode("utf-8", "replace")), base
        except urllib.error.HTTPError as exc:                     # 站点在，只是这个路径 404
            HF_STATE["best"] = base
            last = exc
            break
        except Exception as exc:                                   # noqa: BLE001
            HF_STATE["dead"].add(base)
            last = exc
    raise last or RuntimeError("没有可用的下载站点")


def want_file(name):
    low = name.lower()
    if any(j in low for j in JUNK_DIRS):
        return False
    if low.endswith((".md", ".svg", ".png", ".gif", ".jpg", ".py", ".txt", ".pdf", ".ipynb")):
        return False
    if low.split("/")[-1] in ("sha256sums", "sha256sums.txt", ".gitattributes", "notice"):
        return False
    return low.endswith(PAYLOAD_EXT)


def catalog_start():
    job = {"id": "%d" % int(time.time() * 1000), "state": "running", "items": [],
           "total": 0, "done": 0, "cancel": False, "error": None, "t0": time.time()}
    CATALOG_JOBS[job["id"]] = job
    for old_id in [k for k, v in CATALOG_JOBS.items() if v["state"] == "done"][:-5]:
        CATALOG_JOBS.pop(old_id, None)

    cfg = load_cfg()
    authors = tuple(cfg.get("catalog_authors") or CATALOG_AUTHORS)
    extra = list(cfg.get("catalog_repos") or [])

    def add_repo(repo, downloads=0, note=None):
        item = {"repo": repo, "name": repo.split("/")[-1], "downloads": downloads,
                "owner": repo.split("/")[0], "files": [], "error": note, "endpoint": ""}
        if REPO_RE.match(repo):
            try:
                info, base = hf_json("/api/models/%s?blobs=true" % repo)
                item["endpoint"] = base
                for s in info.get("siblings") or []:
                    fname = s.get("rfilename") or ""
                    if not want_file(fname):
                        continue
                    size = s.get("size") or ((s.get("lfs") or {}).get("size")) or 0
                    item["files"].append({"name": fname, "size": int(size or 0),
                                          "local": os.path.isfile(os.path.join(MODELS, fname))})
                item["files"].sort(key=lambda x: (-x["size"], x["name"]))
                item["error"] = None if item["files"] else "仓库里没有可下载的 .strata / .gguf"
            except Exception as exc:                               # noqa: BLE001
                item["error"] = "取不到文件列表（%s）" % _brief(exc, 90)
                log("catalog: %s failed: %r" % (repo, exc))
        else:
            item["error"] = "仓库名不合法"
        job["items"].append(item)
        job["done"] += 1

    def run():
        try:
            seen = set()
            job["total"] = len(extra) + len(authors)
            for repo in extra:
                if job.get("cancel"):
                    break
                seen.add(repo.lower())
                add_repo(repo, 0, None)
            for author in authors:
                if job.get("cancel"):
                    break
                try:
                    lst, base = hf_json("/api/models?author=%s&limit=100&full=true&sort=downloads&direction=-1"
                                        % urllib.parse.quote(author))
                except Exception as exc:                           # noqa: BLE001
                    job["error"] = "取 %s 的仓库列表失败：%s" % (author, _brief(exc, 90))
                    log("catalog: author %s failed: %r" % (author, exc))
                    job["done"] += 1
                    continue
                rows = [m for m in lst if (m.get("id") or "").lower() not in seen]
                rows.sort(key=lambda m: -(m.get("downloads") or 0))
                job["total"] += max(0, len(rows) - 1)
                for m in rows:
                    if job.get("cancel"):
                        break
                    seen.add((m.get("id") or "").lower())
                    add_repo(m.get("id") or "", m.get("downloads") or 0, None)
        except Exception as exc:                                   # noqa: BLE001
            job["error"] = _brief(exc)
            log("catalog: crashed: %r" % (exc,))
        finally:
            job["state"] = "done"
            job["elapsed"] = round(time.time() - job["t0"], 1)
            log("catalog: %s done in %ss, %d repo(s)" % (job["id"], job["elapsed"], len(job["items"])))

    threading.Thread(target=run, daemon=True).start()
    return job


def catalog_snapshot(job):
    return {"state": job["state"], "items": job["items"], "total": job["total"],
            "done": job["done"], "error": job["error"],
            "elapsed": round(time.time() - job["t0"], 1)}


def _fetch_into(url, part, job):
    """把 url 续传进 part，边写边更新进度。"""
    got = os.path.getsize(part) if os.path.isfile(part) else 0
    headers = {"User-Agent": UA_HTTP, "Accept": "*/*"}
    if got:
        headers["Range"] = "bytes=%d-" % got
    req = urllib.request.Request(url, headers=headers)
    try:
        r = urllib.request.urlopen(req, timeout=30)
    except Exception as exc:
        # 416 = .part 已经比服务器上的文件还长（上次 rename 前被杀）。当它下完了，
        # 交给上层 os.replace，不然会一直"下载失败"、只能手删 .part。
        if got and getattr(exc, "code", None) == 416:
            job["got"] = got
            log("dl: %s 416 - .part 已是全量，按完成处理" % os.path.basename(part))
            return
        raise
    with r:
        job["resp"] = r          # 取消时从别的线程 close() 打断阻塞的 read
        status = getattr(r, "status", None) or r.getcode() or 200
        mode = "wb"
        if got and status == 206:
            mode = "ab"
        elif got and status == 200:                                # 站点不认 Range
            got = 0
            job["got"] = 0
        if job["total"] <= 0:
            try:
                job["total"] = int(r.headers.get("Content-Length") or 0) + (got if mode == "ab" else 0)
            except (TypeError, ValueError):
                job["total"] = 0
        mark, last = got, time.time()
        with open(part, mode) as f:
            while True:
                if job.get("cancel"):
                    raise _Cancelled()
                try:
                    buf = r.read(256 * 1024)
                except Exception:
                    if job.get("cancel"):        # 取消时 socket 被关掉，别当成网络错误
                        raise _Cancelled()
                    raise
                if not buf:
                    break
                f.write(buf)
                got += len(buf)
                job["got"] = got
                now = time.time()
                if now - last >= 0.5:
                    job["speed"] = (got - mark) / max(now - last, 1e-6)
                    mark, last = got, now
    job["got"] = got
    return got


def dl_start(req):
    """后台下载一个模型文件到指定目录，支持断点续传与取消。"""
    repo = str(req.get("repo") or "").strip()
    name = str(req.get("file") or "").strip().replace("/", "\\")
    dest = str(req.get("dir") or "").strip()
    total = int(req.get("size") or 0)
    if not REPO_RE.match(repo):
        raise ValueError("仓库名不合法")
    if not name or ".." in name or not want_file(name.replace("\\", "/")):
        raise ValueError("文件名不合法")
    if not dest:
        raise ValueError("先选一个保存目录")
    dest = os.path.abspath(os.path.expandvars(os.path.expanduser(dest)))
    os.makedirs(dest, exist_ok=True)
    flat = os.path.basename(name)
    target = os.path.join(dest, flat)
    part = target + ".part"
    cfg = load_cfg()
    cfg["dl_dir"] = dest
    save_cfg(cfg)

    job = {"id": "%d" % int(time.time() * 1000), "state": "running", "repo": repo, "file": name,
           "dest": dest, "target": target, "total": total,
           "got": os.path.getsize(part) if os.path.isfile(part) else 0,
           "speed": 0.0, "error": None, "note": None, "cancel": False, "t0": time.time()}
    if os.path.isfile(target) and (not total or os.path.getsize(target) >= total):
        job["got"] = job["total"] = os.path.getsize(target)
        job["state"] = "done"
        job["note"] = "这个文件已经在目录里了，没再下一遍"
        return job
    DL_JOBS[job["id"]] = job
    for old_id in [k for k, v in DL_JOBS.items() if v["state"] in ("done", "error", "cancelled")][:-5]:
        DL_JOBS.pop(old_id, None)

    def run():
        try:
            for base in hf_hosts():
                url = "%s/%s/resolve/main/%s?download=true" % (base, repo, quote(name.replace("\\", "/")))
                try:
                    _fetch_into(url, part, job)
                    job["error"] = None
                    break
                except _Cancelled:
                    job["state"] = "cancelled"
                    job["note"] = "已取消，已下的部分留在 .part 里，再点下载会接着下"
                    log("dl: %s cancelled at %d bytes" % (name, job["got"]))
                    return
                except Exception as exc:                           # noqa: BLE001
                    if job.get("cancel"):                          # 关 socket 引起的异常 = 取消
                        job["state"] = "cancelled"
                        job["note"] = "已取消，已下的部分留在 .part 里，再点下载会接着下"
                        job["got"] = os.path.getsize(part) if os.path.isfile(part) else 0
                        log("dl: %s cancelled at %d bytes" % (name, job["got"]))
                        return
                    job["error"] = "%s 下载失败：%s" % (base.split("//")[-1], _brief(exc, 90))
                    job["got"] = os.path.getsize(part) if os.path.isfile(part) else 0
                    log("dl: %s failed on %s: %r" % (name, base, exc))
            else:
                job["state"] = "error"
                return
            size = os.path.getsize(part)
            if job["total"] and size < job["total"]:
                job["state"] = "error"
                job["error"] = "下载不完整（%d / %d 字节），再点一次可续传" % (size, job["total"])
                return
            os.replace(part, target)
            job["got"] = job["total"] = size
            job["state"] = "done"
            job["note"] = "已保存到 %s" % target
            log("dl: %s done (%d bytes) -> %s" % (name, size, target))
        except Exception as exc:                                   # noqa: BLE001
            job["state"] = "error"
            job["error"] = _brief(exc)
            log("dl: %s crashed: %r" % (name, exc))
        finally:
            job["speed"] = 0.0
            job["elapsed"] = round(time.time() - job["t0"], 1)

    threading.Thread(target=run, daemon=True).start()
    return job


def dl_snapshot(job):
    pct = round(job["got"] * 100.0 / job["total"], 1) if job["total"] else None
    return {"state": job["state"], "repo": job["repo"], "file": job["file"],
            "dir": job["dest"], "target": job["target"], "got": job["got"],
            "total": job["total"], "pct": pct, "speed": round(job["speed"] or 0, 1),
            "error": job["error"], "note": job["note"],
            "elapsed": round(time.time() - job["t0"], 1)}


def pick_dir(initial=None, desc=None):
    """原生“选择文件夹”对话框：优先 pywebview（挂在启动器窗口上），退回 PowerShell。"""
    initial = initial or MODELS
    win = UI.get("win")
    if win is not None:
        try:
            import webview
            try:
                # 这一版 pywebview 的 create_file_dialog 没有 dialog_title 参数（传了必抛
                # TypeError 再走回退），所以干脆不传，标题交给后面的 PowerShell 回退。
                res = win.create_file_dialog(webview.FOLDER_DIALOG, directory=initial,
                                             allow_multiple=False)
            except TypeError:
                res = win.create_file_dialog(webview.FOLDER_DIALOG, directory=initial, allow_multiple=False)
            if res is None:
                return ""
            if isinstance(res, (list, tuple)):
                return res[0] if res else ""
            return str(res)
        except Exception as exc:                                   # noqa: BLE001
            log("setup: pywebview dialog failed (%r), falling back to powershell" % (exc,))
    return pick_dir_powershell(initial, desc)


def pick_dir_powershell(initial, desc=None):
    desc = (desc or "选择模型目录").replace("'", "''")
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms | Out-Null;"
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
        "$d.Description = '%s';"
        "$d.ShowNewFolderButton = $true;"
        "if (Test-Path -LiteralPath '%s') { $d.SelectedPath = '%s' };"
        "$f = New-Object System.Windows.Forms.Form;"
        "$f.TopMost = $true; $f.ShowInTaskbar = $false;"
        "$f.StartPosition = 'Manual'; $f.Location = New-Object System.Drawing.Point(-2000, -2000);"
        "$f.Size = New-Object System.Drawing.Size(1, 1);"
        "try { $f.Show() } catch {};"
        "if ($d.ShowDialog($f) -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.SelectedPath };"
        "$f.Dispose()"
    ) % (desc, initial.replace("'", "''"), initial.replace("'", "''"))
    exe = (shutil.which("powershell")
           or os.path.join(os.environ.get("SystemRoot", r"C:\\Windows"),
                           "System32", "WindowsPowerShell", "v1.0", "powershell.exe"))
    try:
        r = subprocess.run([exe, "-NoProfile", "-STA", "-Command", ps],
                           capture_output=True, timeout=600,
                           creationflags=0x08000000)               # CREATE_NO_WINDOW
        out = (r.stdout or b"").decode("mbcs", "replace").strip().splitlines()
        return out[-1].strip() if out else ""
    except Exception as exc:                                       # noqa: BLE001
        log("setup: powershell dialog failed: %r" % (exc,))
        return ""





def shape_exe(shape, exe_name):
    """engine/shapes/<shape>/engine/<ver>/<exe_name>：形状引擎（Inkling 这种需要专用构建）。

    一键更新会在旁边多放一个版本（旧版留着可回滚），所以按版本号取最新的那个，
    不能靠 os.walk 的目录顺序——那顺序是随机的，可能一直启动旧引擎。
    """
    base = os.path.join(ENGINE_DIR, "shapes", shape, "engine")
    if not os.path.isdir(base):
        base = os.path.join(ENGINE_DIR, "shapes", shape)      # 老布局：直接放在 shape 下
    if not os.path.isdir(base):
        return None

    def ver_key(name):
        return tuple(int(x) for x in re.findall(r"\d+", name)[:4]) or (0,)

    for folder in sorted((os.path.join(base, d) for d in os.listdir(base)),
                         key=lambda p: ver_key(os.path.basename(p)), reverse=True):
        if os.path.isdir(folder) and os.path.isfile(os.path.join(folder, exe_name)):
            return os.path.join(folder, exe_name)
    for dirpath, _dn, fs in os.walk(base):
        if exe_name in fs:
            return os.path.join(dirpath, exe_name)
    return None


def pick(files, *words):
    for f in files:
        low = f.lower()
        if all(w in low for w in words):
            return f
    return None


# Inkling-2-Mini 的 KV 实测值（fp8、1 槽、单卡）：MiB = 0.0161133 * ctx - 132
# 实测点：32K=396、64K=924、128K=1980、256K=4092、512K=8316、1M=16764 MiB
INKLING_KV_SLOPE = 0.0161133
INKLING_KV_BASE = -132.0
INKLING_CONTEXTS = [32768, 65536, 131072, 262144, 524288, 1048576]


def kv_notes(ctxs, scale=1.0):
    """给每个上下文长度配一个「约多少显存」的短标签（只算 KV，不含权重）。"""
    out = {}
    for c in ctxs:
        gb = max(0.0, (INKLING_KV_SLOPE * c + INKLING_KV_BASE) * scale) / 1024.0
        out[str(c)] = ("%.1f GB" % gb) if gb >= 1 else ("%d MB" % int(round(gb * 1024)))
    return out


def make_qwen4_profile(req, pdir, prep, pair, pid, name, port, gpus):
    """Qwen4-35B-A3B：包内 prepared 三件套 + q4_lite 组件里的通用 strata.exe。
    注意不能用同目录的 strata-q4-lite.exe——那是 .strata 档位的精简 serve 版，
    碰到 --pack 直接 exit 2。参数是实测跑通的那套（双卡 256K、KV int8、MTP --spec 2）。"""
    q4exe = shape_exe("q4_lite", "strata.exe")
    if not q4exe:
        raise ValueError("包里缺 q4_lite 引擎（engine\\shapes\\q4_lite），先点左下角「检查更新」装一个")
    q4dir = os.path.dirname(q4exe)
    ctx = int(req.get("max_context") or 262144)
    kv = req.get("kv") if req.get("kv") in ("int8", "fp8") else "int8"
    gpus = gpus or [0]
    args = [
        "--pack", prep["pack"],
        "--native", prep["trunk"],
        "--native-dense-gguf", prep["trunk"],
        "--ple-gguf", pair[1],
        "--ple-io", "ram",
        "--expert-profile", prep["profile"],
        "--expert-cache", "auto",
        "--prefill", "4096",
        "--vram-reserve-mib", "512",
        "--kv", kv,
        "--spec", "2",
        "--max-context", str(ctx),
        "--conversation-cache-mib", "8192",
        "--ram-keep-gib", "40",
        "--resident-budget-gib", "8",
    ]
    if len(gpus) > 1:
        args += ["--layer-split", "auto"]
    mmproj = next((f for f in os.listdir(pdir) if f.lower().startswith("mmproj")), None)
    vis_exe = os.path.join(q4dir, "strata-vision.exe")
    vision = None
    if mmproj and os.path.isfile(vis_exe):
        args += ["--vision"]
        vision = {"exe": vis_exe, "mmproj": os.path.join(pdir, mmproj),
                  "model": prep["trunk"], "gpu": False, "max_tokens": 300, "threads": 14}
    quant = ""
    m = re.search(r"(UD-[A-Z0-9_]+|Q\d[_A-Z0-9]*|IQ\d[_A-Z0-9]*)", os.path.basename(pdir), re.I)
    if m:
        quant = m.group(1)
    prof = {
        "id": pid,
        "name": name,
        "quant": quant,
        "note": "由便携版 prepare 生成：trunk40 + pack + 专家表都在包内 data\\prepared\\，"
                "shard2 当 PLE；专家缓存 auto，支持 MTP（--spec）与多卡分片。",
        "size_gb": round(sum(os.path.getsize(os.path.join(pdir, f)) for f in os.listdir(pdir)
                             if os.path.isfile(os.path.join(pdir, f))) / 1e9, 2),
        "tags": ["模型页添加", "Qwen4", "MoE", "MTP"] + (["多卡分片"] if len(gpus) > 1 else []),
        "gpu_default": gpus,
        "layer_split_default": "auto" if len(gpus) > 1 else "",
        "knobs": [
            {"group": "上下文与缓存", "key": "max_context", "label": "上下文长度",
             "flag": "--max-context", "kind": "int", "value": ctx,
             "presets": [65536, 131072, 262144, 524288, 1048576],
             "hint": "KV int8 约 11.8 KB / token"},
            {"group": "上下文与缓存", "key": "kv", "label": "KV 精度", "flag": "--kv",
             "kind": "choice", "choices": ["int8", "fp8"], "value": kv,
             "hint": "int8 更省显存，fp8 略快"},
            {"group": "上下文与缓存", "key": "prefill", "label": "预填充批大小",
             "flag": "--prefill", "kind": "int", "value": 4096,
             "hint": "越大 prefill 越快、瞬时显存越高"},
            {"group": "上下文与缓存", "key": "conversation_cache_mib", "label": "会话缓存 (MiB)",
             "flag": "--conversation-cache-mib", "kind": "int", "value": 8192},
            {"group": "显存与内存", "key": "vram_reserve_mib", "label": "显存保留 (MiB)",
             "flag": "--vram-reserve-mib", "kind": "int", "value": 512},
            {"group": "显存与内存", "key": "resident_budget_gib", "label": "常驻内存上限 (GiB)",
             "flag": "--resident-budget-gib", "kind": "float", "value": 8,
             "hint": "压住 mmap 常驻的关键参数"},
            {"group": "显存与内存", "key": "ram_keep_gib", "label": "RAM 保留 (GiB)",
             "flag": "--ram-keep-gib", "kind": "float", "value": 40},
            {"group": "解码", "key": "spec", "label": "MTP 投机层数 (--spec)",
             "flag": "--spec", "kind": "int", "value": 2,
             "hint": "0 关闭；2~3 通常最划算"},
            {"group": "并发", "key": "parallel", "label": "并发请求数", "kind": "int", "value": 1, "target": "config",
             "hint": "serve 自动翻成 --batch N（2~8）：多请求同批解码，每槽各占一份会话显存；1 = 关（现状）"},
        ],
        "template": {
            "exe": q4exe,
            "args": args,
            "cwd": ENGINE_HOST,
            "tokenizer": os.path.join(prep["pack"], "tokenizer"),
            "model_name": pid,
            "arch": "qwen4exp_q4_lite",
            "log": os.path.join(BASE, "runtime", "engine-" + pid + ".log"),
            "port": port,
            "drafting": "off",
            "effort": "high",
            "thinking": "on",
            "own_gguf_dir": pdir,
            "gpu": gpus if len(gpus) > 1 else gpus[0],
            "gpu_order": "as_given",
            "gpus_asked": True,
            "layer_split": "auto" if len(gpus) > 1 else "",
            "open_browser": False,
            **({"vision": vision} if vision else {}),
        },
    }
    _portable_template(prof["template"])
    os.makedirs(PROFILES, exist_ok=True)
    path = os.path.join(PROFILES, pid + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False, indent=1)
    cfg = load_cfg()
    cfg["done"] = True
    save_cfg(cfg)
    log("setup: wrote Qwen4 profile %s (prepared in %s)" % (pid, prep["root"]))
    return {"id": pid, "path": path}


ADAPT_ROOT = os.path.join(BASE, "data", "adapt")


def _adapt_tools():
    if TOOLS_DIR not in sys.path:
        sys.path.insert(0, TOOLS_DIR)


def _gguf_meta(path):
    _adapt_tools()
    import pathlib
    from gguf_reader import GGUFFile
    return GGUFFile(pathlib.Path(path))


def model_moe_shape(pdir):
    """MoE 形状 (n_layer, n_expert, arch, 元数据来源 gguf)。层数 = block_count - nextn_predict_layers：
    文件内 MTP 块不算 trunk 路由层（tools/iq_pack.py 的同款口径）；pack 布局读 dense gguf 的元数据。"""
    files = os.listdir(pdir)
    ggufs = [f for f in files if f.lower().endswith(".gguf") and "mmproj" not in f.lower()]
    if not ggufs:
        return None
    if os.path.isdir(os.path.join(pdir, "pack")):
        src = next((f for f in ggufs if "dense" in f.lower()), None) or ggufs[0]
    else:
        src = max(ggufs, key=lambda f: os.path.getsize(os.path.join(pdir, f)))
    try:
        g = _gguf_meta(os.path.join(pdir, src))
    except Exception:
        return None
    ek = next((k for k in g.metadata if k.endswith(".expert_count")), None)
    if not ek:
        return None
    pre = ek[: -len("expert_count")]
    ne = int(g.metadata[ek] or 0)
    bc = int(g.metadata.get(pre + "block_count", 0) or 0)
    nm = int(g.metadata.get(pre + "nextn_predict_layers", 0) or 0)
    if ne <= 0 or bc <= 0 or bc - nm <= 0:
        return None
    return (bc - nm, ne, pre.rstrip("."), os.path.join(pdir, src))


def adapt_model(pdir, pid, force=False):
    """添加时自动适配：补 tokenizer 与 MoE 专家表，产物统一落 data\\adapt\\<pid>\\，幂等可重跑。
    tokenizer 决议链：pack 自带 -> gguf 内嵌元数据 extract -> 目录 tokenizer.json 转换；
    都没有则写 warnings（不建必死卡的依据）。专家表：MoE 形状读出即写中性 STRP。"""
    rep = {"pid": pid, "path": pdir, "tokenizer": None, "tokenizer_src": None,
           "expert_profile": None, "shape": None, "arch": None, "warnings": [], "steps": []}
    out = os.path.join(ADAPT_ROOT, pid)
    files = os.listdir(pdir)
    ggufs = [f for f in files if f.lower().endswith(".gguf") and "mmproj" not in f.lower()]
    dest_tok = os.path.join(out, "tokenizer")
    pack_tok = os.path.join(pdir, "pack", "tokenizer")
    if os.path.isfile(os.path.join(pack_tok, "vocab.json")):
        rep["tokenizer"], rep["tokenizer_src"] = pack_tok, "pack 自带"
        rep["steps"].append("tokenizer：直接用 pack\\tokenizer")
    else:
        src = None
        for f in sorted(ggufs, key=lambda f: os.path.getsize(os.path.join(pdir, f)), reverse=True):
            try:
                g = _gguf_meta(os.path.join(pdir, f))
            except Exception:
                continue
            if "tokenizer.ggml.tokens" in g.metadata:
                src = os.path.join(pdir, f)
                break
        if src:
            if force or not os.path.isfile(os.path.join(dest_tok, "vocab.json")):
                _adapt_tools()
                import strata_tokenizer
                strata_tokenizer.extract(src, out)
                rep["steps"].append("tokenizer：从 gguf 内嵌元数据 extract（%s）" % os.path.basename(src))
            else:
                rep["steps"].append("tokenizer：复用已有 extract 产物")
            rep["tokenizer"], rep["tokenizer_src"] = dest_tok, "gguf 内嵌 extract"
        elif os.path.isfile(os.path.join(pdir, "tokenizer.json")):
            if force or not os.path.isfile(os.path.join(dest_tok, "vocab.json")):
                _adapt_tools()
                import strata_tokenizer
                pre = "gpt-4o"
                for f in ggufs:
                    try:
                        pre = _gguf_meta(os.path.join(pdir, f)).metadata.get("tokenizer.ggml.pre") or pre
                        break
                    except Exception:
                        continue
                strata_tokenizer.extract_hf(pdir, out, pre=pre)
                rep["steps"].append("tokenizer：由目录 tokenizer.json 转换")
            else:
                rep["steps"].append("tokenizer：复用已有转换产物")
            rep["tokenizer"], rep["tokenizer_src"] = dest_tok, "tokenizer.json 转换"
        else:
            rep["warnings"].append("无 tokenizer 来源：pack 无 tokenizer、gguf 无内嵌词表、目录无 tokenizer.json；"
                                   "需补官方 tokenizer 文件或换 pack 布局")
    sh = model_moe_shape(pdir)
    if sh:
        nl, ne, arch, _src = sh
        rep["shape"], rep["arch"] = [nl, ne], arch
        binp = os.path.join(out, "expert-profile-%dx%d.bin" % (nl, ne))
        if force or not os.path.isfile(binp):
            os.makedirs(out, exist_ok=True)
            if ENGINE_HOST not in sys.path:
                sys.path.insert(0, ENGINE_HOST)
            from strata_control.qwen4_family import write_uniform_profile
            write_uniform_profile(binp, nl, ne)
            rep["steps"].append("专家表：中性 STRP %dx%d 已生成" % (nl, ne))
        else:
            rep["steps"].append("专家表：复用已有 STRP %dx%d" % (nl, ne))
        rep["expert_profile"] = binp
    else:
        rep["steps"].append("专家表：非 MoE 或读不到形状，不生成")
    log("adapt: %s tok=%s shape=%s warnings=%d" % (pid, rep["tokenizer_src"], rep["shape"], len(rep["warnings"])))
    return rep


def _profile_model_dir(prof):
    """档案记录的模型目录（adapt.path 或 own_gguf_dir），用于判断撞名档案是否同一个模型。"""
    p = (prof.get("adapt") or {}).get("path") or (prof.get("template") or {}).get("own_gguf_dir") or ""
    return os.path.normcase(os.path.abspath(pkg_abs(p))) if p else ""


def make_profile(req):
    """按模型目录的实际内容生成一份 profile（args 由文件布局推断，界面上可再改）。"""
    pdir = (req.get("path") or "").strip()
    if not pdir or not os.path.isdir(pdir):
        raise ValueError("模型目录不存在")
    files = os.listdir(pdir)
    ggufs = [f for f in files if f.lower().endswith(".gguf")]
    name = (req.get("name") or os.path.basename(pdir)).strip()
    pid = (req.get("id") or "").strip()
    if pid and not PID_RE.fullmatch(pid):
        raise ValueError("档案 id 只能用小写字母、数字和连字符")
    if not pid:
        base = "".join(ch.lower() if ch.isalnum() and ch.isascii() else "-" for ch in name)
        pid = "-".join(p for p in base.split("-") if p) or ("model-" + time.strftime("%H%M%S"))

    # 同名档案已存在：同一个模型目录复用该 id（重添加 = 覆盖刷新）；
    # 不同目录则加数字后缀，别把另一份档案悄悄顶掉
    want = os.path.normcase(os.path.abspath(pdir))

    def _dir_of(pid_):
        try:
            with open(os.path.join(PROFILES, pid_ + ".json"), encoding="utf-8") as f:
                return _profile_model_dir(json.load(f))
        except Exception:
            return None

    if os.path.exists(os.path.join(PROFILES, pid + ".json")) and _dir_of(pid) != want:
        n = 2
        while True:
            cand = "%s-%d" % (pid, n)
            if not os.path.exists(os.path.join(PROFILES, cand + ".json")) or _dir_of(cand) == want:
                pid = cand
                break
            n += 1

    port = int(req.get("port") or 8080)
    gpus = [int(g) for g in (req.get("gpus") or [])]
    ctx = int(req.get("max_context") or 32768)
    kv = req.get("kv") or "int8"

    # Qwen4 分片目录：走包内 prepared 三件套 + q4_lite 引擎，参数不是通用拼法
    pair = qwen4_shards(pdir)
    if pair:
        prep = prepared_info(pdir)
        if not prep:
            raise ValueError("还没准备：先在候选卡上点「准备模型」，完成后再添加")
        return make_qwen4_profile(req, pdir, prep, pair, pid, name, port, gpus)

    args = []
    pack = os.path.join(pdir, "pack")
    stratas = [f for f in files if f.lower().endswith(".strata")]
    low = (pdir + " " + " ".join(files)).lower()
    is_inkling = bool(stratas) and ("inkling" in low or "dspark" in low)
    exe = os.path.join(ENGINE_DIR, "strata.exe")
    tmpl_extra = {}

    if is_inkling:
        # Inkling 走自己的引擎（strata-inkling.exe），参数表也不同：--vram/--ram-experts-gb，kv 只到 fp8
        ink = shape_exe("inkling2", "strata-inkling.exe")
        if ink:
            exe = ink
        main = max(stratas, key=lambda f: os.path.getsize(os.path.join(pdir, f)))
        args += ["--native", os.path.join(pdir, main)]
        vis = next((f for f in stratas if "vision" in f.lower()), None)
        if vis:
            args += ["--vision", os.path.join(pdir, vis)]
        vram_gb = float(req.get("vram_experts_gb") or 8.6)
        ink_kv = kv if kv in ("fp8", "k8v8", "k8v4") else "fp8"
        args += ["--max-context", str(ctx), "--kv", ink_kv,
                 "--vram-experts-gb", str(vram_gb), "--ram-experts-gb", "0"]
        tmpl_extra = {"arch": "inkling2_loop",
                      "drafting": "dflash2" if any(f.lower().startswith("dflash2") for f in files) else "off"}
    else:
        if os.path.isdir(pack):
            ple = pick(ggufs, "ple")
            embd = pick(ggufs, "embd")
            dense = None
            for f in ggufs:
                if f in (ple, embd):
                    continue
                if "dense" in f.lower():
                    dense = f
                    break
            if dense is None:
                rest = [f for f in ggufs if f not in (ple, embd)]
                dense = rest[0] if rest else None
            args += ["--pack", pack]
            if dense:
                args += ["--native", os.path.join(pdir, dense),
                         "--native-dense-gguf", os.path.join(pdir, dense)]
            if ple:
                args += ["--ple-gguf", os.path.join(pdir, ple)]
            if embd:
                args += ["--embd-gguf", os.path.join(pdir, embd)]
            if os.path.exists(EXPERT_PROFILE):
                args += ["--expert-profile", EXPERT_PROFILE]
            mtp = os.path.join(pdir, "mtp")
            if os.path.isdir(mtp):
                args += ["--mtp", mtp]
        elif stratas:
            main = max(stratas, key=lambda f: os.path.getsize(os.path.join(pdir, f)))
            args += ["--native", os.path.join(pdir, main)]
        elif ggufs:
            # 分片 gguf 在包里跑不了 prepare，提示用户先备好 .strata 或 pack/
            cand = [f for f in ggufs if "mmproj" not in f.lower()]
            shards = sorted(f for f in cand if re.search(r"-\d{5}-of-\d{5}\.gguf$", f, re.I))
            if shards:
                raise ValueError("这是分片 gguf（%s…），引擎不直接吃分片：请先用官方 setup/strata pack 把它 prepare 成 pack/ 或 .strata，再回来扫描" % shards[0][:40])
            main = max(cand or ggufs, key=lambda f: os.path.getsize(os.path.join(pdir, f)))
            args += ["--native", os.path.join(pdir, main)]
        else:
            raise ValueError("这个目录里既没有 pack/ 也没有 .gguf / .strata，认不出来")

        # 分块开关按家族分：Inkling 引擎只认 --chunk（自动值只有 512，实测慢 20%），
        # 别的家族用 --prefill。传错名字引擎不报错，等于没设，所以必须分开。
        chunk_flag, chunk_default = ("--chunk", 2048) if is_inkling else ("--prefill", 4096)
        args += ["--max-context", str(ctx), "--kv", kv,
                 "--conversation-cache-mib", str(int(req.get("conversation_cache_mib") or 0)),
                 "--expert-cache", "auto",
                 "--vram-reserve-mib", str(int(req.get("vram_reserve_mib") or 512)),
                 chunk_flag, str(req.get("chunk" if is_inkling else "prefill") or chunk_default)]

    tok_dir = os.path.join(BASE, "data", "tok", pid)
    os.makedirs(tok_dir, exist_ok=True)
    # 自动适配：tokenizer 决议链 + MoE 中性专家表。serve 的现生成只认 Hy4/Inkling/Ling3.2 三家，
    # 不提前补的话别的家族首启必报 tokenizer missing / layer split needs --expert-profile
    rep = adapt_model(pdir, pid)
    if rep.get("tokenizer"):
        tok_dir = rep["tokenizer"]
    if rep.get("expert_profile"):
        if "--expert-profile" in args:
            args[args.index("--expert-profile") + 1] = rep["expert_profile"]
        else:
            args += ["--expert-profile", rep["expert_profile"]]

    prof = {
        "id": pid,
        "name": name,
        "quant": req.get("quant") or "",
        "note": "由便携版模型页添加；args 按目录里的文件推断，可在“参数”页调整。",
        "size_gb": round(sum(os.path.getsize(os.path.join(pdir, f)) for f in files) / 1e9, 2),
        "tags": ["模型页添加"] + (["pack"] if os.path.isdir(pack) else []) + (["inkling"] if is_inkling else []),
        "adapt": rep,
        "gpu_default": gpus or [0],
        "layer_split_default": "auto" if len(gpus) > 1 else "",
        "knobs": ([
            {"group": "上下文与缓存", "key": "max_context", "label": "上下文长度",
             "flag": "--max-context", "kind": "int", "value": ctx,
             "presets": INKLING_CONTEXTS,
             "preset_notes": kv_notes(INKLING_CONTEXTS),
             "est_hint": "按 fp8、单卡单槽实测；权重+专家另占约 5 GB，所以 16 GB 单卡实际能开到 512K，"
                         "1M 得三张卡分摊。"},
            {"group": "上下文与缓存", "key": "kv", "label": "KV 精度", "flag": "--kv",
             "kind": "choice", "choices": ["fp8", "auto", "k8v8", "k8v4"], "value": "fp8",
             "hint": "auto 让引擎按卡自选型（NVIDIA 给 fp8）；k8v8 和 fp8 都是 1 字节/元素（占用一样）；k8v4 的 V 只有 4 bit，KV 约 0.75×"},
            {"group": "显存与内存", "key": "vram_experts_gb", "label": "常驻显存的专家 (GB)",
             "flag": "--vram-experts-gb", "kind": "text", "value": "8.6",
             "hint": "16 GB 卡给 8~9；留不下就把专家交给内存"},
            {"group": "显存与内存", "key": "ram_experts_gb", "label": "放到内存的专家 (GB)",
             "flag": "--ram-experts-gb", "kind": "text", "value": "0"},
            {"group": "并发", "key": "parallel", "label": "并发槽位 (--parallel)", "kind": "int", "value": 1, "target": "config",
             "hint": "Inkling 原生连续批处理 1..64：多请求共享批解码；1 = 关（现状）"},
        ] if is_inkling else [
            {"group": "上下文与缓存", "key": "max_context", "label": "上下文长度",
             "flag": "--max-context", "kind": "int", "value": ctx,
             "presets": [32768, 65536, 131072, 262144]},
            {"group": "上下文与缓存", "key": "kv", "label": "KV 精度", "flag": "--kv",
             "kind": "choice", "choices": ["int8", "k8v4", "q4_0", "fp16"], "value": kv},
            {"group": "上下文与缓存", "key": "conversation_cache_mib", "label": "会话缓存 (MiB)",
             "flag": "--conversation-cache-mib", "kind": "int", "value": 0,
             "hint": "提交上限吃紧时保持 0"},
            {"group": "显存与内存", "key": "expert_cache", "label": "专家缓存槽位",
             "flag": "--expert-cache", "kind": "text", "value": "auto"},
            {"group": "显存与内存", "key": "vram_reserve_mib", "label": "显存预留 (MiB)",
             "flag": "--vram-reserve-mib", "kind": "int", "value": 512},
            {"group": "预处理", "key": "prefill", "label": "预填块大小 (--prefill)",
             "flag": "--prefill", "kind": "int", "value": 4096,
             "presets": [1024, 2048, 4096, 8192],
             "hint": "非 Inkling 家族只认 --prefill；auto 按专家缓存能借的显存取最大块"},
        ]),
        "template": dict({
            "exe": exe,
            "args": args,
            "cwd": ENGINE_HOST,
            # tokenizer 由 adapt_model 决议（pack 自带 / gguf extract / hf 转换）；
            # 决议不到时留每份档案自己的缓存目录，serve 仅对 Hy4/Inkling/Ling3.2 现生成
            "tokenizer": tok_dir,
            "model_name": pid,
            "log": os.path.join(BASE, "runtime", "engine-" + pid + ".log"),
            "port": port,
            "parallel": 1,
            "gpu": gpus if len(gpus) > 1 else (gpus[0] if gpus else 0),
            "gpu_order": "as_given",
            "gpus_asked": True,
            "layer_split": "auto" if len(gpus) > 1 else "",
            "open_browser": False,
        }, **tmpl_extra),
    }
    _portable_template(prof["template"])
    os.makedirs(PROFILES, exist_ok=True)
    path = os.path.join(PROFILES, pid + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False, indent=1)

    cfg = load_cfg()
    cfg["done"] = True
    cfg["models_dir"] = pkg_rel(os.path.dirname(pdir) if not os.path.isdir(MODELS) else MODELS)
    cfg["expert_profile"] = pkg_rel(EXPERT_PROFILE)
    save_cfg(cfg)
    log("setup: wrote profile %s (%d args)" % (pid, len(args)))
    return {"id": pid, "path": path, "adapt": rep}


def _focus_existing():
    """Another launcher already owns the port: bring its window forward instead of stacking a second one."""
    try:
        import ctypes
        u = ctypes.windll.user32
        hwnd = u.FindWindowW(None, "东岳游隼-Strata-快速启动器")
        if hwnd:
            u.ShowWindow(hwnd, 9)
            u.SetForegroundWindow(hwnd)
            return True
    except Exception:
        pass
    return False


def _set_dpi_aware():
    """Become DPI aware before any window exists.

    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 is the pseudo-handle -4: it has to go in as a
    pointer. Passing the plain int lets ctypes hand over a truncated 32-bit value, Windows
    rejects it *without raising*, and the process silently stays DPI-unaware - which is what
    made the window randomly come out 3360x2940 and pushed it off the screen. So check the
    return value and fall back.
    """
    import ctypes
    u = ctypes.windll.user32
    names = []
    try:
        if u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            names.append("per-monitor-v2")
    except Exception:
        pass
    if not names:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
            names.append("per-monitor")
        except Exception:
            pass
    if not names:
        try:
            if u.SetProcessDPIAware():
                names.append("system")
        except Exception:
            pass
    return names[0] if names else "none"


def desktop():
    """Stock desktop window (WebView2 through pywebview): no browser chrome."""
    global SRV
    # WebView2 only lines up with the frame when the process really is per-monitor DPI
    # aware; otherwise pywebview's pixel numbers are virtualised and the page is
    # rasterised 1.75x inside a smaller window.
    aware = _set_dpi_aware()

    import webview
    _patch_webview_cache_flags()

    log("dpi awareness: %s" % aware)

    # 启动 splash：独立透明小窗播游隼徽章（淡入-停留3s-渐隐），固定时间线自毁。
    # 必须在 server/adopt_running 等慢初始化之前 spawn，否则徽章会迟到数秒；
    # 端口已被占用说明是重复启动，不 spawn。
    busy = port_busy(PORT)
    if busy and not _focus_existing():
        # 占着端口却找不到窗口：通常是上一个实例还在 atexit 清扫（缓存+回收站，可达十几秒）。
        # 等它让出端口再正常启动，别开一个指向垂死服务的浏览器页然后自己退出。
        for _ in range(40):
            time.sleep(0.5)
            if not port_busy(PORT):
                break
        busy = port_busy(PORT)
    if not busy:
        try:
            subprocess.Popen([sys.executable, os.path.join(BASE, "splash.py")],
                             cwd=BASE, env=dict(os.environ),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as exc:
            log("splash spawn failed: %r" % (exc,))

    if not busy:
        SRV = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        threading.Thread(target=SRV.serve_forever, daemon=True).start()
        log("launcher up on %s (desktop window)" % URL)
    elif _focus_existing():
        return
    else:
        # Port occupied by another instance but its window wasn't found (title mismatch):
        # don't create a second window with no server behind it; open the live one instead.
        log("port %d busy and the other launcher window was not found; opening it in the browser" % PORT)
        webbrowser.open(URL)
        return

    w, h, scale = _work_area()
    # WIN_W/WIN_H are caps, not a fixed frame: fit inside the work area (minus a
    # margin) so a 1080p screen shows the whole window, and leave the frame user-
    # resizable afterwards — the page reflows on its natural viewport.
    # pywebview sizes in DIPs, so divide physical pixels by the monitor scale.
    # Once the process really is DPI aware, GetSystemMetrics already reports physical
    # pixels; the *scale step is only a correction for the unaware fallback.
    screen_w, screen_h = int(w), int(h)
    if aware == "none":
        screen_w, screen_h = int(w * scale), int(h * scale)
    margin = 40
    fit_w = min(WIN_W, max(720, screen_w - margin))
    fit_h = min(WIN_H, max(440, screen_h - margin))
    width, height = int(round(fit_w / scale)), int(round(fit_h / scale))
    x = max(0, int((screen_w - fit_w) / 2 / scale))
    y = max(0, int((screen_h - fit_h) / 2 / scale))
    log("window: fit %dx%d px (cap %dx%d) at (%s,%s)  [screen %dx%d, scale %.2f]"
        % (fit_w, fit_h, WIN_W, WIN_H, x, y, screen_w, screen_h, scale))

    win = webview.create_window(
        "东岳游隼-Strata-快速启动器", "http://127.0.0.1:%d/?desk=1" % PORT,
        width=width, height=height, x=x, y=y, min_size=(700, 420),
        background_color=("#f4f6f9" if ui_get_theme() == "light" else "#0a0e13"))

    UI["win"] = win

    def on_closing():
        with S.lock:
            busy = S.state != "idle"
        if not busy:
            return True
        if _confirm("模型还在运行。关闭启动器会同时结束它，继续吗？"):
            do_stop()
            return True
        return False

    win.events.closing += on_closing

    threading.Thread(target=_decorate_window, daemon=True,
                     args=("东岳游隼-Strata-快速启动器", os.path.join(BASE, "icon.ico"))).start()
    # 接管"已在运行"的服务放后台：netstat+health 探测不阻塞建窗，状态异步补上
    threading.Thread(target=adopt_running, daemon=True).start()
    webview.start(debug=False, private_mode=False, storage_path=WEBVIEW_ROOT)


def browser():
    global SRV
    if SRV is not None:
        # desktop() 绑好了端口、只是建窗失败就退到这里：server 还活着，但它挂在 daemon
        # 线程上，browser() 一旦返回进程就退出、页面跟着断成“无法访问”。前台驻留把进程留住。
        log("desktop window failed; keeping the bound server alive and opening %s" % URL)
        webbrowser.open(URL)
        threading.Event().wait()
    if port_busy(PORT):
        webbrowser.open(URL)
        return
    SRV = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    log("launcher up on %s" % URL)
    threading.Timer(0.6, lambda: webbrowser.open(URL)).start()
    try:
        SRV.serve_forever()
    except KeyboardInterrupt:
        pass


def prune_stale_procs():
    """引擎在 data\\appdata\\Strata\\procs 给每个实例留一条记录（记录里是绝对命令行），
    正常退出会自己删。整包被复制/搬走后这些命令行已经失效，新机器上万一 PID 撞上，
    引擎会以为"已经有一个实例在跑"。这里只清“可执行文件已经不存在”的记录，
    活着的实例一条都不动。"""
    d = os.path.join(BASE, "data", "appdata", "Strata", "procs")
    if not os.path.isdir(d):
        return
    for name in os.listdir(d):
        if not name.endswith(".json"):
            continue
        p = os.path.join(d, name)
        try:
            with open(p, encoding="utf-8") as f:
                rec = json.load(f)
            cmd = rec.get("cmd") or []
            exe = cmd[0] if cmd and isinstance(cmd[0], str) else ""
            if exe and not os.path.exists(exe):
                os.remove(p)
                log("proc record removed (its exe is gone): %s" % name)
        except (OSError, ValueError):
            continue


def refresh_shortcut():
    """包内 .lnk 里是绝对路径，整包搬走后会指回旧位置。启动时按当前包根重写一次；
    没有 lnk、或者已经指对地方就什么都不做（只读文件判断，不碰 COM）。
    用 -EncodedCommand 传脚本，中文路径不受控制台代码页影响。"""
    lnk = os.path.join(BASE, "DYYS-Strata-Portable.lnk")
    want = os.path.join(BASE, "启动.bat")
    if not (os.path.exists(lnk) and os.path.exists(want)):
        return
    try:
        with open(lnk, "rb") as f:
            raw = f.read()
        if want.encode("utf-16-le") in raw:
            return
    except OSError:
        return
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        return

    def q(s):
        return "'" + s.replace("'", "''") + "'"

    script = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s);"
              "$s.TargetPath=$env:ComSpec;"
              "$s.Arguments='/c \"' + %s + '\"';"
              "$s.WorkingDirectory=%s;"
              "$s.IconLocation=%s;"
              "$s.Save()" % (q(lnk), q(want), q(BASE), q(os.path.join(BASE, "icon.ico"))))
    try:
        subprocess.run([ps, "-NoProfile", "-NonInteractive", "-EncodedCommand",
                        base64.b64encode(script.encode("utf-16-le")).decode()],
                       capture_output=True, timeout=60, creationflags=NO_WINDOW)
        log("package shortcut re-pointed at this folder")
    except Exception as exc:
        log("shortcut refresh failed: %r" % (exc,))


# ------------------------------------------------------------- webview 缓存卫生
# WebView2（Chromium 内核）清理自己的缓存时走的是 Windows 外壳接口，结果是 Code Cache、
# GPUCache、BrowserMetrics 和成堆的 GUID.tmp 全被扔进回收站，而不是直接抹掉。
# 这里在启动前和退出后各扫一次：目录内的残留直接永久删除（不进回收站），已经进了
# 回收站的条目按原路径精准捞出来删掉——只碰 webview 缓存，其它误删文件一律不动。

WEBVIEW_ROOT = os.path.join(BASE, "data", "webview")
_DATA_TEMP = os.path.join(BASE, "data", "temp")
_LOOSE_CACHE_DIRS = ("Code Cache", "GPUCache", "ShaderCache", "GrShaderCache",
                     "GraphiteDawnCache", "DawnCache", "DawnGraphiteCache",
                     "BrowserMetrics", "Crashpad", "Cache", "cache")
_GUID_DIR_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


# Chromium 缓存封顶：面板只加载 127.0.0.1 的本地页面，网络缓存留 32MB 足够，
# 压住 Default\Cache 的无限膨胀；媒体缓存同理给 8MB。
CACHE_FLAGS = "--disk-cache-size=33554432 --media-cache-size=8388608"


def _patch_webview_cache_flags():
    """pywebview 把 AdditionalBrowserArguments 写死、没有透传口；给 EdgeChrome 的
    初始化打补丁追加封顶参数。只影响本包内嵌的 runtime，不动 site-packages 文件。"""
    try:
        from webview.platforms import edgechromium as ec
    except Exception:
        return
    if getattr(ec.EdgeChrome, "_dyys_patched", False):
        return
    orig_init = ec.EdgeChrome.__init__

    def patched_init(self, form, window, cache_dir):
        orig_init(self, form, window, cache_dir)
        try:
            props = self.webview.CreationProperties
            props.AdditionalBrowserArguments = (
                (props.AdditionalBrowserArguments or "") + " " + CACHE_FLAGS).strip()
        except Exception as exc:
            log("webview cache flag patch failed: %r" % (exc,))

    ec.EdgeChrome.__init__ = patched_init
    ec.EdgeChrome._dyys_patched = True
    log("webview cache flags on: %s" % CACHE_FLAGS)


def _lp(path):
    """长路径前缀：EBWebView 里的路径很容易撑破 260。"""
    if os.name != "nt":
        return path
    path = os.path.abspath(path)
    if path.startswith("\\\\?\\"):
        return path
    return "\\\\?\\" + path


def _rm(path):
    """永久删除一个文件或目录树；删不掉就老实返回 False（回收站里的条目常被占用/被 ACL 挡）。"""
    p = _lp(path)
    try:
        if os.path.isdir(p) and not os.path.islink(path):
            shutil.rmtree(p, ignore_errors=True)
        else:
            os.remove(p)
    except OSError:
        pass
    return not os.path.exists(p)


def sweep_webview_cache(tag="startup"):
    """清掉 EBWebView 下遗留的缓存目录和 *.tmp，永久删除，绝不进回收站。"""
    root = os.path.join(WEBVIEW_ROOT, "EBWebView")
    if not os.path.isdir(root):
        return 0
    cutoff = time.time() - 180        # 放过刚写出来的，免得跟正在跑的 webview 抢文件
    gone = 0
    for dirpath, dirnames, filenames in os.walk(root):
        # Local Storage 是界面设置的持久化数据库（leveldb 的 *.log 是数据库日志，不是缓存垃圾），整棵跳过
        if "Local Storage" in dirnames:
            dirnames.remove("Local Storage")
        for d in list(dirnames):
            full = os.path.join(dirpath, d)
            if d in _LOOSE_CACHE_DIRS:
                dirnames.remove(d)
                gone += 1 if _rm(full) else 0
            elif _GUID_DIR_RE.match(d.lower()):
                try:
                    if os.path.getmtime(_lp(full)) < cutoff and not os.listdir(_lp(full)):
                        dirnames.remove(d)
                        gone += 1 if _rm(full) else 0
                except OSError:
                    pass
        for f in filenames:
            if not f.lower().endswith((".tmp", ".log")):
                continue
            full = os.path.join(dirpath, f)
            try:
                if os.path.getmtime(_lp(full)) > cutoff:
                    continue
            except OSError:
                continue
            gone += 1 if _rm(full) else 0
    if gone:
        log("webview cache swept (%s): %d items" % (tag, gone))
    return gone


def sweep_data_temp(tag="exit"):
    """清掉 data\\temp 里引擎/vision 子进程留下的临时文件（子进程的 TEMP/TMP 被重定向到这里）。
    只动 180 秒前就闲置的，正在跑的任务的临时文件不抢；永久删除，不进回收站。"""
    if not os.path.isdir(_DATA_TEMP):
        return 0
    cutoff = time.time() - 180
    gone = 0
    for name in os.listdir(_DATA_TEMP):
        full = os.path.join(_DATA_TEMP, name)
        try:
            if os.path.getmtime(_lp(full)) > cutoff:
                continue
        except OSError:
            continue
        gone += 1 if _rm(full) else 0
    if gone:
        log("data temp swept (%s): %d items" % (tag, gone))
    return gone


def _recycle_original(meta_path):
    """读 $I 元数据里的原始路径（v2 有 16 字节头 + 路径长度，老格式直接是 UTF-16 尾巴）。"""
    try:
        with open(_lp(meta_path), "rb") as f:
            b = f.read()
    except OSError:
        return ""
    if len(b) < 28:
        return ""
    try:
        if int.from_bytes(b[:8], "little") == 2:
            n = int.from_bytes(b[24:28], "little", signed=True)
            raw = b[28:28 + n * 2]
        else:
            raw = b[24:]
        return raw.decode("utf-16-le", "ignore").rstrip("\x00")
    except ValueError:
        return ""


def purge_recycled(prefixes, tag="exit"):
    """把回收站里原路径落在 prefixes 底下的条目删掉；别的条目一条都不碰。"""
    if os.name != "nt":
        return 0
    want = [os.path.abspath(p).lower().rstrip("\\") + "\\" for p in prefixes]
    gone = 0
    denied = 0
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        binroot = "%s:\\$Recycle.Bin" % letter
        try:
            sids = os.listdir(_lp(binroot))
        except OSError:
            continue                                   # 这个盘没有回收站 / 没权限
        for sid in sids:
            if not sid.startswith("S-"):
                continue
            folder = os.path.join(binroot, sid)
            try:
                names = os.listdir(_lp(folder))
            except OSError:
                continue
            for n in names:
                if not n.startswith("$I"):
                    continue
                meta = os.path.join(folder, n)
                orig = _recycle_original(meta).lower()
                if not orig or not any(orig.startswith(w) for w in want):
                    continue
                if "\\local storage\\" in orig:
                    continue        # 设置数据库的条目不清
                ok = _rm(os.path.join(folder, "$R" + n[2:]))
                gone += 1 if ok else 0
                denied += 0 if ok else 1          # 被拒的记个数，便于事后判断到底清没清
                _rm(meta)
    if gone or denied:
        log("recycle bin purged (%s): %d removed, %d denied" % (tag, gone, denied))
    return gone


def purge_later(delay=20.0):
    """独立小助手：等 WebView2 子进程把自己那批缓存删完（它走 Shell 删除，会落到回收站）再补扫一遍。"""
    log("late purge start (+%ds)" % int(delay))
    time.sleep(delay)
    sweep_data_temp("exit+%ds" % int(delay))
    n = purge_recycled([WEBVIEW_ROOT, _DATA_TEMP], "exit+%ds" % int(delay))
    log("late purge done: %d purged" % n)


def spawn_purge_helper(delay=20.0):
    """派出脱离本进程的 pythow 小助手；本进程可以马上退，不必为了多等 20 秒拖着端口。"""
    try:
        flags = 0x00000008 | 0x08000000          # DETACHED_PROCESS | CREATE_NO_WINDOW
        subprocess.Popen([_PYEXE, _SELF, "--purge-later", str(delay)],
                         cwd=BASE, creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log("purge helper scheduled (+%.0fs)" % delay)
    except Exception as exc:
        log("purge helper failed: %r" % (exc,))


def cleanup_on_exit():
    """收窗后 webview 子进程还会再抖一两秒，等它收干净先扫两遍；末尾再派个 20 秒后的补扫。"""
    spawn_purge_helper(20.0)
    for delay in (1.0, 2.5):
        time.sleep(delay)
        sweep_webview_cache("exit")
        sweep_data_temp("exit")
        purge_recycled([WEBVIEW_ROOT, _DATA_TEMP], "exit")


def main():
    if "--purge-later" in sys.argv:                 # 关窗 20 秒后的补扫，独立进程跑完就退
        try:
            purge_later(float(sys.argv[sys.argv.index("--purge-later") + 1]))
        except Exception as exc:
            log("late purge failed: %r" % (exc,))
        return
    # 上一轮启动器若被外杀（任务管理器/重启脚本），它派生的更新子进程会孤儿持锁，
    # 这里先清扫；正常退出时 atexit 再清一次自己派生的。
    sweep_upd_children("startup")
    atexit.register(sweep_upd_children, "exit")
    # webview 缓存同理：开窗前扫一遍免得上轮垃圾被 Chromium 再翻一遍，收窗后再扫+清回收站。
    sweep_webview_cache("startup")
    atexit.register(cleanup_on_exit)
    prune_stale_procs()
    threading.Thread(target=refresh_shortcut, daemon=True).start()
    if "--browser" in sys.argv:
        browser()
    else:
        try:
            desktop()
        except Exception as exc:
            log("desktop window failed (%r) - falling back to the browser" % (exc,))
            browser()


if __name__ == "__main__":
    main()


