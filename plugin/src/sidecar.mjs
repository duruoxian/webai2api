import { mkdtempSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync, existsSync } from "node:fs";
import path from "node:path";
import { randomUUID } from "node:crypto";
import { fileURLToPath } from "node:url";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 插件从 GitHub 安装时仓库里没有 82MB 的 sidecar（.gitignore 排除），
// 首次使用时按需从 Release 取一次，之后落盘复用。
export const SIDECAR_RELEASE =
  process.env.WEBAI2API_SIDECAR_RELEASE || "plugin-v0.1.24";
const REPO = "duruoxian/webai2api";
const here = path.dirname(fileURLToPath(import.meta.url));
const bundledBin = path.join(here, "..", "bin", process.platform === "win32" ? "webai2api.exe" : "webai2api");

async function run(bin, args, { timeoutMs = 300000 } = {}) {
  const { spawn } = await import("node:child_process");
  return await new Promise((resolve, reject) => {
    const child = spawn(bin, args, { windowsHide: true, stdio: "ignore" });
    const timer = setTimeout(() => {
      try {
        child.kill();
      } catch {
        // ignore
      }
      reject(new Error(`${bin} 超时（${Math.round(timeoutMs / 1000)}s）`));
    }, timeoutMs);
    child.on("error", (err) => {
      clearTimeout(timer);
      reject(err);
    });
    child.on("exit", (code) => {
      clearTimeout(timer);
      code === 0 ? resolve() : reject(new Error(`${bin} 退出码 ${code}`));
    });
  });
}

// Bun 的 fetch 读 GitHub 的 release 附件会卡住，优先用系统 curl；
// curl 不可用（老系统）时再退回 fetch。
async function downloadTo(url, zipPath, fetchImpl) {
  try {
    await run(process.platform === "win32" ? "curl.exe" : "curl", [
      "-L",
      "--fail",
      "--silent",
      "--show-error",
      "--connect-timeout",
      "20",
      "--max-time",
      "600",
      "--retry",
      "2",
      "--retry-delay",
      "1",
      "-o",
      zipPath,
      url,
    ]);
    return;
  } catch (err) {
    const res = await fetchImpl(url, {
      redirect: "follow",
      signal: AbortSignal.timeout?.(300000),
    });
    if (!res.ok) throw new Error(`sidecar 下载失败: HTTP ${res.status} (${url})`);
    writeFileSync(zipPath, Buffer.from(await res.arrayBuffer()));
  }
}

// Git Bash 的 GNU tar 解不了 zip，Windows 上直接用系统 bsdtar。
function tarBin() {
  if (process.platform === "win32") {
    const p = path.join(process.env.SystemRoot || "C:\\Windows", "System32", "tar.exe");
    if (existsSync(p)) return p;
  }
  return "tar";
}

async function downloadSidecar({ dataDir, fetchImpl, log }) {
  const cacheDir = path.join(dataDir, "sidecar", SIDECAR_RELEASE);
  const exe = path.join(cacheDir, "webai2api.exe");
  if (existsSync(exe)) return exe;

  const url =
    process.env.WEBAI2API_SIDECAR_URL ||
    `https://github.com/${REPO}/releases/download/${SIDECAR_RELEASE}/webai2api-sidecar-win64.zip`;
  mkdirSync(cacheDir, { recursive: true });
  const zipPath = path.join(cacheDir, "sidecar.zip");
  const partPath = `${zipPath}.part`;
  const stagingDir = mkdtempSync(`${cacheDir}.tmp-`);
  try {
    if (!existsSync(zipPath)) {
      // 先写 .part 再改名：宿主中途退出时不会留下被当成完整的坏 zip。
      rmSync(partPath, { force: true });
      log(`[webai2api] sidecar 未内置，下载 ${url}`);
      await downloadTo(url, partPath, fetchImpl);
      const head = readFileSync(partPath).subarray(0, 2).toString("latin1");
      if (head !== "PK") {
        throw new Error("sidecar 下载内容不是 zip，请检查网络或代理后重试");
      }
      renameSync(partPath, zipPath);
    }

    try {
      await run(tarBin(), ["-xf", zipPath, "-C", stagingDir]);
    } catch (err) {
      throw new Error(
        `sidecar 解压失败（需要系统 tar，Windows 10+ 自带）：${err?.message || err}`
      );
    }
    if (!existsSync(path.join(stagingDir, "webai2api.exe"))) {
      throw new Error("sidecar 解压后找不到 webai2api.exe；可设置 WEBAI2API_BIN 手动指定");
    }
    // tar 可能先写出 exe 再报 CRC 错误；仅在完整解压成功后发布整个目录。
    rmSync(cacheDir, { recursive: true, force: true });
    renameSync(stagingDir, cacheDir);
    log(`[webai2api] sidecar 已就绪: ${exe}`);
    return exe;
  } finally {
    rmSync(stagingDir, { recursive: true, force: true });
    // 失败的包与 .part 不可复用，下次启动重新下载。
    rmSync(zipPath, { force: true });
    rmSync(partPath, { force: true });
  }
}

export async function resolveCmd({
  options,
  port,
  dataDir,
  fetchImpl,
  log,
  bundled = bundledBin,
}) {
  const args = ["--headless", "--port", String(port)];
  if (options.command) return options.command;
  if (String(options.bin || "").trim()) return [String(options.bin).trim(), ...args];
  if (process.env.WEBAI2API_BIN) return [process.env.WEBAI2API_BIN, ...args];
  if (process.env.WEBAI2API_PYTHON) {
    return [process.env.WEBAI2API_PYTHON, "-m", "webai2api", ...args];
  }

  const bin =
    (existsSync(bundled) && bundled) ||
    (options.download === false
      ? ""
      : await downloadSidecar({ dataDir, fetchImpl, log }));
  if (!bin) {
    throw new Error(
      "找不到 sidecar：内置 bin 缺失且下载被关闭；" +
        "请设置 WEBAI2API_BIN（webai2api.exe 路径）或 WEBAI2API_PYTHON"
    );
  }
  return [bin, ...args];
}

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
const PING_TIMEOUT_MS = 4000;
const pingInit = (init = {}) =>
  typeof AbortSignal !== "undefined" && AbortSignal.timeout
    ? { ...init, signal: AbortSignal.timeout(PING_TIMEOUT_MS) }
    : init;

async function isUsableSidecar(baseUrl, token, fetchImpl) {
  try {
    const h = await fetchImpl(`${baseUrl}/health`, pingInit({ method: "GET" }));
    if (!h.ok) return false;
    const info = await h.json();
    if (typeof info?.version !== "string") return false;

    const res = await fetchImpl(
      `${baseUrl}/internal/accounts`,
      pingInit({ method: "GET", headers: { authorization: `Bearer ${token}` } })
    );
    if (!res.ok) return false;
    const data = await res.json();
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
  if (await isUsableSidecar(baseUrl, token, fetchImpl)) return { baseUrl, token };

  const cmd = await resolveCmd({ options, port, dataDir, fetchImpl, log });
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
      child.stderr?.unref?.();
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
