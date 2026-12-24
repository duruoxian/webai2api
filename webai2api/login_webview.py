"""内置浏览器登录（WebView2 版）。

用一个**内嵌的 WebView2 窗口**（pywebview）打开对应平台的登录页，
完全在 app 内部运行，独立 storage_path（每账号一套），
**不调用系统 Edge / Chrome**，因此与用户日常浏览器零冲突。

运行方式：主程序以子进程调用
    <exe> --login <account_id>
登录成功后抓取凭证写入 SQLite，并把状态写到 data/login_state/<id>.json。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from . import credential_mode
from .paths import user_data_dir
from .platform_caps import effective_caps
from .store import Store

# 同一时刻只允许一个登录窗口（WebView2 代理参数是进程级环境变量）
_WEBVIEW_PROXY_LOCK = threading.Lock()

DEEPSEEK_URL = "https://chat.deepseek.com/"
CHATGLM_URL = "https://chatglm.cn/main/alltoolsdetail?lang=zh"
KIMI_URL = "https://www.kimi.com/"
QWEN_URL = "https://chat.qwen.ai/"
YUANBAO_URL = "https://yuanbao.tencent.com/"

# 每个平台接受哪些域的 cookie：document.cookie 只有非 HttpOnly 的，
# WAF（aws-waf-token 等）和会话 cookie 往往是 HttpOnly，必须从 WebView2
# 的 CookieManager 补齐，否则请求缺 WAF token 会被挑战/空响应。
COOKIE_HOSTS: dict[str, tuple[str, ...]] = {
    "deepseek": ("deepseek.com",),
    "chatglm": ("chatglm.cn",),
    "kimi": ("kimi.com",),
    "qwen": ("qwen.ai", "aliyun.com"),
}


PROBE_DIR = "login_probe"

# state-only 登录探针（§7.5「登录探针配置」）：每个锚点 ≥3 候选，改版只改
# data/login_probe/<provider>.json，不改代码。默认值是**候选**，不是已验证
# 的站点选择器（元宝的真实锚点由 P5-a spike 判定）。
_DEFAULT_PROBE: dict[str, dict] = {
    "selectors": {
        "input": ["textarea", "[contenteditable='true']", "div[role='textbox']"],
        "user": ["[data-testid='user-avatar']", "img[class*='avatar']",
                 "[class*='user-info']", "[class*='yb-nav__user']",
                 "[class*='avatar']", "[class*='userName']",
                 "[class*='user-name']"],
        "login_cta": ["button[class*='login']", "a[href*='login']",
                      "[class*='login-btn']"],
        "guest": ["[class*='guest']", "[data-guest='1']", "[class*='visitor']"],
        "stop": ["button[class*='stop']", "[data-testid='stop']",
                 "button[aria-label*='停止']"],
    },
    "identity": {
        "attr": ["[data-nickname]", "[data-name]", "[aria-label][class*='avatar']",
                 "[class*='yb-nav__user']", "[class*='nickname']"],
        "text": ["[class*='nickname']", "[class*='user-name']",
                 "[class*='yb-nav__user']", "[class*='userName']",
                 "[class*='profile'] span"],
    },
}

_CLEAR_SESSION_JS = (
    "document.cookie.split(';').forEach(c=>{"
    "const n=c.split('=')[0].trim();"
    "document.cookie=n+'=;expires=Thu, 01 Jan 1970 00:00:00 GMT;path=/';});"
    "try{localStorage.clear()}catch(e){}"
    "try{sessionStorage.clear()}catch(e){}"
    "setTimeout(()=>location.reload(),300);"
)


def login_probe_path(provider: str, *, data_dir: Path | None = None) -> Path:
    root = Path(data_dir) if data_dir is not None else Path(user_data_dir())
    return root / PROBE_DIR / f"{provider}.json"


def load_login_probe_config(provider: str, *, data_dir: Path | None = None) -> dict:
    """默认配置 + `data/login_probe/<provider>.json` 覆盖；坏配置按默认。"""
    cfg = json.loads(json.dumps(_DEFAULT_PROBE))
    try:
        raw = json.loads(login_probe_path(provider, data_dir=data_dir)
                         .read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return cfg
    if not isinstance(raw, dict):
        return cfg
    for group in ("selectors", "identity"):
        block = raw.get(group)
        if not isinstance(block, dict):
            continue
        for key, values in block.items():
            if isinstance(values, list):
                items = [str(v).strip() for v in values if str(v).strip()]
                if items:
                    cfg[group][key] = items
    return cfg


def validate_probe_config(cfg: dict, *, minimum: int = 3) -> list[str]:
    """返回候选数不足的锚点（空列表 = 合法）。"""
    problems: list[str] = []
    selectors = (cfg or {}).get("selectors") or {}
    identity = (cfg or {}).get("identity") or {}
    for key in ("input", "user", "login_cta", "guest", "stop"):
        items = selectors.get(key) or []
        if len(items) < minimum:
            problems.append(f"selectors.{key}")
    for key in ("attr", "text"):
        items = identity.get(key) or []
        if len(items) < minimum:
            problems.append(f"identity.{key}")
    return problems


def build_login_probe_js(cfg: dict) -> str:
    """把探针配置编译成一段自包含 JS；返回 JSON 字符串。"""
    payload = json.dumps(cfg or {}, ensure_ascii=False)
    return r"""
(function(){
  const cfg = __CFG__;
  function first(list, visibleOnly){
    for (const sel of (list||[])) {
      try {
        const el = document.querySelector(sel);
        if (!el) continue;
        if (visibleOnly && !el.getClientRects().length) continue;
        return el;
      } catch(e){}
    }
    return null;
  }
  function ident(){
    for (const sel of ((cfg.identity||{}).attr)||[]) {
      try {
        const el = document.querySelector(sel); if (!el) continue;
        const v = el.getAttribute('data-nickname') || el.getAttribute('data-name')
          || el.getAttribute('aria-label') || el.getAttribute('title') || '';
        if (String(v).trim()) return {raw: String(v).trim(), src: 'attr'};
      } catch(e){}
    }
    for (const sel of ((cfg.identity||{}).text)||[]) {
      try {
        const el = document.querySelector(sel); if (!el) continue;
        const v = el.textContent || '';
        if (String(v).trim()) return {raw: String(v).trim(), src: 'text'};
      } catch(e){}
    }
    return {raw: '', src: 'none'};
  }
  try {
    const identv = ident();
    const meta = document.querySelector('meta[name="build"], meta[name="version"]');
    return JSON.stringify({
      input: !!first((cfg.selectors||{}).input, true),
      user: !!first((cfg.selectors||{}).user, true),
      login_cta: !!first((cfg.selectors||{}).login_cta, true),
      guest: !!first((cfg.selectors||{}).guest, false),
      stop: !!first((cfg.selectors||{}).stop, true),
      identity_raw: identv.raw,
      src: identv.src,
      page_build: (meta && (meta.getAttribute('content')||'')) || ''
    });
  } catch(e) {
    return JSON.stringify({input:false,user:false,login_cta:true,guest:false,
      stop:false,identity_raw:'',src:'none',page_build:''});
  }
})()
""".replace("__CFG__", payload)


def state_only_probe_ok(probe: dict) -> bool:
    """成功判据（§7.5）：input && user && !login_cta && identity_raw && !guest。"""
    if not isinstance(probe, dict):
        return False
    return bool(
        probe.get("input")
        and probe.get("user")
        and not probe.get("login_cta")
        and str(probe.get("identity_raw") or "").strip()
        and not probe.get("guest")
    )


def handle_state_only_probe(store, acc_id: str, acc: dict, probe: dict) -> dict:
    """state-only 探针 → 登录结论。

    成功时只写 `profile.login/identity`（摘要，原值不落库），并清空四列
    历史凭证；命中其它账号摘要按「旧会话」处理，不写 login.ok。
    返回 `{"status": "waiting"|"success"|"conflict", "digest": str}`。
    """
    if not state_only_probe_ok(probe):
        return {"status": "waiting", "digest": ""}
    source = str(probe.get("src") or "none")
    digest = credential_mode.identity_digest(
        str(probe.get("identity_raw") or ""), src=source
    )
    conflict = credential_mode.identity_conflict(
        store, acc, str(digest.get("digest") or "")
    )
    if conflict is not None:
        # 旧会话残留：命中其它账号摘要。必须把旧 profile.login.ok 清成 false，
        # 否则 profile 重建后 account_ready 仍为真（旧登录态被误判有效）。
        credential_mode.clear_login(store, acc_id, source=source)
        return {"status": "conflict", "digest": str(digest.get("digest") or ""),
                "other": str(conflict.get("id") or "")}
    credential_mode.record_login(
        store, acc_id, ok=True, mode=credential_mode.MODE_PROFILE,
        source=source, raw=str(probe.get("identity_raw") or ""),
    )
    return {"status": "success", "digest": str(digest.get("digest") or "")}


def purge_profile_on_failure(acc: dict, *, status: str, env: dict | None = None) -> bool:
    """失败是否删 profile（§7.5）：成功不删；`WAPI_LOGIN_PURGE_ON_FAILURE=0` 回滚。"""
    if str(status or "") == "success":
        return False
    return credential_mode.purge_profile_on_failure(acc, env=env)


def _clear_page_session(window) -> None:
    try:
        window.evaluate_js(_CLEAR_SESSION_JS)
    except Exception:  # noqa: BLE001
        pass


def _state_only_tick(store, acc_id: str, acc: dict, window, probe_js: str) -> bool:
    """跑一次 state-only 探针；返回 True 表示登录完成（调用方关窗口）。"""
    try:
        raw = window.evaluate_js(probe_js)
    except Exception:  # noqa: BLE001
        return False
    try:
        probe = json.loads(raw or "{}")
    except Exception:  # noqa: BLE001
        return False
    result = handle_state_only_probe(store, acc_id, acc, probe)
    status = result.get("status")
    if status == "success":
        write_state(acc_id, "success", "登录成功（登录态已保存在本机）")
        return True
    if status == "conflict":
        _clear_page_session(window)
    return False


def merged_cookie_header(window, provider: str, seed: str) -> str:
    """把 document.cookie（seed）与 WebView2 CookieManager 里的 cookie 合并。

    seed 优先：页面 JS 读到的值就是当前生效值；CookieManager 只补缺
    （主要是 HttpOnly 的 WAF/session cookie）。取不到就原样返回 seed。
    """
    pairs: dict[str, str] = {}
    for part in str(seed or "").split(";"):
        piece = part.strip()
        if "=" in piece:
            name, _, value = piece.partition("=")
            if name:
                pairs[name] = value
    try:
        cookies = window.get_cookies() or []
    except Exception:  # noqa: BLE001  取不到不影响登录主流程
        return "; ".join(f"{k}={v}" for k, v in pairs.items())
    hosts = COOKIE_HOSTS.get(provider, ())
    for c in cookies:
        try:
            if isinstance(c, dict):
                name = str(c.get("name") or "")
                value = str(c.get("value") or "")
                domain = str(c.get("domain") or "")
            else:
                name = str(getattr(c, "name", "") or "")
                value = str(getattr(c, "value", "") or "")
                domain = str(getattr(c, "domain", "") or "")
        except Exception:  # noqa: BLE001
            continue
        if not name or name in pairs:
            continue
        dom = domain.lstrip(".").lower()
        if hosts and not any(dom == h or dom.endswith("." + h) for h in hosts):
            continue
        pairs[name] = value
    return "; ".join(f"{k}={v}" for k, v in pairs.items())


DEEPSEEK_EXTRACT_JS = r"""
(function(){
  const raw = {
    t: localStorage.getItem('userToken'),
    d: localStorage.getItem('deepseek-device-id:chat'),
    s: localStorage.getItem('settingsJwt'),
    c: document.cookie,
  };
  const unwrap = (v) => { if(!v) return ''; try{ const o=JSON.parse(v);
    if(o && typeof o==='object' && 'value' in o) return o.value; }catch(e){} return v; };
  const token = unwrap(raw.t);
  let settings = '';
  if(raw.s){ try{ const o=JSON.parse(raw.s); const val=(o&&o.value)?o.value:o;
    settings = val&&val.jwt ? val.jwt : (typeof val==='string'?val:''); }catch(e){ settings=raw.s; } }
  return JSON.stringify({
    auth_token: typeof token==='string'?token:'',
    device_id: raw.d||'', settings_token: settings||'', cookie: raw.c||'',
    u: navigator.userAgent||'', p: navigator.platform||''
  });
})()
"""

# 智谱清言：refresh_token 在 cookie 里（chatglm_refresh_token）
# 注意：未登录时站点也会下发一个游客 refresh_token（JWT 里 is_guest=true），
# 必须忽略，否则会瞬间“登录成功”并关闭窗口。
CHATGLM_EXTRACT_JS = r"""
(function(){
  function getCookie(name){
    const m = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'));
    return m ? decodeURIComponent(m[1]) : '';
  }
  let refresh = getCookie('chatglm_refresh_token');
  if(!refresh){
    try{
      const v = localStorage.getItem('chatglm_refresh_token');
      if(v){ refresh = JSON.parse(v); if(refresh && refresh.value) refresh = refresh.value; }
    }catch(e){}
  }
  let guest = false;
  if(refresh){
    try{
      let p = refresh.split('.')[1] || '';
      p = p.replace(/-/g,'+').replace(/_/g,'/');
      while(p.length % 4) p += '=';
      const payload = JSON.parse(atob(p));
      guest = payload && payload.is_guest === true;
    }catch(e){}
  }
  return JSON.stringify({
    auth_token: refresh||'', device_id: '', settings_token: '', cookie: document.cookie||'',
    guest: guest
  });
})()
"""

# ── Kimi / 通义千问：登录凭证在 localStorage（zustand persist / OpenWebUI token）──
# 通用策略：遍历 localStorage（含嵌套 JSON 的 state.accessToken / token / access_token），
# 找出「像 JWT」且**不属于游客态**的字符串作为 auth_token。
# Kimi 未登录也会下发 anonymous_access_token / anonymous_refresh_token，必须排除，
# 否则窗口会瞬间"登录成功"。guest 判定：JWT payload 里带 is_anonymous/anonymous 标记，
# 或键名本身含 anonymous。
def _jwt_find_js(guest_markers: str) -> str:
    return r"""
(function(){
  const JWT = /^[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}$/;
  const SKIP = /(anonymous|guest|demo)/i;
  function decodePayload(t){
    try{
      let p = String(t).split('.')[1] || '';
      p = p.replace(/-/g,'+').replace(/_/g,'/');
      while(p.length % 4) p += '=';
      return JSON.parse(atob(p));
    }catch(e){ return {}; }
  }
  const isGuestToken = (t, key) => {
    if(key && SKIP.test(key)) return true;
    const pl = decodePayload(t);
    if(pl && (pl.is_anonymous === true || pl.anonymous === true || pl.is_guest === true)) return true;
    return !!(pl && pl.uid === 'anonymous');
  };
  // 只接受「访问令牌」：明确排除 refresh（Kimi 会同时下发 access/refresh，
  // 用 refresh 调 /api/user 会 401 auth.token.invalid）
  const isRefreshToken = (t, key) => {
    if(key && /refresh/i.test(key)) return true;
    const pl = decodePayload(t);
    return !!(pl && (pl.typ === 'refresh' || pl.type === 'refresh'));
  };
  let auth = '', key = '', refreshTok = '';
  const consider = (val, k) => {
    if(typeof val !== 'string' || auth) return;
    if(!JWT.test(val)) return;
    if(isGuestToken(val, k)) return;
    if(isRefreshToken(val, k)){
      // 顺手记住 refresh token，供 Kimi 自动续期（access 只有 15 分钟）
      if(!refreshTok) refreshTok = val;
      return;
    }
    auth = val; key = k || '';
  };
  const walk = (obj, path, depth) => {
    if(!obj || depth > 3) return;
    if(typeof obj === 'string'){ consider(obj, path); return; }
    if(typeof obj !== 'object') return;
    for(const k of Object.keys(obj)){
      const v = obj[k];
      const p = path ? (path + '.' + k) : k;
      if(typeof v === 'string') consider(v, p);
      else if(v && typeof v === 'object') walk(v, p, depth + 1);
      if(auth) return;
    }
  };
  for(let i = 0; i < localStorage.length && !auth; i++){
    const lk = localStorage.key(i);
    const raw = localStorage.getItem(lk);
    if(!raw) continue;
    // 键名优先：access_token / accessToken 一定要排在 refresh 前面处理
    if(JWT.test(raw) && !isGuestToken(raw, lk) && !isRefreshToken(raw, lk)){
      auth = raw; key = lk; break;
    }
    try{ walk(JSON.parse(raw), lk, 0); }catch(e){}
  }
  // 兜底：先扫一遍所有 access 键，再扫 JSON 嵌套（避免随机遍历顺序拿到 refresh）
  if(!auth){
    for(let i = 0; i < localStorage.length && !auth; i++){
      const lk = localStorage.key(i);
      if(!/access/i.test(lk)) continue;
      const raw = localStorage.getItem(lk);
      if(raw && JWT.test(raw) && !isGuestToken(raw, lk) && !isRefreshToken(raw, lk)){
        auth = raw; key = lk;
      }
    }
  }
  if(!auth){ try{ walk(window.__INITIAL_STATE__ || {}, 'state', 0); }catch(e){} }
  let guest = false;
  if(!auth){
    // 没找到用户级 JWT，但存在游客 token → 明确告诉调用方"还在游客态"
    for(let i = 0; i < localStorage.length; i++){
      const lk = localStorage.key(i);
      const raw = localStorage.getItem(lk);
      if(!raw) continue;
      try{
        const o = JSON.parse(raw);
        const s = (o && o.state) ? o.state : o;
        for(const k of Object.keys(s || {})){
          const v = s[k];
          if(typeof v === 'string' && JWT.test(v) && SKIP.test(k)){ guest = true; break; }
        }
      }catch(e){
        if(JWT.test(raw) && SKIP.test(lk)) guest = true;
      }
      if(guest) break;
    }
  }
  return JSON.stringify({
    auth_token: auth, device_id: '', settings_token: refreshTok,
    cookie: document.cookie||'', guest: guest,
    token_key: key,
    u: navigator.userAgent||'', p: navigator.platform||''
  });
})()
"""


KIMI_EXTRACT_JS = _jwt_find_js("anonymous")
QWEN_EXTRACT_JS = _jwt_find_js("guest")


def _login_state_dir() -> Path:
    d = user_data_dir() / "login_state"
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_state(acc_id: str, status: str, message: str = "") -> None:
    safe = str(acc_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", safe):
        # 拼进状态文件路径：含 ../ 或路径分隔符会写到 login_state 之外
        #（--login 参数一路传到这里，2026-11-02 审查）
        raise ValueError(f"非法账号 id: {acc_id!r}")
    p = _login_state_dir() / f"{safe}.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"status": status, "message": message}, ensure_ascii=False),
        encoding="utf-8",
    )
    tmp.replace(p)


def read_state(acc_id: str) -> dict:
    safe = str(acc_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", safe):
        return {"status": "idle", "message": ""}
    try:
        data = json.loads((_login_state_dir() / f"{safe}.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"status": "idle", "message": ""}
    return data if isinstance(data, dict) else {"status": "idle", "message": ""}


def _kill_webview_processes_for(storage: Path) -> None:
    r"""杀掉命令行里带本账号 storage 路径的 msedgewebview2 进程。

    残留进程会锁住 Cookies / Local Storage，导致 rmtree 失败、旧登录态被复用。
    只杀 cmdline 命中给定路径的进程：主面板（data/panel_profile）、
    千问中继（browser_profiles/<acc>）等其它目录不受影响。
    """
    try:
        needle = str(storage).lower().replace("\\", "/")
        ps = (
            "Get-CimInstance Win32_Process -Filter \"name='msedgewebview2.exe'\" "
            "| Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
        )
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout or "[]"
        data = json.loads(out) if out.strip() else []
        if isinstance(data, dict):
            data = [data]
        killed = False
        for p in data:
            cl = str(p.get("CommandLine") or "").lower().replace("\\", "/")
            pid = p.get("ProcessId")
            if pid and needle in cl:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True, timeout=8,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                killed = True
        if killed:
            time.sleep(0.3)  # 等进程真正退出、释放文件锁
    except Exception:
        pass


def _purge_login_state(storage: Path) -> None:
    """rmtree 整体失败时的兜底：只删保留登录态的子文件/目录。

    注意 WebView2 的 cookie 实际落在 EBWebView/Default/Network/Cookies，
    老版本 pywebview/Chrome 才在 Default/Cookies，两处都要清。
    """
    default = storage / "EBWebView" / "Default"
    if not default.exists():
        default = storage / "Default"
    if not default.exists():
        return
    for rel in ("Network/Cookies", "Network/Cookies-journal", "Cookies", "Cookies-journal",
                "Login Data", "Login Data-journal", "Web Data", "Web Data-journal",
                "History", "History-journal"):
        try:
            f = default / rel
            if f.exists():
                f.unlink()
        except Exception:
            pass
    for rel in ("Local Storage", "Session Storage", "IndexedDB", "Service Worker",
                "Cache", "Code Cache", "GPUCache"):
        try:
            d = default / rel
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
        except Exception:
            pass


def _egress_badge_js(mode: str) -> str:
    """注入到登录页右下角的只读出口标签（每轮轮询重新确保存在）。"""
    label = {"direct": "直连", "custom": "自定义代理",
             "system": "跟随系统代理"}.get(mode, mode)
    text = "webai2api 登录窗口 · 当前出口：" + label
    safe = json.dumps(text, ensure_ascii=False)
    return (
        "(function(){try{"
        "var b=document.getElementById('webai-egress-badge');"
        "if(!b){if(!document.body)return;"
        "b=document.createElement('div');b.id='webai-egress-badge';"
        "b.style.cssText='position:fixed;right:10px;bottom:10px;z-index:2147483647;"
        "background:#1c1c1e;color:#fff;padding:6px 10px;border-radius:8px;"
        "font:12px/1.4 system-ui;box-shadow:0 2px 8px rgba(0,0,0,.3);opacity:.92';"
        "document.body.appendChild(b);}b.textContent=" + safe + ";}catch(e){}})()"
    )


def cleanup_browser_residue(logger=None) -> dict:
    """清除本机残留的浏览器登录痕迹（面板「清浏览器痕迹」按钮的后端）。

    范围：
    - browser_profiles/_session/*：一次性登录目录的残留（正常在每次登录开头
      被清扫，pywebview 关窗即杀进程时会漏掉）；
    - %APPDATA%\\pywebview：旧版本（<0.1.21）登录窗口共用的默认 WebView2
      存储，旧 cookie（如微信授权残留）会一直留在机器上；新版面板已改用
      data/panel_profile，此目录成为纯残留，整目录删除。
    不碰 browser_profiles/<acc_id>（千问中继的常驻登录态，删了要重新扫码）。
    """
    import logging

    log = logger or logging.getLogger("webai2api.login")
    data_dir = user_data_dir()
    removed: list[str] = []

    # 1) 一次性登录目录残留
    session_root = data_dir / "browser_profiles" / "_session"
    if session_root.exists():
        for child in session_root.iterdir():
            if child.is_dir():
                _kill_webview_processes_for(child)
                shutil.rmtree(child, ignore_errors=True)
            if not child.exists():
                removed.append(str(child))
        try:
            session_root.rmdir()
            removed.append(str(session_root))
        except OSError:
            pass

    # 2) 旧版默认 WebView2 存储。只杀 cmdline 里带该路径的进程：
    #    新版主面板用 data/panel_profile、登录窗口用一次性目录、
    #    千问中继用 browser_profiles/<acc>，都不会被误伤。
    legacy = Path(
        os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    ) / "pywebview"
    if legacy.exists():
        _kill_webview_processes_for(legacy)
        shutil.rmtree(legacy, ignore_errors=True)
        if not legacy.exists():
            removed.append(str(legacy))

    log.info("浏览器痕迹清理完成，移除 %d 项", len(removed))
    return {"ok": True, "removed": removed}


def run_webview_login(acc_id: str) -> None:
    """在子进程里跑：打开内嵌浏览器，抓凭证，写状态。"""
    import webview

    data_dir = user_data_dir()
    store = Store(data_dir / "webai2api.db")
    acc = store.get_account(acc_id)
    if not acc:
        write_state(acc_id, "error", "账号不存在")
        return

    log_path = data_dir / "login_helper.log"

    def _log(msg: str) -> None:
        try:
            line = time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg)
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def _hook(exc_type, exc, tb):
        import traceback
        _log("uncaught: " + "".join(traceback.format_exception(exc_type, exc, tb)))

    sys.excepthook = _hook
    try:
        threading.excepthook = lambda a: _hook(a.exc_type, a.exc_value, a.exc_traceback)
    except Exception:
        pass
    _log(f"helper start acc={acc_id}")
    provider = acc.get("provider", "deepseek")
    caps = effective_caps(provider)
    state_only = caps.login_mode == "state_only"
    probe_js = (build_login_probe_js(load_login_probe_config(provider))
                if state_only else "")
    if provider == "chatglm":
        start_url, extract_js, title = CHATGLM_URL, CHATGLM_EXTRACT_JS, "登录 GLM"
    elif provider == "kimi":
        start_url, extract_js, title = KIMI_URL, KIMI_EXTRACT_JS, "登录 Kimi"
    elif provider == "qwen":
        start_url, extract_js, title = QWEN_URL, QWEN_EXTRACT_JS, "登录 Qwen"
    elif provider == "yuanbao":
        # state-only：不抽取任何凭证，extract_js 留空，由登录探针判定
        start_url, extract_js, title = YUANBAO_URL, "", "登录 Yuanbao"
    else:
        start_url, extract_js, title = DEEPSEEK_URL, DEEPSEEK_EXTRACT_JS, "登录 DeepSeek"

    # profile 互斥（§7.5）：与中继宿主共用同一目录时必须**先拿锁再做任何
    # 破坏性操作**（杀 WebView2 进程 / 删 profile 目录）；拿不到就不碰磁盘，
    # 写 error 状态并以退出码 3 退出（父进程据 error 状态提示用户）。
    profile_lock = None
    if caps.relay_profile_lock:
        from .profile_lock import ProfileLock
        profile_lock = ProfileLock(acc_id, "login")
        if not profile_lock.acquire(timeout=0):
            write_state(acc_id, "error", "该账号的浏览器配置正被占用，请稍后重试")
            _log("profile lock busy")
            raise SystemExit(3)

    window = None
    try:
        write_state(acc_id, "opening", "正在打开内置浏览器…")

        # 内置浏览器登录窗口的 profile 策略：
        # - 其它平台：每次登录用一个**全新的一次性目录**，绝不复用。页面永远是
        #   未登录状态，不会带出上一个账号的 cookie / 微信授权信息。
        #   （pywebview 关窗时可能直接结束进程、跳过清理，所以历史残留在
        #   每次登录开头统一清扫。）
        # - 千问例外：它的聊天请求靠一个常驻的隐藏中继窗口在页面里发 fetch，
        #   登录态必须留在 browser_profiles/<acc_id> 里给中继用，所以固定用该
        #   目录；干净度靠"打开前彻底删除重建 + 精准兜底清理"保证。
        base = data_dir / "browser_profiles"
        session_root = base / "_session"
        if session_root.exists():
            for stale in session_root.glob(f"{acc_id}-*"):
                _kill_webview_processes_for(stale)
                shutil.rmtree(stale, ignore_errors=True)
        if caps.persist_profile:
            storage = base / acc_id
        else:
            storage = session_root / f"{acc_id}-{uuid.uuid4().hex[:12]}"
        if storage.exists():
            _kill_webview_processes_for(storage)
            cleared = False
            for _ in range(10):
                shutil.rmtree(storage, ignore_errors=True)
                if not storage.exists():
                    cleared = True
                    break
                time.sleep(0.3)
            if not cleared:
                # 极端情况删不掉：精准清登录态文件（含 WebView2 真实 cookie 路径），
                # 绝不允许旧 cookie/localStorage 残留导致登录页带出旧账号。
                _purge_login_state(storage)
        storage.mkdir(parents=True, exist_ok=True)
        from .egress import normalize_egress
        egress_mode = normalize_egress(str(acc.get("egress") or "system"))

        # webview 创建/运行全程在 try 内：create_window 抛异常也必须走
        # finally 释放 profile 锁（此前在锁外创建，异常路径永远不释放）。
        try:
            window = webview.create_window(
                title,
                start_url,
                width=1000,
                height=760,
                text_select=True,
            )
        except Exception as exc:  # noqa: BLE001
            write_state(acc_id, "error", f"内置浏览器启动失败: {exc}")
            raise

        done = {"v": False}

        def _on_closed() -> None:
            _log(f"window closed (done={done['v']})")
            if not done["v"]:
                write_state(acc_id, "error", "登录窗口被关闭，请重新点登录")

        try:
            window.events.closed += _on_closed
        except Exception:
            pass
        # 同平台其它账号已用的凭证，抓到就说明是旧会话残留
        #（「全新账号清残留」分支已删：条件恒假——fresh 蕴含 auth_token 为空，
        # 而比较对象 token 恒非空；残留由一次性 profile 兜底，2026-11-02 复审）
        other_tokens = {
            (a.get("auth_token") or "").strip()
            for a in store.list_accounts(provider)
            if a.get("id") != acc_id and (a.get("auth_token") or "").strip()
        }

        def worker() -> None:
            deadline = time.time() + 1800
            announced = False
            guest_noted = False
            badge_injected = 0.0
            while time.time() < deadline and not done["v"]:
                time.sleep(0.5)
                # 右下角只读角标：只在需要时注入（页面导航后重新补），
                # 不再每秒反复操作 DOM——Kimi 这类重页面会被持续重排拖到卡死。
                now = time.time()
                if now - badge_injected > 5.0:
                    badge_injected = now
                    try:
                        window.evaluate_js(_egress_badge_js(egress_mode))
                    except Exception:
                        pass
                if state_only:
                    if not announced:
                        announced = True
                        write_state(acc_id, "waiting",
                                    f"请在内置浏览器里完成 {provider} 登录…")
                    if _state_only_tick(store, acc_id, acc, window, probe_js):
                        done["v"] = True
                        try:
                            window.hide()
                        except Exception:
                            pass
                        time.sleep(0.25)
                        try:
                            window.destroy()
                        except Exception:
                            pass
                        return
                    continue
                try:
                    val = window.evaluate_js(extract_js)
                except Exception:
                    # 页面正在加载/重绘时 evaluate_js 会抛错；不要紧贴着重试
                    time.sleep(0.5)
                    continue
                if not announced:
                    announced = True
                    write_state(acc_id, "waiting", f"请在内置浏览器里完成 {provider} 登录…")
                if not val:
                    continue
                try:
                    creds = json.loads(val)
                except Exception:
                    continue
                token = (creds.get("auth_token") or "").strip()
                if not token:
                    continue
                # 智谱未登录时会下发游客 token，不能当作登录成功
                if creds.get("guest"):
                    if not guest_noted:
                        guest_noted = True
                        write_state(acc_id, "waiting", "当前是游客会话，请在页面里扫码 / 手机号登录新账号…")
                    continue
                # 抓到的凭证如果已经属于别的账号，说明是旧会话残留，清掉重来
                if token in other_tokens:
                    try:
                        window.evaluate_js(
                            "document.cookie.split(';').forEach(c=>{"
                            "const n=c.split('=')[0].trim();"
                            "document.cookie=n+'=;expires=Thu, 01 Jan 1970 00:00:00 GMT;path=/';});"
                            "try{localStorage.clear()}catch(e){}"
                            "try{sessionStorage.clear()}catch(e){}"
                            "setTimeout(()=>location.reload(),300);"
                        )
                    except Exception:
                        pass
                    if not guest_noted:
                        guest_noted = True
                        write_state(acc_id, "waiting", "检测到旧账号会话，已清除，请登录新账号…")
                    time.sleep(1.5)
                    continue
                # 登录后站点可能立刻轮换一次 token（页面初始化/刷新会话时），
                # 快速确认是否稳定，避免无谓等待 6 秒。
                stable = token
                same_count = 0
                for _ in range(3):
                    time.sleep(0.45)
                    try:
                        _again = json.loads(window.evaluate_js(extract_js) or "{}")
                    except Exception:
                        break
                    _cand = (_again.get("auth_token") or "").strip()
                    if _cand and _cand != stable:
                        stable = _cand
                        same_count = 0
                    else:
                        same_count += 1
                        if same_count >= 1:
                            break
                token = stable
                # 给 WebView2 短暂时间把 cookie 落盘
                time.sleep(0.2)
                fields: dict = {
                    "auth_token": token,
                    "device_id": creds.get("device_id", ""),
                    "settings_token": creds.get("settings_token", ""),
                    # document.cookie + WebView2 CookieManager（补 HttpOnly 的
                    # WAF/session cookie，DeepSeek 空响应/40003 的修复项之一）
                    "cookie": merged_cookie_header(
                        window, provider, creds.get("cookie", "")
                    ),
                }
                # 记录登录时真实浏览器画像（WebView2/Edge 的 UA 与 platform），
                # 供后续 API 请求复用，避免同一 token 出现两套 UA。
                # 三段提取 JS 返回的键名是 "u"（非 "ua"）——此前恒取空串，
                # profile.ua 从不落库、API 请求回退默认 UA（2026-11-02 复审）
                ua = (creds.get("u") or "").strip()
                platform = (creds.get("p") or "").strip()
                if ua or platform:
                    try:
                        cur = store.get_account(acc_id) or {}
                        try:
                            profile = json.loads(cur.get("profile") or "{}")
                        except (TypeError, ValueError):
                            profile = {}
                        if not isinstance(profile, dict):
                            profile = {}
                        if ua:
                            profile["ua"] = ua
                        if platform:
                            profile["platform"] = platform
                        # 账号级固定设备指纹：首次登录生成一次，之后永不改变
                        if not profile.get("device_id"):
                            import hashlib
                            _pfx = {"chatglm": "glm", "kimi": "kimi",
                                    "qwen": "qwen"}.get(provider, provider)
                            seed = f"{acc_id}:{ua or platform or token[:16]}"
                            profile["device_id"] = hashlib.sha256(
                                f"{_pfx}-device:{seed}".encode()).hexdigest()[:32]
                        fields["profile"] = json.dumps(profile, ensure_ascii=False)
                    except Exception:
                        pass
                store.update_account(acc_id, **fields)
                _log(f"credentials saved for {provider}")
                done["v"] = True
                write_state(acc_id, "success", "登录成功，凭证已保存")
                # 立即隐藏窗口，用户无需等待后台刷盘/进程收尾。
                try:
                    window.hide()
                except Exception:
                    pass
                # 千问要把整个 profile 搬给常驻中继，在隐藏状态下让 WebView2
                # 把 localStorage/cookie 刷盘，避免中继读到空壳。
                if caps.persist_profile:
                    try:
                        window.evaluate_js(
                            "try{localStorage.setItem('__flush__',Date.now());"
                            "localStorage.removeItem('__flush__');}catch(e){}"
                        )
                    except Exception:
                        pass
                    time.sleep(1.5)
                try:
                    window.destroy()
                except Exception:
                    pass
                return
            if not done["v"]:
                _log("deadline reached")
                write_state(acc_id, "error", "等待登录超时，请重试")
                try:
                    window.destroy()
                except Exception:
                    pass

        threading.Thread(target=worker, daemon=True).start()
        # 内置浏览器（WebView2）的出口要与账号设置一致：
        #   direct → 强制忽略系统代理；custom → 用账号代理；system → 跟随系统
        # WebView2 通过 WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS 接受额外命令行参数。
        with _WEBVIEW_PROXY_LOCK:
            prev_args = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
            extra = _webview_proxy_args(acc)
            try:
                if extra:
                    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
                        (prev_args + " " + extra).strip())
                try:
                    # private_mode=False：站点把 cookie/localStorage 正常写进这个
                    # 一次性目录（InPrivate 下部分站点会拒绝登录），目录本身每次
                    # 都是新建的，用完即删，所以同样保证绝对干净。
                    _log("webview.start begin")
                    webview.start(private_mode=False, storage_path=str(storage))
                    _log("webview.start returned")
                except Exception as exc:  # noqa: BLE001
                    write_state(acc_id, "error", f"内置浏览器启动失败: {exc}")
            finally:
                if extra:
                    if prev_args:
                        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = prev_args
                    else:
                        os.environ.pop("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", None)
                # 单次收尾清理残留 WebView2 子进程，释放文件锁。
                _kill_webview_processes_for(storage)
                if caps.persist_profile and done["v"]:
                    time.sleep(0.2)
                final_status = str(read_state(acc_id).get("status") or "")
                if caps.persist_profile:
                    # 平台要求保留 profile（中继复用）：成功保留，失败一律删掉
                    # 重建（§7.5）。回滚开关 WAPI_LOGIN_PURGE_ON_FAILURE=0 恢复
                    # 「失败也留着」的旧行为一版。
                    if purge_profile_on_failure(acc, status=final_status):
                        credential_mode.purge_profile(acc_id)
                else:
                    # 一次性 profile：窗口关闭后整目录丢弃，不留在磁盘上。
                    for _ in range(10):
                        if not storage.exists():
                            break
                        shutil.rmtree(storage, ignore_errors=True)
                        if storage.exists():
                            time.sleep(0.3)
    finally:
        if profile_lock is not None:
            profile_lock.release()


def _webview_proxy_args(acc: dict) -> str:
    """把账号 egress 翻译成 WebView2 的代理参数（空串=不干预）。"""
    from .egress import EGRESS_CUSTOM, EGRESS_DIRECT, normalize_egress
    from .proxy import parse_proxy

    mode = normalize_egress(str(acc.get("egress") or "system"))
    if mode == EGRESS_DIRECT:
        # 强制绕过系统代理，和聊天请求保持一致
        return '--proxy-server="direct://" --proxy-bypass-list=*'
    if mode == EGRESS_CUSTOM:
        px = parse_proxy(str(acc.get("proxy") or ""))
        if px is None:
            return ""
        scheme = "socks5" if px.scheme.startswith("socks") else "http"
        # 注意：Chromium 命令行不支持代理认证，带账号密码的自定义代理
        # 在内置浏览器里可能弹认证框；聊天请求不受影响。
        return f'--proxy-server="{scheme}://{px.host}:{px.port}"'
    return ""
