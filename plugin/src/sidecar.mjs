import { mkdirSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import path from "node:path";
import { randomUUID } from "node:crypto";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 按 port 去重：五个供应商并发加载时只跑一次探测→spawn→等待。
const starting = new Map();
// 只回收本插件真正 spawn 的进程；复用已有实例时绝不 kill。
const owned = new Map();
let exitHooksInstalled = false;

function installExitHooks() {
  if (exitHooksInstalled) return;
  exitHooksInstalled = true;
  const cleanup = () => {
    for (const child of owned.values()) {
      try {
        child.kill?.();
      } catch {
        // 退出 hook 不能抛错
      }
    }
    owned.clear();
  };
  process.once("exit", cleanup);
  for (const sig of ["SIGINT", "SIGTERM"]) {
    process.once(sig, () => {
      cleanup();
      process.exit(0);
    });
  }
}

// 真正可用 = /health 200 + 带本地 token 的 /internal/accounts 返回 ok:true。
// 只看 /health 会把「别的实例占了端口但 token 不同」误判成可复用。
async function isUsableSidecar(baseUrl, token, fetchImpl) {
  try {
    const h = await fetchImpl(`${baseUrl}/health`, { method: "GET" });
    if (!h.ok) return false;
    const info = await h.json().catch(() => ({}));
    if (typeof info?.version !== "string") return false;

    const res = await fetchImpl(`${baseUrl}/internal/accounts`, {
      method: "GET",
      headers: { authorization: `Bearer ${token}` },
    });
    if (!res.ok) return false;
    const data = await res.json().catch(() => ({}));
    return data?.ok === true;
  } catch {
    return false;
  }
}

async function doEnsure({
  $,
  directory,
  options = {},
  fetchImpl = fetch,
  spawnImpl = null,
  log = () => {},
  healthTimeoutMs = 15000,
  pollIntervalMs = 250,
}) {
  const port = Number(options.port) || 18321;
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error(`无效的 sidecar 端口: ${options.port}`);
  }
  const baseUrl = `http://127.0.0.1:${port}`;
  const dataDir = path.join(directory || process.cwd(), "webai2api");
  mkdirSync(dataDir, { recursive: true });
  const tokenPath = path.join(dataDir, "internal-token");
  const pidPath = path.join(dataDir, "sidecar.pid");

  let token = String(options.token || "").trim();
  if (!token && existsSync(tokenPath)) {
    token = readFileSync(tokenPath, "utf8").trim();
  }
  if (!token) {
    token = randomUUID();
    writeFileSync(tokenPath, token, { mode: 0o600 });
  } else if (!existsSync(tokenPath)) {
    writeFileSync(tokenPath, token, { mode: 0o600 });
  }
  if (!token) throw new Error("webai2api: missing internal token");

  if (await isUsableSidecar(baseUrl, token, fetchImpl)) return { baseUrl, token };

  const cmd =
    options.command ||
    (process.env.WEBAI2API_BIN
      ? [process.env.WEBAI2API_BIN, "--headless", "--port", String(port)]
      : process.env.WEBAI2API_PYTHON
        ? [
            process.env.WEBAI2API_PYTHON,
            "-m",
            "webai2api",
            "--headless",
            "--port",
            String(port),
          ]
        : ["webai2api", "--headless", "--port", String(port)]);
  const env = {
    ...process.env,
    WAPI_INTERNAL_TOKEN: token,
    // 独立数据目录：不跟用户手动运行的实例抢单实例锁。
    WAPI_DATA_DIR: path.join(dataDir, "data"),
  };
  log(`[webai2api] starting sidecar on ${baseUrl}`);

  let child = null;
  let stderrTail = "";
  if (spawnImpl) {
    child = spawnImpl(cmd, env);
  } else if (typeof Bun !== "undefined" && Bun.spawn) {
    child = Bun.spawn(cmd, {
      env,
      stdio: ["ignore", "ignore", "pipe"],
      onExit: () => {},
    });
    const p = child?.stderr;
    if (p && typeof p.text === "function") {
      p.text().then((text) => { stderrTail = String(text || "").slice(-2000); }).catch(() => {});
    }
  } else {
    try {
      const { spawn } = await import("node:child_process");
      child = spawn(cmd[0], cmd.slice(1), {
        env,
        stdio: ["ignore", "ignore", "pipe"],
        detached: true,
      });
      child.on("error", (err) => { stderrTail = String(err?.message || err); });
      child.stderr?.on("data", (chunk) => {
        stderrTail = (stderrTail + String(chunk)).slice(-2000);
      });
      child.unref();
    } catch (err) {
      throw new Error(`没有可用的 spawn 实现: ${err?.message || err}`);
    }
  }

  if (child?.pid) {
    writeFileSync(pidPath, String(child.pid), "utf8");
    owned.set(port, child);
    installExitHooks();
  }

  const deadline = Date.now() + healthTimeoutMs;
  while (Date.now() < deadline) {
    if (await isUsableSidecar(baseUrl, token, fetchImpl)) return { baseUrl, token };
    await sleep(pollIntervalMs);
  }

  // 启动失败：回收自己拉起的进程，避免僵尸占用端口。
  if (child?.kill) {
    try { child.kill(); } catch { /* ignore */ }
  }
  owned.delete(port);
  const hint = stderrTail ? `；stderr: ${stderrTail}` : "";
  throw new Error(
    `sidecar 启动超时或 token 不匹配（端口 ${port} 可能被其它实例占用）${hint}`
  );
}

export async function ensureSidecar(args) {
  const port = Number(args.options?.port) || 18321;
  let p = starting.get(port);
  if (!p) {
    p = doEnsure(args).finally(() => starting.delete(port));
    starting.set(port, p);
  }
  return p;
}
