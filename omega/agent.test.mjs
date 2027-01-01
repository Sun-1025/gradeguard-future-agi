import assert from "node:assert/strict";
import test from "node:test";
import { gradeBatch, runGradeBatch } from "./agent.mjs";

test("grade_batch tool runs the Python core end to end", async () => {
  const out = await runGradeBatch("demo");
  assert.equal(out.synthetic, true);
  assert.equal(out.stopped_after, 2);
  assert.equal(out.resumed_to, 6);
  assert.equal(out.results.R4.guard_failures[0], "F4_INJECTION");
  assert.equal(out.results.R4.route, "teacher_review");
  assert.equal(out.audit_export.second_written, false);
});

test("tool definition is registered for the Omega runtime", () => {
  assert.equal(gradeBatch.name, "grade_batch");
  assert.equal(typeof gradeBatch.execute, "function");
});
