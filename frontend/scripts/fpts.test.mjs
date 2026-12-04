import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";

const read = path => readFileSync(new URL("../" + path, import.meta.url));
const catalog = JSON.parse(read("src/fpts.json"));
for (const slug of ["london-brick","london-activity","london-character","london-facades","shanghai-activity","shanghai-shikumen"]) {
  test(slug, () => {
    const {city,count,channels,camera} = catalog[slug];
    assert.ok(slug.startsWith(city.toLowerCase()));
    const data = gunzipSync(read("public/fpts/" + slug + ".bin"));
    const stride = 8 + channels.length;
    assert.equal(data.length, count * stride);
    for (let i = 0; i < data.length; i += stride) {
      assert.ok(Math.abs(data.readInt32LE(i)/1e6-camera[0]) < 1);
      assert.ok(Math.abs(data.readInt32LE(i+4)/1e6-camera[1]) < 1);
      for (let j=0;j<channels.length;j++) assert.ok(data[i+8+j] < channels[j].colors.length);
    }
    if (slug === "shanghai-shikumen") {
      assert.equal(channels[0].prompt,"pano 103110");
      assert.ok(read("public/fpts/reference.webp").length);
    }
  });
}
