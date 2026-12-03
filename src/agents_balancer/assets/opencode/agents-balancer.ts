// agents-balancer for OpenCode: a global plugin (~/.config/opencode/plugins/agents-balancer.ts).
// Before a heavy shell call (builds, tests, blender, procedural python; see the rules in the agents-balancer
// config) the call waits for a slot. The slot is released when the tool finishes.
// Light calls cost one short `agents-balancer hook opencode` round trip. If agents-balancer is missing or
// fails, the call goes through unchanged.
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

// The desktop app writes its bundled CLI's path here when it installs this file.
const PINNED_BIN: string | undefined = undefined;
const BIN = process.env.AGENTS_BALANCER_BIN
  ?? PINNED_BIN
  ?? [join(homedir(), ".local", "bin", "agents-balancer"), "/opt/homebrew/bin/agents-balancer", "/usr/local/bin/agents-balancer"]
    .find((p) => existsSync(p))
  ?? "agents-balancer";

// Tools whose calls are worth classifying. Everything else is skipped without spawning anything.
const WATCHED = /^(bash|blender.*)$/i;

function call(input: object): Promise<any> {
  return new Promise((resolve) => {
    let out = "";
    let done = false;
    const finish = (v: any) => { if (!done) { done = true; resolve(v); } };
    try {
      const child = spawn(BIN, ["hook", "opencode"], { stdio: ["pipe", "pipe", "ignore"] });
      child.stdout.on("data", (d) => { out += d; });
      child.on("error", () => finish(null));
      child.on("close", () => {
        try { finish(out.trim() ? JSON.parse(out) : null); } catch { finish(null); }
      });
      child.stdin.end(JSON.stringify(input));
    } catch {
      finish(null);
    }
  });
}

export const AgentsBalancer = async () => {
  const held = new Set<string>();
  return {
    "tool.execute.before": async (input: any, output: any) => {
      if (!WATCHED.test(input?.tool ?? "")) return;
      const command = typeof output?.args?.command === "string" ? output.args.command : "";
      const r = await call({
        event: "tool_call", tool: input.tool, command, id: input.callID, session: input.sessionID,
        pid: process.pid, cwd: process.cwd(),
      });
      if (!r) return; // agents-balancer unavailable: never block work because of it
      if (r.heavy) held.add(input.callID);
      if (r.heavy && !r.granted) throw new Error(r.reason);
    },
    "tool.execute.after": async (input: any) => {
      if (!held.delete(input?.callID)) return;
      await call({ event: "tool_end", id: input.callID, session: input.sessionID });
    },
  };
};
