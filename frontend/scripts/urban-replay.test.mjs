import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import test from "node:test";

const read = path => readFileSync(new URL("../" + path, import.meta.url));
const catalog = JSON.parse(read("src/replay/catalog.json"));
const views = JSON.parse(read("src/replay/views.json"));

for (const [key, plate] of Object.entries(catalog)) {
  test(key + " has complete coordinates and valid colour indices", () => {
    const bytes = gunzipSync(read("public/urban/" + key + ".bin"));
    const { colors, limits } = plate.channels[0];
    assert.equal(bytes.length, plate.count * 9);
    assert.equal(colors.length, limits.length + 1);
    if (key.endsWith("-coverage")) {
      const outline = JSON.parse(read("public/urban/" + key.split("-")[0] + ".geojson"));
      assert.equal(outline.type, "MultiLineString");
      assert.ok(outline.coordinates.length);
    }
    for (let i = 0; i < bytes.length; i += 9) {
      assert.ok(Math.abs(bytes.readInt32LE(i) / 1e6 - plate.camera[0]) < 1);
      assert.ok(Math.abs(bytes.readInt32LE(i + 4) / 1e6 - plate.camera[1]) < 1);
      assert.ok(bytes[i + 8] < colors.length);
    }
  });
}
test("inspection photos and propagation columns match the published links", () => {
  assert.deepEqual(views.inspection.map(p => p.id), [333778, 436947]);
  for (const p of views.inspection) assert.ok(read("public/urban/" + p.id + ".webp").length);
  assert.deepEqual(views.graph.steps, [0, 1, 2, 4]);
  for (const row of views.graph.points) {
    assert.equal(row.length, 6);
    assert.ok(row.slice(2).every(w => w >= 0 && w <= 1));
  }
});
