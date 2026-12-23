"""腾讯元宝隐藏 WebView2 会话与页面内请求桥（P5）。

为什么放在 `browser_session` 包外：包内契约测试禁止出现
`webview.create_window` / `ThreadingHTTPServer`（窗口与进程生命周期归
宿主，driver 只做页面动作）。本模块负责创建隐藏窗口，并通过页面自己的
公共/签名模块完成请求，避免复刻元宝的 `X-Uskey` / `X-Bus-Params-Md5`
等签名头。

失败一律显式返回/抛错；不导出 cookie/token，不把提示词或响应写日志。
"""
from __future__ import annotations

import base64
import codecs
import json
import os
import queue
import threading
import time
import uuid
from pathlib import Path

from .paths import user_data_dir

YUANBAO_CHAT_URL = "https://yuanbao.tencent.com/chat/naQivTmsDa"
AGENT_ID = "naQivTmsDa"


class YuanbaoBrowserError(RuntimeError):
    pass


def sanitize_model_catalog(raw) -> dict:
    """Return model-only metadata; never forward an upstream response verbatim."""
    def text(row, *keys, limit=256):
        for key in keys:
            value = row.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:limit]
        return ""

    def mode(row):
        if not isinstance(row, dict):
            return None
        model_id = text(row, "chat_model_id", "modelId", "chatModelId")
        if not model_id:
            return None
        out = {"chat_model_id": model_id}
        for dest, keys in (
            ("name", ("name", "modelName")),
            ("mode_id", ("mode_id", "modeId")),
            ("description", ("description", "modelDesc")),
        ):
            value = text(row, *keys)
            if value:
                out[dest] = value
        mode_type = row.get("mode_type", row.get("modeType"))
        if type(mode_type) is int and mode_type in (1, 2, 3):
            out["mode_type"] = mode_type
        for dest, source in (
            ("disable", "disable"), ("choose_default", "chooseDefault"),
            ("is_agent_mode_model", "isAgentModeModel"),
        ):
            value = row.get(dest, row.get(source))
            if isinstance(value, bool):
                out[dest] = value
        functions = row.get("support_functions", row.get("supportFunctions"))
        if isinstance(functions, list) and all(isinstance(item, str) for item in functions):
            out["support_functions"] = [item[:128] for item in functions[:32]]
        return out

    def family(row, depth=0):
        if not isinstance(row, dict) or depth > 6:
            return None
        model_id = text(row, "id", "chatModelId")
        if not model_id:
            return None
        out = {"id": model_id, "name": text(row, "name", "modelName"), "modes": []}
        leaves = row.get("modes", row.get("agentModeModelList", []))
        if isinstance(leaves, list):
            out["modes"] = [value for leaf in leaves[:100] if (value := mode(leaf)) is not None]
        children = row.get("sub_models", row.get("subModelList"))
        if isinstance(children, list):
            out["sub_models"] = [
                value for child in children[:100]
                if (value := family(child, depth + 1)) is not None
            ]
        return out

    rows = raw
    for _ in range(4):
        if not isinstance(rows, dict):
            break
        rows = rows.get("models", rows.get("modelList", rows.get("data")))
    if not isinstance(rows, list):
        raise YuanbaoBrowserError("元宝模型目录结构不可用")
    return {"models": [value for row in rows[:100] if (value := family(row)) is not None]}


class YuanbaoBrowserBridge:
    """宿主 runtime 与隐藏窗口之间的线程安全桥。"""

    def __init__(self, runtime, *, logger=None) -> None:
        self.runtime = runtime
        self.logger = logger
        self.window = None
        self._lock = threading.Lock()
        self.page_loaded = False

    # pywebview 会把这个方法暴露成 window.pywebview.api.relay_push
    def relay_push(self, req_id: str, kind: str, data: str) -> bool:
        kind = str(kind or "")
        if kind not in ("meta", "delta", "reasoning", "done", "error"):
            return False
        try:
            return bool(self.runtime.push(str(req_id), kind, str(data or "{}")))
        except Exception:  # noqa: BLE001
            return False

    def eval_js(self, expr: str):
        with self._lock:
            win = self.window
            if win is None:
                raise YuanbaoBrowserError("元宝浏览器窗口尚未就绪")
            return win.evaluate_js(expr)

    def start_chat(self, req_id: str, req: dict) -> None:
        if not self.page_loaded:
            raise YuanbaoBrowserError("元宝页面尚未就绪，请稍后重试")
        js = (
            "window.__ybRelayStart("
            + json.dumps(str(req_id), ensure_ascii=False)
            + ","
            + json.dumps(req or {}, ensure_ascii=False)
            + ")"
        )
        self.eval_js(js)

    def model_catalog(self, *, timeout_s: float = 15.0) -> dict:
        """Read the page's own business SDK through a short-lived private queue."""
        if not self.page_loaded:
            raise YuanbaoBrowserError("元宝页面尚未就绪")
        req_id = "models-" + uuid.uuid4().hex
        events = self.runtime.register_queue(req_id, maxsize=2)
        try:
            # Do not wait for a JavaScript Promise while holding the eval lock;
            # its result returns through the same existing pywebview bridge.
            self.eval_js(
                "(function(){window.__ybRelayModels(" + json.dumps(req_id) + ");return true;})()"
            )
            kind, data = events.get(timeout=max(0.01, float(timeout_s)))
            if kind != "meta":
                raise YuanbaoBrowserError("元宝模型目录读取失败，请确认页面登录状态")
            try:
                return sanitize_model_catalog(json.loads(data))
            except (ValueError, TypeError):
                raise YuanbaoBrowserError("元宝模型目录结构不可用") from None
        except queue.Empty:
            raise YuanbaoBrowserError("元宝模型目录读取超时") from None
        finally:
            self.runtime.drop_queue(req_id)

    def stop_chat(self, req_id: str) -> bool:
        try:
            js = "window.__ybRelayStop(" + json.dumps(str(req_id), ensure_ascii=False) + ")"
            return bool(self.eval_js(js))
        except Exception:  # noqa: BLE001
            return False


_RELAY_JS = r"""
(function(){
  if (window.__ybRelayStart) return 'already';
  var AGENT = (function(){
    var m = (window.location.pathname || '').match(/^\/chat\/([^\/?#]+)/);
    return (m && decodeURIComponent(m[1])) || __AGENT__;
  })();
  var DEFAULT_MODEL_LITERAL = 'gpt_175B_0404';
  var state = { aborted: new Set(), active: new Map() };

  function getReq(){
    if (window.__ybReq) return window.__ybReq;
    try {
      if (window.webpackChunk_N_E) {
        window.webpackChunk_N_E.push([[('yb_wapi_' + Math.random())], {}, function(req){
          window.__ybReq = req;
        }]);
      }
    } catch(e) {}
    return window.__ybReq || null;
  }
  function findModule(req, needles){
    if (!req || !req.m) return null;
    for (var id in req.m) {
      var src = '';
      try { src = String(req.m[id]); } catch(e) { continue; }
      if (needles.every(function(n){ return src.indexOf(n) >= 0; })) {
        try { return req(id); } catch(e) {}
      }
    }
    return null;
  }
  async function push(reqId, kind, data){
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api.relay_push) {
        await window.pywebview.api.relay_push(reqId, kind, JSON.stringify(data || {}));
      }
    } catch(e) {}
  }
  function aborted(reqId){ return state.aborted.has(reqId); }

  // Model listing reuses the site's business SDK. No anonymous fetch fallback
  // and no raw response/account data leave the page via this endpoint.
  window.__ybRelayModels = async function(reqId){
    function pickText(row, keys){
      for (var i = 0; i < keys.length; i++) {
        var value = row[keys[i]];
        if (typeof value === 'string' && value.trim()) return value.trim().slice(0, 256);
      }
      return '';
    }
    function mode(row){
      if (!row || typeof row !== 'object') return null;
      var id = pickText(row, ['chat_model_id', 'modelId', 'chatModelId']);
      if (!id) return null;
      var out = {chat_model_id:id};
      [['name',['name','modelName']],['description',['description','modelDesc']],['mode_id',['mode_id','modeId']]].forEach(function(pair){
        var value = pickText(row, pair[1]); if (value) out[pair[0]] = value;
      });
      var mt = row.mode_type === undefined ? row.modeType : row.mode_type;
      if (mt === 1 || mt === 2 || mt === 3) out.mode_type = mt;
      [['disable','disable'],['choose_default','chooseDefault'],['is_agent_mode_model','isAgentModeModel']].forEach(function(pair){
        var value = row[pair[0]] === undefined ? row[pair[1]] : row[pair[0]];
        if (typeof value === 'boolean') out[pair[0]] = value;
      });
      var fs = row.support_functions || row.supportFunctions;
      if (Array.isArray(fs) && fs.every(function(v){ return typeof v === 'string'; })) {
        out.support_functions = fs.slice(0,32).map(function(v){ return v.slice(0,128); });
      }
      return out;
    }
    function family(row, depth){
      if (!row || typeof row !== 'object' || depth > 6) return null;
      var id = pickText(row, ['id','chatModelId']); if (!id) return null;
      var leaves = row.modes || row.agentModeModelList || [];
      var out = {id:id, name:pickText(row,['name','modelName']), modes:[]};
      if (Array.isArray(leaves)) out.modes = leaves.slice(0,100).map(mode).filter(Boolean);
      var children = row.sub_models || row.subModelList;
      if (Array.isArray(children)) out.sub_models = children.slice(0,100).map(function(v){ return family(v, depth+1); }).filter(Boolean);
      return out;
    }
    try {
      var req = getReq(); if (!req) throw new Error('catalog_sdk_unavailable');
      var sdk = null;
      try { sdk = req(209505); } catch(e) {}
      var rows;
      if (sdk && sdk.C && typeof sdk.C.getModelList === 'function') {
        rows = await sdk.C.getModelList();
      } else {
        var api = null; try { api = req(237970); } catch(e) {}
        if (!api || typeof api.request !== 'function') throw new Error('catalog_sdk_unavailable');
        rows = await api.request({apiType:'GET_MODEL_LIST', data:{agentId:AGENT}, hideTip:true});
      }
      for (var i = 0; i < 4 && rows && !Array.isArray(rows); i++) {
        rows = rows.models || rows.modelList || rows.data;
      }
      if (!Array.isArray(rows)) throw new Error('catalog_shape_unavailable');
      await push(reqId, 'meta', {models:rows.slice(0,100).map(function(v){ return family(v,0); }).filter(Boolean)});
    } catch(e) {
      await push(reqId, 'error', {message:'元宝模型目录读取失败', code:'model_catalog_unavailable'});
    }
  };

  async function buildHeaders(url, extra){
    var headers = Object.assign({
      'Content-Type': 'application/json',
      'X-Requested-With': 'XMLHttpRequest',
      'chat_version': 'v1'
    }, extra || {});
    var signed = false;
    try {
      if (window.$webApi && typeof window.$webApi.getYbCommonHeaders === 'function') {
        Object.assign(headers, window.$webApi.getYbCommonHeaders());
      }
    } catch(e) {}
    try {
      if (window.$webApi && typeof window.$webApi.setContextualRequestHeaders === 'function') {
        await window.$webApi.setContextualRequestHeaders({ url: url, headers: headers });
        signed = true;
      }
    } catch(e) {}
    if (!signed) {
      try {
        var req = getReq();
        var sign = findModule(req, ['getUSKeySync', 'X-Bus-Params-Md5']);
        if (sign) {
          var fn = sign.f8 || sign.f8 === undefined && Object.keys(sign).map(function(k){ return sign[k]; }).find(function(v){ return typeof v === 'function'; });
          if (typeof fn === 'function') fn(url, headers);
        }
      } catch(e) {}
    }
    if (!headers['x-commit-tag'] && !headers['X-Commit-Tag']) headers['x-commit-tag'] = 'b4ab474f';
    if (!headers['X-WebVersion']) headers['X-WebVersion'] = '2.98.0';
    headers['X-AgentID'] = AGENT;
    return headers;
  }

  async function errorForResponse(resp){
    var status = resp.status || 0;
    var text = '';
    try { text = await resp.text(); } catch(e) {}
    var detail = '';
    try {
      var obj = JSON.parse(text);
      detail = String(obj.message || obj.msg || (obj.error && (obj.error.message || obj.error)) || obj.code || '');
    } catch(e) { detail = String(text || '').slice(0, 160); }
    if (status === 401 || status === 403) return {status: status, message: '元宝登录已失效，请在 Magpie 里重新登录该账号'};
    if (status === 429) return {status: status, message: '元宝请求过于频繁，请稍后重试'};
    if (status >= 500) return {status: status, message: '元宝服务异常，请稍后重试'};
    return {status: status, message: ('元宝请求失败（HTTP ' + status + '）' + (detail ? '：' + detail.slice(0, 120) : ''))};
  }

  async function createConversation(reqId, signal){
    var url = '/api/user/agent/conversation/create';
    var headers = await buildHeaders(url, {'Content-Type': 'application/json'});
    var resp = await fetch(url, {
      method: 'POST', credentials: 'include', headers: headers,
      body: JSON.stringify({ agentId: AGENT }), signal: signal
    });
    if (!resp.ok) {
      var err = await errorForResponse(resp);
      throw new Error(err.message);
    }
    var text = await resp.text();
    var data = null;
    try { data = JSON.parse(text); } catch(e) {}
    var cur = data;
    for (var i = 0; i < 4 && cur && typeof cur === 'object'; i++) {
      if (typeof cur.id === 'string' && cur.id) return cur.id;
      if (typeof cur.conversationId === 'string' && cur.conversationId) return cur.conversationId;
      if (typeof cur.conversation_id === 'string' && cur.conversation_id) return cur.conversation_id;
      cur = cur.data || cur.result || null;
    }
    if (typeof data === 'string' && data && data.length < 200) return data;
    throw new Error('元宝未返回会话 id');
  }

  async function emitContent(reqId, kind, cur){
    // deepSearchAgent 的增量块用 text 字段（如 {"type":"text","text":"OK"}）；
    // 普通 text/think 帧则分别用 msg / content，三者都要兼容。
    var txt = typeof cur === 'string' ? cur : (typeof cur.text === 'string' ? cur.text : (typeof cur.content === 'string' ? cur.content : (typeof cur.msg === 'string' ? cur.msg : '')));
    if (txt) await push(reqId, kind, { content: txt });
  }

  async function handleObject(reqId, obj, depth){
    if (!obj || typeof obj !== 'object') return;
    depth = depth || 0;
    if (depth > 6) return;
    if (obj.error || (obj.success === false && obj.code !== undefined && obj.code !== 0 && obj.code !== '0')) {
      var msg = String(obj.message || obj.msg || (obj.error && (obj.error.message || obj.error)) || '元宝返回错误');
      var code = String(obj.code || '');
      if (/401|403|auth|login|unauthorized|登录/i.test(code + ' ' + msg)) throw new Error('元宝登录已失效，请在 Magpie 里重新登录该账号');
      if (/429|rate|频繁|限流/i.test(code + ' ' + msg)) throw new Error('元宝请求过于频繁，请稍后重试');
      throw new Error(msg.slice(0, 300));
    }
    if (obj.code !== undefined && obj.code !== 0 && obj.code !== '0' && obj.code !== 200 && !obj.type && !obj.data && !obj.contents) {
      var cmsg = String(obj.msg || obj.message || obj.code);
      if (/401|403|auth|login|unauthorized|登录/i.test(cmsg)) throw new Error('元宝登录已失效，请在 Magpie 里重新登录该账号');
      throw new Error(cmsg.slice(0, 300));
    }
    var t = String(obj.type || '');
    if (t === 'think' || t === 'thinking' || t === 'reasoner' || t === 'deepSearchCot') {
      await emitContent(reqId, 'reasoning', obj);
    } else if (t === 'text' || t === 'delta') {
      await emitContent(reqId, 'delta', obj);
    } else if (t === 'deepSearchAgent' || t === 'searchDeepMode' || t === 'deepSearch' || t === 'deepSearchMode') {
      var arr = obj.contents || obj.content || obj.data;
      if (Array.isArray(arr)) {
        for (var i = 0; i < arr.length; i++) {
          if (arr[i] && typeof arr[i] === 'object') await handleObject(reqId, arr[i], depth + 1);
        }
      }
    } else if (Array.isArray(obj.contents)) {
      for (var j = 0; j < obj.contents.length; j++) {
        if (obj.contents[j] && typeof obj.contents[j] === 'object') await handleObject(reqId, obj.contents[j], depth + 1);
      }
    } else if (obj.content && typeof obj.content === 'object') {
      await handleObject(reqId, obj.content, depth + 1);
    }
  }

  window.__ybRelayStart = async function(reqId, req){
    var ctrl = new AbortController();
    state.active.set(reqId, { ctrl: ctrl, convId: '' });
    var cleanup = function(){ state.active.delete(reqId); state.aborted.delete(reqId); };
    try {
      var model = (req && req.model) || {};
      var prompt = (req && req.prompt) || '';
      if (!prompt) { await push(reqId, 'error', { message: '空提示词' }); cleanup(); return; }
      var convId = await createConversation(reqId, ctrl.signal);
      if (aborted(reqId)) { await push(reqId, 'done', { finish: 'stop', stopped: true }); cleanup(); return; }
      var st = state.active.get(reqId); if (st) st.convId = convId;
      await push(reqId, 'meta', { chat_id: convId });
      var url = '/api/chat/' + encodeURIComponent(convId);
      var headers = await buildHeaders(url, {
        'Content-Type': 'application/json',
        'Accept': 'text/event-stream',
        'X-Event-Input-Type': 'text'
      });
      var extInfo = {
        modelId: model.parent_model_id || model.chat_model_id,
        agentModeModelSetting: { modelId: model.chat_model_id }
      };
      var body = {
        model: model.model_literal || DEFAULT_MODEL_LITERAL,
        prompt: prompt,
        displayPrompt: prompt,
        displayPromptType: 1,
        agentId: AGENT,
        chatModelId: model.chat_model_id,
        supportFunctions: Array.isArray(model.support_functions) ? model.support_functions : [],
        plugin: 'Adaptive',
        supportHint: 1,
        version: 'v2',
        multimedia: [],
        options: {},
        isTemporary: false,
        chatModelExtInfo: JSON.stringify(extInfo)
      };
      if (req && req.search) {
        body.supportFunctions = Array.from(new Set(body.supportFunctions.concat(['supportInternetSearch'])));
      }
      var resp;
      try {
        resp = await fetch(url, {
          method: 'POST', credentials: 'include', headers: headers,
          body: JSON.stringify(body), signal: ctrl.signal
        });
      } catch(e) {
        if (aborted(reqId)) { await push(reqId, 'done', { finish: 'stop', stopped: true }); cleanup(); return; }
        await push(reqId, 'error', { message: '元宝连接失败: ' + String((e && e.message) || e).slice(0, 200) });
        cleanup(); return;
      }
      if (!resp.ok) {
        var err = await errorForResponse(resp);
        await push(reqId, 'error', { message: err.message, status: err.status });
        cleanup(); return;
      }
      var ctype = String(resp.headers.get('content-type') || '').toLowerCase();
      var finish = '';
      async function lineOut(line){
        line = String(line || '').replace(/\r$/, '');
        if (!line || line.charAt(0) === ':') return;
        if (/^(event|id|retry):/.test(line)) return;
        var payload = line.indexOf('data:') === 0 ? line.slice(5).trim() : line.trim();
        if (!payload) return;
        if (payload === '[DONE]') { if (!finish) finish = 'stop'; return; }
        var obj = null;
        try { obj = JSON.parse(payload); } catch(e) { return; }
        if (obj && typeof obj === 'object') {
          if (obj.stopReason || obj.type === 'done' || obj.done === true) finish = finish || 'stop';
          await handleObject(reqId, obj, 0);
        }
      }
      if (!resp.body || !resp.body.getReader || ctype.indexOf('application/json') >= 0) {
        var text = await resp.text();
        var whole = null;
        try { whole = JSON.parse(text); } catch(e) {}
        if (whole && typeof whole === 'object') {
          if (whole.stopReason || whole.type === 'done') finish = 'stop';
          await handleObject(reqId, whole, 0);
        } else if (text && text.trim()) {
          var lines = text.split(/\r?\n/);
          for (var i = 0; i < lines.length; i++) await lineOut(lines[i]);
        }
        if (!finish) finish = 'stop';
        await push(reqId, 'done', { finish: finish });
        cleanup(); return;
      }
      var reader = resp.body.getReader();
      var dec = new TextDecoder();
      var buf = '';
      while (true) {
        var chunk = await reader.read();
        if (chunk.done) break;
        buf += dec.decode(chunk.value, {stream: true});
        var idx;
        while ((idx = buf.indexOf('\n')) >= 0) {
          var line = buf.slice(0, idx); buf = buf.slice(idx + 1);
          await lineOut(line);
          if (aborted(reqId)) break;
        }
        if (aborted(reqId)) break;
      }
      buf += dec.decode();
      if (buf.trim() && !aborted(reqId)) await lineOut(buf);
      if (aborted(reqId)) {
        await push(reqId, 'done', { finish: 'stop', stopped: true });
      } else {
        await push(reqId, 'done', { finish: finish || 'length' });
      }
    } catch(e) {
      if (aborted(reqId)) {
        try { await push(reqId, 'done', { finish: 'stop', stopped: true }); } catch(_) {}
      } else {
        await push(reqId, 'error', { message: String((e && e.message) || e).slice(0, 400) });
      }
    } finally {
      cleanup();
    }
  };

  window.__ybRelayStop = function(reqId){
    try {
      state.aborted.add(reqId);
      var st = state.active.get(reqId);
      if (!st) return false;
      try { st.ctrl.abort(); } catch(e) {}
      if (st.convId) {
        var url = '/api/stop/conversation';
        buildHeaders(url, {'Content-Type': 'application/json'}).then(function(headers){
          try {
            fetch(url, {
              method: 'POST', credentials: 'include', headers: headers,
              body: JSON.stringify({ conversationId: st.convId, chatId: st.convId })
            }).catch(function(){});
          } catch(e) {}
        }).catch(function(){});
      }
      return true;
    } catch(e) { return false; }
  };

  window.__ybCheckLogin = function(){
    try {
      function vis(el){ return !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length)); }
      var ed = Array.from(document.querySelectorAll('.ql-editor[contenteditable="true"], [contenteditable="true"]')).find(vis);
      var loginBtn = Array.from(document.querySelectorAll('.agent-dialogue__tool__login')).find(vis);
      var head = (document.body && document.body.innerText || '').slice(0, 800);
      var guest = head.indexOf('未登录') >= 0;
      var loginOk = !!ed && !loginBtn && !guest;
      var scripts = Array.from(document.scripts || []).map(function(s){ return s.src || ''; }).join('|');
      var h = 5381;
      for (var i = 0; i < scripts.length; i++) h = ((h * 33) ^ scripts.charCodeAt(i)) >>> 0;
      return JSON.stringify({
        input: !!ed, login_cta: !!loginBtn, logged_in: loginOk,
        page_build: h.toString(16).slice(0, 12), title: document.title || ''
      });
    } catch(e) {
      return JSON.stringify({ input: false, login_cta: true, logged_in: false, page_build: '', error: String(e) });
    }
  };
  return 'ok';
})()
"""


def _relay_js() -> str:
    return _RELAY_JS.replace("__AGENT__", json.dumps(AGENT_ID, ensure_ascii=False))


def _page_ready(bridge: YuanbaoBrowserBridge) -> bool:
    try:
        val = bridge.eval_js(
            "(function(){try{return JSON.stringify({url:location.href,host:location.hostname,"
            "ready:document.readyState,editor:!!document.querySelector('.ql-editor,[contenteditable=\"true\"]')});}"
            "catch(e){return '{}';}})()"
        )
        data = json.loads(val or "{}") if isinstance(val, str) else {}
    except Exception:  # noqa: BLE001
        return False
    return bool(data.get("ready") == "complete" and data.get("editor"))


def _check_login(bridge: YuanbaoBrowserBridge) -> dict:
    try:
        raw = bridge.eval_js("window.__ybCheckLogin ? window.__ybCheckLogin() : '{}'")
        data = json.loads(raw or "{}") if isinstance(raw, str) else {}
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def run_window(runtime, bridge: YuanbaoBrowserBridge, *, account: dict | None = None,
               logger=None) -> None:
    """创建隐藏 WebView2 并阻塞运行；runtime.stop 或窗口关闭时退出。"""
    import webview  # noqa: WPS433 - only in relay process

    acc_id = str(runtime.acc_id or "")
    storage = Path(user_data_dir()) / "browser_profiles" / acc_id
    try:
        storage.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass

    window = webview.create_window(
        "腾讯元宝浏览器会话",
        YUANBAO_CHAT_URL,
        width=1100,
        height=760,
        hidden=True,
        text_select=True,
    )
    window.expose(bridge.relay_push)
    bridge.window = window

    def worker():
        try:
            # 等待页面 DOM 可用（首次加载/用户配置较慢时给足时间）。
            deadline = time.time() + 60
            injected = False
            last_check = 0.0
            while not runtime.stop.is_set():
                now = time.time()
                if not injected:
                    if _page_ready(bridge):
                        try:
                            bridge.eval_js(_relay_js())
                            bridge.page_loaded = True
                            injected = True
                        except Exception:  # noqa: BLE001
                            pass
                    elif now > deadline:
                        logger and logger.warning("元宝页面加载超时")
                        deadline = now + 60
                else:
                    if now - last_check >= 1.0:
                        last_check = now
                        state = _check_login(bridge)
                        if state:
                            runtime.logged_in = bool(state.get("logged_in"))
                            runtime.selectors_ok = bool(state.get("input"))
                            runtime.page_build = str(state.get("page_build") or "")
                            if not runtime.logged_in:
                                runtime.note_selectors(bool(state.get("input")))
                if runtime.stop.wait(0.5):
                    break
        finally:
            bridge.page_loaded = False
            try:
                window.destroy()
            except Exception:  # noqa: BLE001
                pass

    try:
        webview.start(worker, storage_path=str(storage), private_mode=False)
    finally:
        bridge.page_loaded = False
        bridge.window = None


__all__ = [
    "AGENT_ID",
    "YUANBAO_CHAT_URL",
    "YuanbaoBrowserBridge",
    "YuanbaoBrowserError",
    "run_window",
]
