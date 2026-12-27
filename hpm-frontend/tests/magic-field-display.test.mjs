import { test } from "node:test";
import assert from "node:assert/strict";
import { createFieldRaster, fieldTint } from "../src/utils/magicFieldDisplay.js";

// Render one display pixel centred at a chosen physical location.
function at(frame, px, py, max = 1, radius = 2) {
  const pixels = new Uint8ClampedArray(4);
  pixels.fill(255);
  const raster = createFieldRaster(frame, {
    xmin: px, xmax: px, ymin: py, ymax: py, width: 1, height: 1, radius,
  });
  raster.paint(pixels, frame.z, max);
  return pixels[3] ? `rgb(${pixels[0]},${pixels[1]},${pixels[2]})` : null;
}

test("原始色标保持一致，平滑视图按非均匀物理坐标插值并复现各采样点", () => {
  assert.equal(fieldTint(-1), "rgb(21,84,204)");
  assert.equal(fieldTint(0), "rgb(241,245,252)");
  assert.equal(fieldTint(1), "rgb(212,51,32)");
  const frame = { x: [0,1,4], y: [0,2,3], z: [0,0,0, 0,0,1, 0,-1,0], polar: false };
  for (let j = 0; j < 3; j++) for (let i = 0; i < 3; i++)
    assert.equal(at(frame, frame.x[i], frame.y[j]), fieldTint(frame.z[j*3+i]));
  assert.equal(at(frame, 2.5, 1), fieldTint(0.25));
  assert.equal(at(frame, 2.5, 1, 0.5), fieldTint(0.5)); // locked color scale
  assert.equal(at(frame, 1.75, 2.5), fieldTint(-0.25));
  assert.equal(at(frame, -0.01, 0), null);
  assert.equal(at(frame, 0, 3.01), null);
});

test("极坐标采用真实半径和方位，偏置周期边界连续，未采样区域留空", () => {
  const phi = 0.0545415328815579;
  const frame = { x: [0.25,1.25], y: [phi,phi+Math.PI/2,phi+Math.PI,6.33772612083703],
    z: [0,1, 1,1, -1,-1, 0,1], polar: true };
  const polar = (r,t) => at(frame, r*Math.cos(t), r*Math.sin(t));
  assert.equal(polar(0.75, phi+Math.PI/4), fieldTint(0.75));
  assert.equal(polar(0.75, phi+Math.PI), fieldTint(-1));
  assert.equal(polar(0.75, phi-1e-7), fieldTint(0.5));
  assert.equal(polar(0.75, phi+1e-7), fieldTint(0.5+1e-7/Math.PI));
  assert.equal(polar(0, phi), null);
  assert.equal(polar(1.3, phi), null);
  assert.equal(at(frame, 1.2, 0, 1, 1), null);
  assert.equal(at({ ...frame, y: [0,1,2,3] }, 0, -1), null);
});

test("局部插值限制在四个原始邻点内，远处峰值没有影响", () => {
  const frame = { x: [1,2,5], y: [0,1,4], z: [1,2,90, 3,4,80, -65,-80,100], polar: false };
  for (let i = 0; i <= 8; i++) for (let j = 0; j <= 8; j++) {
    const u = i/8, v = j/8;
    const expected = 1 + u + 2*v;
    assert.equal(at(frame, 1+u, v, 4), fieldTint(expected/4));
  }
});

test("播放仅复用显示坐标，切帧不沿用上一帧场值，缩放和坐标变化重建映射", () => {
  const frame = Object.freeze({
    x: Object.freeze([0,2]), y: Object.freeze([0,2]), polar: false,
    z: Object.freeze([0,0,1,1]), lo: 0, hi: 1,
  });
  const view = { width: 2, height: 2, xmin: 0, xmax: 2, ymin: 0, ymax: 2 };
  const raster = createFieldRaster(frame, view);
  const pixels = new Uint8ClampedArray(16);
  raster.paint(pixels, frame.z, 1);
  const rgb = i => `rgb(${pixels[i]},${pixels[i+1]},${pixels[i+2]})`;
  assert.equal(rgb(0), fieldTint(0.75)); // upper left is higher Y
  assert.equal(rgb(12), fieldTint(0.25));
  const next = structuredClone(frame);
  next.z = [-1,0,-1,0];
  assert.ok(raster.matches(next, view));
  raster.paint(pixels, next.z, 1);
  assert.equal(rgb(0), fieldTint(-0.75));
  assert.equal(rgb(12), fieldTint(-0.25));
  assert.deepEqual(next.z, [-1,0,-1,0]);
  assert.ok(!raster.matches(frame, { ...view, xmax: 1 }));
  assert.ok(!raster.matches(frame, { ...view, width: 3 }));
  assert.ok(!raster.matches({ ...frame, x: [0,3] }, view));
  assert.ok(!raster.matches({ ...frame, polar: true }, view));
});
