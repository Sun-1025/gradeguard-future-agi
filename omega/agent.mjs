// GradeGuard as an Omega agent (Future AGI Hacks, Track 01: "Use Omega").
//
// The Omega runtime owns the agent loop and the trace; the grading itself is
// a tool that shells out to the zero-dependency Python core (../demo.py),
// so the checkpoint / guardrail / audit behaviour is identical whether a
// judge runs the Python demo directly or talks to this agent.
//
//   npm install
//   node agent.mjs                      # echo backend, no key, no network:
//                                       # proves the runtime + trace load.
//                                       # Echo does not call tools.
//   OMEGA_MODEL=openai:gpt-4o-mini OPENAI_API_KEY=... node agent.mjs
//                                       # real model: calls grade_batch.
//
// Model choice is a vendor:model string per the Omega docs; the vendor key
// comes from that vendor's environment variable. No key is stored here.
import { execFile } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { runAgent, tool } from "@future-agi/omega-core";

const execFileAsync = promisify(execFile);
const here = dirname(fileURLToPath(import.meta.url));

export async function runGradeBatch(batch = "demo") {
  // The batch name is a label for the run, never a path: the demo data is
  // synthetic and fixed, so there is nothing for a caller to point at.
  const { stdout } = await execFileAsync(
    "python3",
    [join(here, "..", "demo.py"), "--json"],
    { timeout: 60_000 },
  );
  return { batch, ...JSON.parse(stdout) };
}

export const gradeBatch = tool({
  name: "grade_batch",
  description:
    "Grade a batch of lab reports against a rubric. Returns per-report " +
    "scores with routes (auto / teacher_review), named guardrail failures, " +
    "kill-and-resume proof, an unseen-rubric result, and eval numbers. " +
    "Scores that fail a guardrail are never auto-finalized.",
  inputSchema: { batch: "string" },
  execute: ({ batch }) => runGradeBatch(batch),
});

export async function main(model = process.env.OMEGA_MODEL || "echo") {
  const result = await runAgent(
    {
      name: "GradeGuard",
      instructions:
        "You grade lab-report batches for a teacher. Call grade_batch, " +
        "then report: how many reports finished, which were routed to " +
        "teacher review and why (named guardrail failures), and whether " +
        "the batch survived being stopped halfway. Never invent a score " +
        "the tool did not return.",
      model,
      tools: [gradeBatch],
    },
    "Grade the demo batch and summarize what needs the teacher.",
  );
  for (const call of result.toolResults ?? []) {
    console.log(`tool ${call.name} ok=${call.ok}`);
  }
  console.log(`answer: ${result.content}`);
  return result;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  await main();
}
