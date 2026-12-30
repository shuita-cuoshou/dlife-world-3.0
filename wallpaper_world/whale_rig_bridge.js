/* whale_rig_bridge.js
 * 把「别人人工绑好骨头的完整大肥鱼模型包」接入海面小屋壁纸世界。
 *
 * 只调用模型包自带的 figure.js / body.js / rig.js（WebGL 骨骼渲染 + 67 个动作词），
 * 不绑骨、不换皮、不生成动画；角色位置/日程/大模型表情由世界状态与 llm_action_map.json 驱动。
 */
import { createWhaleFigure } from '/whale-rig/figure.js';
import { createBody } from '/whale-rig/body.js';

const BASE = '/whale-rig/';
const VW = 1920, VH = 1080, FLOOR = 930, PET_H = 520;

async function boot() {
  const view = window.__view;
  const layer = document.getElementById('whale-layer');
  const canvas = document.getElementById('view');
  if (!view || !layer || !canvas) { console.warn('[whale-rig] 页面元素未就绪'); return; }

  const manifest = await (await fetch(BASE + 'figure.json', { cache: 'no-store' })).json();
  // 把模型包 figure.json 的 67 个 vocab 词原样交给 body 引擎
  const words = {};
  for (const v of manifest.vocab || []) {
    if (v.kind === 'expression') words[v.id] = { expression: { like: v.id, seconds: v.seconds || 0.9 } };
    else if (v.kind === 'motion') words[v.id] = { motion: { seconds: v.seconds || 1.0 } };
  }

  const stage = { floorY: FLOOR + 14, S: PET_H / 256 };
  const host = {
    root: layer,
    start: { x: 960, facing: 1 },
    bounds: () => ({ W: VW, H: VH, floorY: stage.floorY, S: stage.S }),
    emit: () => {},
    sound: () => {},
  };
  const figure = await createWhaleFigure(new URL(BASE, location.href));
  const body = createBody(host, { figure, words, roam: 'off', tune: { autonomy: false } });
  body.set({ roam: 'off', tune: { autonomy: false } });
  // viewBox 保证内部坐标恒为 1920×1080，与 canvas 的 CSS 缩放一致
  const svg = layer.querySelector('svg.kit');
  if (svg) {
    svg.setAttribute('viewBox', `0 0 ${VW} ${VH}`);
    svg.setAttribute('preserveAspectRatio', 'none');
  }

  function fitLayer() {
    layer.style.width = canvas.style.width;
    layer.style.height = canvas.style.height;
  }
  fitLayer();
  window.addEventListener('resize', fitLayer);

  // 骨骼层就绪后，world_core.js 只画地面阴影，角色本体交给这套 WebGL 骨骼
  window.WorldCore.setRigMode(true);

  let lastFrameMs = performance.now();
  let lastWord = null, lastRigAt = 0, lastTalk = false;
  let lastExpr = '', lastDirection = '', lastManner = '', lastVerdict = '';
  view._onFrame = function (now, st, cam) {
    const ms = performance.now();
    const dt = Math.min(0.05, Math.max(0.001, (ms - lastFrameMs) / 1000));
    lastFrameMs = ms;
    const pet = st.pet || {};
    const px = pet.x === undefined ? 1120 : pet.x;
    // 与 world_core.js 相同的相机投影，脚底落在 drawPet 的 FLOOR + 14
    const sx = VW / 2 + (px - cam.cx) * cam.zoom;
    const sy = VH / 2 + (FLOOR + 14 - cam.cy) * cam.zoom;
    stage.floorY = sy;
    stage.S = (PET_H * cam.zoom) / 256;
    body.resize();
    const rig = pet.rig || {};
    const facing = (rig.facing_override === -1 || rig.facing_override === 1)
      ? rig.facing_override : (pet.facing === -1 ? -1 : 1);
    body.place(sx, facing);

    // V3.1 意图 × 约束：动作词与表情分开下发（body.do 执行 motion 会清空 expr，故表情在动作之后叠加）
    const word = rig.word || 'neutral';
    const at = Number(rig.at) || 0;
    if (word !== lastWord || at !== lastRigAt) {
      const did = body.do(word);
      const face = rig.expression;
      const secs = Number(rig.expr_seconds) > 0 ? Number(rig.expr_seconds) : 2.8;
      if (face && face !== word && words[face]?.expression) {
        try { body.setExpr(face, secs); } catch (e) { console.warn('[whale-rig] setExpr skip', face, e); }
      }
      lastExpr = face || '';
      lastDirection = rig.direction || '';
      lastManner = rig.manner || '';
      lastVerdict = rig.verdict || '';
      if (did) { lastWord = word; lastRigAt = at; }
    }
    const talking = !!(st.bubble && st.bubble.text && now < (st.bubble.until || 0));
    if (talking !== lastTalk) { body.set({ listening: talking }); lastTalk = talking; }
    body.step(dt);
  };

  window.__whaleRig = {
    body, figure, manifest, words,
    do: (w) => body.do(w),
    status: () => ({ ready: true, word: lastWord, expression: lastExpr, direction: lastDirection,
                     manner: lastManner, verdict: lastVerdict, scheme: figure.scheme }),
  };
  console.info('[whale-rig] 手工绑骨模型已接入：', manifest.name?.zh, manifest.version, '词数', Object.keys(words).length);
}

boot().catch((e) => {
  console.error('[whale-rig] 接入失败，保持原帧动画：', e);
  window.WorldCore.setRigMode(false);
});
