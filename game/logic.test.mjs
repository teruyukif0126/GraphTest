import { test } from 'node:test';
import assert from 'node:assert';
import {
  WIDTH, HEIGHT, createPlayer, movePlayer, collides, anyCollision,
  difficulty, spawnObstacle, updateObstacles, createState, step, formatScore,
} from './logic.js';

test('プレイヤーは画面端で止まる', () => {
  let p = createPlayer();
  p = movePlayer(p, -1, 10);
  assert.equal(p.x, 0);
  p = movePlayer(p, 1, 10);
  assert.equal(p.x, WIDTH - p.w);
});

test('移動方向に動く', () => {
  const p = createPlayer();
  assert.ok(movePlayer(p, 1, 0.1).x > p.x);
  assert.ok(movePlayer(p, -1, 0.1).x < p.x);
  assert.equal(movePlayer(p, 0, 0.1).x, p.x);
});

test('当たり判定', () => {
  const p = { x: 100, y: 100, w: 40, h: 20 };
  assert.equal(collides(p, { x: 120, y: 110, r: 5 }), true);
  assert.equal(collides(p, { x: 120, y: 90, r: 5 }), false);
  assert.equal(collides(p, { x: 120, y: 94, r: 10 }), true);
  assert.equal(anyCollision(p, [{ x: 0, y: 0, r: 5 }]), false);
  assert.equal(anyCollision(p, [{ x: 0, y: 0, r: 5 }, { x: 110, y: 100, r: 5 }]), true);
});

test('難易度は時間とともに上がる', () => {
  const a = difficulty(0), b = difficulty(30);
  assert.ok(b.speed > a.speed);
  assert.ok(b.spawnInterval < a.spawnInterval);
  assert.ok(difficulty(10000).spawnInterval > 0);
});

test('障害物は画面内の上から生成される', () => {
  const o = spawnObstacle(0, () => 0.5);
  assert.ok(o.x - o.r >= 0 && o.x + o.r <= WIDTH);
  assert.ok(o.y < 0);
});

test('障害物は落下し、画面外で消える', () => {
  const [o] = updateObstacles([{ x: 10, y: 0, r: 5, speed: 100 }], 1);
  assert.equal(o.y, 100);
  assert.equal(updateObstacles([{ x: 10, y: HEIGHT + 100, r: 5, speed: 100 }], 0.1).length, 0);
});

test('stepでスコアが増え、衝突でゲームオーバー', () => {
  let s = createState();
  s = step(s, 0, 0.016, () => 0.5);
  assert.ok(s.elapsed > 0);
  assert.equal(s.gameOver, false);
  const hit = { ...createState(), obstacles: [{ x: 240, y: 620, r: 10, speed: 0 }] };
  assert.equal(step(hit, 0, 0.016, () => 0.5).gameOver, true);
  const over = { ...hit, gameOver: true, elapsed: 5 };
  assert.equal(step(over, 0, 1).elapsed, 5);
});

test('スコア表示', () => {
  assert.equal(formatScore(12.345), '12.3');
});
