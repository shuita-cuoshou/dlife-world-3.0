/* world_core.js —— 海面小屋：世界画面 + 摄像机（1920×1080 画布）
 *
 * 这个文件不生产状态，只做两件事：
 *   1) 把「世界状态」（world_sim.py 里她真实的生活状态）画出来；
 *   2) 提供一组真实机位（follow / wide / desk / window / bowl / sofa / shelf），
 *      摄像机平滑移动；镜头拍到哪，壁纸/观察窗就显示哪 —— 壁纸看到的永远是世界的“摄像画面”。
 *
 * 依赖：../数字生命_EP01/assets/pet/<clip>/f_###.png（大肥鱼帧动画）
 */
(function () {
  'use strict';

  const W = 3400, H = 1080, FLOOR = 930, VW = 1920, VH = 1080;
  const ZONES = { desk: 470, window: 1120, bowl: 1780, sofa: 2480, shelf: 3040 };
  const CAM_NAMES = ['follow', 'wide', 'desk', 'window', 'bowl', 'sofa', 'shelf'];
  const PET_H = 520;
  const PET_DIR = '/dlife-assets/pet/';  // world_server 的只读别名 → ../数字生命_EP01/assets/pet
  const PET_FRAMES = { idle_breath: 96, look_around: 96, pat_happy: 96, pat_wave: 96, startle: 72, think: 72,
                       work: 72, eat_rice: 84, sleep_loop: 96, done: 60, spin: 60, dance: 72, bubble: 72 };
  const CLIP_ALIAS = { walk: 'look_around' };
  const CY = 540;
  // 人工绑骨模型接入模式：开启后角色本体由 SVG/WebGL 骨骼层绘制，这里只保留地面投影
  let RIG_MODE = false;

  // ------------------------------------------------------------------ 工具
  const clamp = (v, a, b) => Math.max(a === undefined ? 0 : a, Math.min(b === undefined ? 1 : b, v));
  const easeOut = (x) => { x = clamp(x); return 1 - Math.pow(1 - x, 3); };
  const backout = (x) => { x = clamp(x); const c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2); };
  const hash = (n) => { const s = Math.sin(n * 127.1) * 43758.5453; return s - Math.floor(s); };

  function rr(ctx, x, y, w, h, r) {
    r = Math.min(r === undefined ? 12 : r, Math.abs(w) / 2, Math.abs(h) / 2);
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }
  function ell(ctx, x, y, rx, ry, fill, stroke, lw) {
    ctx.beginPath(); ctx.ellipse(x, y, rx, ry, 0, 0, Math.PI * 2);
    if (fill) { ctx.fillStyle = fill; ctx.fill(); }
    if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw || 3; ctx.stroke(); }
  }
  function line(ctx, x1, y1, x2, y2, color, lw) {
    ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2);
    ctx.strokeStyle = color; ctx.lineWidth = lw || 2; ctx.stroke();
  }
  function txt(ctx, s, x, y, font, fill, align) {
    ctx.font = font; ctx.fillStyle = fill; ctx.textAlign = align || 'left'; ctx.textBaseline = 'alphabetic';
    ctx.fillText(s, x, y);
  }

  // ------------------------------------------------------------------ 帧图缓存（按 clip 懒加载，最多保留 3 个 clip）
  const clipCache = {};
  const clipLoadedOnce = {};
  function ensureClip(clip) {
    const dir = CLIP_ALIAS[clip] || clip;
    if (clipCache[dir]) return clipCache[dir];
    const n = PET_FRAMES[dir] || 0;
    const arr = new Array(n);
    for (let i = 0; i < n; i++) {
      const im = new Image();
      im.src = PET_DIR + dir + '/f_' + String(i + 1).padStart(3, '0') + '.png';
      arr[i] = im;
    }
    clipCache[dir] = arr;
    clipLoadedOnce[dir] = true;
    const keys = Object.keys(clipCache);
    if (keys.length > 3) {
      // 保留当前 clip 与最近 2 个
      for (const k of keys.slice(0, keys.length - 3)) delete clipCache[k];
    }
    return arr;
  }
  function pickFrame(clip, idx) {
    const arr = ensureClip(clip);
    const n = arr.length; if (!n) return null;
    idx = ((idx % n) + n) % n;
    for (let d = 0; d < n; d++) {
      const a = arr[(idx + d) % n];
      if (a && a.complete && a.naturalWidth) return a;
      const b = arr[(idx - d + n) % n];
      if (b && b.complete && b.naturalWidth) return b;
    }
    return null;
  }

  // ------------------------------------------------------------------ 天空 / 窗外
  function skyInfo(clockMin, weather) {
    const h = clockMin / 60;
    let p;
    if (h >= 6.2 && h < 17.0) p = 'day';
    else if (h >= 17.0 && h < 19.4) p = 'dusk';
    else if (h >= 5.0 && h < 6.2) p = 'dawn';
    else p = 'night';
    const P = {
      day:   { top: '#7cc6e8', mid: '#a9def4', low: '#e2f4fb', sea1: '#2f86b5', sea2: '#57a9c9', sun: '#fff3c2', sunGlow: 'rgba(255,240,180,.55)' },
      dusk:  { top: '#e9816a', mid: '#f7a979', low: '#fbd79a', sea1: '#9c5a68', sea2: '#d0855f', sun: '#ffe0a0', sunGlow: 'rgba(255,200,120,.6)' },
      dawn:  { top: '#5d6fa9', mid: '#a58bb4', low: '#f8b98a', sea1: '#3d5b88', sea2: '#7b82ab', sun: '#ffe1ad', sunGlow: 'rgba(255,205,150,.5)' },
      night: { top: '#07142b', mid: '#0d2240', low: '#17355a', sea1: '#0f2c4a', sea2: '#1d4669', sun: '#f5f0d8', sunGlow: 'rgba(220,230,255,.35)' },
    }[p];
    P.phase = p; P.hour = h; P.weather = weather || 'clear';
    return P;
  }

  function drawWindow(ctx, cx, cy, r, t, state) {
    const sk = skyInfo(state.clock_min || 720, state.weather);
    const hour = sk.hour;
    ctx.save();
    ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.clip();
    // 天空
    let g = ctx.createLinearGradient(0, cy - r, 0, cy + 26);
    g.addColorStop(0, sk.top); g.addColorStop(.55, sk.mid); g.addColorStop(1, sk.low);
    ctx.fillStyle = g; ctx.fillRect(cx - r, cy - r, r * 2, r + 26 + 4);
    // 星星（夜）
    if (sk.phase === 'night' || sk.phase === 'dawn') {
      const alpha = sk.phase === 'night' ? 1 : 0.45;
      for (let i = 0; i < 34; i++) {
        const sx = cx - r + hash(i * 3.1 + 7) * r * 2, sy = cy - r + hash(i * 5.7 + 2) * r * 1.15;
        const tw = 0.45 + 0.55 * Math.abs(Math.sin(t * (0.8 + hash(i) * 1.2) + i));
        ell(ctx, sx, sy, 1.6 + hash(i * 2) * 1.4, 1.6 + hash(i * 2) * 1.4, 'rgba(255,246,220,' + (0.75 * tw * alpha).toFixed(2) + ')');
      }
    }
    // 太阳 / 月亮
    if (sk.phase === 'night') {
      // 月亮（带一点月牙）
      ell(ctx, cx + 62, cy - 78, 46, 46, sk.sun);
      ctx.save(); ctx.beginPath(); ctx.arc(cx + 62, cy - 78, 56, 0, Math.PI * 2); ctx.clip();
      ell(ctx, cx + 82, cy - 90, 38, 38, sk.top);
      ctx.restore();
      // 柔光
      const mg = ctx.createRadialGradient(cx + 62, cy - 78, 20, cx + 62, cy - 78, 120);
      mg.addColorStop(0, 'rgba(240,235,200,.18)'); mg.addColorStop(1, 'rgba(240,235,200,0)');
      ctx.fillStyle = mg; ctx.fillRect(cx - r, cy - r, r * 2, r * 2);
    } else {
      const frac = sk.phase === 'dusk' ? 0.55 : (sk.phase === 'dawn' ? 0.3 : clamp((hour - 6) / 12));
      const sx = cx - 120 + 240 * frac;
      const sy = cy - 28 - Math.sin(Math.PI * frac) * 95;
      const sg = ctx.createRadialGradient(sx, sy, 8, sx, sy, 95);
      sg.addColorStop(0, sk.sunGlow); sg.addColorStop(1, 'rgba(255,220,150,0)');
      ctx.fillStyle = sg; ctx.fillRect(cx - r, cy - r, r * 2, r * 2);
      ell(ctx, sx, sy, 30, 30, sk.sun);
    }
    // 云（阴天/雨天多些）
    const clouds = sk.weather === 'clear' ? 2 : 4;
    for (let i = 0; i < clouds; i++) {
      const cxp = cx - r + ((hash(i * 4.3) * r * 2 + t * (4 + i * 2)) % (r * 2 + 120)) - 60;
      const cyp = cy - r * 0.55 + i * 34;
      ctx.fillStyle = sk.phase === 'night' ? 'rgba(150,170,200,.20)' : 'rgba(255,255,255,.42)';
      ctx.beginPath(); ctx.ellipse(cxp, cyp, 46, 13, 0, 0, Math.PI * 2); ctx.ellipse(cxp + 28, cyp - 7, 30, 12, 0, 0, Math.PI * 2); ctx.fill();
    }
    // 海面
    const hz = cy + 28;
    g = ctx.createLinearGradient(0, hz, 0, cy + r);
    g.addColorStop(0, sk.sea2); g.addColorStop(1, sk.sea1);
    ctx.fillStyle = g; ctx.fillRect(cx - r, hz, r * 2, r - 28 + 10);
    // 海浪纹
    for (let k = 0; k < 4; k++) {
      ctx.beginPath();
      for (let x = cx - r; x <= cx + r; x += 8) {
        const y = hz + 18 + k * 26 + Math.sin(x * 0.055 + t * (0.9 + k * 0.25) + k * 1.7) * (3 + k);
        if (x === cx - r) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = 'rgba(255,255,255,' + (0.20 - k * 0.03).toFixed(2) + ')'; ctx.lineWidth = 3; ctx.stroke();
    }
    // 太阳/月亮倒影
    if (sk.phase !== 'night') {
      const fx = cx - 40 + Math.sin(t * 0.6) * 14;
      for (let k = 0; k < 3; k++) line(ctx, fx - 26 + k * 8, hz + 16 + k * 18, fx + 26 - k * 8, hz + 16 + k * 18, 'rgba(255,235,180,.25)', 4);
    }
    // 雨
    if (sk.weather === 'rain') {
      ctx.fillStyle = 'rgba(20,36,56,.30)'; ctx.fillRect(cx - r, cy - r, r * 2, r * 2);
      for (let i = 0; i < 30; i++) {
        const rx = cx - r + hash(i * 9.1) * r * 2;
        const ry = cy - r + ((hash(i * 2.7) * (r * 2) + t * 420) % (r * 2));
        line(ctx, rx, ry, rx - 9, ry + 26, 'rgba(200,225,255,.42)', 2.4);
      }
    }
    ctx.restore();

    // 窗框
    ctx.beginPath(); ctx.arc(cx, cy, r + 12, 0, Math.PI * 2); ctx.strokeStyle = '#b5864f'; ctx.lineWidth = 30; ctx.stroke();
    ctx.beginPath(); ctx.arc(cx, cy, r + 28, 0, Math.PI * 2); ctx.strokeStyle = '#8a623a'; ctx.lineWidth = 6; ctx.stroke();
    ctx.beginPath(); ctx.arc(cx, cy, r - 3, 0, Math.PI * 2); ctx.strokeStyle = '#f0cf98'; ctx.lineWidth = 5; ctx.stroke();
    for (let i = 0; i < 8; i++) {
      const a = i * Math.PI / 4 + 0.39;
      ell(ctx, cx + Math.cos(a) * (r + 12), cy + Math.sin(a) * (r + 12), 5, 5, '#e7c288');
    }
    // 窗台 + 窗帘
    rr(ctx, cx - 236, cy + r - 6, 472, 28, 12); ctx.fillStyle = '#9b7047'; ctx.fill();
    rr(ctx, cx - 236, cy + r - 6, 472, 10, 6); ctx.fillStyle = 'rgba(255,255,255,.14)'; ctx.fill();
    // 左侧窗帘
    ctx.beginPath(); ctx.moveTo(cx - r - 122, cy - r - 20); ctx.quadraticCurveTo(cx - r - 42, cy - 20, cx - r - 118, cy + r + 180);
    ctx.quadraticCurveTo(cx - r - 180, cy + 60, cx - r - 172, cy - r - 20); ctx.closePath();
    ctx.fillStyle = '#39637f'; ctx.fill();
    ctx.strokeStyle = 'rgba(0,0,0,.16)'; ctx.lineWidth = 4;
    for (let i = 0; i < 3; i++) { ctx.beginPath(); ctx.moveTo(cx - r - 152 + i * 14, cy - r - 10); ctx.quadraticCurveTo(cx - r - 122 + i * 8, cy + 30, cx - r - 150 + i * 10, cy + r + 150); ctx.stroke(); }
    // 右侧窗帘
    ctx.beginPath(); ctx.moveTo(cx + r + 122, cy - r - 20); ctx.quadraticCurveTo(cx + r + 42, cy - 20, cx + r + 118, cy + r + 180);
    ctx.quadraticCurveTo(cx + r + 180, cy + 60, cx + r + 172, cy - r - 20); ctx.closePath();
    ctx.fillStyle = '#39637f'; ctx.fill();
    for (let i = 0; i < 3; i++) { ctx.beginPath(); ctx.moveTo(cx + r + 152 - i * 14, cy - r - 10); ctx.quadraticCurveTo(cx + r + 122 - i * 8, cy + 30, cx + r + 150 - i * 10, cy + r + 150); ctx.stroke(); }
    // 飘窗坐垫
    ell(ctx, cx, cy + r + 156, 205, 58, '#e3ab5a');
    ctx.save(); ctx.beginPath(); ctx.ellipse(cx, cy + r + 156, 205, 58, 0, 0, Math.PI * 2); ctx.clip();
    for (let i = -6; i <= 6; i++) line(ctx, cx + i * 46 - 14, cy + r + 90, cx + i * 46 + 14, cy + r + 230, 'rgba(160,110,50,.35)', 8);
    ctx.restore();
    ell(ctx, cx, cy + r + 156, 205, 58, null, 'rgba(255,255,255,.20)', 4);
    // 抱枕
    ctx.save(); ctx.translate(cx - 142, cy + r + 124); ctx.rotate(-0.22);
    rr(ctx, -58, -42, 116, 84, 28); ctx.fillStyle = '#5aa39c'; ctx.fill();
    rr(ctx, -58, -42, 116, 84, 28); ctx.strokeStyle = 'rgba(255,255,255,.25)'; ctx.lineWidth = 4; ctx.stroke();
    ell(ctx, 0, 0, 5, 5, 'rgba(255,255,255,.4)');
    ctx.restore();
  }

  // ------------------------------------------------------------------ 静态布景
  function drawBackWall(ctx, t, state) {
    // 墙（足够大，wide 机位也看不到边）
    let g = ctx.createLinearGradient(0, -800, 0, FLOOR);
    g.addColorStop(0, '#101f30'); g.addColorStop(.55, '#1a2f44'); g.addColorStop(1, '#213a52');
    ctx.fillStyle = g; ctx.fillRect(-200, -900, W + 400, FLOOR + 900);
    // 墙板缝
    for (let y = -740; y < 760; y += 140) line(ctx, -100, y, W + 100, y, 'rgba(255,255,255,.03)', 2);
    for (let x = 40; x < W; x += 460) line(ctx, x, -700, x, 760, 'rgba(0,0,0,.06)', 2);
    // 护墙板
    ctx.fillStyle = '#1b3246'; ctx.fillRect(-100, 790, W + 200, FLOOR - 790 - 14);
    ctx.fillStyle = '#2a4862'; ctx.fillRect(-100, 780, W + 200, 12);
    for (let x = 0; x < W; x += 112) line(ctx, x, 794, x, FLOOR - 16, 'rgba(0,0,0,.18)', 3);
    // 踢脚线
    ctx.fillStyle = '#0c1926'; ctx.fillRect(-100, FLOOR - 14, W + 200, 16);

    // 地板
    g = ctx.createLinearGradient(0, FLOOR, 0, 2300);
    g.addColorStop(0, '#5b4030'); g.addColorStop(.5, '#493226'); g.addColorStop(1, '#2f2118');
    ctx.fillStyle = g; ctx.fillRect(-200, FLOOR, W + 400, 1600);
    for (let row = 0; row < 16; row++) {
      const y = FLOOR + row * 68;
      line(ctx, -100, y, W + 100, y, 'rgba(0,0,0,.20)', 3);
      for (let x = (row % 2 ? 120 : 0); x < W; x += 340) line(ctx, x, y, x, y + 68, 'rgba(0,0,0,.14)', 2);
    }
    // 地毯
    ctx.save();
    ell(ctx, 1860, 1000, 1310, 104, 'rgba(104,58,48,.90)');
    ell(ctx, 1860, 1000, 1310, 104, null, 'rgba(0,0,0,.25)', 6);
    ctx.setLineDash([22, 18]);
    ell(ctx, 1860, 1000, 1180, 78, null, 'rgba(240,200,150,.34)', 5);
    ctx.setLineDash([]);
    ell(ctx, 1860, 1000, 1010, 54, null, 'rgba(240,200,150,.20)', 4);
    ctx.restore();

    // 串灯
    const xs = [80, 560, 1040, 1520, 2000, 2480, 2960, 3320];
    const night = state.clock_min >= 17 * 60 || state.clock_min < 6 * 60 + 20;
    const bulbA = night ? 0.95 : 0.55;
    for (let s = 0; s < xs.length - 1; s++) {
      const x0 = xs[s], x1 = xs[s + 1], y0 = 110, y1 = 110;
      ctx.beginPath(); ctx.moveTo(x0, y0); ctx.quadraticCurveTo((x0 + x1) / 2, 176, x1, y1);
      ctx.strokeStyle = 'rgba(8,14,22,.9)'; ctx.lineWidth = 4; ctx.stroke();
      const n = 4;
      for (let k = 1; k <= n; k++) {
        const u = k / (n + 1);
        const bx = (1 - u) * (1 - u) * x0 + 2 * (1 - u) * u * ((x0 + x1) / 2) + u * u * x1;
        const by = (1 - u) * (1 - u) * y0 + 2 * (1 - u) * u * 176 + u * u * y1;
        const flick = 0.88 + 0.12 * Math.sin(t * 2.1 + s * 1.7 + k);
        const gr = ctx.createRadialGradient(bx, by + 10, 2, bx, by + 10, 36);
        gr.addColorStop(0, 'rgba(255,210,130,' + (0.42 * bulbA * flick).toFixed(2) + ')');
        gr.addColorStop(1, 'rgba(255,210,130,0)');
        ctx.fillStyle = gr; ctx.beginPath(); ctx.arc(bx, by + 10, 36, 0, Math.PI * 2); ctx.fill();
        ell(ctx, bx, by + 9, 7.5, 9.5, 'rgba(255,228,165,' + (0.9 * bulbA + 0.1).toFixed(2) + ')');
        rr(ctx, bx - 4, by - 2, 8, 6, 2); ctx.fillStyle = '#2b3642'; ctx.fill();
      }
    }
  }

  function drawWallDecor(ctx, t, state) {
    // 挂钟
    const cx = 1960, cy = 262, r = 74;
    ell(ctx, cx, cy, r + 14, r + 14, '#8d643d');
    ell(ctx, cx, cy, r + 4, r + 4, '#c2935c');
    ell(ctx, cx, cy, r - 4, r - 4, '#f2e8d3');
    for (let i = 0; i < 12; i++) {
      const a = i * Math.PI / 6;
      const r1 = r - (i % 3 === 0 ? 22 : 14), r2 = r - 8;
      line(ctx, cx + Math.cos(a) * r1, cy + Math.sin(a) * r1, cx + Math.cos(a) * r2, cy + Math.sin(a) * r2, '#3b4350', i % 3 === 0 ? 5 : 2.5);
    }
    const cm = state.clock_min || 0;
    const ah = (cm / 60 % 12) / 12 * Math.PI * 2 - Math.PI / 2;
    const am = (cm % 60) / 60 * Math.PI * 2 - Math.PI / 2;
    line(ctx, cx, cy, cx + Math.cos(ah) * 34, cy + Math.sin(ah) * 34, '#222a35', 8);
    line(ctx, cx, cy, cx + Math.cos(am) * 52, cy + Math.sin(am) * 52, '#222a35', 5);
    ell(ctx, cx, cy, 6, 6, '#c96f4a');
    ctx.beginPath(); ctx.arc(cx, cy, r - 6, Math.PI * 1.08, Math.PI * 1.42); ctx.strokeStyle = 'rgba(255,255,255,.55)'; ctx.lineWidth = 5; ctx.stroke();

    // 两幅小画
    function frame(x, y, w, h, rot, drawFn) {
      ctx.save(); ctx.translate(x + w / 2, y + h / 2); ctx.rotate(rot);
      rr(ctx, -w / 2 - 8, -h / 2 - 8, w + 16, h + 16, 8); ctx.fillStyle = '#7c5639'; ctx.fill();
      rr(ctx, -w / 2, -h / 2, w, h, 4); ctx.fillStyle = '#f1e7d2'; ctx.fill();
      ctx.beginPath(); rr(ctx, -w / 2 + 10, -h / 2 + 10, w - 20, h - 20, 2); ctx.clip();
      drawFn(w, h); ctx.restore();
    }
    frame(590, 250, 150, 116, -0.03, (w, h) => {
      const g = ctx.createLinearGradient(0, -h / 2, 0, h / 2); g.addColorStop(0, '#f4b06a'); g.addColorStop(1, '#e4735c');
      ctx.fillStyle = g; ctx.fillRect(-w / 2, -h / 2, w, h);
      ell(ctx, 14, -8, 24, 24, '#fff0c0');
      ctx.fillStyle = '#2e6f8c'; ctx.beginPath(); ctx.moveTo(-w / 2, 12); ctx.quadraticCurveTo(0, 2, w / 2, 16); ctx.lineTo(w / 2, h / 2); ctx.lineTo(-w / 2, h / 2); ctx.fill();
    });
    frame(2280, 246, 150, 116, 0.03, (w, h) => {
      ctx.fillStyle = '#22405a'; ctx.fillRect(-w / 2, -h / 2, w, h);
      ctx.fillStyle = '#5aa39c'; ctx.beginPath(); ctx.moveTo(0, 26); ctx.quadraticCurveTo(-42, 0, -25, -26); ctx.quadraticCurveTo(0, -4, 25, -26); ctx.quadraticCurveTo(42, 0, 0, 26); ctx.fill();
      ell(ctx, 0, -4, 4, 4, '#fff');
    });

    // 书桌上方小搁板
    rr(ctx, 200, 500, 300, 14, 6); ctx.fillStyle = '#7c583e'; ctx.fill();
    rr(ctx, 232, 462, 22, 40, 3); ctx.fillStyle = '#c96b4e'; ctx.fill();
    rr(ctx, 258, 470, 18, 32, 3); ctx.fillStyle = '#d9a441'; ctx.fill();
    rr(ctx, 280, 458, 20, 44, 3); ctx.fillStyle = '#5b8fa8'; ctx.fill();
    rr(ctx, 420, 466, 52, 34, 6); ctx.fillStyle = '#e9dcc4'; ctx.fill();
    ell(ctx, 446, 462, 22, 12, '#4f9072'); ell(ctx, 434, 450, 12, 9, '#5fa886'); ell(ctx, 458, 452, 11, 9, '#3f7d63');
  }

  function drawDesk(ctx, t, state) {
    const x = ZONES.desk;
    ell(ctx, x, FLOOR + 6, 300, 20, 'rgba(0,0,0,.30)');
    // 腿
    rr(ctx, x - 255, 738, 22, 194, 4); ctx.fillStyle = '#6a4a35'; ctx.fill();
    rr(ctx, x + 233, 738, 22, 194, 4); ctx.fillStyle = '#6a4a35'; ctx.fill();
    // 桌面
    rr(ctx, x - 278, 712, 556, 28, 10); ctx.fillStyle = '#986d4d'; ctx.fill();
    rr(ctx, x - 278, 712, 556, 9, 5); ctx.fillStyle = 'rgba(255,255,255,.13)'; ctx.fill();
    // 抽屉
    rr(ctx, x + 64, 740, 168, 88, 8); ctx.fillStyle = '#7c583e'; ctx.fill();
    rr(ctx, x + 64, 740, 168, 10, 5); ctx.fillStyle = 'rgba(255,255,255,.08)'; ctx.fill();
    ell(ctx, x + 148, 786, 7, 7, '#d9b57e');
    // 书堆
    rr(ctx, x - 252, 688, 122, 14, 4); ctx.fillStyle = '#c96b4e'; ctx.fill();
    rr(ctx, x - 246, 676, 110, 13, 4); ctx.fillStyle = '#d9a441'; ctx.fill();
    rr(ctx, x - 238, 665, 96, 12, 4); ctx.fillStyle = '#5b8fa8'; ctx.fill();
    // 笔记本
    rr(ctx, x - 104, 690, 196, 14, 6); ctx.fillStyle = '#ced6df'; ctx.fill();
    rr(ctx, x - 112, 698, 212, 8, 4); ctx.fillStyle = 'rgba(0,0,0,.20)'; ctx.fill();
    rr(ctx, x - 96, 614, 176, 82, 8); ctx.fillStyle = '#0f1a25'; ctx.fill();
    rr(ctx, x - 96, 614, 176, 82, 8); ctx.strokeStyle = '#96a4b3'; ctx.lineWidth = 4; ctx.stroke();
    const working = state.pet && (state.pet.act === 'work' || state.pet.act === 'interact');
    const glow = working ? 0.85 : 0.35;
    const lg = ctx.createLinearGradient(x - 84, 626, x + 60, 680); lg.addColorStop(0, 'rgba(45,212,191,' + glow + ')'); lg.addColorStop(1, 'rgba(56,189,248,' + (glow * 0.6) + ')');
    rr(ctx, x - 82, 628, 74 + (working ? 26 * Math.abs(Math.sin(t * 2.2)) : 0), 6, 3); ctx.fillStyle = lg; ctx.fill();
    rr(ctx, x - 82, 644, 104, 6, 3); ctx.fillStyle = 'rgba(125,211,252,' + (glow * 0.8) + ')'; ctx.fill();
    rr(ctx, x - 82, 660, 58, 6, 3); ctx.fillStyle = 'rgba(94,234,212,' + (glow * 0.7) + ')'; ctx.fill();
    rr(ctx, x - 82, 676, 80, 6, 3); ctx.fillStyle = 'rgba(148,163,184,' + (glow * 0.6) + ')'; ctx.fill();
    // 杯子
    rr(ctx, x + 92, 670, 46, 40, 8); ctx.fillStyle = '#ece3d3'; ctx.fill();
    ctx.beginPath(); ctx.arc(x + 142, 690, 14, -Math.PI / 2, Math.PI / 2); ctx.strokeStyle = '#ece3d3'; ctx.lineWidth = 7; ctx.stroke();
    ell(ctx, x + 115, 671, 21, 6, '#7a583f');
    // 台灯
    ell(ctx, x + 186, 710, 46, 10, '#3a2a20');
    rr(ctx, x + 181, 598, 9, 112, 4); ctx.fillStyle = '#b98a5b'; ctx.fill();
    if (state.objects && state.objects.lamp_on) {
      const lg2 = ctx.createRadialGradient(x + 186, 606, 10, x + 186, 606, 330);
      lg2.addColorStop(0, 'rgba(255,206,120,.34)'); lg2.addColorStop(.5, 'rgba(255,196,110,.12)'); lg2.addColorStop(1, 'rgba(255,196,110,0)');
      ctx.fillStyle = lg2; ctx.beginPath(); ctx.arc(x + 186, 606, 330, 0, Math.PI * 2); ctx.fill();
    }
    ctx.beginPath(); ctx.moveTo(x + 128, 604); ctx.lineTo(x + 244, 604); ctx.lineTo(x + 214, 548); ctx.lineTo(x + 158, 548); ctx.closePath();
    ctx.fillStyle = '#e2a64f'; ctx.fill();
    ctx.beginPath(); ctx.moveTo(x + 128, 604); ctx.lineTo(x + 244, 604); ctx.lineTo(x + 238, 592); ctx.lineTo(x + 134, 592); ctx.closePath();
    ctx.fillStyle = 'rgba(255,240,200,.35)'; ctx.fill();
    if (state.objects && state.objects.lamp_on) ell(ctx, x + 186, 604, 46, 10, 'rgba(255,238,190,.55)');
  }

  function drawBowl(ctx, t, state) {
    const x = ZONES.bowl;
    ell(ctx, x, 950, 196, 46, 'rgba(54,132,124,.90)');
    ctx.save(); ctx.setLineDash([16, 12]); ell(ctx, x, 950, 166, 34, null, 'rgba(255,255,255,.28)', 4); ctx.restore();
    ell(ctx, x, FLOOR + 8, 96, 14, 'rgba(0,0,0,.28)');
    // 碗身（半椭圆）
    ctx.beginPath(); ctx.ellipse(x, 900, 86, 68, 0, 0, Math.PI); ctx.closePath();
    ctx.fillStyle = '#f3f6f9'; ctx.fill();
    ctx.strokeStyle = '#c3cfda'; ctx.lineWidth = 4; ctx.stroke();
    // 蓝纹
    ctx.beginPath(); ctx.ellipse(x, 900, 72, 55, 0, 0.18, Math.PI - 0.18); ctx.strokeStyle = '#2f6f9e'; ctx.lineWidth = 8; ctx.stroke();
    // 米饭
    const full = !!(state.objects && state.objects.bowl_full);
    if (full) {
      ctx.fillStyle = '#fdfcf6';
      ell(ctx, x, 886, 78, 34, '#fdfcf6');
      ell(ctx, x - 34, 878, 30, 24, '#fdfcf6'); ell(ctx, x + 6, 868, 34, 28, '#fdfcf6'); ell(ctx, x + 44, 880, 26, 22, '#fdfcf6');
      ctx.strokeStyle = 'rgba(180,170,150,.35)'; ctx.lineWidth = 3;
      for (let i = 0; i < 12; i++) {
        const px = x - 56 + hash(i * 3.3) * 112, py = 858 + hash(i * 7.7) * 34;
        ell(ctx, px, py, 3, 2, 'rgba(210,200,180,.6)');
      }
    } else {
      ell(ctx, x, 899, 76, 13, '#a9b8c6');
    }
    // 碗沿
    ctx.beginPath(); ctx.ellipse(x, 900, 86, 17, 0, 0, Math.PI * 2); ctx.strokeStyle = '#b9c7d3'; ctx.lineWidth = 5; ctx.stroke();
    // 小木牌
    ctx.save(); ctx.translate(x + 150, 902); ctx.rotate(-0.12);
    rr(ctx, -36, -22, 72, 44, 8); ctx.fillStyle = '#ead9b9'; ctx.fill();
    rr(ctx, -36, -22, 72, 44, 8); ctx.strokeStyle = '#b9986a'; ctx.lineWidth = 3; ctx.stroke();
    txt(ctx, '白饭', 0, 9, '700 24px "Microsoft YaHei", sans-serif', '#5a3c27', 'center');
    ctx.restore();
    // 空碗提示小字
    if (!full) txt(ctx, '饭盆空了', x - 150, 860, '600 20px "Microsoft YaHei", sans-serif', 'rgba(255,220,170,.55)', 'right');
  }

  function drawSofa(ctx, t, state) {
    const cx = ZONES.sofa;
    ell(ctx, cx, 946, 250, 22, 'rgba(0,0,0,.30)');
    // 懒人沙发
    rr(ctx, cx - 190, 684, 380, 190, 92); ctx.fillStyle = '#c98c3f'; ctx.fill();
    rr(ctx, cx - 226, 782, 452, 164, 76); ctx.fillStyle = '#d79b4b'; ctx.fill();
    rr(ctx, cx - 200, 794, 400, 122, 58); ctx.fillStyle = '#e2ab59'; ctx.fill();
    rr(ctx, cx - 160, 702, 300, 120, 60); ctx.fillStyle = 'rgba(255,255,255,.07)'; ctx.fill();
    // 毯子
    ctx.save(); ctx.translate(cx - 152, 846); ctx.rotate(0.06);
    rr(ctx, -74, -64, 148, 136, 22); ctx.fillStyle = '#5aa39c'; ctx.fill();
    for (let i = 0; i < 4; i++) line(ctx, -64 + i * 36, -64, -64 + i * 36, 72, 'rgba(255,255,255,.16)', 5);
    for (let i = 0; i < 6; i++) line(ctx, -74 + i * 26, 70, -74 + i * 26, 88, 'rgba(220,240,235,.65)', 4);
    ctx.restore();
    // 唱片机
    const gx = cx + 300;
    ell(ctx, gx, 940, 92, 14, 'rgba(0,0,0,.28)');
    rr(ctx, gx - 68, 768, 136, 166, 10); ctx.fillStyle = '#7b5639'; ctx.fill();
    rr(ctx, gx - 54, 798, 108, 72, 8); ctx.fillStyle = '#684830'; ctx.fill();
    ell(ctx, gx, 806, 5, 5, '#d9b57e');
    rr(ctx, gx - 60, 768, 120, 12, 6); ctx.fillStyle = 'rgba(255,255,255,.10)'; ctx.fill();
    // 唱盘
    ell(ctx, gx - 8, 754, 42, 12, '#1b1b1e');
    ell(ctx, gx - 8, 754, 42, 12, null, '#4a4a4f', 2);
    ell(ctx, gx - 8, 754, 13, 4, '#e7b14b');
    if (state.objects && state.objects.record_playing) line(ctx, gx - 8, 754, gx + 20, 742, '#d8d8d8', 4);
    // 喇叭
    ctx.beginPath(); ctx.moveTo(gx - 12, 746); ctx.quadraticCurveTo(gx + 6, 690, gx + 58, 664); ctx.lineTo(gx + 94, 700);
    ctx.quadraticCurveTo(gx + 46, 718, gx + 12, 756); ctx.closePath();
    const hg = ctx.createLinearGradient(gx, 650, gx + 100, 760); hg.addColorStop(0, '#f0c977'); hg.addColorStop(1, '#9c6f2d');
    ctx.fillStyle = hg; ctx.fill();
    ctx.save(); ctx.translate(gx + 78, 682); ctx.rotate(-0.62); ell(ctx, 0, 0, 18, 38, '#7e5722'); ell(ctx, 0, 0, 18, 38, null, '#f2d390', 5); ctx.restore();
    // 音符
    if (state.objects && state.objects.record_playing) {
      for (let i = 0; i < 3; i++) {
        const p = ((t * 0.55 + i * 0.33) % 1);
        const nx = gx + 46 + i * 24 + Math.sin(t * 2 + i) * 10, ny = 636 - p * 110;
        ctx.globalAlpha = Math.sin(Math.PI * p) * 0.9;
        txt(ctx, i % 2 ? '♫' : '♪', nx, ny, '700 30px "Microsoft YaHei", sans-serif', '#ffe2a6', 'center');
      }
      ctx.globalAlpha = 1;
    }
  }

  function drawShelf(ctx, t, state) {
    const x = ZONES.shelf;
    ell(ctx, x, FLOOR + 8, 230, 16, 'rgba(0,0,0,.28)');
    rr(ctx, x - 214, 296, 428, 634, 10); ctx.fillStyle = '#6c4a33'; ctx.fill();
    rr(ctx, x - 190, 320, 380, 594, 6); ctx.fillStyle = '#182832'; ctx.fill();
    const shelfY = [470, 610, 750, 858];
    const colors = ['#c96b4e', '#5b8fa8', '#d9a441', '#6d8f6a', '#8e6fa8', '#dcd2c2', '#b5524a', '#3f7f8c', '#c98e5a', '#7d9a6b'];
    shelfY.forEach((sy, r) => {
      let bx = x - 180;
      const rows = r === 3 ? 9 : 11;
      for (let i = 0; i < rows; i++) {
        const bw = 16 + hash(r * 11 + i * 3.7) * 16;
        const bh = 78 + hash(r * 7 + i * 5.1) * 42 - (r === 3 ? 30 : 0);
        if (bx + bw > x + 180) break;
        rr(ctx, bx, sy - bh, bw, bh, 3); ctx.fillStyle = colors[(i * 3 + r * 2) % colors.length]; ctx.fill();
        rr(ctx, bx + 3, sy - bh + 10, bw - 6, 4, 2); ctx.fillStyle = 'rgba(255,255,255,.22)'; ctx.fill();
        bx += bw + 3;
      }
      rr(ctx, x - 196, sy, 392, 14, 4); ctx.fillStyle = '#7f5a3d'; ctx.fill();
      rr(ctx, x - 196, sy, 392, 5, 2); ctx.fillStyle = 'rgba(255,255,255,.10)'; ctx.fill();
    });
    // 顶上小物件
    rr(ctx, x - 130, 262, 54, 34, 8); ctx.fillStyle = '#d8c7a8'; ctx.fill();
    ell(ctx, x - 103, 256, 24, 13, '#4f9072'); ell(ctx, x - 116, 242, 13, 10, '#5fa886'); ell(ctx, x - 90, 244, 12, 10, '#3f7d63');
    rr(ctx, x + 30, 262, 112, 36, 6); ctx.fillStyle = '#e8dcc4'; ctx.fill();
    txt(ctx, '成长日记', x + 86, 288, '700 22px "Microsoft YaHei", sans-serif', '#5b3e2a', 'center');
    // 一侧小盆栽
    const px = 3300;
    ctx.beginPath(); ctx.moveTo(px - 40, 880); ctx.lineTo(px + 40, 880); ctx.lineTo(px + 28, 934); ctx.lineTo(px - 28, 934); ctx.closePath(); ctx.fillStyle = '#b8603f'; ctx.fill();
    rr(ctx, px - 46, 870, 92, 18, 6); ctx.fillStyle = '#c96f4a'; ctx.fill();
    for (let i = 0; i < 5; i++) {
      const a = -Math.PI / 2 + (i - 2) * 0.42 + Math.sin(t * 1.1 + i) * 0.02;
      const lx = px + Math.cos(a) * 96, ly = 862 + Math.sin(a) * 110;
      ctx.save(); ctx.translate(lx, ly); ctx.rotate(a + Math.PI / 2);
      ell(ctx, 0, 0, 20, 48, i % 2 ? '#4f9072' : '#3f7d63'); ctx.restore();
    }
  }

  function drawBigPlant(ctx, t) {
    const x = 838;
    ell(ctx, x, 940, 70, 12, 'rgba(0,0,0,.25)');
    ctx.beginPath(); ctx.moveTo(x - 46, 812); ctx.lineTo(x + 46, 812); ctx.lineTo(x + 32, 934); ctx.lineTo(x - 32, 934); ctx.closePath(); ctx.fillStyle = '#b8603f'; ctx.fill();
    rr(ctx, x - 54, 800, 108, 20, 7); ctx.fillStyle = '#c96f4a'; ctx.fill();
    const leaves = [[-86, 640, -0.9, 1.0], [78, 655, 0.85, 0.95], [-36, 590, -0.35, 1.05], [30, 600, 0.4, 1.0], [-120, 720, -1.1, 0.85], [112, 730, 1.05, 0.85]];
    leaves.forEach((l, i) => {
      const sway = Math.sin(t * 0.8 + i * 0.9) * 0.035;
      const ex = x + l[0], ey = l[1] + sway * 60;
      ctx.beginPath(); ctx.moveTo(x, 804); ctx.quadraticCurveTo(x + l[0] * 0.4, 720, ex, ey); ctx.strokeStyle = '#2e5f4b'; ctx.lineWidth = 6; ctx.stroke();
      ctx.save(); ctx.translate(ex, ey); ctx.rotate(l[2] + sway);
      ell(ctx, 0, 0, 26 * l[3], 58 * l[3], i % 2 ? '#4f9072' : '#3f7d63');
      line(ctx, 0, -50 * l[3], 0, 50 * l[3], 'rgba(255,255,255,.14)', 4);
      ctx.restore();
    });
  }

  // ------------------------------------------------------------------ 她 + 气泡
  function petBox(state) {
    const p = state.pet || {};
    const x = p.x === undefined ? 1120 : p.x;
    return { x: x, top: FLOOR + 14 - PET_H, bottom: FLOOR + 14, halfW: 255 };
  }

  function drawPet(ctx, now, state) {
    const p = state.pet || {};
    const x = p.x === undefined ? 1120 : p.x;
    const clip = p.clip || 'idle_breath';
    const since = p.clip_since || now;
    const cnt = PET_FRAMES[CLIP_ALIAS[clip] || clip] || 1;
    let idx = Math.floor((now - since) * 24);
    const img = pickFrame(clip, idx);
    ell(ctx, x, FLOOR + 8, 165, 26, 'rgba(0,0,0,.34)');
    if (RIG_MODE) return;  // 角色本体交给手工绑骨骨骼层
    if (!img) return;
    const h = PET_H, w = h * (img.naturalWidth / img.naturalHeight);
    const bob = clip === 'walk' ? Math.sin(now * 10) * 6 : 0;
    const feetY = FLOOR + 16 + bob;
    const facing = p.facing === -1 ? -1 : 1;
    ctx.save();
    ctx.translate(x, 0);
    ctx.scale(facing, 1);
    ctx.drawImage(img, -w / 2, feetY - h, w, h);
    ctx.restore();
  }

  const NO_START = '，。！？、；：…）】」』”’!?,.;:)';
  function wrapText(ctx, text, maxW) {
    const out = [];
    let cur = '';
    for (const ch of String(text || '')) {
      if (ch === '\n') { out.push(cur); cur = ''; continue; }
      const t = cur + ch;
      if (cur && ctx.measureText(t).width > maxW) {
        if (NO_START.indexOf(ch) >= 0) { cur = t; continue; } // 标点不放行首
        out.push(cur); cur = ch;
      } else cur = t;
    }
    if (cur) out.push(cur);
    return out.slice(0, 4);
  }

  function drawBubble(ctx, now, state) {
    const b = state.bubble;
    if (!b || !b.text) return;
    const until = b.until || 0;
    if (now >= until) return;
    const startAt = until - 6.0;
    const pin = clamp((now - startAt) / 0.24);
    const pout = clamp((until - now) / 0.3);
    const alpha = Math.min(1, clamp((now - startAt) / 0.1)) * pout;
    if (alpha <= 0.01) return;
    const pet = state.pet || {};
    const x0 = pet.x === undefined ? 1120 : pet.x;
    const s = 0.82 + 0.18 * backout(pin);
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.translate(x0, FLOOR + 14 - PET_H - 8);
    ctx.scale(s, s);
    ctx.font = '700 30px "Microsoft YaHei", "Noto Sans SC", sans-serif';
    const lines = wrapText(ctx, b.text, 560);
    let mw = 0; lines.forEach(l => { mw = Math.max(mw, ctx.measureText(l).width); });
    const padX = 24, padY = 16, lineH = 42;
    const bw = mw + padX * 2, bh = lines.length * lineH + padY * 2 - 6;
    const bx = -bw / 2, by = -bh - 26;
    // 尾巴
    ctx.beginPath();
    ctx.moveTo(-18, by + bh - 2); ctx.lineTo(0, by + bh + 22); ctx.lineTo(20, by + bh - 2); ctx.closePath();
    ctx.fillStyle = 'rgba(255,253,247,.97)'; ctx.fill();
    ctx.strokeStyle = 'rgba(251,191,36,.9)'; ctx.lineWidth = 4; ctx.stroke();
    rr(ctx, bx, by, bw, bh, 22); ctx.fillStyle = 'rgba(255,253,247,.97)'; ctx.fill();
    ctx.strokeStyle = 'rgba(251,191,36,.9)'; ctx.lineWidth = 4; ctx.stroke();
    ctx.fillStyle = '#1a2330'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    lines.forEach((l, i) => ctx.fillText(l, 0, by + padY + lineH * i + lineH / 2 - 3));
    ctx.restore();
  }

  function drawDust(ctx, t) {
    for (let i = 0; i < 26; i++) {
      const x = 120 + ((hash(i * 3.9) * 3200 + t * (6 + hash(i) * 8)) % 3200);
      const y = 180 + hash(i * 8.3) * 700 - Math.sin(t * 0.5 + i) * 18;
      const a = 0.10 + 0.16 * Math.abs(Math.sin(t * 0.7 + i * 1.3));
      ell(ctx, x, y, 2.4, 2.4, 'rgba(255,232,190,' + a.toFixed(2) + ')');
    }
  }

  // ------------------------------------------------------------------ 摄像机
  function cameraTarget(name, state, now) {
    const pet = state || {};
    const px = (pet.pet && pet.pet.x !== undefined) ? pet.pet.x : 1120;
    const focus = pet.focus_until && now < pet.focus_until;
    if (name === 'wide') return { cx: W / 2, cy: CY, zoom: 0.602 };
    if (name === 'follow' || !name) {
      const z = focus ? 1.17 : 1.04;
      return { cx: clamp(px, VW / 2 / z, W - VW / 2 / z), cy: CY, zoom: z };
    }
    if (ZONES[name] !== undefined) {
      const z = 1.06;
      return { cx: clamp(ZONES[name], VW / 2 / z, W - VW / 2 / z), cy: CY, zoom: z };
    }
    return { cx: clamp(px, VW / 2 / 1.04, W - VW / 2 / 1.04), cy: CY, zoom: 1.04 };
  }

  function renderWorld(ctx, state, now, t) {
    drawBackWall(ctx, t, state);
    drawWindow(ctx, ZONES.window, 462, 186, t, state);
    drawWallDecor(ctx, t, state);
    drawDesk(ctx, t, state);
    drawBowl(ctx, t, state);
    drawSofa(ctx, t, state);
    drawShelf(ctx, t, state);
    drawBigPlant(ctx, t);
    drawDust(ctx, t);
    drawPet(ctx, now, state);
    drawBubble(ctx, now, state);
  }

  // ------------------------------------------------------------------ 视图对象
  function WorldView(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.state = null;
    this.camName = 'follow';
    this.cam = null;           // 当前平滑后的摄像机
    this.lastStateAt = 0;      // performance.now()
    this.serverNowAt = 0;      // state.now
    this._raf = 0;
    this._lastFrame = 0;
    this._onFrame = null;
  }

  WorldView.prototype.setState = function (s) {
    if (!s) return;
    this.state = s;
    this.lastStateAt = performance.now();
    this.serverNowAt = Number(s.now) || (Date.now() / 1000);
    if (s.pet && s.pet.clip) ensureClip(s.pet.clip);
  };

  WorldView.prototype.nowEst = function () {
    if (!this.state) return Date.now() / 1000;
    return this.serverNowAt + (performance.now() - this.lastStateAt) / 1000;
  };

  WorldView.prototype.setCamera = function (name) {
    if (CAM_NAMES.indexOf(name) >= 0) this.camName = name;
    else if (name === undefined || name === null || name === '') this.camName = 'follow';
  };

  WorldView.prototype.currentCamera = function () { return this.camName; };

  WorldView.prototype.hitPet = function (clientX, clientY) {
    const st = this.state; if (!st || !this.cam) return false;
    const r = this.canvas.getBoundingClientRect();
    const sx = (clientX - r.left) / r.width * VW;
    const sy = (clientY - r.top) / r.height * VH;
    const wx = (sx - VW / 2) / this.cam.zoom + this.cam.cx;
    const wy = (sy - VH / 2) / this.cam.zoom + this.cam.cy;
    const pet = st.pet || {}; const px = pet.x === undefined ? 1120 : pet.x;
    // 轮廓近似：头/身体上下两段（不是整块矩形）
    const dx = Math.abs(wx - px);
    const top = FLOOR + 14 - PET_H;
    if (wy < top + 200) return dx < 172 && wy > top + 8;              // 头
    if (wy <= FLOOR + 18) return dx < 136 + (wy - (top + 200)) * 0.09; // 身体（下摆略宽）
    return false;
  };

  WorldView.prototype.drawOnce = function (forceNow) {
    const ctx = this.ctx, canvas = this.canvas;
    const now = forceNow || this.nowEst();
    const t = now;
    const st = this.state || {
      clock_min: 720, weather: 'clear',
      pet: { x: 1120, clip: 'idle_breath', clip_since: now, facing: 1, act: 'idle' },
      objects: { lamp_on: false, bowl_full: true, record_playing: false }, bubble: null, focus_until: 0,
    };
    // 摄像机平滑
    const tgt = cameraTarget(this.camName, st, now);
    if (!this.cam) this.cam = { cx: tgt.cx, cy: tgt.cy, zoom: tgt.zoom };
    else {
      const k = 1 - Math.exp(-(this.camName === 'follow' ? 2.9 : 2.1) * 0.033);
      this.cam.cx += (tgt.cx - this.cam.cx) * k;
      this.cam.cy += (tgt.cy - this.cam.cy) * k;
      this.cam.zoom += (tgt.zoom - this.cam.zoom) * k;
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, VW, VH);
    ctx.save();
    ctx.translate(VW / 2, VH / 2);
    ctx.scale(this.cam.zoom, this.cam.zoom);
    ctx.translate(-this.cam.cx, -this.cam.cy);
    renderWorld(ctx, st, now, t);
    ctx.restore();
    // 画面暗角（摄像机感）
    const vg = ctx.createRadialGradient(VW / 2, VH / 2, VH * 0.42, VW / 2, VH / 2, VH * 0.86);
    vg.addColorStop(0, 'rgba(0,0,0,0)'); vg.addColorStop(1, 'rgba(0,0,0,.42)');
    ctx.fillStyle = vg; ctx.fillRect(0, 0, VW, VH);
    if (this._onFrame) this._onFrame(now, st, this.cam);
  };

  WorldView.prototype.start = function () {
    const self = this;
    if (this._raf) return;
    function loop() {
      self.drawOnce();
      self._raf = requestAnimationFrame(loop);
    }
    this._raf = requestAnimationFrame(loop);
  };
  WorldView.prototype.stop = function () {
    if (this._raf) cancelAnimationFrame(this._raf);
    this._raf = 0;
  };

  window.WorldCore = {
    W: W, H: H, FLOOR: FLOOR, ZONES: ZONES, CAM_NAMES: CAM_NAMES, WorldView: WorldView,
    cameraTarget: cameraTarget,
    setRigMode: function (on) { RIG_MODE = !!on; },
    isRigMode: function () { return RIG_MODE; },
  };
})();
