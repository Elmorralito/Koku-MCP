#!/usr/bin/env node
// koku-mcp: installs koku (a Python package) with uv, sets up one project and registers the
// koku MCP server with Claude Code and Cursor (docs/archive/v1/02-decisions/ADR-021-npx-launcher.md).
// Plain JavaScript with no dependencies, so `npx` needs nothing but Node to run it.

import { spawn, spawnSync } from "node:child_process";
import {
  accessSync,
  closeSync,
  constants as fsConstants,
  existsSync,
  mkdirSync,
  mkdtempSync,
  openSync,
  readFileSync,
  realpathSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
  writeSync,
} from "node:fs";
import { homedir, constants as osConstants, platform, tmpdir } from "node:os";
import { delimiter, dirname, isAbsolute, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const PACKAGE_ROOT = dirname(dirname(realpathSync(fileURLToPath(import.meta.url))));
const SERVER = "koku";
// ADR-014: only the read tools are pre-allowed; ctx_record always asks.
const READ_TOOLS = ["ctx_search", "ctx_context_for", "ctx_get", "ctx_recall", "ctx_pointers"];
// ADR-014: the shim must not inherit a PYTHONPATH or PYTHONHOME from the host's environment.
const LAUNCH = ["/usr/bin/env", "-u", "PYTHONPATH", "-u", "PYTHONHOME"];
const IS_WIN = platform() === "win32";
const EXE = IS_WIN ? ".exe" : "";
const PYTHON = "3.14";
const SCOPES = {
  local: "only you, only this project",
  project: "shared through the repository",
  user: "you, in every project",
};
const HOSTS = ["claude", "cursor", "gemini", "antigravity", "copilot"];
const HTTP_HOSTS = new Set(["gemini", "antigravity", "copilot"]);
const HOST_TO_SYNC_NAME = {
  claude: "claude_code",
  cursor: "cursor",
  gemini: "gemini_cli",
  antigravity: "antigravity",
  copilot: "copilot",
};

const OPTIONS = {
  install: {
    root: "value",
    host: "value",
    scope: "value",
    from: "value",
    domain: "value",
    sensitivity: "value",
    "http-url": "value",
    consolidated: "flag",
    editable: "flag",
    force: "flag",
    "no-fts": "flag",
    service: "flag",
    "dry-run": "flag",
  },
  uninstall: {
    root: "value",
    host: "value",
    scope: "value",
    "keep-tool": "flag",
    service: "flag",
    "dry-run": "flag",
  },
};

const USAGE = `usage: koku-mcp <command> [options]

commands:
  install     install koku with uv, set up a project and register the MCP server
  uninstall   remove the registrations and the uv tool; the encrypted data is kept
  serve       run the MCP server on stdio (the installed koku-shim)
  engine      run the koku engine in the foreground

install and uninstall options:
  --root DIR           the project (default: the git top level, else the current directory)
  --host LIST          claude, cursor, gemini, antigravity, copilot, all or none (default: detected)
  --scope SCOPE        local (default: only you, only this project), project (files to
                       commit) or user (you, in every project)
  --http-url URL       register gemini, antigravity, and copilot over loopback HTTP MCP via
                       \`koku sync-hosts\` (implies --consolidated for stdio hosts)
  --consolidated       use the consolidated 7-tool \`koku-shim --consolidated\` surface
  --dry-run            print every change without making it

install only:
  --from SPEC          what uv installs (default: the koku sources in this package)
  --editable           install --from as an editable path
  --domain NAME        domain for koku setup (default: general)
  --sensitivity LABEL  sensitivity for koku setup (default: internal)
  --force              let uv replace existing koku executables
  --no-fts             skip DuckDB's fts extension
  --service            start the engine at login (koku service install)

uninstall only:
  --keep-tool          leave the koku tool installed
  --service            stop the engine's login service (also done when the tool is removed)
`;

class UsageError extends Error {}
class StepError extends Error {}

async function main(argv) {
  const [command, ...rest] = argv;
  if (command === undefined || ["help", "--help", "-h"].includes(command)) {
    process.stdout.write(USAGE);
    return command === undefined ? 2 : 0;
  }
  if (command === "--version" || command === "-V") {
    process.stdout.write(`koku-mcp ${packageVersion()}\n`);
    return 0;
  }
  if (!["darwin", "linux", "win32"].includes(platform())) {
    process.stderr.write("koku-mcp: koku runs on macOS, Linux, and Windows only\n");
    return 1;
  }
  try {
    switch (command) {
      case "install":
        return install(parseOptions(command, rest));
      case "uninstall":
        return uninstall(parseOptions(command, rest));
      case "serve":
        return await passThrough("koku-shim", rest);
      case "engine":
        return await passThrough("koku", ["engine", ...rest]);
      default:
        throw new UsageError(`unknown command: ${command}`);
    }
  } catch (error) {
    if (error instanceof UsageError) {
      process.stderr.write(`koku-mcp: ${error.message}\n\n${USAGE}`);
      return 2;
    }
    if (error instanceof StepError) {
      process.stderr.write(`koku-mcp: ${error.message}\n`);
      return 1;
    }
    throw error;
  }
}

function parseOptions(command, argv) {
  const known = OPTIONS[command];
  const options = {};
  for (let index = 0; index < argv.length; index += 1) {
    const argument = argv[index];
    if (!argument.startsWith("--")) throw new UsageError(`unexpected argument: ${argument}`);
    const equals = argument.indexOf("=");
    const name = argument.slice(2, equals === -1 ? undefined : equals);
    const kind = known[name];
    if (kind === undefined) throw new UsageError(`${command} has no option --${name}`);
    if (kind === "flag") {
      if (equals !== -1) throw new UsageError(`--${name} takes no value`);
      options[name] = true;
      continue;
    }
    let value = argument.slice(equals + 1);
    if (equals === -1) {
      index += 1;
      value = argv[index];
    }
    if (value === undefined || value === "") throw new UsageError(`--${name} needs a value`);
    options[name] = value;
  }
  return options;
}

function plan(options) {
  const scope = options.scope ?? "local";
  if (!(scope in SCOPES)) throw new UsageError("--scope must be local, project or user");
  return {
    dryRun: Boolean(options["dry-run"]),
    scope,
    root: projectRoot(options.root),
    hosts: chooseHosts(options.host ?? "auto"),
    home: homedir(),
  };
}

function projectRoot(given) {
  const start = resolve(given ?? process.cwd());
  if (!existsSync(start) || !statSync(start).isDirectory()) {
    throw new UsageError(`not a directory: ${start}`);
  }
  const real = realpathSync(start);
  if (given !== undefined) return real;
  const top = capture("git", ["-C", real, "rev-parse", "--show-toplevel"]);
  return top.ok ? realpathSync(top.stdout.trim()) : real;
}

function chooseHosts(value) {
  if (value === "auto") return HOSTS.filter(hostFound);
  if (value === "all") return [...HOSTS];
  if (value === "none") return [];
  const hosts = [...new Set(value.split(",").map((item) => item.trim()).filter(Boolean))];
  for (const host of hosts) {
    if (!HOSTS.includes(host)) {
      throw new UsageError(`unknown host: ${host} (${HOSTS.join(", ")}, all or none)`);
    }
  }
  return hosts;
}

function hostFound(host) {
  if (host === "claude") return which("claude") !== null;
  if (host === "cursor") return existsSync(join(homedir(), ".cursor")) || which("cursor") !== null || cursorCli();
  if (host === "gemini") return which("gemini") !== null || existsSync(join(homedir(), ".gemini", "settings.json"));
  if (host === "antigravity") return existsSync(join(homedir(), ".gemini", "config"));
  if (host === "copilot") return which("copilot") !== null || existsSync(join(homedir(), ".copilot"));
  return false;
}

function cursorCli() {
  return which("cursor-agent") !== null || existsSync(join(homedir(), ".cursor", "cli-config.json"));
}

// --- install -------------------------------------------------------------------------------

function install(options) {
  const target = plan(options);
  const out = reporter(target.dryRun);
  const uv = which("uv");
  if (uv === null) {
    throw new StepError(
      "uv is not installed. Install it (https://docs.astral.sh/uv/getting-started/installation/) and run this again.",
    );
  }
  const source = installSource(options);
  out.header("install", target, [["source", source.label]]);

  const scratch = mkdtempSync(join(tmpdir(), "koku-mcp-"));
  try {
    const args = ["tool", "install", "--python", PYTHON, "--reinstall-package", "koku"];
    if (source.locked) {
      const constraints = join(scratch, "constraints.txt");
      writeFileSync(constraints, lockedConstraints(readFileSync(join(source.spec, "poetry.lock"), "utf8")));
      args.push("--constraints", constraints);
    }
    if (options.force) args.push("--force");
    if (source.editable) args.push("--editable");
    args.push(source.spec);
    out.run(uv, args, { label: "install koku with uv", stream: true });
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }

  const bin = uvToolDir(uv, ["--bin"]);
  const koku = join(bin, `koku${EXE}`);
  const shim = join(bin, `koku-shim${EXE}`);
  if (!target.dryRun) {
    for (const program of [koku, shim]) {
      if (!isExecutable(program)) throw new StepError(`uv did not install ${show(program)}`);
    }
  }
  if (!options["no-fts"]) {
    const doctor = out.run(koku, ["doctor"], { label: "install DuckDB's fts extension (koku doctor)", allowFailure: true });
    if (!doctor.ok) {
      out.warn("DuckDB's fts extension is not installed, so search uses the slower token scan. Run `koku doctor` with network access to add it.");
    }
  }

  const setup = ["setup", target.root];
  if (options.domain) setup.push("--domain", options.domain);
  if (options.sensitivity) setup.push("--sensitivity", options.sensitivity);
  const result = out.run(koku, setup, { label: `set up ${show(target.root)}` });
  const environment = /env_id: (\S+)/.exec(result.stdout)?.[1];
  if (environment) out.detail(`environment ${environment}`);

  const httpUrl = options["http-url"] ? requireLoopbackHttpUrl(options["http-url"]) : "";
  const consolidated = Boolean(options.consolidated || httpUrl);
  const installTarget = { ...target, consolidated };
  const httpHostsToSync = [];

  for (const host of target.hosts) {
    if (host === "claude") registerClaude(installTarget, shim, out);
    else if (host === "cursor") registerCursor(installTarget, shim, out);
    else if (httpUrl && HTTP_HOSTS.has(host)) httpHostsToSync.push(HOST_TO_SYNC_NAME[host]);
    else registerGenericHost(host, installTarget, shim, out);
  }
  if (httpHostsToSync.length > 0) {
    out.run(koku, ["sync-hosts", "--http-url", httpUrl, "--hosts", ...httpHostsToSync], {
      label: `register ${httpHostsToSync.join(", ")} over loopback HTTP MCP (koku sync-hosts)`,
    });
  }
  if (options.service) {
    out.run(koku, ["service", "install"], { label: "start the engine at login (koku service install)" });
  }
  nextSteps(target, bin, out, Boolean(options.service));
  return 0;
}

function installSource(options) {
  if (options.from) {
    const editable = Boolean(options.editable);
    return { spec: options.from, editable, locked: false, label: `${options.from}${editable ? " (editable)" : ""}` };
  }
  if (!existsSync(join(PACKAGE_ROOT, "pyproject.toml"))) {
    throw new StepError(`no koku sources next to the launcher in ${show(PACKAGE_ROOT)}; pass --from`);
  }
  const editable = Boolean(options.editable) || existsSync(join(PACKAGE_ROOT, ".git"));
  const locked = existsSync(join(PACKAGE_ROOT, "poetry.lock"));
  const notes = [editable ? "editable checkout" : "", locked ? "versions from poetry.lock" : ""].filter(Boolean);
  return { spec: PACKAGE_ROOT, editable, locked, label: `${show(PACKAGE_ROOT)}${notes.length ? ` (${notes.join(", ")})` : ""}` };
}

// `name==version` for every runtime ("main" group) package in a poetry.lock, as a uv
// constraints file: uv installs only what koku needs and holds those to the locked versions.
function lockedConstraints(lock) {
  const pins = [];
  for (const block of lock.split(/^\[\[package\]\]$/m).slice(1)) {
    const name = /^name = "([^"]+)"$/m.exec(block)?.[1];
    const version = /^version = "([^"]+)"$/m.exec(block)?.[1];
    const groups = /^groups = \[([^\]]*)\]$/m.exec(block)?.[1] ?? "";
    if (name && version && groups.includes('"main"')) pins.push(`${name}==${version}`);
  }
  return pins.length ? `${pins.join("\n")}\n` : "";
}

function uvToolDir(uv, extra) {
  const args = ["tool", "dir", ...extra];
  const result = capture(uv, args);
  if (!result.ok) throw new StepError(`\`uv ${args.join(" ")}\` failed`);
  return result.stdout.trim();
}

function requireLoopbackHttpUrl(raw) {
  let parsed;
  try {
    parsed = new URL(String(raw).trim());
  } catch {
    throw new StepError(`--http-url must be a valid loopback http:// URL, got: ${raw}`);
  }
  const host = (parsed.hostname || "").toLowerCase();
  const loopback = host === "127.0.0.1" || host === "localhost" || host === "::1" || host === "[::1]";
  if (parsed.protocol !== "http:" || !loopback || parsed.username || parsed.password) {
    throw new StepError(`--http-url must target loopback http://127.0.0.1|localhost|::1, got: ${raw}`);
  }
  return parsed.toString();
}

function shimCommand(target, shim, host = "") {
  const extraArgs = target.consolidated
    ? ["--consolidated", ...(host ? ["--agent", HOST_TO_SYNC_NAME[host] ?? host] : [])]
    : [];
  // A committed file cannot hold one machine's paths, so project scope finds the shim on PATH.
  if (IS_WIN) {
    return {
      type: "stdio",
      command: target.scope === "project" ? "koku-shim" : shim,
      args: extraArgs,
      env: { PYTHONPATH: "", PYTHONHOME: "" },
    };
  }
  return {
    type: "stdio",
    command: LAUNCH[0],
    args: [...LAUNCH.slice(1), target.scope === "project" ? "koku-shim" : shim, ...extraArgs],
  };
}

function registerClaude(target, shim, out) {
  const json = JSON.stringify(shimCommand(target, shim, "claude"));
  const claude = which("claude");
  if (claude === null) {
    out.warn(`Claude Code is not on PATH, so koku was not registered with it. Once it is installed, run:\n  claude mcp add-json ${SERVER} '${json}' --scope ${target.scope}`);
    return;
  }
  out.run(claude, ["mcp", "remove", SERVER, "--scope", target.scope], { cwd: target.root, quiet: true, allowFailure: true });
  out.run(claude, ["mcp", "add-json", SERVER, json, "--scope", target.scope], {
    cwd: target.root,
    label: `register with Claude Code (${target.scope} scope)`,
  });
  writeScoped(target, claudeSettings(target), (data) => addRules(data, claudeRules()), out, "allow the read tools in Claude Code");
}

function registerCursor(target, shim, out) {
  const entry = shimCommand(target, shim, "cursor");
  // Cursor documents no working directory for stdio servers, but expands ${workspaceFolder}. The
  // shim falls back to its working directory when that is not a registered project.
  entry.env = { ...(entry.env ?? {}), KOKU_ROOT: "${workspaceFolder}" };
  writeScoped(target, cursorConfig(target), (data) => setServer(data, entry), out, "register with Cursor");
  if (target.scope === "user") {
    out.warn("Cursor does not document what ${workspaceFolder} is for a global server; koku tries it, then the working directory. If koku answers in Cursor that it has no environment, register it per project instead (--scope local).");
  }
  if (cursorCli()) {
    writeScoped(target, cursorCliConfig(target), (data) => addRules(data, cursorRules()), out, "allow the read tools in the Cursor CLI", {
      initial: target.scope === "project" ? {} : { version: 1 },
    });
  }
}

function genericHostConfig(host, target) {
  if (host === "gemini") return join(target.home, ".gemini", "settings.json");
  if (host === "antigravity") return join(target.home, ".gemini", "config", "mcp_config.json");
  return join(target.home, ".copilot", "mcp-config.json");
}

function registerGenericHost(host, target, shim, out) {
  const entry = shimCommand(target, shim, host);
  writeScoped(target, genericHostConfig(host, target), (data) => setServer(data, entry), out, `register with ${host}`);
}

function nextSteps(target, bin, out, service) {
  const onPath = (process.env.PATH ?? "").split(delimiter).includes(bin);
  const koku = onPath ? "koku" : join(show(bin), "koku");
  const log = platform() === "darwin" ? `its log is ${show(join(homedir(), "Library", "Logs", "koku", "engine.log"))}` : "see journalctl --user -u koku-engine";
  const steps = [
    service
      ? `The engine starts at login and runs in the background; ${log}. \`${koku} service status\` shows it.`
      : `Start the engine and leave it running: ${koku} engine`,
    `The engine syncs the project when idle. To sync now: ${koku} mine --root ${quote(show(target.root))}`,
  ];
  if (target.hosts.includes("claude")) {
    steps.push(`Restart Claude Code in the project. \`claude mcp get ${SERVER}\` shows whether it connected.`);
  }
  if (target.hosts.includes("cursor")) {
    steps.push(`In Cursor, turn on "${SERVER}" in the MCP settings, and choose "Always allow" for ${READ_TOOLS.join(", ")} when asked. ctx_record keeps asking.`);
  }
  if (target.scope === "project") {
    steps.push("Commit the project files written above. Each teammate runs this install once with --host none to get koku and set up the project, and approves the server when their host asks.");
  }
  process.stdout.write(`\n${out.dryRun ? "After a real run:" : "Next:"}\n`);
  steps.forEach((step, index) => process.stdout.write(`  ${index + 1}. ${step}\n`));
  if (!onPath) {
    out.warn(`${show(bin)} is not on PATH${target.scope === "project" ? ", and the project entries find koku-shim there" : ""}. Run \`uv tool update-shell\` to add it.`);
  }
}

// --- uninstall -----------------------------------------------------------------------------

function uninstall(options) {
  const target = plan(options);
  const out = reporter(target.dryRun);
  out.header("uninstall", target);
  for (const host of target.hosts) {
    if (host === "claude") {
      const claude = which("claude");
      if (claude !== null) {
        out.run(claude, ["mcp", "remove", SERVER, "--scope", target.scope], {
          cwd: target.root,
          label: `remove koku from Claude Code (${target.scope} scope)`,
          allowFailure: true,
        });
      }
      editJson(claudeSettings(target), (data) => removeRules(data, claudeRules()), out, "remove the read-tool rules from Claude Code", { create: false });
    } else if (host === "cursor") {
      editJson(cursorConfig(target), removeServer, out, "remove koku from Cursor", { create: false });
      editJson(cursorCliConfig(target), (data) => removeRules(data, cursorRules()), out, "remove the read-tool rules from the Cursor CLI", { create: false });
    } else {
      editJson(genericHostConfig(host, target), removeServer, out, `remove koku from ${host}`, { create: false });
    }
  }
  if (options.service || !options["keep-tool"]) {
    const koku = installedProgram("koku");
    if (koku !== null) {
      out.run(koku, ["service", "uninstall"], { label: "stop the engine's login service", allowFailure: true });
    }
  }
  if (!options["keep-tool"]) {
    const uv = which("uv");
    if (uv === null) out.warn("uv is not on PATH, so the koku tool stays installed");
    else out.run(uv, ["tool", "uninstall", "koku"], { label: "uninstall the koku tool", allowFailure: true });
  }
  process.stdout.write(`\nKept: the encrypted environment files in ${show(dataDir())}, and their key in the OS keychain (service "koku"). Delete that folder to remove the data.\n`);
  return 0;
}

// --- serve and engine ----------------------------------------------------------------------

function passThrough(name, args) {
  const program = installedProgram(name);
  if (program === null) {
    process.stderr.write(`koku-mcp: ${name} is not installed; run \`koku-mcp install\` first\n`);
    return Promise.resolve(1);
  }
  const env = { ...process.env };
  delete env.PYTHONPATH;
  delete env.PYTHONHOME;
  return new Promise((done) => {
    const child = spawn(program, args, { stdio: "inherit", env });
    for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(signal, () => child.kill(signal));
    child.on("error", (error) => {
      process.stderr.write(`koku-mcp: ${error.message}\n`);
      done(1);
    });
    child.on("exit", (code, signal) => done(code ?? 128 + (osConstants.signals[signal] ?? 0)));
  });
}

function installedProgram(name) {
  const filename = `${name}${EXE}`;
  const uv = which("uv");
  if (uv !== null) {
    const bin = capture(uv, ["tool", "dir", "--bin"]);
    const path = join(bin.stdout.trim(), filename);
    if (bin.ok && isExecutable(path)) return path;
  }
  return which(filename) ?? which(name);
}

// --- host files ----------------------------------------------------------------------------

function claudeSettings(target) {
  return {
    local: join(target.root, ".claude", "settings.local.json"),
    project: join(target.root, ".claude", "settings.json"),
    user: join(target.home, ".claude", "settings.json"),
  }[target.scope];
}

function cursorConfig(target) {
  return target.scope === "user" ? join(target.home, ".cursor", "mcp.json") : join(target.root, ".cursor", "mcp.json");
}

function cursorCliConfig(target) {
  return target.scope === "project" ? join(target.root, ".cursor", "cli.json") : join(target.home, ".cursor", "cli-config.json");
}

function claudeRules() {
  return READ_TOOLS.map((tool) => `mcp__${SERVER}__${tool}`);
}

function cursorRules() {
  return READ_TOOLS.map((tool) => `Mcp(${SERVER}:${tool})`);
}

function setServer(data, entry) {
  data.mcpServers ??= {};
  if (!isObject(data.mcpServers)) throw new StepError('"mcpServers" is not an object');
  if (JSON.stringify(data.mcpServers[SERVER]) === JSON.stringify(entry)) return false;
  data.mcpServers[SERVER] = entry;
  return true;
}

function removeServer(data) {
  if (!isObject(data.mcpServers) || !(SERVER in data.mcpServers)) return false;
  delete data.mcpServers[SERVER];
  return true;
}

function addRules(data, rules) {
  data.permissions ??= {};
  if (!isObject(data.permissions)) throw new StepError('"permissions" is not an object');
  data.permissions.allow ??= [];
  if (!Array.isArray(data.permissions.allow)) throw new StepError('"permissions.allow" is not a list');
  const missing = rules.filter((rule) => !data.permissions.allow.includes(rule));
  data.permissions.allow.push(...missing);
  return missing.length > 0;
}

function removeRules(data, rules) {
  if (!isObject(data.permissions) || !Array.isArray(data.permissions.allow)) return false;
  const kept = data.permissions.allow.filter((rule) => !rules.includes(rule));
  const changed = kept.length !== data.permissions.allow.length;
  data.permissions.allow = kept;
  return changed;
}

function writeScoped(target, path, mutate, out, label, extra = {}) {
  const inProject = isInside(target.root, path);
  const local = target.scope === "local" && inProject;
  if (local && trackedByGit(target.root, path)) {
    out.warn(`${show(path)} is committed to the repository, so a local install leaves it alone. Use --scope project to change it for everyone.`);
    return;
  }
  editJson(path, mutate, out, label, { mode: inProject ? 0o644 : 0o600, ...extra });
  if (local) keepOutOfGit(target.root, path, out);
}

function editJson(path, mutate, out, label, { mode = 0o644, initial = {}, create = true } = {}) {
  // Write through a symlink to its target, so dotfiles kept in another repository stay linked.
  const file = existsSync(path) ? realpathSync(path) : path;
  const exists = existsSync(file);
  if (!exists && !create) return;
  const before = exists ? readFileSync(file, "utf8") : "";
  let data = structuredClone(initial);
  if (before.trim() !== "") {
    try {
      data = JSON.parse(before);
    } catch {
      throw new StepError(`${show(path)} is not plain JSON (it may contain comments), so it was left unchanged`);
    }
    if (!isObject(data)) throw new StepError(`${show(path)} does not hold a JSON object, so it was left unchanged`);
  }
  let changed;
  try {
    changed = mutate(data);
  } catch (error) {
    if (error instanceof StepError) throw new StepError(`${show(path)}: ${error.message}, so it was left unchanged`);
    throw error;
  }
  if (!changed) {
    out.step(`${label}: ${show(path)} is already up to date`);
    return;
  }
  if (out.dryRun) {
    out.step(`would ${label}: ${exists ? "update" : "create"} ${show(path)}`);
    return;
  }
  mkdirSync(dirname(file), { recursive: true });
  const temporary = `${file}.${process.pid}.tmp`;
  const writeOpts = IS_WIN ? undefined : { mode: exists ? statSync(file).mode & 0o777 : mode };
  writeFileSync(temporary, `${JSON.stringify(data, null, 2)}\n`, writeOpts);
  renameSync(temporary, file);
  out.step(`${label}: ${exists ? "updated" : "created"} ${show(path)}`);
}

// --- git -----------------------------------------------------------------------------------

function git(root, args) {
  return capture("git", ["-C", root, ...args]);
}

function inWorkTree(root) {
  const result = git(root, ["rev-parse", "--is-inside-work-tree"]);
  return result.ok && result.stdout.trim() === "true";
}

function trackedByGit(root, path) {
  return inWorkTree(root) && git(root, ["ls-files", "--error-unmatch", "--", relative(root, path)]).ok;
}

function keepOutOfGit(root, path, out) {
  if (!inWorkTree(root)) return;
  const name = relative(root, path);
  if (git(root, ["check-ignore", "-q", "--", name]).ok) return;
  const prefix = git(root, ["rev-parse", "--show-prefix"]).stdout.trim();
  const exclude = resolve(root, git(root, ["rev-parse", "--git-path", "info/exclude"]).stdout.trim());
  const pattern = `/${prefix}${name}`;
  if (out.dryRun) {
    const current = existsSync(exclude) ? readFileSync(exclude, "utf8") : "";
    if (current.split("\n").includes(pattern)) return;
    out.step(`would keep ${name} out of git: add ${pattern} to ${show(exclude)}`);
    return;
  }
  mkdirSync(dirname(exclude), { recursive: true });
  // One descriptor for the check and the write: "a+" creates the file if it is missing and
  // appends, so nothing can replace it between reading and appending (CodeQL js/file-system-race).
  const descriptor = openSync(exclude, "a+");
  try {
    const current = readFileSync(descriptor, "utf8");
    if (current.split("\n").includes(pattern)) return;
    writeSync(descriptor, `${current === "" || current.endsWith("\n") ? "" : "\n"}${pattern}\n`);
  } finally {
    closeSync(descriptor);
  }
  out.step(`keep ${name} out of git: added ${pattern} to ${show(exclude)}`);
}

// --- processes and output ------------------------------------------------------------------

function capture(command, args, { cwd, stream = false } = {}) {
  const result = spawnSync(command, args, {
    cwd,
    encoding: "utf8",
    stdio: ["ignore", "pipe", stream ? "inherit" : "pipe"],
  });
  return {
    ok: result.status === 0 && result.error === undefined,
    stdout: result.stdout ?? "",
    stderr: result.stderr ?? "",
  };
}

function reporter(dryRun) {
  return {
    dryRun,
    header(command, target, extra = []) {
      process.stdout.write(`koku-mcp ${packageVersion()}: ${command}${dryRun ? " (dry run, nothing is changed)" : ""}\n`);
      const rows = [
        ["root", show(target.root)],
        ["scope", `${target.scope} (${SCOPES[target.scope]})`],
        ["hosts", target.hosts.join(", ") || "none"],
        ...extra,
      ];
      for (const [name, value] of rows) process.stdout.write(`  ${name.padEnd(8)}${value}\n`);
      process.stdout.write("\n");
    },
    step(text) {
      process.stdout.write(`- ${text}\n`);
    },
    detail(text) {
      process.stdout.write(`  ${text}\n`);
    },
    warn(text) {
      process.stderr.write(`warning: ${text}\n`);
    },
    run(command, args, { cwd, label, quiet = false, allowFailure = false, stream = false } = {}) {
      const line = [command, ...args].map((item) => quote(show(item))).join(" ");
      if (dryRun) {
        this.step(`would run: ${line}${cwd ? `  (in ${show(cwd)})` : ""}`);
        return { ok: true, stdout: "", stderr: "" };
      }
      if (!quiet) this.step(label ?? line);
      const result = capture(command, args, { cwd, stream });
      if (!result.ok && !allowFailure) {
        const reason = result.stderr.trim().split("\n").slice(-5).join("\n");
        throw new StepError(`${label ?? line} failed${reason ? `:\n${reason}` : ""}`);
      }
      return result;
    },
  };
}

function which(name) {
  for (const directory of (process.env.PATH ?? "").split(delimiter)) {
    if (directory === "") continue;
    const candidate = join(directory, name);
    if (isExecutable(candidate)) return candidate;
  }
  return null;
}

function isExecutable(path) {
  try {
    if (!IS_WIN) accessSync(path, fsConstants.X_OK);
    return statSync(path).isFile();
  } catch {
    return false;
  }
}

function isInside(parent, child) {
  const path = relative(parent, child);
  return path === "" || (!path.startsWith("..") && !isAbsolute(path));
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function show(path) {
  const home = homedir();
  return path === home || path.startsWith(`${home}/`) ? `~${path.slice(home.length)}` : path;
}

function quote(text) {
  return /^[\w@%+=:,./~-]+$/.test(text) ? text : `'${text.replaceAll("'", "'\\''")}'`;
}

function dataDir() {
  if (process.env.KOKU_DATA_DIR) return process.env.KOKU_DATA_DIR;
  if (platform() === "win32") return join(process.env.LOCALAPPDATA || join(homedir(), "AppData", "Local"), "koku");
  if (platform() === "darwin") return join(homedir(), "Library", "Application Support", "koku");
  return join(process.env.XDG_DATA_HOME || join(homedir(), ".local", "share"), "koku");
}

function packageVersion() {
  return JSON.parse(readFileSync(join(PACKAGE_ROOT, "package.json"), "utf8")).version;
}

process.exitCode = await main(process.argv.slice(2));
