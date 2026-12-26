import { mkdtempSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync, existsSync, chmodSync, unlinkSync, lstatSync, readdirSync, openSync, readSync, closeSync } from "node:fs";
import path from "node:path";
import { createHash, randomUUID } from "node:crypto";
import { inflateRawSync } from "node:zlib";
import { fileURLToPath } from "node:url";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const here = path.dirname(fileURLToPath(import.meta.url));
// Trust anchor ships inside the plugin package. Never fetch a hash from an
// unauthenticated remote manifest alongside the executable it is meant to pin.
const RELEASE_MANIFEST = JSON.parse(readFileSync(path.join(here, "..", "release-manifest.json"), "utf8"));
export const SIDECAR_RELEASE = RELEASE_MANIFEST.sidecar_release;

// 给上层（登录说明文案）区分两种"还没就绪"：缓存已存在只是启动慢（几十秒），
// 还是要首次从 GitHub 下载 43 MB（一两分钟）。只看缓存目录在不在，不跑校验
//（校验由 ensureSidecar 负责，这里只给文案一个粗判）。
export function hasSidecarCache(directory) {
  try {
    return existsSync(path.join(directory || process.cwd(), "webai2api", "sidecar", SIDECAR_RELEASE));
  } catch {
    return false;
  }
}
const bundledBin = path.join(here, "..", "bin", process.platform === "win32" ? "webai2api.exe" : "webai2api");
const SHA256 = /^[0-9a-f]{64}$/;
const MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024;
const MAX_FILE_BYTES = 512 * 1024 * 1024;
const MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024;
const hash = (bytes) => createHash("sha256").update(bytes).digest("hex");
const failure = (message) => new Error(`sidecar integrity: ${message}`);

function safeName(name) {
  if (typeof name !== "string" || !name || name.length > 1024 || /[\\\\:\x00-\x1f\x7f]/.test(name)) return false;
  return name.split("/").every((part) => part && part !== "." && part !== ".." &&
    !/[. ]$/.test(part) && !/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(part));
}

function platformId() {
  if (process.platform === "win32" && process.arch === "x64") return "win64";
  if (process.platform === "darwin" && ["arm64", "x64"].includes(process.arch)) return `macos-${process.arch}`;
  if (process.platform === "linux" && process.arch === "x64") return "linux-x64";
  throw failure(`unsupported_platform: ${process.platform}-${process.arch}`);
}

export function validateReleaseManifest(manifest, { requireAssets = false } = {}) {
  if (manifest?.schema_version !== 1 || !/^\d+\.\d+\.\d+$/.test(manifest.core_version) ||
      !/^\d+\.\d+\.\d+$/.test(manifest.plugin_version) ||
      manifest.sidecar_release !== `plugin-v${manifest.core_version}` ||
      !Number.isInteger(manifest.protocol_version) || manifest.protocol_version < 1 ||
      !Number.isInteger(manifest.plugin_protocol?.min) || manifest.plugin_protocol.min < 1 ||
      !Number.isInteger(manifest.plugin_protocol?.max) ||
      manifest.plugin_protocol.min > manifest.protocol_version || manifest.plugin_protocol.max < manifest.protocol_version ||
      !["unpublished", "prepared"].includes(manifest.status) || !Array.isArray(manifest.assets)) {
    throw failure("invalid release manifest / protocol compatibility");
  }
  if ((requireAssets || manifest.status === "prepared") && !manifest.assets.length) throw failure("release assets not prepared");
  if (manifest.status === "unpublished" && manifest.assets.length) throw failure("unpublished manifest must not contain assets");
  const platforms = new Set();
  for (const asset of manifest.assets) {
    const bin = asset.platform_id === "win64" ? "webai2api.exe" : "webai2api";
    if (!["win64", "macos-arm64", "macos-x64", "linux-x64"].includes(asset.platform_id) || platforms.has(asset.platform_id) ||
        asset.kind !== "sidecar" || asset.archive_name !== `webai2api-sidecar-${manifest.core_version}-${asset.platform_id}.zip` ||
        !SHA256.test(asset.sha256) || !SHA256.test(asset.bundle_sha256) ||
        !Number.isSafeInteger(asset.size) || asset.size < 22 || asset.size > MAX_ARCHIVE_BYTES ||
        typeof asset.archive_root !== "string" || (asset.archive_root !== "" && !safeName(asset.archive_root)) ||
        asset.bin_name !== bin || asset.exec_relpath !== (asset.archive_root ? `${asset.archive_root}/` : "") + bin) {
      throw failure("invalid pinned asset");
    }
    const url = new URL(asset.url);
    if (url.protocol !== "https:" || url.username || url.password || url.hash) throw failure("asset URL must use HTTPS");
    platforms.add(asset.platform_id);
  }
  return manifest;
}

function pinnedAsset(manifest) {
  validateReleaseManifest(manifest);
  if (process.env.WEBAI2API_SIDECAR_RELEASE && process.env.WEBAI2API_SIDECAR_RELEASE !== manifest.sidecar_release) {
    throw failure("release override has no trusted pin; update the packaged manifest");
  }
  const asset = manifest.assets.find((entry) => entry.platform_id === platformId());
  if (!asset) throw failure("release assets not prepared for this platform; use an explicit WEBAI2API_BIN / WEBAI2API_PYTHON");
  return asset;
}

function bundleEntry(asset) {
  return (asset.archive_root ? `${asset.archive_root}/` : "") + "bundle.json";
}

function readPinnedBundle(bytes, asset) {
  if (hash(bytes) !== asset.bundle_sha256) throw failure("bundle.json sha256 mismatch");
  const bundle = JSON.parse(bytes.toString("utf8"));
  if (bundle.schema_version !== 1 || bundle.archive_root !== asset.archive_root ||
      bundle.exec_relpath !== asset.exec_relpath || bundle.bin_name !== asset.bin_name ||
      !bundle.files || typeof bundle.files !== "object" || Array.isArray(bundle.files) ||
      bundle.file_count !== Object.keys(bundle.files).length || !Object.hasOwn(bundle.files, asset.exec_relpath)) {
    throw failure("invalid bundle layout / files");
  }
  const names = new Set([bundleEntry(asset).toLowerCase()]);
  let total = 0;
  for (const [name, meta] of Object.entries(bundle.files)) {
    if (!safeName(name) || (asset.archive_root && !name.startsWith(asset.archive_root + "/")) ||
        names.has(name.toLowerCase()) || !SHA256.test(meta?.sha256) ||
        !Number.isSafeInteger(meta?.size) || meta.size < 0 || meta.size > MAX_FILE_BYTES) throw failure("unsafe bundle file");
    names.add(name.toLowerCase()); total += meta.size;
  }
  if (total > MAX_TOTAL_BYTES) throw failure("bundle too large");
  return bundle;
}

function fileHash(file) {
  const state = createHash("sha256"), chunk = Buffer.allocUnsafe(1024 * 1024);
  const fd = openSync(file, "r");
  try { for (let size; (size = readSync(fd, chunk)) > 0;) state.update(chunk.subarray(0, size)); }
  finally { closeSync(fd); }
  return state.digest("hex");
}

// 冻结版 sidecar（webai2api.exe）把运行日志 webai2api.log 及轮转文件写在
// exe 同级；headless 下 exe 就在校验缓存里。日志不是安装内容，纳入文件集合
// 校验会让缓存每次运行后都被判损坏并整份重下。只放过这些日志名，其余多文件 /
// 少文件 / 内容改动仍然判失败，保持严格完整性。
const runtimeLog = (name) => /(?:^|\/)webai2api\.log(?:\.\d+)?$/i.test(name);

function verifyDirectory(directory, asset) {
  if (!lstatSync(directory).isDirectory() || lstatSync(directory).isSymbolicLink()) throw failure("cache root is not a real directory");
  const actual = new Map();
  function visit(folder, prefix = "") {
    for (const entry of readdirSync(folder)) {
      const name = prefix + entry, local = path.join(folder, entry), info = lstatSync(local);
      if (!safeName(name) || info.isSymbolicLink()) throw failure("unsafe cache path / symlink");
      if (info.isDirectory()) visit(local, name + "/");
      else if (info.isFile() && info.nlink === 1) {
        if (!runtimeLog(name)) actual.set(name, info);
      } else throw failure("cache contains a non-regular file");
    }
  }
  visit(directory);
  const entry = bundleEntry(asset), info = actual.get(entry);
  if (!info || info.size > MAX_FILE_BYTES) throw failure("missing bundle.json");
  const bundle = readPinnedBundle(readFileSync(path.join(directory, entry)), asset);
  if (actual.size !== bundle.file_count + 1) throw failure("cache file set mismatch");
  for (const [name, meta] of Object.entries(bundle.files)) {
    if (actual.get(name)?.size !== meta.size || fileHash(path.join(directory, name)) !== meta.sha256) throw failure(`file sha256 / size mismatch: ${name}`);
  }
  return path.join(directory, asset.exec_relpath);
}

const crcTable = Uint32Array.from({ length: 256 }, (_, n) => {
  for (let i = 0; i < 8; i++) n = (n >>> 1) ^ ((n & 1) ? 0xedb88320 : 0);
  return n >>> 0;
});
function crc32(bytes) {
  let n = 0xffffffff;
  for (const byte of bytes) n = (n >>> 8) ^ crcTable[(n ^ byte) & 255];
  return (n ^ 0xffffffff) >>> 0;
}

// Deliberately restricted ZIP reader: no external executable, links, encrypted
// records or ZIP64. Preflight both central and local names before any writes.
function zipRecords(bytes) {
  let end = -1;
  for (let i = bytes.length - 22; i >= Math.max(0, bytes.length - 65557); i--) {
    if (bytes.readUInt32LE(i) === 0x06054b50 && i + 22 + bytes.readUInt16LE(i + 20) === bytes.length) { end = i; break; }
  }
  if (end < 0) throw failure("invalid ZIP end record");
  const count = bytes.readUInt16LE(end + 10), size = bytes.readUInt32LE(end + 12), start = bytes.readUInt32LE(end + 16);
  if (!count || count === 65535 || bytes.readUInt16LE(end + 4) || bytes.readUInt16LE(end + 6) ||
      count !== bytes.readUInt16LE(end + 8) || start + size !== end) throw failure("unsupported ZIP64 / multi-disk / central directory");
  const entries = [], names = new Set(), intervals = [];
  let pos = start, total = 0;
  for (let i = 0; i < count; i++) {
    if (pos + 46 > end || bytes.readUInt32LE(pos) !== 0x02014b50) throw failure("invalid ZIP central record");
    const flags = bytes.readUInt16LE(pos + 8), method = bytes.readUInt16LE(pos + 10), crc = bytes.readUInt32LE(pos + 16);
    const packed = bytes.readUInt32LE(pos + 20), size = bytes.readUInt32LE(pos + 24);
    const nameSize = bytes.readUInt16LE(pos + 28), extra = bytes.readUInt16LE(pos + 30), comment = bytes.readUInt16LE(pos + 32);
    const mode = bytes.readUInt32LE(pos + 38) >>> 16, offset = bytes.readUInt32LE(pos + 42);
    if (pos + 46 + nameSize + extra + comment > end) throw failure("truncated ZIP central record");
    const rawName = bytes.subarray(pos + 46, pos + 46 + nameSize);
    const name = new TextDecoder("utf-8", { fatal: true }).decode(rawName);
    const directory = name.endsWith("/"), normalized = directory ? name.slice(0, -1) : name;
    if (!safeName(normalized) || names.has(normalized.toLowerCase())) throw failure("unsafe / duplicate ZIP path");
    names.add(normalized.toLowerCase());
    if ((flags & ~0x80e) || ![0, 8].includes(method) || bytes.readUInt16LE(pos + 34) ||
        ![0, directory ? 0x4000 : 0x8000].includes(mode & 0xf000) ||
        size > MAX_FILE_BYTES || packed === 0xffffffff || offset === 0xffffffff || (directory && size)) throw failure("unsupported ZIP file type / encryption / size");
    if (offset + 30 > start || bytes.readUInt32LE(offset) !== 0x04034b50 ||
        bytes.readUInt16LE(offset + 6) !== flags || bytes.readUInt16LE(offset + 8) !== method) throw failure("invalid ZIP local record");
    const localNameSize = bytes.readUInt16LE(offset + 26), localExtra = bytes.readUInt16LE(offset + 28);
    const dataStart = offset + 30 + localNameSize + localExtra, dataEnd = dataStart + packed;
    if (dataEnd > start || !rawName.equals(bytes.subarray(offset + 30, offset + 30 + localNameSize)) ||
        (!(flags & 8) && (bytes.readUInt32LE(offset + 14) !== crc || bytes.readUInt32LE(offset + 18) !== packed || bytes.readUInt32LE(offset + 22) !== size))) {
      throw failure("ZIP local/central mismatch");
    }
    intervals.push([offset, dataEnd]); total += size;
    entries.push({ name, directory, method, crc, size, executable: !!(mode & 0o111), data: bytes.subarray(dataStart, dataEnd) });
    pos += 46 + nameSize + extra + comment;
  }
  intervals.sort((a, b) => a[0] - b[0]);
  if (pos !== end || total > MAX_TOTAL_BYTES || intervals.some((v, i) => i && v[0] < intervals[i - 1][1])) throw failure("overlapping / oversized ZIP");
  for (const entry of entries) {
    const parts = entry.name.replace(/\/$/, "").split("/");
    while (parts.length > 1) {
      parts.pop();
      if (entries.some((other) => !other.directory && other.name.toLowerCase() === parts.join("/").toLowerCase())) throw failure("ZIP file/directory collision");
    }
  }
  return entries;
}

function unzipEntry(entry) {
  const data = entry.method === 8 ? inflateRawSync(entry.data, { maxOutputLength: Math.max(1, entry.size) }) : entry.data;
  if (data.length !== entry.size || crc32(data) !== entry.crc) throw failure("ZIP CRC / size mismatch");
  return data;
}

function extractPinnedZip(bytes, directory, asset) {
  const entries = zipRecords(bytes), entryName = bundleEntry(asset);
  const bundleRecord = entries.find((item) => item.name === entryName && !item.directory);
  if (!bundleRecord) throw failure("missing bundle.json in ZIP");
  const bundleBytes = unzipEntry(bundleRecord), bundle = readPinnedBundle(bundleBytes, asset);
  const files = entries.filter((entry) => !entry.directory);
  if (files.length !== bundle.file_count + 1) throw failure("ZIP file set mismatch");
  for (const entry of entries) {
    if (entry.directory) {
      if (!files.some((file) => file.name.startsWith(entry.name))) throw failure("unlisted ZIP directory");
      continue;
    }
    const data = entry === bundleRecord ? bundleBytes : unzipEntry(entry), meta = bundle.files[entry.name];
    if (entry !== bundleRecord && (!meta || meta.size !== data.length || meta.sha256 !== hash(data))) throw failure(`file sha256 mismatch: ${entry.name}`);
    const local = path.join(directory, entry.name);
    mkdirSync(path.dirname(local), { recursive: true });
    writeFileSync(local, data, { flag: "wx", mode: entry.name === asset.exec_relpath || entry.executable ? 0o700 : 0o600 });
  }
}

// 下载总超时（首次拉 43 MB）与停滞超时（连接挂着但不再传数据）。参考
// magpie-gemini-web 的 downloadBinaryViaFetch：光有 300 s 总超时，遇到
// "连接建了又不传数据" 会干等满 5 分钟；每收到一段就重置一个 stallMs 的
// 计时器，超时即中止并报可读原因。用「读一段 vs 计时器」竞速实现，既能打断
// 真实 fetch 的挂起流，也能在 fetch 未把 signal 接到流上时（自造 Response）生效。
const DOWNLOAD_TOTAL_MS = 300000;
const DOWNLOAD_STALL_MS = 60000;

async function downloadTo(url, zipPath, asset, fetchImpl, { totalMs = DOWNLOAD_TOTAL_MS, stallMs = DOWNLOAD_STALL_MS } = {}) {
  const parsed = new URL(url);
  if (parsed.protocol !== "https:" || parsed.username || parsed.password) throw failure("download URL must use HTTPS");
  const deadline = Date.now() + totalMs;
  const timeoutError = () => new Error(`sidecar 下载超时（超过 ${Math.round(totalMs / 1000)}s）`);
  const readWithStall = async (read, message) => {
    let timer;
    try {
      return await Promise.race([read, new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error(message)), stallMs);
      })]);
    } finally {
      clearTimeout(timer);
    }
  };
  let res;
  try {
    res = await readWithStall(
      fetchImpl(url, { redirect: "follow" }),
      `sidecar 下载停滞：${Math.round(stallMs / 1000)}s 未收到响应（连接不稳定或被中断）`
    );
  } catch (err) {
    if (Date.now() >= deadline) throw timeoutError();
    throw err;
  }
  if (!res.ok) { await res.body?.cancel?.().catch?.(() => {}); throw new Error(`sidecar 下载失败: HTTP ${res.status}`); }
  const reader = res.body?.getReader?.();
  if (!reader) throw failure("missing download body");
  try {
    const chunks = [];
    let size = 0;
    while (true) {
      if (Date.now() >= deadline) throw timeoutError();
      const part = await readWithStall(
        reader.read(),
        `sidecar 下载停滞：${Math.round(stallMs / 1000)}s 没有新数据（网络不稳定或被中断）`
      );
      if (part.done) break;
      size += part.value.length;
      if (size > asset.size) throw failure("archive size mismatch");
      chunks.push(Buffer.from(part.value));
    }
    const bytes = Buffer.concat(chunks);
    if (size !== asset.size || hash(bytes) !== asset.sha256) throw failure("archive sha256 / size mismatch");
    writeFileSync(zipPath, bytes, { flag: "wx", mode: 0o600 });
  } finally {
    // 读循环里 read() 已让流进入 error/close 时再 cancel 会抛「locked」盖掉真因；
    // cancel 失败吞掉，保留原始抛出的错误。
    await Promise.resolve(reader.cancel?.()).catch?.(() => {});
  }
}

const installing = new Map();
async function downloadSidecar({ dataDir, fetchImpl, log, manifest, asset, downloadTimeouts }) {
  const parent = path.join(dataDir, "sidecar"), cacheDir = path.join(parent, manifest.sidecar_release);
  mkdirSync(parent, { recursive: true });
  if (lstatSync(parent).isSymbolicLink()) throw failure("cache parent is a symlink");
  if (existsSync(cacheDir)) {
    try { return verifyDirectory(cacheDir, asset); }
    catch (err) {
      // 不能静默删缓存：真实校验原因必须留在日志里，否则“又去下载”无从解释。
      log(`[webai2api] sidecar 缓存校验失败，将重新下载: ${err?.message || err}`);
      rmSync(cacheDir, { recursive: true, force: true });
    }
  }
  const key = path.resolve(cacheDir) + ":" + asset.bundle_sha256;
  if (installing.has(key)) return installing.get(key);
  const install = (async () => {
    const work = mkdtempSync(path.join(parent, `${manifest.sidecar_release}.tmp-`));
    const part = path.join(work, "archive.zip.part"), tree = path.join(work, "tree");
    try {
      log(`[webai2api] 获取并核验 sidecar ${manifest.sidecar_release}`);
      // A mirror URL may change transport only; it never changes the trusted digest.
      await downloadTo(process.env.WEBAI2API_SIDECAR_URL || asset.url, part, asset, fetchImpl, downloadTimeouts);
      mkdirSync(tree);
      extractPinnedZip(readFileSync(part), tree, asset);
      verifyDirectory(tree, asset);
      // A concurrent process may have published the same complete cache meanwhile.
      if (existsSync(cacheDir)) return verifyDirectory(cacheDir, asset);
      try { renameSync(tree, cacheDir); }
      catch (error) {
        if (!existsSync(cacheDir)) throw error;
        return verifyDirectory(cacheDir, asset);
      }
      return path.join(cacheDir, asset.exec_relpath);
    } finally { rmSync(work, { recursive: true, force: true }); }
  })();
  installing.set(key, install);
  try { return await install; }
  finally { installing.delete(key); }
}

export async function resolveCmd({
  options = {}, port, dataDir, fetchImpl = fetch, log = () => {},
  bundled = bundledBin, releaseManifest = RELEASE_MANIFEST, downloadTimeouts,
}) {
  const args = ["--headless", "--port", String(port)];
  // Explicit local executables are user-controlled development overrides, not
  // automatic downloads. No downloaded code is executed by this resolver.
  if (options.command) return options.command;
  if (String(options.bin || "").trim()) return [String(options.bin).trim(), ...args];
  if (process.env.WEBAI2API_BIN) return [process.env.WEBAI2API_BIN, ...args];
  if (process.env.WEBAI2API_PYTHON) return [process.env.WEBAI2API_PYTHON, "-m", "webai2api", ...args];
  if (!existsSync(bundled) && options.download === false) {
    throw new Error("找不到 sidecar：内置 bin 缺失且下载被关闭；请设置 WEBAI2API_BIN 或 WEBAI2API_PYTHON");
  }
  const manifest = structuredClone(releaseManifest), asset = pinnedAsset(manifest);
  if (existsSync(bundled)) return [verifyDirectory(path.dirname(bundled), asset), ...args];
  const bin = await downloadSidecar({ dataDir, fetchImpl, log, manifest, asset, downloadTimeouts });
  return [bin, ...args];
}

// 按 directory + baseUrl + port 去重：五个供应商并发加载时只跑一次探测→spawn→等待，
// 但不同工作目录（不同 token / 数据目录）即使共用端口也不共享启动流程。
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

async function isUsableSidecar(baseUrl, token, fetchImpl, manifest, log) {
  let health;
  try {
    health = await fetchImpl(`${baseUrl}/health`, pingInit({ method: "GET" }));
  } catch {
    return false;
  }
  if (!health.ok) return false;
  const occupied = (detail) => new Error(`sidecar 端口已占用（${baseUrl}）：${detail}；请停止旧实例并重启兼容 sidecar，不会启动或终止外部进程`);
  let info;
  try { info = await health.json(); }
  catch { throw occupied("/health JSON 无效"); }
  if (typeof info?.version !== "string" || !info.version) throw occupied("/health 缺少版本标识");
  let authenticated = false;
  try {
    const response = await fetchImpl(`${baseUrl}/internal/accounts`,
      pingInit({ method: "GET", headers: { authorization: `Bearer ${token}` } }));
    authenticated = response.ok && (await response.json())?.ok === true;
  } catch { /* A responding health endpoint owns this port even if auth is invalid. */ }
  if (!authenticated) throw occupied("token 不匹配或鉴权响应无效");
  const { min, max } = manifest.plugin_protocol;
  if (!Number.isInteger(info.protocol_version) || info.protocol_version < min || info.protocol_version > max) {
    throw occupied(`protocol ${JSON.stringify(info.protocol_version) ?? "missing"} 不兼容，插件要求 ${min}..${max}`);
  }
  if (info.version !== manifest.core_version) {
    log(`[webai2api] compatible protocol ${info.protocol_version}; core ${info.version} differs from pinned ${manifest.core_version}`);
  }
  return true;
}

async function doEnsure({
  $,
  directory,
  startingKey,
  options = {},
  fetchImpl = fetch,
  spawnImpl = null,
  log = () => {},
  healthTimeoutMs = 15000,
  pollIntervalMs = 250,
  releaseManifest = RELEASE_MANIFEST,
  downloadTimeouts,
}) {
  validateReleaseManifest(releaseManifest);
  const port = Number(options.port) || 18321;
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error(`无效的 sidecar 端口: ${options.port}`);
  }
  const baseUrl = `http://127.0.0.1:${port}`;
  const dataDir = path.join(directory || process.cwd(), "webai2api");
  const wapiDataDir = path.join(dataDir, "data");
  mkdirSync(wapiDataDir, { recursive: true, mode: 0o700 });
  try {
    chmodSync(dataDir, 0o700);
    chmodSync(wapiDataDir, 0o700);
  } catch {
    // Windows 无 POSIX mode，权限由 ACL 表达（P1 W-ACL）
  }
  // token 单一 canon：<WAPI_DATA_DIR>/internal-token（与 Python 同一公式）。
  // 旧版本写在 <dataDir>/internal-token，首次迁移读一次、写新位置、删旧文件。
  const tokenPath = path.join(wapiDataDir, "internal-token");
  const legacyTokenPath = path.join(dataDir, "internal-token");
  if (!existsSync(tokenPath) && existsSync(legacyTokenPath)) {
    try {
      const legacy = readFileSync(legacyTokenPath, "utf8").trim();
      if (legacy) writeFileSync(tokenPath, legacy, { mode: 0o600 });
    } catch {
      // 读旧文件失败就按新生成处理
    }
    try {
      unlinkSync(legacyTokenPath);
    } catch {
      // 删不掉不影响新路径
    }
  }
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
  try {
    chmodSync(tokenPath, 0o600);
  } catch {
    // 同上：Windows 走 ACL
  }
  if (await isUsableSidecar(baseUrl, token, fetchImpl, releaseManifest, log)) return { baseUrl, token };

  const cmd = await resolveCmd({ options, port, dataDir, fetchImpl, log, releaseManifest, downloadTimeouts });
  const env = {
    ...process.env,
    WAPI_INTERNAL_TOKEN: token,
    // 独立数据目录：不跟用户手动运行的实例抢单实例锁。
    WAPI_DATA_DIR: wapiDataDir,
  };
  log(`[webai2api] starting sidecar on ${baseUrl}`);

  let child = null;
  let stderrTail = "";
  let childExited = false;
  const markChildExited = () => { childExited = true; };
  if (spawnImpl) {
    child = spawnImpl(cmd, env);
  } else if (typeof Bun !== "undefined" && Bun.spawn) {
    child = Bun.spawn(cmd, {
      env,
      stdio: ["ignore", "ignore", "pipe"],
      windowsHide: true,
      onExit: markChildExited,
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
        windowsHide: true,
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
    owned.set(startingKey, child);
    installExitHooks();
  }
  // 假 spawn 可能没有 exit 事件，但已带退出状态；也兼容稍后触发 exit 的对象。
  const exited = () =>
    childExited ||
    (child != null &&
      ((child.exitCode !== null && child.exitCode !== undefined) ||
        (child.signalCode !== null && child.signalCode !== undefined)));
  child?.on?.("exit", markChildExited);

  const deadline = Date.now() + healthTimeoutMs;
  let probeError;
  while (Date.now() < deadline) {
    try {
      if (await isUsableSidecar(baseUrl, token, fetchImpl, releaseManifest, log)) return { baseUrl, token };
    } catch (error) { probeError = error; break; }
    if (child && exited()) break;
    await sleep(pollIntervalMs);
  }
  if (child && exited()) childExited = true;

  // 启动失败：回收自己拉起的进程，避免僵尸占用端口。
  if (child?.kill) {
    try { child.kill(); } catch { /* ignore */ }
  }
  owned.delete(startingKey);
  if (probeError) throw probeError;
  const hint = stderrTail ? `；stderr: ${stderrTail}` : "";
  if (child && childExited) {
    const exitInfo = child.signalCode
      ? `信号 ${child.signalCode}`
      : `退出码 ${child.exitCode ?? "未知"}`;
    throw new Error(`sidecar 进程提前退出（${exitInfo}，端口 ${port}）${hint}`);
  }
  throw new Error(
    `sidecar 启动超时或 token 不匹配（端口 ${port} 可能被其它实例占用）${hint}`
  );
}

export async function ensureSidecar(args) {
  const port = Number(args.options?.port) || 18321;
  const startingKey = [
    String(args.directory || process.cwd()),
    String(args.options?.baseUrl || ""),
    port,
  ].join("|");
  let p = starting.get(startingKey);
  if (!p) {
    p = doEnsure({ ...args, startingKey }).finally(() => starting.delete(startingKey));
    starting.set(startingKey, p);
  }
  return p;
}
