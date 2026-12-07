import assert from "node:assert/strict";
import { describe, it, beforeEach } from "node:test";
import {
  clearCachedEdits,
  loadExclusions,
  loadReviewed,
  saveExclusions,
  saveReviewed,
} from "./exclusion-cache.ts";

class MemoryStorage implements Storage {
  private map = new Map<string, string>();
  get length() {
    return this.map.size;
  }
  clear() {
    this.map.clear();
  }
  getItem(key: string) {
    return this.map.has(key) ? this.map.get(key)! : null;
  }
  key(index: number) {
    return [...this.map.keys()][index] ?? null;
  }
  removeItem(key: string) {
    this.map.delete(key);
  }
  setItem(key: string, value: string) {
    this.map.set(key, value);
  }
}

describe("exclusion cache", () => {
  beforeEach(() => {
    globalThis.localStorage = new MemoryStorage();
  });

  it("round-trips removed rooms and disabled links for one model", () => {
    saveExclusions("lowzone", new Set(["space:a", "space:b"]), new Set(["edge:1"]));
    const loaded = loadExclusions("lowzone");
    assert.deepEqual([...loaded.nodes].sort(), ["space:a", "space:b"]);
    assert.deepEqual([...loaded.edges], ["edge:1"]);
    assert.equal(loadExclusions("other").nodes.size, 0);
  });

  it("returns an empty set when the saved value is not a list", () => {
    localStorage.setItem("infer.exclusions.v1.lowzone", "{");
    const loaded = loadExclusions("lowzone");
    assert.equal(loaded.nodes.size, 0);
    assert.equal(loaded.edges.size, 0);
  });

  it("drops v1 review ticks and keeps ticks saved after removals", () => {
    localStorage.setItem(
      "infer.nestedReviewed.v1.e1cad0ab-52b8-47a0-a425-5deaeb6e41c3",
      JSON.stringify(["space:old"]),
    );
    saveReviewed("e1cad0ab-52b8-47a0-a425-5deaeb6e41c3", new Set(["space:kept"]));
    const reviewed = loadReviewed("e1cad0ab-52b8-47a0-a425-5deaeb6e41c3");
    assert.deepEqual([...reviewed], ["space:kept"]);
    assert.equal(
      localStorage.getItem("infer.nestedReviewed.v1.e1cad0ab-52b8-47a0-a425-5deaeb6e41c3"),
      null,
    );
  });

  it("clears one model's removals and review ticks and leaves the other model", () => {
    saveExclusions("lowzone", new Set(["space:a"]), new Set(["edge:1"]));
    saveReviewed("lowzone", new Set(["space:a"]));
    saveExclusions("other", new Set(["space:z"]), new Set(["edge:9"]));
    saveReviewed("other", new Set(["space:z"]));

    clearCachedEdits("lowzone");

    assert.equal(loadExclusions("lowzone").nodes.size, 0);
    assert.equal(loadExclusions("lowzone").edges.size, 0);
    assert.equal(loadReviewed("lowzone").size, 0);
    assert.deepEqual([...loadExclusions("other").nodes], ["space:z"]);
    assert.deepEqual([...loadReviewed("other")], ["space:z"]);
  });
});
