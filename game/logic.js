// 描画に依存しない純粋なゲームロジック
export const WIDTH = 480;
export const HEIGHT = 640;
export const PLAYER_W = 40;
export const PLAYER_H = 20;
export const PLAYER_SPEED = 320; // px/sec

export function createPlayer() {
  return { x: (WIDTH - PLAYER_W) / 2, y: HEIGHT - PLAYER_H - 10, w: PLAYER_W, h: PLAYER_H };
}

export function clamp(v, min, max) {
  return Math.max(min, Math.min(max, v));
}

// dir: -1(左) / 0 / 1(右)
export function movePlayer(player, dir, dt) {
  const x = clamp(player.x + dir * PLAYER_SPEED * dt, 0, WIDTH - player.w);
  return { ...player, x };
}

// 矩形(player)と円(obstacle: {x,y,r}の中心座標)の当たり判定
export function collides(player, ob) {
  const cx = clamp(ob.x, player.x, player.x + player.w);
  const cy = clamp(ob.y, player.y, player.y + player.h);
  const dx = ob.x - cx;
  const dy = ob.y - cy;
  return dx * dx + dy * dy < ob.r * ob.r;
}

export function anyCollision(player, obstacles) {
  return obstacles.some((o) => collides(player, o));
}

// 経過秒数に応じた難易度
export function difficulty(elapsed) {
  return {
    speed: 150 + elapsed * 12, // 落下速度 px/sec
    spawnInterval: Math.max(0.15, 0.7 - elapsed * 0.015), // 秒
  };
}

// rng: 0以上1未満を返す関数
export function spawnObstacle(elapsed, rng = Math.random) {
  const r = 10 + Math.floor(rng() * 12);
  const speed = difficulty(elapsed).speed * (0.8 + rng() * 0.5);
  return { x: r + rng() * (WIDTH - 2 * r), y: -r, r, speed };
}

export function updateObstacles(obstacles, dt) {
  return obstacles
    .map((o) => ({ ...o, y: o.y + o.speed * dt }))
    .filter((o) => o.y - o.r <= HEIGHT);
}

export function formatScore(elapsed) {
  return elapsed.toFixed(1);
}

export function createState() {
  return { player: createPlayer(), obstacles: [], elapsed: 0, spawnTimer: 0, gameOver: false };
}

// 1フレーム更新。dtは大きすぎる値を丸める
export function step(state, dir, dt, rng = Math.random) {
  if (state.gameOver) return state;
  dt = Math.min(dt, 0.05);
  const elapsed = state.elapsed + dt;
  const player = movePlayer(state.player, dir, dt);
  let obstacles = updateObstacles(state.obstacles, dt);
  let spawnTimer = state.spawnTimer + dt;
  const interval = difficulty(elapsed).spawnInterval;
  while (spawnTimer >= interval) {
    spawnTimer -= interval;
    obstacles.push(spawnObstacle(elapsed, rng));
  }
  const gameOver = anyCollision(player, obstacles);
  return { player, obstacles, elapsed, spawnTimer, gameOver };
}
