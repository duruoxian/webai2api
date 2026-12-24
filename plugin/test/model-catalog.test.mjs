import assert from "node:assert/strict";
import test from "node:test";
import {
  combinedConfigEntry, combinedFallbacks, combinedModels, PLATFORMS,
  platformForModel, providerConfigEntry, staticModelEntry,
} from "../src/providers.mjs";

test("Zhipu built-ins use GLM-5.4 first and only keep GLM-5.3-Flash alongside it", () => {
  const ids = ["GLM-5.4", "GLM-5.3-Flash"];
  assert.deepEqual(Object.keys(PLATFORMS.chatglm.models), ids);
  assert.deepEqual(Object.keys(providerConfigEntry("chatglm").models), ids);
  for (const models of [PLATFORMS.chatglm.models, combinedModels(), combinedConfigEntry().models]) {
    assert.deepEqual(Object.keys(models).filter((id) => /^glm/i.test(id)), ids);
    for (const id of ids) {
      assert.equal(models[id].name, id);
      assert.deepEqual(models[id].limit, { context: 1048576, output: 131072 });
      assert.equal(models[id].tool_call, true);
      assert.equal(models[id].reasoning, true);
      assert.deepEqual(models[id].variants, { low: {}, medium: {}, high: {} });
      assert.equal(staticModelEntry(id), PLATFORMS.chatglm.models[id]);
    }
  }
  assert.equal(staticModelEntry("GLM-5.3"), null);
  assert.equal(staticModelEntry("GLM-5.5"), null, "unknown-model coverage must not become static");
  assert.deepEqual(Object.keys(combinedFallbacks()).filter((id) => /^glm/i.test(id)), []);
});

test("Yuanbao advertises ds and Hy4 without yb prefixes", () => {
  assert.deepEqual(Object.keys(PLATFORMS.yuanbao.models), ["hy4-flash", "hy4", "ds"]);
  const models = combinedModels();
  assert.ok(models["deepseek-v4.1-flash"]);
  assert.ok(models.ds);
  assert.equal(models["yb-hunyuan"], undefined);
  assert.equal(models["yb-deepseek-v3"], undefined);
  assert.deepEqual(Object.keys(models.ds.variants), ["low", "high"]);
  assert.deepEqual(Object.keys(models["hy4-flash"].variants), ["low", "high"]);
  assert.equal(models.hy4.variants, undefined);
});

test("Yuanbao names route to its account pool rather than standalone DeepSeek", () => {
  for (const model of ["ds", "hy4", "hy4-flash", "yuanbao-deepseek", "hunyuan-4", "hunyuan-4-flash", "webai2api/ds", "webai2api/hy4", "webai2api/yuanbao-deepseek"]) {
    assert.equal(platformForModel(model), "yuanbao", model);
  }
  const combined = combinedConfigEntry().models;
  assert.equal(combined["hunyuan-4-flash"].name, "Hunyuan 4 Flash");
  assert.equal(combined["hunyuan-4-flash"].api.id, "hy4-flash");
  assert.equal(combined["hunyuan-4"].name, "Hunyuan 4");
  assert.equal(combined["hunyuan-4"].api.id, "hy4");
  assert.equal(combined["yuanbao-deepseek"].name, "Yuanbao DeepSeek");
  assert.equal(combined["yuanbao-deepseek"].api.id, "ds");
  assert.equal(platformForModel("deepseek-v4.1-flash"), "deepseek");
  assert.equal(platformForModel("yb-hunyuan"), "yuanbao");
  assert.equal(platformForModel("yb-deepseek-v3"), "yuanbao");
  assert.equal(platformForModel("dsmith-custom"), "");
});

test("static display names describe the selected model generation", () => {
  assert.equal(staticModelEntry("ds").name, "ds");
  assert.equal(staticModelEntry("hy4").name, "hy4");
  assert.equal(staticModelEntry("hy4-flash").name, "hy4-flash");
});
