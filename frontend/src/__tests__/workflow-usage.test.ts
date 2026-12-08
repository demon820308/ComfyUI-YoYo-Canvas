import { describe, expect, test } from "bun:test";
import {
  loadRememberedOutputs,
  saveRememberedOutputs,
  sortWorkflowsByUsage,
  type WorkflowSummary,
} from "../components/workflow-utils";

const mkWf = (id: string, name = id): WorkflowSummary => ({
  id,
  name,
  ports: [],
  outputs: [],
  updatedAt: 0,
});

describe("sortWorkflowsByUsage", () => {
  test("sorts by highest count, then most recent, preserving original order for unused", () => {
    const list = [mkWf("a"), mkWf("b"), mkWf("c"), mkWf("d")];
    const sorted = sortWorkflowsByUsage(list, {
      c: { count: 2, lastUsed: 100 },
      b: { count: 5, lastUsed: 50 },
      d: { count: 2, lastUsed: 200 },
    });
    expect(sorted.map((w) => w.id)).toEqual(["b", "d", "c", "a"]);
  });
});

describe("remembered output checkboxes", () => {
  test("saves and restores per-workflow outputs and drops stale IDs", () => {
    const store = new Map<string, string>();
    (globalThis as unknown as { localStorage: Storage }).localStorage = {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => {
        store.set(k, v);
      },
      removeItem: (k: string) => {
        store.delete(k);
      },
      clear: () => store.clear(),
      key: () => null,
      length: 0,
    };

    saveRememberedOutputs("local:demo.json", ["135", "192"]);
    expect(loadRememberedOutputs("local:demo.json", ["135", "162", "192"])).toEqual(["135", "192"]);
    // Drops IDs removed from the workflow
    expect(loadRememberedOutputs("local:demo.json", ["135", "162"])).toEqual(["135"]);
    // Falls back to undefined (defaults) if every saved ID vanished
    expect(loadRememberedOutputs("local:demo.json", ["999"])).toBeUndefined();
  });
});
