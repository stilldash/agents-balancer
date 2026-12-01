// agents-balancer for pi (and Orca, which runs pi with the same ~/.pi/agent directory).
// Before a heavy tool call (blender, procedural python, builds — see the rules in the agents-balancer
// config) the call waits for a slot; the footer shows why. The slot is released when the tool
// finishes, or later if the heavy process keeps running in the background.
// Light calls cost one short `agents-balancer hook pi` round trip. If agents-balancer is missing or fails,
// the call goes through unchanged.
import { spawn, spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

// Installed CLI first; then the launcher shipped next to this file (`pi install git:…` of the repo).
const HERE = (() => { try { return dirname(fileURLToPath(import.meta.url)); } catch { return ""; } })();
// The desktop app writes its bundled CLI's path here when it installs this file.
const PINNED_BIN: string | undefined = undefined;
const BIN = process.env.AGENTS_BALANCER_BIN
  ?? PINNED_BIN
  ?? [join(homedir(), ".local", "bin", "agents-balancer"), "/opt/homebrew/bin/agents-balancer", "/usr/local/bin/agents-balancer",
      ...(HERE && process.platform !== "win32" ? [join(HERE, "..", "..", "bin", "agents-balancer")] : [])]
    .find((p) => existsSync(p))
  ?? "agents-balancer";

// Tools whose calls are worth classifying. Everything else is skipped without spawning anything.
const WATCHED = /^(bash|mcp__blender__.*|blender.*)$/i;

function call(input: object, signal?: AbortSignal, onLine?: (s: string) => void): Promise<any> {
  return new Promise((resolve) => {
    let out = "";
    let done = false;
    const finish = (v: any) => { if (!done) { done = true; resolve(v); } };
    try {
      const child = spawn(BIN, ["hook", "pi"], { stdio: ["pipe", "pipe", "pipe"] });
      const abort = () => { child.kill("SIGTERM"); finish({ cancelled: true }); };
      signal?.addEventListener("abort", abort, { once: true });
      child.stdout.on("data", (d) => { out += d; });
      child.stderr.on("data", (d) => { for (const l of String(d).split("\n")) if (l.trim()) onLine?.(l.trim()); });
      child.on("error", () => finish(null));
      child.on("close", () => {
        signal?.removeEventListener("abort", abort);
        try { finish(out.trim() ? JSON.parse(out) : null); } catch { finish(null); }
      });
      child.stdin.end(JSON.stringify(input));
    } catch {
      finish(null);
    }
  });
}

export default function (pi: any) {
  let session = `${process.pid}`;
  const held = new Set<string>();

  pi.on("session_start", async (_e: any, ctx: any) => {
    try { session = ctx?.sessionManager?.getSessionFile?.() ?? session; } catch { /* keep pid */ }
  });

  pi.on("tool_call", async (event: any, ctx: any) => {
    if (!WATCHED.test(event.toolName)) return;
    const command = typeof event.input?.command === "string" ? event.input.command : "";
    const r = await call(
      { event: "tool_call", tool: event.toolName, command, id: event.toolCallId, session, pid: process.pid, cwd: ctx?.cwd ?? process.cwd() },
      ctx?.signal,
      (line) => ctx?.ui?.setStatus?.("agents-balancer", line.replace(/^agents-balancer: /, "⏳ ")),
    );
    ctx?.ui?.setStatus?.("agents-balancer", undefined);
    if (!r) return; // agents-balancer unavailable: never block work because of it
    if (r.cancelled) return { block: true, reason: "agents-balancer: cancelled while waiting for a slot" };
    if (r.heavy) held.add(event.toolCallId);
    if (r.heavy && !r.granted) return { block: true, reason: r.reason };
  });

  pi.on("tool_execution_end", async (event: any) => {
    if (!held.delete(event.toolCallId)) return;
    await call({ event: "tool_end", id: event.toolCallId, session });
  });

  pi.on("session_shutdown", async () => {
    held.clear();
    try { spawnSync(BIN, ["hook", "pi"], { input: JSON.stringify({ event: "session_end", session }), timeout: 3000 }); } catch { /* ignore */ }
  });
}
