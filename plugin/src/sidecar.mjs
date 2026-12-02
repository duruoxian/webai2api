import { mkdirSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import path from "node:path";
import { randomUUID } from "node:crypto";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 确认端口上跑的是 webai2api，而不是别的服务。
async function isOurSidecar(baseUrl, fetchImpl) {
  try {
    const res = await fetchImpl(`${baseUrl}/health`, { method: "GET" });
    if (!res.ok) return false;
    const data = await res.json();
    return typeof data?.version === "string";
  } catch {
    return false;
  }
}

export async function ensureSidecar({
  $,
  directory,
  options = {},
  fetchImpl = fetch,
  spawnImpl = null,
  log = () => {},
  healthTimeoutMs = 15000,
  pollIntervalMs = 250,
}) {
  const port = Number(options.port || 18321);
  const baseUrl = `http://127.0.0.1:${port}`;
  const dataDir = path.join(directory, "webai2api");
  mkdirSync(dataDir, { recursive: true });
  const tokenPath = path.join(dataDir, "internal-token");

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

  if (await isOurSidecar(baseUrl, fetchImpl)) return { baseUrl, token };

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
  log(`[webai2api] starting sidecar: ${cmd.join(" ")}`);

  if (spawnImpl) {
    spawnImpl(cmd, env);
  } else if (typeof Bun !== "undefined" && Bun.spawn) {
    Bun.spawn(cmd, { env, stdio: ["ignore", "ignore", "ignore"] });
  } else {
    // 非 Bun 测试/开发环境：用 Node 子进程，参数数组逐项传递，不拼 shell 字符串。
    try {
      const { spawn } = await import("node:child_process");
      const child = spawn(cmd[0], cmd.slice(1), {
        env,
        stdio: "ignore",
        detached: true,
      });
      child.unref();
    } catch (err) {
      throw new Error(`没有可用的 spawn 实现: ${err?.message || err}`);
    }
  }

  const deadline = Date.now() + healthTimeoutMs;
  while (Date.now() < deadline) {
    if (await isOurSidecar(baseUrl, fetchImpl)) return { baseUrl, token };
    await sleep(pollIntervalMs);
  }
  throw new Error("sidecar 启动超时");
}
