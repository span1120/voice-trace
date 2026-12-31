/* 声鉴 VoiceTrace · 实时检测悬浮窗（默认形态 CASE-05 战术声鉴匣，可循环切换 TOWER / 环舱）
 * 轻量独立页面：麦克风 / 虚拟跳线选择、开始 / 关闭检测、可信度读数、声型标签、真假统计、配色切换。
 * 兼容完整版与极速轻量版的 /ws/mic 协议；在原生 WebView2 悬浮窗中通过 postMessage 控制窗口。
 */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const QS = new URLSearchParams(location.search);
  const PREVIEW = QS.get('preview') || '';
  const HAS_HOST = !!(window.chrome && window.chrome.webview && window.chrome.webview.postMessage);
  const ANDROID = !!(window.NativeBridge);
  let ANDROID_VERSION = '';
  // 原生 WebView2 宿主与 ?embed=1 预览共用同一套窗口嵌入式布局
  if (HAS_HOST || QS.get('embed') === '1') document.body.classList.add('embed');
  if (ANDROID) document.body.classList.add('android');

  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const pad2 = (n) => String(Math.max(0, Math.round(Number(n) || 0))).padStart(2, '0');
  const ALARM_PCT = 70;   // 可疑度达到 70% 即触发报警（黄色三角警示 + 红光 + 闪烁）
  const ALARM_OFF_PCT = 60; // 已报警后回落到 60% 以下解除
  const CRIT_PCT = 80;    // 80% 以上进入强警报态，闪烁与红光加强
  const ROLL_SR = 16000, ROLL_MAX_SECONDS = 180, ROLL_MAX = ROLL_SR * ROLL_MAX_SECONDS; // 最近 3 分钟滚动音频缓存
  const WAVE_SPAN = 6144; // 屏幕波形取最近 0.384 秒真实采样
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // ------------------------------------------------------------------ //
  // 配色主题（4 套预设 + 自定义主色，仅改灯光，不改读数与 50% 分界语义）
  // ------------------------------------------------------------------ //
  const THEMES = [
    { name: '等离子蓝', p: '#3DE2FF', h: '#FFB23E', s: '#A58BFF' },
    { name: '熔岩橙', p: '#FF7A3D', h: '#FFE066', s: '#FF5E7A' },
    { name: '量子紫', p: '#A58BFF', h: '#FF6BD5', s: '#3DE2FF' },
    { name: '反应堆绿', p: '#B8FF3D', h: '#FFD84A', s: '#49E8FF' },
  ];
  const THEME_KEY = 'vt_float_theme_v1';
  const DEVICE_KEY = 'vt_float_device_v1';
  const ANDROID_SRC_KEY = 'vt_android_source_v1';
  let themePref = { preset: 0, custom: '#3DE2FF' };
  let activeRgb = { p: '61, 226, 255', h: '255, 178, 62', s: '165, 139, 255' };
  let baseTheme = null, lastHeatKey = '';

  function hexToRgb(hex) {
    let h = String(hex || '').replace('#', '').trim();
    if (h.length === 3) h = h.split('').map((x) => x + x).join('');
    if (!/^[0-9a-fA-F]{6}$/.test(h)) return { r: 61, g: 226, b: 255 };
    return { r: parseInt(h.slice(0, 2), 16), g: parseInt(h.slice(2, 4), 16), b: parseInt(h.slice(4, 6), 16) };
  }
  function rgbToHex(r, g, b) {
    const c = (n) => clamp(Math.round(n), 0, 255).toString(16).padStart(2, '0');
    return '#' + c(r) + c(g) + c(b);
  }
  function mixHex(a, b, t) {
    const A = hexToRgb(a), B = hexToRgb(b);
    return rgbToHex(A.r + (B.r - A.r) * t, A.g + (B.g - A.g) * t, A.b + (B.b - A.b) * t);
  }
  function rotateHue(hex, deg, sat, light) {
    const { r, g, b } = hexToRgb(hex);
    const rr = r / 255, gg = g / 255, bb = b / 255;
    const mx = Math.max(rr, gg, bb), mn = Math.min(rr, gg, bb);
    let h = 0;
    const l = (mx + mn) / 2;
    const d = mx - mn;
    const s = d === 0 ? 0 : d / (1 - Math.abs(2 * l - 1));
    if (d !== 0) {
      if (mx === rr) h = ((gg - bb) / d) % 6;
      else if (mx === gg) h = (bb - rr) / d + 2;
      else h = (rr - gg) / d + 4;
      h *= 60;
      if (h < 0) h += 360;
    }
    h = (h + deg + 360) % 360;
    const S = sat == null ? s : sat;
    const L = light == null ? l : light;
    const C = (1 - Math.abs(2 * L - 1)) * S;
    const X = C * (1 - Math.abs(((h / 60) % 2) - 1));
    const m = L - C / 2;
    let R = 0, G = 0, B = 0;
    if (h < 60) [R, G, B] = [C, X, 0];
    else if (h < 120) [R, G, B] = [X, C, 0];
    else if (h < 180) [R, G, B] = [0, C, X];
    else if (h < 240) [R, G, B] = [0, X, C];
    else if (h < 300) [R, G, B] = [X, 0, C];
    else [R, G, B] = [C, 0, X];
    return rgbToHex((R + m) * 255, (G + m) * 255, (B + m) * 255);
  }
  function rgbCsv(hex) {
    const { r, g, b } = hexToRgb(hex);
    return `${r}, ${g}, ${b}`;
  }
  function loadTheme() {
    try {
      const raw = localStorage.getItem(THEME_KEY);
      if (raw) {
        const p = JSON.parse(raw);
        if (p && (p.preset === 'custom' || (Number.isInteger(p.preset) && p.preset >= 0 && p.preset < THEMES.length))) {
          themePref = { preset: p.preset, custom: /^#[0-9a-fA-F]{6}$/.test(p.custom || '') ? p.custom : '#3DE2FF' };
        }
      }
    } catch (e) { /* ignore */ }
  }
  function saveTheme() {
    try { localStorage.setItem(THEME_KEY, JSON.stringify(themePref)); } catch (e) { /* ignore */ }
  }
  function resolveTheme() {
    if (themePref.preset === 'custom') {
      const p = themePref.custom;
      return { name: '自定义', p, h: mixHex(p, '#FFD36B', 0.52), s: rotateHue(p, 135, 0.86, 0.7) };
    }
    return THEMES[themePref.preset] || THEMES[0];
  }
  function applyTheme() {
    const t = resolveTheme();
    baseTheme = t;
    lastHeatKey = '';
    const st = document.body.style;
    st.setProperty('--p', t.p);
    st.setProperty('--h', t.h);
    st.setProperty('--s', t.s);
    st.setProperty('--prgb', rgbCsv(t.p));
    st.setProperty('--hrgb', rgbCsv(t.h));
    st.setProperty('--srgb', rgbCsv(t.s));
    activeRgb = { p: rgbCsv(t.p), h: rgbCsv(t.h), s: rgbCsv(t.s) };
    renderThemeDots();
    $('customColor').value = themePref.custom;
    const knob = $('lampKnob');
    if (knob) {
      const deg = themePref.preset === 'custom' ? 135 : (Number(themePref.preset) || 0) * 90;
      knob.style.transform = `rotate(${deg}deg)`;
    }
  }
  function renderThemeDots() {
    const box = $('themeDots');
    box.innerHTML = '';
    THEMES.forEach((t, i) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.style.background = t.p;
      b.style.color = t.p;
      b.title = `灯光配色：${t.name}`;
      b.setAttribute('aria-label', `灯光配色：${t.name}`);
      if (themePref.preset === i) b.classList.add('active');
      b.addEventListener('click', () => {
        themePref.preset = i;
        saveTheme(); applyTheme();
      });
      box.appendChild(b);
    });
    const add = $('btnCustom');
    if (themePref.preset === 'custom') {
      add.style.borderColor = themePref.custom;
      add.style.color = themePref.custom;
      add.textContent = '＋ 自定义 ●';
    } else {
      add.style.borderColor = '';
      add.style.color = '';
      add.textContent = '＋ 自定义';
    }
  }
  loadTheme();
  applyTheme();
  $('btnCustom').addEventListener('click', () => { try { $('customColor').click(); } catch (e) { /* ignore */ } });
  $('customColor').addEventListener('input', (e) => {
    themePref.preset = 'custom';
    themePref.custom = e.target.value || '#3DE2FF';
    applyTheme();
  });
  $('customColor').addEventListener('change', () => { saveTheme(); });

  // ------------------------------------------------------------------ //
  // 状态
  // ------------------------------------------------------------------ //
  const S = {
    running: false, starting: false,
    ws: null, stream: null, audioCtx: null, source: null, node: null, proc: null, gain: null,
    deviceId: '', devices: [], labelsReady: false, devicesLoaded: false, labelsPending: false,
    stage: 'idle', targetPct: 0, displayPct: 0, hasScore: false,
    fastActive: false, fastPct: 0, modelPct: null, models: {}, rms: null, latency: null,
    currentKind: null, isLite: null, edition: '',
    counts: { real: 0, fake: 0 }, total: 0, modelCount: 0, fastCount: 0, silentStreak: 0,
    startedAt: 0, elapsedMs: 0, timerId: 0, modelTimer: 0,
    errorShort: '', stoppedNote: '',
    audioLevel: 0, liveLevel: 0, dialAngle: 42,
    pin: true, sheetOpen: false, preview: !!PREVIEW, permissionError: '', refreshBusy: false,
    lastModelAt: 0,
    recording: false, recChunks: [], recLen: 0, recStartedAt: 0, recUiAt: 0,
    androidSource: 'mic', androidOverlayAsked: false,
  };
  try { const savedSrc = localStorage.getItem(ANDROID_SRC_KEY); if (savedSrc === 'mic' || savedSrc === 'playback') S.androidSource = savedSrc; } catch (e) { /* ignore */ }
  try { const savedDev = localStorage.getItem(DEVICE_KEY); if (savedDev) S.deviceId = savedDev; } catch (e) { /* ignore */ }
  // 形态库：默认 CASE-05 战术声鉴匣；右上角旋转键按 声鉴匣 → 立式声塔 → 横控台 → 环舱 循环切换
  const FORM_KEY = 'vt_float_form_v2';
  const ORIENT_KEY_V2 = 'vt_float_orient_v2';
  const FORMS = [
    { id: 'case', skin: 'case', orient: 'portrait', w: 520, h: 720, name: 'VT-CASE · 05', toast: '战术声鉴匣形态' },
    { id: 'tower', skin: 'tower', orient: 'portrait', w: 480, h: 768, name: 'VT-TOWER · 07', toast: '立式声鉴塔形态' },
    { id: 'tower-wide', skin: 'tower', orient: 'landscape', w: 760, h: 500, name: 'VT-TOWER · 07', toast: '横控台形态' },
    { id: 'orbit', skin: 'orbit', orient: 'portrait', w: 600, h: 600, name: 'VT-ORBIT · 09', toast: '环舱形态' },
  ];
  const formIdx = (pred, fallback = 0) => { const i = FORMS.findIndex(pred); return i >= 0 ? i : fallback; };
  const savedOrient = (() => { try { return localStorage.getItem(ORIENT_KEY_V2) || ''; } catch (e) { return ''; } })();
  const savedForm = (() => { try { return localStorage.getItem(FORM_KEY) || ''; } catch (e) { return ''; } })();
  let formIndex = 0; // CASE-05 战术声鉴匣
  if (savedForm !== '' && FORMS[Number(savedForm)]) formIndex = Number(savedForm);
  else if (savedOrient === 'landscape') formIndex = formIdx((f) => f.id === 'tower-wide');
  const qForm = QS.get('form') || '';
  if (qForm) {
    const fi = FORMS.findIndex((f) => f.id === qForm || f.skin === qForm);
    if (fi >= 0) formIndex = fi;
  }
  if (QS.get('orient') === 'landscape') formIndex = formIdx((f) => f.id === 'tower-wide');
  if (QS.get('orient') === 'portrait') formIndex = 0; // 默认竖版：CASE-05
  if (!HAS_HOST && !qForm && !QS.get('orient') && savedForm === '' && !savedOrient && window.innerWidth >= 700 && window.innerWidth > window.innerHeight * 1.15) formIndex = formIdx((f) => f.id === 'tower-wide');
  if (ANDROID) formIndex = 0; // 安卓端固定 CASE-05 战术声鉴匣形态（竖屏等比适配）
  S.formIndex = formIndex;
  S.SW = FORMS[formIndex].w;
  S.SH = FORMS[formIndex].h;
  // 最近 3 分钟滚动音频缓存 / 手动录制 / 录音档案 / 热度警报
  S.roll = []; S.rollLen = 0;
  S.archiveOpen = false; S.clips = []; S.clipProfile = ''; S.clipBusy = false;
  S.clipAudio = null; S.clipPlayingName = '';
  S.heat = 0;
  let waveSized = false, waveW = 0, waveH = 0, waveDpr = 1;

  // ------------------------------------------------------------------ //
  // 布局与画布粒子
  // ------------------------------------------------------------------ //
  const fx = $('fx');
  const fctx = fx.getContext('2d');
  let W = 0, H = 0, DPR = 1, rigTop = 0, rigH = 0, rigW = 0;
  const dust = [];
  const sparks = [];

  function layout() {
    const embed = document.body.classList.contains('embed');
    const form = FORMS[S.formIndex] || FORMS[0];
    const landscape = form.orient === 'landscape';
    const SW = form.w, SH = form.h;
    S.SW = SW; S.SH = SH;
    document.body.classList.remove('skin-tower', 'skin-orbit', 'skin-case');
    document.body.classList.add('skin-' + form.skin);
    document.body.classList.toggle('landscape', landscape);
    const bm = $('brandModel');
    if (bm && bm.textContent !== form.name) bm.textContent = form.name;
    const stage = $('towerRig');
    if (stage) {
      stage.style.setProperty('--sw', SW + 'px');
      stage.style.setProperty('--sh', SH + 'px');
    }
    const vw = window.innerWidth, vh = window.innerHeight;
    // 原生窗口：宿主按当前形态尺寸 1:1 承载（CASE 520×720 / TOWER 480×768 / 横控台 760×500 / 环舱 600×600）；浏览器：等比缩放居中
    let sc;
    if (embed) sc = Math.min(1, vw / SW, vh / SH);
    else sc = clamp(Math.min((vw - 12) / SW, (vh - 12) / SH), 0.3, 1); // 浏览器独立小窗只缩不放，保证机器面板 1:1 锐利
    if (stage) stage.style.transform = `translate(-50%, -50%) scale(${sc.toFixed(4)})`;
    rigW = SW * sc;
    rigH = SH * sc;
    rigTop = (vh - rigH) / 2;
    resizeFx();
    resizeWaveCanvas();
  }
  function resizeWaveCanvas() {
    const cv = $('waveCanvas');
    if (!cv) return;
    const rect = cv.getBoundingClientRect();
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const w = Math.max(1, Math.round((rect.width || 1) * dpr));
    const h = Math.max(1, Math.round((rect.height || 1) * dpr));
    if (!waveSized || cv.width !== w || cv.height !== h) {
      cv.width = w; cv.height = h; waveW = rect.width || 1; waveH = rect.height || 1; waveDpr = dpr; waveSized = true;
    }
  }
  function resizeFx() {
    DPR = Math.min(2, window.devicePixelRatio || 1);
    W = window.innerWidth; H = window.innerHeight;
    fx.width = Math.max(1, Math.round(W * DPR));
    fx.height = Math.max(1, Math.round(H * DPR));
    fctx.setTransform(DPR, 0, 0, DPR, 0, 0);
  }
  function initDust() {
    dust.length = 0;
    const n = W < 600 ? 42 : 64;
    for (let i = 0; i < n; i++) {
      dust.push({
        x: Math.random() * W, y: Math.random() * H,
        r: 0.5 + Math.random() * 1.35,
        vx: (Math.random() - 0.5) * 0.10,
        vy: -(0.05 + Math.random() * 0.20),
        a: 0.07 + Math.random() * 0.26,
        ph: Math.random() * Math.PI * 2,
        tw: 0.5 + Math.random() * 1.1,
        warm: Math.random() < 0.24,
      });
    }
  }
  function spawnSpark(level) {
    if (sparks.length > 90) return;
    const half = rigW * (0.22 + Math.random() * 0.20);
    const side = Math.random() < 0.5 ? -1 : 1;
    const warm = S.targetPct >= ALARM_PCT && Math.random() < 0.32;
    sparks.push({
      x: W / 2 + side * half,
      y: rigTop + rigH * (0.60 + Math.random() * 0.33),
      vx: side * (0.08 + Math.random() * 0.26),
      vy: -(0.35 + Math.random() * 1.15) * (0.55 + level),
      life: 1, decay: 0.012 + Math.random() * 0.018,
      r: 0.8 + Math.random() * 1.5,
      warm,
    });
  }
  function drawFx(ts) {
    fctx.clearRect(0, 0, W, H);
    // 底座下方柔光（随电平/分数轻微呼吸）
    const sc = Math.max(0.4, rigH / 768);
    const glowY = rigTop + rigH * 0.964;
    const glowR = Math.min(rigW * 0.48, 420 * sc);
    const pulse = 0.5 + 0.5 * Math.sin(ts / 900);
    const g = fctx.createRadialGradient(W / 2, glowY, 2, W / 2, glowY, glowR);
    const baseA = 0.10 + (S.running ? 0.10 + S.audioLevel * 0.10 : 0.03) + pulse * 0.025;
    g.addColorStop(0, `rgba(${activeRgb.p}, ${baseA.toFixed(3)})`);
    g.addColorStop(0.55, `rgba(${activeRgb.p}, ${(baseA * 0.30).toFixed(3)})`);
    g.addColorStop(1, 'rgba(0,0,0,0)');
    fctx.save();
    fctx.globalCompositeOperation = 'lighter';
    fctx.fillStyle = g;
    fctx.beginPath();
    fctx.ellipse(W / 2, glowY, glowR, glowR * 0.115, 0, 0, Math.PI * 2);
    fctx.fill();

    // 悬浮尘埃
    for (const d of dust) {
      d.x += d.vx + Math.sin(ts / 2400 + d.ph) * 0.03;
      d.y += d.vy * (S.running ? 1.35 : 0.7);
      if (d.y < -8) { d.y = H + 8; d.x = Math.random() * W; }
      if (d.x < -8) d.x = W + 8; else if (d.x > W + 8) d.x = -8;
      const tw = 0.55 + 0.45 * Math.sin(ts / 620 * d.tw + d.ph);
      const a = d.a * tw;
      const rgb = d.warm ? activeRgb.h : activeRgb.p;
      fctx.fillStyle = `rgba(${rgb}, ${a.toFixed(3)})`;
      fctx.beginPath(); fctx.arc(d.x, d.y, d.r, 0, Math.PI * 2); fctx.fill();
    }

    // 检测时从机身两侧上升的粒子
    if (S.running && S.audioLevel > 0.05) {
      const n = Math.min(3, Math.floor(S.audioLevel * 4.2 + 0.35));
      for (let i = 0; i < n; i++) spawnSpark(S.audioLevel);
    }
    for (let i = sparks.length - 1; i >= 0; i--) {
      const p = sparks[i];
      p.x += p.vx; p.y += p.vy; p.vy *= 0.996; p.life -= p.decay;
      if (p.life <= 0) { sparks.splice(i, 1); continue; }
      const rgb = p.warm ? activeRgb.h : activeRgb.p;
      const a = p.life * 0.7;
      fctx.strokeStyle = `rgba(${rgb}, ${(a * 0.55).toFixed(3)})`;
      fctx.lineWidth = Math.max(0.6, p.r * 0.9);
      fctx.beginPath(); fctx.moveTo(p.x, p.y); fctx.lineTo(p.x - p.vx * 7, p.y - p.vy * 7); fctx.stroke();
      fctx.fillStyle = `rgba(${rgb}, ${a.toFixed(3)})`;
      fctx.beginPath(); fctx.arc(p.x, p.y, p.r, 0, Math.PI * 2); fctx.fill();
    }
    fctx.restore();
  }

  // ------------------------------------------------------------------ //
  // 刻度 / 文案 / 读数
  // ------------------------------------------------------------------ //
  const BLOCKS = [];
  (function buildMeter() {
    const box = $('meter');
    for (let i = 0; i < 20; i++) {
      const el = document.createElement('i');
      el.className = 'to-block';
      box.appendChild(el);
      BLOCKS.push(el);
    }
  })();

  function levelInfo(v) {
    v = clamp(Number(v) || 0, 0, 100);
    if (v >= CRIT_PCT) return { label: '高度可疑', color: '#FF7C8A' };
    if (v >= ALARM_PCT) return { label: '可疑偏高', color: '#FFB36B' };
    if (v >= 50) return { label: '需要留意', color: '#FFD27A' };
    if (v >= 30) return { label: '可疑度偏低', color: '#7CE8DB' };
    return { label: '暂未见异常', color: '#8EEFC9' };
  }
  function zoneText(v) {
    const on = Math.round(ALARM_PCT);
    const crit = Math.max(on + 10, CRIT_PCT);
    if (v >= crit) return `已越过 ${on}% 报警线 · ${crit}–100 高疑区间`;
    if (v >= ALARM_PCT) return `已越过 ${on}% 报警线 · ${on}–${crit} 可疑区间`;
    if (v >= 50) return `高于 50% 真假分界 · 尚未达到 ${on}% 报警线`;
    if (v >= 30) return '低于 50% 真假分界 · 30–50 证据不足区间';
    return '低于 50% 真假分界 · 更倾向真实';
  }
  function statUnit() { return S.isLite === false ? '窗' : '段'; }
  function statVerb() { return S.isLite === false ? '复核' : '录制'; }
  function setText(el, text) { if (el && el.textContent !== text) el.textContent = text; }
  function setColor(el, color) { if (el && el.style.color !== color) el.style.color = color; }

  let lastMeterKey = '';
  function updateMeter(v) {
    const key = (Math.round(v * 10) / 10).toFixed(1);
    if (key === lastMeterKey) return;
    lastMeterKey = key;
    const frac = clamp(v, 0, 100) / 5; // 20 格，每格 5%
    for (let i = 0; i < 20; i++) {
      const el = BLOCKS[i];
      const fill = clamp(frac - i, 0, 1);
      const isA = i < 10;
      if (fill >= 0.98) {
        const cls = 'to-block ' + (isA ? 'a' : 'h');
        if (el.className !== cls) el.className = cls;
        if (el.style.background) el.style.background = '';
        if (el.style.boxShadow) el.style.boxShadow = '';
      } else if (fill > 0.025) {
        if (el.className !== 'to-block') el.className = 'to-block';
        const pct = (fill * 100).toFixed(1) + '%';
        el.style.background = `linear-gradient(90deg, var(${isA ? '--p' : '--h'}) 0 ${pct}, #0d151d ${pct} 100%)`;
        el.style.boxShadow = `0 0 6px rgba(${isA ? activeRgb.p : activeRgb.h}, .35)`;
      } else {
        if (el.className !== 'to-block') el.className = 'to-block';
        if (el.style.background) el.style.background = '';
        if (el.style.boxShadow) el.style.boxShadow = '';
      }
    }
    $('mptr').style.left = clamp(v, 0, 100).toFixed(1) + '%';
  }

  let lastBigText = '';
  function updateDynamicDisplay() {
    const active = S.hasScore && (S.stage === 'fast' || S.stage === 'model');
    if (!active) {
      if (lastBigText !== '--') {
        lastBigText = '--';
        setText($('bigNum'), '--');
        $('bigScore').classList.add('idle');
        $('bigScore').classList.remove('five');
        updateMeter(0);
      }
      $('dialPtr').style.transform = `rotate(${S.dialAngle.toFixed(1)}deg)`;
      return;
    }
    let txt = S.displayPct.toFixed(1);
    if (S.displayPct >= 99.95) txt = '100.0';
    if (txt !== lastBigText) {
      lastBigText = txt;
      setText($('bigNum'), txt);
      $('bigScore').classList.remove('idle');
      $('bigScore').classList.toggle('five', txt.length >= 5);
    }
    updateMeter(S.displayPct);
    $('dialPtr').style.transform = `rotate(${S.dialAngle.toFixed(1)}deg)`;
  }

  let lastVerdict = '', lastSub = '', lastEyebrow = '', lastLiveSub = '', lastLive = '', lastVColor = '';
  function setVerdict(text, color) {
    if (lastVerdict !== text) { lastVerdict = text; setText($('verdict'), text); }
    if (lastVColor !== color) { lastVColor = color; setColor($('verdict'), color); }
  }
  function setSub(text) {
    if (lastSub !== text) { lastSub = text; setText($('subNote'), text); $('subNote').title = text; }
  }
  function setEyebrow(text) { if (lastEyebrow !== text) { lastEyebrow = text; setText($('stageEyebrow'), text); } }
  function setLiveSub(text) { if (lastLiveSub !== text) { lastLiveSub = text; setText($('liveSub'), text); } }
  function setLive(text) { if (lastLive !== text) { lastLive = text; setText($('liveText'), text); } }

  function applyDynamicText() {
    if (S.stage === 'fast') {
      if (ANDROID) {
        if (S.fastActive) {
          setVerdict('端侧模型分析中', '#FFE1A6');
          setSub('端侧双旗舰复核中 · 首窗需约 4 秒音频，请稍候');
        } else {
          setVerdict('环境过静', '#C9DCEC');
          setSub('未检测到有效人声 · 请确认输入源与音量');
        }
      } else if (S.fastActive) {
        const info = levelInfo(S.targetPct);
        setVerdict(info.label, info.color);
        setSub('快速声学初筛 · 4 秒后双旗舰复核');
      } else {
        setVerdict('环境过静', '#C9DCEC');
        setSub('未检测到有效人声 · 请确认输入源与音量');
      }
    } else if (S.stage === 'model') {
      const info = levelInfo(S.targetPct);
      setVerdict(info.label, info.color);
      setSub(zoneText(S.targetPct));
    }
  }

  function refreshPrimary() {
    let eb = '', vd = '', vc = '#FFE1A6', sb = '', ls = '', lv = '';
    switch (S.stage) {
      case 'starting':
        eb = 'LIVE · CONNECTING'; vd = '正在接入'; vc = '#FFE1A6';
        sb = '正在请求输入设备权限并连接实时服务…'; ls = '正在接入输入源'; lv = 'LINKING';
        break;
      case 'fast':
        eb = ANDROID ? 'AI 倾向 · ANALYZING' : '声学初筛 · FAST SCAN';
        ls = ANDROID ? (S.fastActive ? '端侧双旗舰复核中 · 等待首窗' : '环境过静 · 等待人声')
          : (S.fastActive ? '快速初筛 · 速度优先' : '环境过静 · 等待人声');
        lv = formatLive();
        break;
      case 'model':
        eb = 'AI 倾向 · LIVE FUSION'; ls = `双旗舰复核中 · ${S.modelCount} 窗`; lv = formatLive();
        break;
      case 'stopped':
        eb = 'SESSION · CLOSED'; vd = '已关闭'; vc = '#D8E8F6';
        sb = S.stoppedNote || '检测已关闭'; ls = '检测已关闭'; lv = 'STOPPED';
        break;
      case 'error':
        eb = 'SYSTEM · ALERT'; vd = '检测出错'; vc = '#FF96A2';
        sb = S.errorShort || '实时检测出现异常，请检查输入设备'; ls = '请检查输入设备'; lv = 'ERROR';
        break;
      default:
        eb = 'AI 倾向 · STANDBY'; vd = '等待开始'; vc = '#FFE1A6';
        sb = ANDROID ? '点击下方「开始检测」，选择手机麦克风或获取本设备播放声音' : '点击下方「开始检测」接入麦克风或虚拟跳线';
        ls = '等待开始检测'; lv = 'STANDBY';
        break;
    }
    setEyebrow(eb);
    if (S.stage === 'fast' || S.stage === 'model') applyDynamicText();
    else { setVerdict(vd, vc); setSub(sb); }
    setLiveSub(ls);
    setLive(lv);
    const isLive = (S.stage === 'fast' || S.stage === 'model');
    document.body.classList.toggle('hot', isLive && S.targetPct >= ALARM_PCT && (S.stage === 'model' || (!ANDROID && S.fastActive)));
    document.body.classList.toggle('stopped', S.stage === 'stopped');
    updateButtons();
    updateMicroUI();
    updateRecUI();
  }

  function fmt1(v) { return v == null || !Number.isFinite(Number(v)) ? '—' : Number(v).toFixed(1); }
  function rmsTxt() {
    if (S.rms == null || !Number.isFinite(Number(S.rms))) return '— dBFS';
    const v = Number(S.rms);
    return `${v < 0 ? '−' : ''}${Math.abs(v).toFixed(1)} dBFS`;
  }
  function updateMicroUI() {
    const el = $('microLine');
    let txt;
    if (S.stage === 'model' && S.modelPct != null) {
      txt = `AASIST4 ${fmt1(S.models.aasist4)} · SPECTRA ${fmt1(S.models.spectra)} → 融合 ${S.modelPct.toFixed(1)} · 输入 ${rmsTxt()}`;
    } else if (S.stage === 'fast' || S.stage === 'starting') {
      txt = ANDROID ? `AASIST4 — · SPECTRA — → 双旗舰复核中 · 输入 ${rmsTxt()}`
        : `AASIST4 — · SPECTRA — → 融合 待复核 · 输入 ${rmsTxt()}`;
    } else if (S.stage === 'stopped' && S.modelCount > 0) {
      txt = `本次复核 ${S.modelCount} 窗 · 真唱 ${pad2(S.counts.real)} / 假唱 ${pad2(S.counts.fake)} · 结果保存在网页端`;
    } else if (S.stage === 'error') {
      txt = '实时检测已中止 · 请检查输入源或本地服务';
    } else {
      txt = 'AASIST4 / SPECTRA 双旗舰 · 50% 真假分界 · 70% 触发报警 · 等待声音';
    }
    setText(el, txt);
    el.title = txt;
  }

  function updateKindUI() {
    const tag = $('kindTag'), per = $('kindPer');
    const k = S.currentKind;
    if (k && k.active && (k.kind === 'singing' || k.kind === 'speech')) {
      const label = k.label || (k.kind === 'singing' ? '唱歌' : '说话');
      tag.textContent = label;
      tag.className = 'kind-tag ' + k.kind;
      const c = Number(k.confidence);
      per.textContent = Number.isFinite(c) && c > 0 ? Math.round(c) + '%' : '';
      tag.title = `自动识别当前声音更像${label}${Number.isFinite(c) && c > 0 ? `（置信度约 ${c.toFixed(0)}%）` : ''}；仅作展示提示，不改变 AI 倾向评分。`;
    } else {
      let txt = '待识别';
      if (S.running || S.starting) {
        if (S.stage === 'fast' && !S.fastActive) txt = '等待人声';
        else txt = '识别中…';
      }
      tag.textContent = txt;
      tag.className = 'kind-tag waiting';
      per.textContent = '';
      tag.title = '自动识别当前声音更像唱歌还是说话';
    }
  }

  function updateStatsUI() {
    setText($('statLab'), `本次${statVerb()} · 共 ${S.total} ${statUnit()}`);
    setText($('realCnt'), `真唱 ${pad2(S.counts.real)}`);
    setText($('fakeCnt'), `假唱 ${pad2(S.counts.fake)}`);
    $('realCnt').title = `本次归入真唱表单：${S.counts.real} ${statUnit()}`;
    $('fakeCnt').title = `本次归入假唱表单：${S.counts.fake} ${statUnit()}`;
  }
  function updateFooter() {
    if (ANDROID) { setText($('footText'), (ANDROID_VERSION ? 'v' + ANDROID_VERSION + ' · ' : '') + '安卓离线版'); return; }
    const lite = S.edition === 'lite' || S.isLite === true;
    setText($('footText'), lite ? '极速轻量版 · 悬浮窗' : '完整版 · 悬浮窗');
  }

  function updateButtons() {
    const b = $('btnToggle'), t = $('btnToggleTxt');
    const isRunning = S.running && !S.starting;
    b.classList.toggle('running', isRunning);
    b.classList.toggle('starting', S.starting);
    b.disabled = S.starting || S.stage === 'starting';
    if (S.starting || S.stage === 'starting') t.textContent = '正在接入…';
    else if (S.running) t.textContent = '关闭检测';
    else t.textContent = '开始检测';
  }

  function formatLive() {
    const sec = Math.max(0, Math.floor(S.elapsedMs / 1000));
    const m = Math.floor(sec / 60), s = sec % 60;
    return `LIVE ${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }
  function startTimer() {
    S.startedAt = performance.now();
    S.elapsedMs = 0;
    if (S.timerId) clearInterval(S.timerId);
    S.timerId = setInterval(() => {
      if (!S.running) return;
      S.elapsedMs = performance.now() - S.startedAt;
      if (S.stage === 'fast' || S.stage === 'model') setLive(formatLive());
    }, 250);
  }
  function stopTimer() {
    if (S.timerId) { clearInterval(S.timerId); S.timerId = 0; }
    if (S.modelTimer) { clearInterval(S.modelTimer); S.modelTimer = 0; }
  }

  // ------------------------------------------------------------------ //
  // 提示
  // ------------------------------------------------------------------ //
  let toastTimer = 0;
  function showToast(text, kind) {
    const el = $('toast');
    el.textContent = text;
    el.className = 'toast show' + (kind ? ' ' + kind : '');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = 'toast ' + (kind || ''); }, 3200);
  }

  // ------------------------------------------------------------------ //
  // 设备枚举与切换
  // ------------------------------------------------------------------ //
  const VIRTUAL_RE = /(stereo\s*mix|立体声混音|what\s*u\s*hear|loopback|virtual|cable|voicemeeter|voice\s*meeter|obs|blackhole|soundflower|跳线|虚拟|内录|混音|vb-audio|vac|wave\s*link|sound\s*source|monitor)/i;
  const MIC_SVG = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3M8 21h8"/></svg>';
  const WAVE_SVG = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M3 12h3l2-6 3 12 3-15 3 17 2-8h2"/></svg>';
  const DEF_SVG = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M4 7h11M4 7l3-3M4 7l3 3M20 17H9M20 17l-3-3M20 17l-3 3"/></svg>';
  const CHECK_SVG = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12.5l5 5L20 6.5"/></svg>';

  function deviceLabel(d, idx) {
    return (d && d.label) || `声音输入设备 ${idx + 1}（授权后显示名称）`;
  }
  function deviceDisplayName(id) {
    if (!id) return '系统默认输入（跟随 Windows）';
    const i = S.devices.findIndex((d) => d.deviceId === id);
    if (i >= 0) return deviceLabel(S.devices[i], i);
    return '已选择的输入设备（当前未连接）';
  }
  function androidSourceLabel(src) {
    return src === 'playback' ? '系统播放声音（扬声器内录）' : '手机麦克风';
  }
  function updateSourceLabel() {
    const name = ANDROID ? androidSourceLabel(S.androidSource) : deviceDisplayName(S.deviceId);
    setText($('srcName'), name);
    const btn = $('btnSource');
    btn.title = ANDROID
      ? `当前输入通道：${name} · 点击切换麦克风 / 设备播放内录`
      : `当前输入源：${name} · 点击更换麦克风或虚拟跳线`;
  }
  function saveDevice() {
    try { if (S.deviceId) localStorage.setItem(DEVICE_KEY, S.deviceId); else localStorage.removeItem(DEVICE_KEY); } catch (e) { /* ignore */ }
  }

  async function refreshDevices(silent) {
    if (ANDROID) {
      S.devices = []; S.devicesLoaded = true; S.labelsReady = true;
      updateSourceLabel();
      if (S.sheetOpen) renderSourceList();
      return;
    }
    let inputs = [];
    try {
      if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) throw new Error('unsupported');
      const all = await navigator.mediaDevices.enumerateDevices();
      inputs = all.filter((d) => d.kind === 'audioinput' && d.deviceId && d.deviceId !== 'default');
    } catch (e) { inputs = []; }
    if (S.preview && S.devices.some((d) => String(d.deviceId || '').startsWith('mock-'))) return; // 预览演示用
    S.devices = inputs;
    S.devicesLoaded = true;
    S.labelsReady = inputs.some((d) => !!d.label);
    if (S.deviceId && !inputs.some((d) => d.deviceId === S.deviceId)) {
      // 设备已被拔掉或不可见：回到系统默认，避免反复 OverconstrainedError
      S.deviceId = '';
      saveDevice();
    }
    updateSourceLabel();
    if (S.sheetOpen) renderSourceList();
    if (!silent) { /* reserved */ }
  }

  async function ensurePermissionForLabels() {
    if (ANDROID) return;
    if (S.labelsPending || S.running || S.starting) return;
    S.labelsPending = true;
    S.permissionError = '';
    if (S.sheetOpen) setText($('sourceFoot'), '正在请求麦克风权限以读取设备名称…');
    let probeStream = null;
    try {
      probeStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 },
        video: false,
      });
    } catch (e) {
      S.permissionError = mediaErrorInfo(e);
    }
    try { if (probeStream) probeStream.getTracks().forEach((t) => t.stop()); } catch (e) { /* ignore */ }
    S.labelsPending = false;
    await refreshDevices(true);
    if (S.sheetOpen) {
      renderSourceList();
      if (S.permissionError) setText($('sourceFoot'), S.permissionError);
      else setText($('sourceFoot'), S.devices.length ? `找到 ${S.devices.length} 个输入设备 · 声音只在本机处理` : '未发现输入设备 · 请检查系统声音设置');
    }
  }

  function renderAndroidSourceList() {
    const list = $('sourceList');
    if (!list) return;
    const cur = S.androidSource;
    const rows = [
      { key: 'mic', ico: MIC_SVG, nm: '手机麦克风', tag: '麦克风', sub: '实时监听手机麦克风 / 外接麦；声音只在本机端侧推理' },
      { key: 'playback', ico: WAVE_SVG, nm: '获取本设备发出到扬声器的声音', tag: '设备内录', sub: 'Android 10+ 系统播放内录（AudioPlaybackCapture）：抓取本机播放的音乐/直播声；部分播放器禁止内录时会提示' },
    ];
    list.innerHTML = `<div class="src-group">实时检测输入通道 · 二选一</div>` + rows.map((r) => {
      const active = cur === r.key;
      return `<button class="src-row${r.key === 'playback' ? ' virtual' : ''}${active ? ' active' : ''}" type="button" data-src="${r.key}" role="option" aria-selected="${active}">
        <span class="ico">${r.ico}</span>
        <span class="meta"><span class="nm">${r.nm}</span><span class="sub">${r.sub}</span></span>
        <span class="src-tag">${r.tag}</span>
        <span class="src-check">${active ? CHECK_SVG : ''}</span>
      </button>`;
    }).join('');
  }
  function renderSourceList() {
    const list = $('sourceList');
    if (!list) return;
    if (ANDROID) { renderAndroidSourceList(); return; }
    const cur = S.deviceId;
    const items = S.devices.map((d, i) => {
      const nm = deviceLabel(d, i);
      return { d, i, nm, virtual: VIRTUAL_RE.test(nm), labeled: !!d.label };
    });
    let html = '';
    // 系统默认输入
    html += `<button class="src-row default${cur === '' ? ' active' : ''}" type="button" data-dev="__default__" role="option" aria-selected="${cur === ''}">
      <span class="ico">${DEF_SVG}</span>
      <span class="meta"><span class="nm">系统默认输入（跟随 Windows）</span><span class="sub">自动使用 Windows 当前默认的麦克风或已设为默认的虚拟跳线</span></span>
      <span class="src-tag">默认</span>
      <span class="src-check">${cur === '' ? CHECK_SVG : ''}</span>
    </button>`;

    const virtuals = items.filter((x) => x.virtual);
    const physicals = items.filter((x) => !x.virtual);
    const rowHtml = (x) => {
      const active = cur === x.d.deviceId;
      const sub = !x.labeled ? '授权麦克风权限后可显示设备名称' : (x.virtual ? '虚拟跳线 / 系统内录通道 · 适合接入直播、播放器或声卡跳线' : '实体麦克风 / 声卡输入');
      return `<button class="src-row${x.virtual ? ' virtual' : ''}${active ? ' active' : ''}" type="button" data-dev="${esc(x.d.deviceId)}" role="option" aria-selected="${active}">
        <span class="ico">${x.virtual ? WAVE_SVG : MIC_SVG}</span>
        <span class="meta"><span class="nm">${esc(x.nm)}</span><span class="sub">${esc(sub)}</span></span>
        <span class="src-tag">${x.virtual ? '跳线 / 系统' : '麦克风'}</span>
        <span class="src-check">${active ? CHECK_SVG : ''}</span>
      </button>`;
    };
    if (virtuals.length) {
      html += `<div class="src-group">虚拟跳线与系统声音</div>` + virtuals.map(rowHtml).join('');
    }
    if (physicals.length) {
      html += `<div class="src-group">麦克风与实体输入</div>` + physicals.map(rowHtml).join('');
    }
    if (!items.length) {
      const msg = S.labelsPending ? '正在读取输入设备…' : (S.permissionError ? S.permissionError : '未发现声音输入设备 · 点击右下角「刷新设备」');
      html += `<div class="src-empty">${esc(msg)}</div>`;
    }
    list.innerHTML = html;
  }

  function openSourceSheet() {
    if (S.sheetOpen) return;
    if (S.archiveOpen) closeArchiveSheet();
    S.sheetOpen = true;
    const sheet = $('sourceSheet');
    sheet.classList.remove('hidden');
    if (ANDROID) {
      setText($('sourceTitle'), '选择实时检测输入通道');
      const sub = sheet.querySelector('.sheet-sub');
      if (sub) sub.textContent = '安卓端提供两种输入通道，二选一进行实时可疑度检测：① 手机麦克风；② 获取本设备发出到扬声器的声音（Android 10+ 系统播放内录）。切换通道会自动重新接入。';
      setText($('sourceFoot'), '端侧离线推理 · 声音只在本机处理，不上传云端');
    }
    renderSourceList();
    const foot = $('sourceFoot');
    if (!ANDROID && S.devices.length) setText(foot, `找到 ${S.devices.length} 个输入设备 · 声音只在本机处理`);
    else if (!ANDROID) setText(foot, S.labelsPending ? '正在读取设备名称…' : '声音只在本机处理，不上传云端');
    if (!ANDROID && !S.labelsReady && !S.running && !S.starting) {
      ensurePermissionForLabels();
    } else if (!ANDROID && !S.devices.length && !S.labelsPending) {
      refreshDevices(true).then(() => { if (S.sheetOpen) renderSourceList(); });
    }
  }
  function closeSourceSheet() {
    if (!S.sheetOpen) return;
    S.sheetOpen = false;
    $('sourceSheet').classList.add('hidden');
  }

  $('btnSource').addEventListener('click', openSourceSheet);
  $('sourceClose').addEventListener('click', closeSourceSheet);
  $('sourceSheet').addEventListener('click', (e) => { if (e.target === $('sourceSheet')) closeSourceSheet(); });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (S.sheetOpen) closeSourceSheet();
    if (S.archiveOpen) closeArchiveSheet();
  });
  $('sourceList').addEventListener('click', (e) => {
    const row = e.target.closest('.src-row');
    if (!row) return;
    if (ANDROID) {
      const src = row.getAttribute('data-src') || 'mic';
      switchAndroidSource(src);
      return;
    }
    const dev = row.getAttribute('data-dev');
    switchDevice(dev === '__default__' ? '' : dev);
  });
  $('sourceRefresh').addEventListener('click', onRefreshDevices);
  async function onRefreshDevices() {
    if (ANDROID) {
      renderSourceList();
      setText($('sourceFoot'), '端侧离线推理 · 声音只在本机处理，不上传云端');
      showToast('输入通道列表已刷新', '');
      return;
    }
    if (S.refreshBusy) return;
    S.refreshBusy = true;
    $('sourceRefresh').disabled = true;
    const foot = $('sourceFoot');
    setText(foot, '正在重新扫描输入设备…');
    if (!S.running && !S.starting && !S.labelsReady) {
      S.labelsPending = false;
      await ensurePermissionForLabels();
    } else {
      await refreshDevices(true);
      if (S.sheetOpen) renderSourceList();
    }
    if (!S.labelsPending) {
      renderSourceList();
      if (S.permissionError && !S.labelsReady) setText(foot, S.permissionError);
      else if (S.devices.length) setText(foot, `找到 ${S.devices.length} 个输入设备 · 声音只在本机处理`);
      else setText(foot, '未发现输入设备 · 请检查系统声音设置');
    }
    $('sourceRefresh').disabled = false;
    S.refreshBusy = false;
  }
  if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
    let devTimer = 0;
    navigator.mediaDevices.addEventListener('devicechange', () => {
      clearTimeout(devTimer);
      devTimer = setTimeout(() => { refreshDevices(true); }, 350);
    });
  }

  // ------------------------------------------------------------------ //
  // 实时采集（与 lite.js 相同的 16 kHz 单声道 / 关闭降噪回声自动增益）
  // ------------------------------------------------------------------ //
  const WORKLET_CODE = `
    class VtFloatMicProcessor extends AudioWorkletProcessor {
      constructor() { super(); this.buf = new Float32Array(2048); this.n = 0; }
      process(inputs) {
        const ch = inputs[0] && inputs[0][0];
        if (!ch) return true;
        for (let i = 0; i < ch.length; i++) {
          this.buf[this.n++] = ch[i];
          if (this.n >= this.buf.length) { this.port.postMessage(this.buf.slice(0, this.n)); this.n = 0; }
        }
        return true;
      }
    }
    registerProcessor('vt-float-mic-processor', VtFloatMicProcessor);
  `;

  function resampleLinear(input, inRate, outRate) {
    if (inRate === outRate) return input;
    const ratio = inRate / outRate;
    const outLen = Math.max(1, Math.round(input.length / ratio));
    const out = new Float32Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const x = i * ratio;
      const i0 = Math.min(input.length - 1, Math.floor(x));
      const i1 = Math.min(input.length - 1, i0 + 1);
      const f = x - i0;
      out[i] = input[i0] * (1 - f) + input[i1] * f;
    }
    return out;
  }

  function mediaErrorInfo(err) {
    const name = err && err.name;
    if (name === 'NotAllowedError' || name === 'SecurityError') return '麦克风权限被拒绝：请允许访问后重试';
    if (name === 'NotFoundError' || name === 'DevicesNotFoundError') return '未找到可用输入设备：请接入麦克风或虚拟跳线';
    if (name === 'NotReadableError' || name === 'TrackStartError') return '输入设备被占用或无法读取：请更换输入源';
    if (name === 'AbortError') return '输入设备启动被中断，请重试';
    return '无法读取输入设备：' + (err && err.message ? err.message : String(err));
  }

  function sendBinary(f32) {
    const ws = S.ws;
    if (!ws || ws.readyState !== 1) return;
    try { ws.send(f32.buffer); } catch (e) { /* 忽略偶发发送失败 */ }
  }

  async function openStream(deviceId) {
    const baseAudio = { echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 };
    try {
      const constraints = { audio: deviceId ? Object.assign({ deviceId: { exact: deviceId } }, baseAudio) : baseAudio, video: false };
      return await navigator.mediaDevices.getUserMedia(constraints);
    } catch (err) {
      if (deviceId && err && (err.name === 'OverconstrainedError' || err.name === 'NotFoundError' || err.name === 'DevicesNotFoundError')) {
        S.deviceId = ''; saveDevice(); updateSourceLabel();
        return await navigator.mediaDevices.getUserMedia({ audio: baseAudio, video: false });
      }
      throw err;
    }
  }

  async function setupAudioGraph(stream) {
    let ctx;
    try { ctx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 16000, latencyHint: 'interactive' }); }
    catch (e) { ctx = new (window.AudioContext || window.webkitAudioContext)(); }
    S.audioCtx = ctx;
    if (ctx.state === 'suspended') { try { await ctx.resume(); } catch (e) { /* ignore */ } }
    S.source = ctx.createMediaStreamSource(stream);
    const inRate = ctx.sampleRate || 16000;
    const onSamples = (arr) => {
      if (!S.running && !S.starting) return;
      const out = inRate === 16000 ? arr : resampleLinear(arr, inRate, 16000);
      pushRoll(out);
      sendBinary(out);
    };
    let usedWorklet = false;
    if (ctx.audioWorklet && window.AudioWorkletNode) {
      try {
        const blob = new Blob([WORKLET_CODE], { type: 'application/javascript' });
        const url = URL.createObjectURL(blob);
        await ctx.audioWorklet.addModule(url);
        URL.revokeObjectURL(url);
        const node = new AudioWorkletNode(ctx, 'vt-float-mic-processor', { numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1, channelCountMode: 'explicit' });
        node.port.onmessage = (ev) => onSamples(ev.data);
        S.gain = ctx.createGain(); S.gain.gain.value = 0;
        S.source.connect(node); node.connect(S.gain); S.gain.connect(ctx.destination);
        S.node = node; usedWorklet = true;
      } catch (e) { usedWorklet = false; }
    }
    if (!usedWorklet) {
      const proc = ctx.createScriptProcessor(2048, 1, 1);
      proc.onaudioprocess = (ev) => onSamples(new Float32Array(ev.inputBuffer.getChannelData(0)));
      S.gain = ctx.createGain(); S.gain.gain.value = 0;
      S.source.connect(proc); proc.connect(S.gain); S.gain.connect(ctx.destination);
      S.proc = proc;
    }
  }

  function cleanupAudio() {
    try { if (S.node && S.node.port) S.node.port.onmessage = null; } catch (e) { /* ignore */ }
    try { if (S.node) S.node.disconnect(); } catch (e) { /* ignore */ }
    try { if (S.proc) { S.proc.onaudioprocess = null; S.proc.disconnect(); } } catch (e) { /* ignore */ }
    try { if (S.source) S.source.disconnect(); } catch (e) { /* ignore */ }
    try { if (S.gain) S.gain.disconnect(); } catch (e) { /* ignore */ }
    try { if (S.stream) S.stream.getTracks().forEach((t) => t.stop()); } catch (e) { /* ignore */ }
    try { if (S.audioCtx) S.audioCtx.close(); } catch (e) { /* ignore */ }
    S.node = S.proc = S.source = S.gain = S.stream = S.audioCtx = null;
  }
  function closeSocketSilently() {
    const ws = S.ws; S.ws = null;
    if (!ws) return;
    ws.onmessage = null; ws.onerror = null; ws.onclose = null;
    try { ws.close(); } catch (e) { /* ignore */ }
  }

  function resetSessionForStart() {
    S.roll = []; S.rollLen = 0;
    S.recording = false; S.recChunks = []; S.recLen = 0;
    S.stage = 'starting';
    S.targetPct = 0; S.displayPct = 0; S.hasScore = false;
    S.fastActive = false; S.fastPct = 0; S.modelPct = null; S.models = {}; S.rms = null; S.latency = null;
    S.currentKind = null; S.silentStreak = 0;
    S.counts = { real: 0, fake: 0 }; S.total = 0; S.modelCount = 0; S.fastCount = 0;
    S.errorShort = ''; S.stoppedNote = ''; S.audioLevel = 0;
    lastMeterKey = '';
    updateStatsUI();
    updateKindUI();
  }

  function onFast(msg) {
    if (!S.running) return;
    if (S.stage === 'starting') S.stage = 'fast';
    S.fastCount += 1;
    S.fastActive = !!msg.active;
    const p = clamp(Number(msg.pct) || 0, 0, 100);
    S.fastPct = p;
    if (msg.rms_db != null && Number.isFinite(Number(msg.rms_db))) {
      S.rms = Number(msg.rms_db);
      S.audioLevel = clamp((S.rms + 58) / 46, 0, 1);
    } else {
      S.audioLevel = msg.active ? clamp(p / 100, 0.18, 1) : 0.04;
    }
    if (msg.latency_ms != null) S.latency = Number(msg.latency_ms);
    if (msg.active) S.silentStreak = 0; else S.silentStreak += 1;
    if (!msg.active) {
      if (S.currentKind) { S.currentKind = null; updateKindUI(); }
    } else if (!S.currentKind) updateKindUI();

    if (ANDROID) {
      // 安卓端主码表只显示端侧双旗舰模型分，快速声学启发式仅用于判断有没有人声，
      // 不把启发式分数当成 P(AI) 显示（与桌面 v1.53 口径一致）。
      if (S.stage !== 'model') {
        S.targetPct = 0; S.hasScore = false;
        setLiveSub(S.fastActive ? '端侧双旗舰复核中 · 等待首窗' : '环境过静 · 等待人声');
        applyDynamicText();
        setEyebrow('AI 倾向 · ANALYZING');
        document.body.classList.remove('hot');
      } else if (!msg.active && S.silentStreak >= 8) {
        S.stage = 'fast'; S.modelPct = null; S.targetPct = 0; S.hasScore = false;
        S.currentKind = null; updateKindUI();
        setEyebrow('AI 倾向 · ANALYZING');
        applyDynamicText(); setLiveSub('环境过静 · 等待人声');
        document.body.classList.remove('hot');
      }
      updateMicroUI();
      return;
    }

    if (S.stage !== 'model') {
      S.targetPct = msg.active ? p : 0;
      S.hasScore = true;
      applyDynamicText();
      setLiveSub(S.fastActive ? '快速初筛 · 速度优先' : '环境过静 · 等待人声');
      document.body.classList.toggle('hot', S.fastActive && S.targetPct >= ALARM_PCT);
    } else {
      if (!msg.active && S.silentStreak >= 8) {
        S.stage = 'fast'; S.modelPct = null; S.targetPct = 0; S.hasScore = true;
        S.currentKind = null; updateKindUI();
        applyDynamicText(); setEyebrow('声学初筛 · FAST SCAN'); setLiveSub('环境过静 · 等待人声');
        document.body.classList.remove('hot');
      }
    }
    updateMicroUI();
  }

  function onKind(msg) {
    if (!S.running) return;
    if (msg.active && (msg.kind === 'singing' || msg.kind === 'speech')) {
      S.currentKind = { active: true, kind: msg.kind, label: msg.label, confidence: msg.confidence, score: msg.score };
    } else {
      S.currentKind = null;
    }
    updateKindUI();
  }

  function onWindow(msg) {
    if (!S.running) return;
    const p = clamp(Number(msg.p_ai) || 0, 0, 100);
    const isLite = Object.prototype.hasOwnProperty.call(msg, 'record');
    if (isLite) S.isLite = true;
    else if (S.isLite === null) S.isLite = false;
    S.stage = 'model'; S.modelCount += 1; S.modelPct = p; S.targetPct = p; S.hasScore = true;
    S.silentStreak = 0; S.lastModelAt = performance.now();
    if (msg.models && typeof msg.models === 'object') {
      if (msg.models.aasist4 != null) S.models.aasist4 = Number(msg.models.aasist4);
      if (msg.models.spectra != null) S.models.spectra = Number(msg.models.spectra);
    }
    if (msg.kind && msg.kind.active && (msg.kind.kind === 'singing' || msg.kind.kind === 'speech')) {
      S.currentKind = { active: true, kind: msg.kind.kind, label: msg.kind.label, confidence: msg.kind.confidence, score: msg.kind.score };
      updateKindUI();
    } else if (!S.currentKind) updateKindUI();
    if (msg.latency_ms != null) S.latency = Number(msg.latency_ms);
    if (isLite) {
      const rec = msg.record;
      if (rec && (rec.group === 'real' || rec.group === 'fake')) {
        S.counts[rec.group] += 1; S.total += 1; updateStatsUI();
      }
    } else {
      if (p >= 50) S.counts.fake += 1; else S.counts.real += 1;
      S.total += 1; updateStatsUI();
    }
    setEyebrow('AI 倾向 · LIVE FUSION');
    applyDynamicText();
    setLiveSub(`双旗舰复核中 · ${S.modelCount} 窗`);
    document.body.classList.toggle('hot', S.targetPct >= ALARM_PCT);
    updateMicroUI();
    updateFooter();
  }

  function onMicError(msg) {
    const text = msg.message || '实时检测出现异常';
    if (msg.fatal) { failLive(text); return; }
    showToast(text, 'warn');
    if (S.running) setLiveSub('复核模块暂有告警 · 实时检测继续');
  }

  function onSocketMessage(msg) {
    if (!msg || !msg.type) return;
    if (msg.type === 'mic_ready') {
      if (ANDROID) S.androidReady = true;
      if (msg.session_id) S.isLite = true;
      if (S.stage === 'starting') { S.stage = 'fast'; S.fastActive = false; S.hasScore = false; S.targetPct = 0; }
      refreshPrimary();
      if (ANDROID && S.running) setLiveSub('端侧双旗舰复核中 · 等待首窗');
    } else if (msg.type === 'mic_fast') onFast(msg);
    else if (msg.type === 'mic_kind') onKind(msg);
    else if (msg.type === 'mic_window') onWindow(msg);
    else if (msg.type === 'mic_error' || msg.type === 'error') onMicError(msg);
    else if (msg.type === 'mic_stopped') {
      if (ANDROID && (S.running || S.starting)) {
        stopLive('stopped');
        showToast('实时采集已停止', 'warn');
      }
    }
  }

  async function startLive() {
    if (S.running || S.starting) return;
    if (ANDROID) { startLiveAndroid(); return; }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      failLive('当前环境不支持麦克风访问：请用系统浏览器或桌面悬浮窗打开');
      return;
    }
    closeSourceSheet();
    closeArchiveSheet();
    S.starting = true;
    S.running = false;
    resetSessionForStart();
    refreshPrimary();
    let ws;
    try {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      ws = new WebSocket(`${proto}//${location.host}/ws/mic`);
      ws.binaryType = 'arraybuffer';
      S.ws = ws;
      ws.onmessage = (ev) => {
        if (S.ws !== ws) return;
        let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
        onSocketMessage(msg);
      };
      ws.onerror = () => { /* onclose 统一处理 */ };
      ws.onclose = () => {
        if (S.ws !== ws) return;
        S.ws = null;
        const wasActive = S.running || S.starting;
        if (ws._vtClosing) return;
        if (wasActive) failLive('实时检测连接已断开：请确认本地服务仍在运行');
      };
    } catch (e) {
      failLive('无法连接实时检测服务');
      return;
    }
    let stream;
    try {
      stream = await openStream(S.deviceId);
    } catch (err) {
      failLive(mediaErrorInfo(err));
      return;
    }
    if (!S.starting) { try { stream.getTracks().forEach((t) => t.stop()); } catch (e) { /* ignore */ } return; }
    S.stream = stream;
    const track = stream.getAudioTracks()[0];
    const settings = track && track.getSettings ? track.getSettings() : {};
    if (settings.deviceId && settings.deviceId !== S.deviceId) {
      S.deviceId = settings.deviceId; saveDevice(); updateSourceLabel();
    }
    try {
      await setupAudioGraph(stream);
    } catch (err) {
      failLive('音频采集初始化失败：' + (err && err.message ? err.message : String(err)));
      return;
    }
    if (!S.starting) { cleanupAudio(); closeSocketSilently(); return; }
    S.starting = false;
    S.running = true;
    document.body.classList.add('running');
    S.stage = 'starting';
    startTimer();
    updateButtons();
    refreshPrimary();
    updateSourceLabel();
    // 启动后设备名称通常已可读取（权限已授予）
    refreshDevices(true).then(() => {
      if (!S.labelsReady && !S.sheetOpen) return;
    });
    // 提示复核阶段切换（不覆盖错误状态）
    if (S.modelTimer) clearInterval(S.modelTimer);
    S.modelTimer = setInterval(() => {
      if (S.running && S.stage === 'model' && !S.currentKind) { updateKindUI(); }
    }, 2500);
  }

  function cleanupActive() {
    if (S.recording) finishRecording(true, '');
    stopTimer();
    cleanupAudio();
    if (S.ws) S.ws._vtClosing = true;
    closeSocketSilently();
    S.starting = false; S.running = false;
    document.body.classList.remove('running', 'hot');
    updateRecUI();
  }

  // ---- Android 原生采集通道：WebSocket 纯作 PCM/JSON 传输，采集由前台 CaptureService 完成 ----
  function androidSetBridgeCallbacks() {
    window.__vtCaptureReady = function (ok, msg) {
      if (ok) {
        if (!S.starting && !S.running) return;
        S.starting = false; S.running = true;
        document.body.classList.add('running');
        if (S.stage !== 'fast' && S.stage !== 'model') S.stage = 'starting';
        startTimer();
        refreshPrimary();
        updateSourceLabel();
        setLiveSub('原生采集中 · 等待首个声学窗口');
        showToast(msg || '已开始实时检测', '');
      } else {
        failLive(msg || '无法启动采集');
      }
    };
    window.__vtCaptureStopped = function () { /* stopLive 已更新界面 */ };
    window.__vtOverlayReady = function (ok, msg) {
      showToast(msg || (ok ? '悬浮码表已开启' : '无法开启悬浮码表'), ok ? '' : 'warn');
    };
    window.__vtModelsChanged = function (ok, msg) {
      showToast(msg || '', ok ? '' : 'warn');
    };
  }
  function startLiveAndroid() {
    closeSourceSheet();
    closeArchiveSheet();
    S.starting = true; S.running = false;
    resetSessionForStart();
    refreshPrimary();
    updateSourceLabel();
    setLiveSub('正在连接本机原生采集…');
    let ws;
    try {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      ws = new WebSocket(`${proto}//${location.host}/ws/mic`);
      ws.binaryType = 'arraybuffer';
      S.ws = ws;
      ws.onmessage = (ev) => {
        if (S.ws !== ws) return;
        if (ev.data instanceof ArrayBuffer) {
          if (!S.starting && !S.running) return;
          const f32 = new Float32Array(ev.data);
          pushRoll(f32);
          return;
        }
        let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
        onSocketMessage(msg);
      };
      ws.onerror = () => { /* onclose 统一处理 */ };
      ws.onclose = () => {
        if (S.ws !== ws) return;
        S.ws = null;
        if (ws._vtClosing) return;
        if (S.running || S.starting) failLive('实时检测连接已断开：请点击「开始检测」重新连接');
      };
      ws.onopen = () => {
        if (S.ws !== ws || !S.starting) return;
        try {
          NativeBridge.prepareCapture(S.androidSource);
        } catch (e) {
          failLive('无法调用安卓原生采集：' + (e && e.message ? e.message : e));
        }
      };
    } catch (e) {
      failLive('无法连接本机实时检测服务');
      return;
    }
    if (S.modelTimer) clearInterval(S.modelTimer);
    S.modelTimer = setInterval(() => {
      if (S.running && S.stage === 'model' && !S.currentKind) updateKindUI();
    }, 2500);
  }
  function switchAndroidSource(src) {
    src = src === 'playback' ? 'playback' : 'mic';
    closeSourceSheet();
    if (src === S.androidSource) return;
    S.androidSource = src;
    try { localStorage.setItem(ANDROID_SRC_KEY, src); } catch (e) { /* ignore */ }
    updateSourceLabel();
    if (S.running || S.starting) {
      stopLive('switch');
      resetSessionForStart();
      refreshPrimary();
      showToast('已切换输入通道：' + androidSourceLabel(src), '');
      startLive();
    } else {
      showToast('已选择输入通道：' + androidSourceLabel(src), '');
      if (S.stage === 'stopped' || S.stage === 'error') {
        S.stage = 'idle'; S.stoppedNote = ''; S.errorShort = '';
        refreshPrimary(); updateKindUI(); updateMicroUI();
      }
    }
  }

  function stopLive(reason) {
    const was = S.running || S.starting;
    if (!was && reason !== 'error') { if (reason !== 'switch') return; }
    cleanupActive();
    if (ANDROID && reason !== 'switch') {
      try { NativeBridge.stopCapture(); } catch (e) { /* ignore */ }
    }
    S.currentKind = null; S.fastActive = false; S.hasScore = false; S.targetPct = 0; S.audioLevel = 0;
    if (reason === 'switch') return; // 由 switchDevice 立即重新 startLive
    if (reason === 'error') {
      S.stage = 'error';
    } else {
      S.stage = 'stopped';
      if (S.total > 0) {
        S.stoppedNote = S.isLite === false
          ? `本次复核 ${S.total} 窗 · 真唱 ${pad2(S.counts.real)} / 假唱 ${pad2(S.counts.fake)}`
          : `本次真唱 ${pad2(S.counts.real)} 段 / 假唱 ${pad2(S.counts.fake)} 段 · 切片保存在网页端`;
      } else {
        S.stoppedNote = S.isLite === false ? '本次未产生复核窗口，已关闭检测' : '本次未检测到有效人声，未生成切片';
      }
    }
    refreshPrimary();
    updateKindUI();
    updateStatsUI();
    updateSourceLabel();
  }

  function failLive(text) {
    cleanupActive();
    if (ANDROID) { try { NativeBridge.stopCapture(); } catch (e) { /* ignore */ } }
    S.errorShort = text || '实时检测出现异常';
    S.stage = 'error';
    S.currentKind = null; S.fastActive = false; S.hasScore = false; S.targetPct = 0; S.audioLevel = 0;
    lastVerdict = ''; lastSub = ''; lastEyebrow = ''; lastLive = ''; lastLiveSub = '';
    refreshPrimary();
    updateKindUI();
    updateSourceLabel();
    showToast(S.errorShort, 'err');
  }

  function switchDevice(id) {
    closeSourceSheet();
    if (id === S.deviceId) return;
    S.deviceId = id || '';
    saveDevice();
    updateSourceLabel();
    const active = S.running || S.starting;
    const shortName = deviceDisplayName(S.deviceId);
    if (active) {
      stopLive('switch');
      resetSessionForStart();
      refreshPrimary();
      showToast('已切换输入源：' + (shortName.length > 22 ? shortName.slice(0, 22) + '…' : shortName), '');
      startLive();
    } else {
      showToast('已选择输入源：' + (shortName.length > 22 ? shortName.slice(0, 22) + '…' : shortName), '');
      if (S.stage === 'stopped' || S.stage === 'error') {
        S.stage = 'idle'; S.stoppedNote = ''; S.errorShort = '';
        refreshPrimary(); updateKindUI(); updateMicroUI();
      }
    }
  }

  $('btnToggle').addEventListener('click', () => {
    if (S.starting || S.stage === 'starting') return;
    if (S.running) {
      stopLive('stopped');
      showToast('检测已关闭', '');
    } else {
      startLive();
    }
  });

  // ------------------------------------------------------------------ //
  // 窗口控制（原生悬浮窗）
  // ------------------------------------------------------------------ //
  function postHost(obj) {
    try { if (window.chrome && window.chrome.webview) window.chrome.webview.postMessage(JSON.stringify(obj)); } catch (e) { /* ignore */ }
  }
  function setPinUI(pinned) {
    S.pin = !!pinned;
    const b = $('btnPin');
    b.classList.toggle('on', S.pin);
    b.classList.toggle('off', !S.pin);
    b.title = S.pin ? '已固定置顶 · 点击取消置顶' : '未置顶 · 点击固定置顶';
    b.setAttribute('aria-pressed', String(S.pin));
  }
  setPinUI(true);
  $('btnPin').addEventListener('click', () => {
    const next = !S.pin;
    setPinUI(next);
    postHost({ type: 'pin', pinned: next });
  });
  // 循环切换机器形态（立式声塔 → 横控台 → 环舱 → 战术声鉴匣）；界面重排并通知原生窗口调整到对应尺寸
  function toggleOrientation() {
    S.formIndex = (S.formIndex + 1) % FORMS.length;
    const f = FORMS[S.formIndex];
    try {
      localStorage.setItem(FORM_KEY, String(S.formIndex));
      localStorage.setItem(ORIENT_KEY_V2, f.orient);
    } catch (e) { /* ignore */ }
    layout();
    initDust();
    if (HAS_HOST) postHost({ type: 'resize', width: S.SW, height: S.SH });
    showToast('已切换为' + f.toast, '');
  }
  if ($('btnRotate')) $('btnRotate').addEventListener('click', toggleOrientation);
  if ($('btnMin')) $('btnMin').addEventListener('click', () => { postHost({ type: 'minimize' }); });
  $('btnClose').addEventListener('click', () => {
    if (ANDROID) {
      if (S.running || S.starting) stopLive('stopped');
      showToast('已关闭检测 · 可点击底部「实时」重新进入', '');
      return;
    }
    if (S.running || S.starting) stopLive('stopped');
    postHost({ type: 'close' });
    if (!HAS_HOST) { try { window.close(); } catch (e) { /* ignore */ } }
  });
  if (window.chrome && window.chrome.webview && window.chrome.webview.addEventListener) {
    window.chrome.webview.addEventListener('message', (ev) => {
      let m = ev.data;
      if (typeof m === 'string') { try { m = JSON.parse(m); } catch (e) { return; } }
      if (!m || !m.type) return;
      if (m.type === 'pinState') setPinUI(!!m.pinned);
    });
  }
  // 按住机身金属外壳 / 屏幕 / 顶栏即拖动整个悬浮窗（按钮和输入面板除外）
  document.addEventListener('pointerdown', (e) => {
    if (!HAS_HOST || e.button !== 0) return;
    if (e.target.closest('button, input, a, label, .source-sheet, .archive-sheet, .win-ctrl, .palette-bar, .toast')) return;
    if (e.target.closest('#towerRig') || e.target === document.body) postHost({ type: 'drag' });
  });

  // ------------------------------------------------------------------ //
  // 最近 3 分钟滚动缓存 / 手动录制 / 录音档案舱
  // ------------------------------------------------------------------ //
  function pushRoll(arr) {
    if (!arr || !arr.length) return;
    S.roll.push(arr);
    S.rollLen += arr.length;
    while (S.rollLen > ROLL_MAX && S.roll.length) {
      const first = S.roll[0];
      const over = S.rollLen - ROLL_MAX;
      if (first.length <= over) { S.roll.shift(); S.rollLen -= first.length; }
      else { S.roll[0] = first.subarray(over); S.rollLen -= over; }
    }
    // 手动录制：单独累积从点击「录制」开始的真实采样，结束或达到 3 分钟上限时整段存进档案
    if (S.recording) {
      const remain = ROLL_MAX - S.recLen;
      if (remain > 0) {
        const piece = arr.length > remain ? arr.subarray(0, remain).slice() : arr.slice();
        S.recChunks.push(piece);
        S.recLen += piece.length;
      }
      if (S.recLen >= ROLL_MAX) finishRecording(true, '已达到 3 分钟上限，自动结束录制并存入档案');
    }
  }
  function getLatestSamples(count) {
    const want = Math.max(1, Math.min(count, S.rollLen));
    const out = new Float32Array(want);
    let need = want, pos = want;
    for (let i = S.roll.length - 1; i >= 0 && need > 0; i--) {
      const c = S.roll[i];
      const take = Math.min(need, c.length);
      pos -= take;
      out.set(c.subarray(c.length - take), pos);
      need -= take;
    }
    return need > 0 ? out.subarray(pos) : out;
  }
  function encodeWavChunks(chunks, total) {
    if (!chunks || !chunks.length || !total) return null;
    const n = Math.min(total, ROLL_MAX);
    const buf = new ArrayBuffer(44 + n * 2);
    const v = new DataView(buf);
    const wstr = (off, s) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)); };
    wstr(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); wstr(8, 'WAVE');
    wstr(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, ROLL_SR, true); v.setUint32(28, ROLL_SR * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
    wstr(36, 'data'); v.setUint32(40, n * 2, true);
    const pcm = new Int16Array(buf, 44, n);
    let o = 0;
    for (const c of chunks) {
      for (let i = 0; i < c.length && o < n; i++) {
        const s = clamp(c[i], -1, 1);
        pcm[o++] = s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7fff);
      }
    }
    return new Blob([buf], { type: 'audio/wav' });
  }
  function encodeRollWav() { return encodeWavChunks(S.roll, S.rollLen); }
  function mockRoll(seconds) {
    const n = Math.floor(seconds * ROLL_SR);
    const arr = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      const t = i / ROLL_SR;
      const env = 0.42 + 0.32 * Math.sin(t * 2.1) + 0.18 * Math.sin(t * 5.3 + 1.2);
      const v = Math.sin(2 * Math.PI * 196 * t + Math.sin(t * 3) * 1.8) * 0.55
        + Math.sin(2 * Math.PI * 392 * t) * 0.28 + Math.sin(2 * Math.PI * 784 * t) * 0.12
        + (Math.random() - 0.5) * 0.12;
      arr[i] = clamp(v * env * 0.5, -0.9, 0.9);
    }
    return arr;
  }
  function fmtClipDur(sec) {
    const s = Math.max(0, Number(sec) || 0);
    return s >= 10 ? s.toFixed(1) + ' 秒' : s.toFixed(2) + ' 秒';
  }
  function fmtClipSize(bytes) {
    const b = Number(bytes) || 0;
    if (b >= 1048576) return (b / 1048576).toFixed(2) + ' MB';
    return Math.max(1, Math.round(b / 1024)) + ' KB';
  }
  function updateArchiveBadge() {
    const badge = $('archiveBadge');
    if (badge) {
      badge.textContent = String(S.clips.length);
      badge.classList.toggle('hidden', S.clips.length === 0);
    }
    setText($('archiveCount'), `${S.clips.length} 条`);
  }
  function updateArchiveBuffer() {
    const btn = $('archiveSave'), sub = $('archiveBuffer');
    if (!btn || !sub) return;
    const sec = S.rollLen / ROLL_SR;
    if (S.clipBusy) {
      btn.disabled = true;
      sub.textContent = '正在写入本机录音档案…';
      return;
    }
    btn.disabled = sec < 0.35;
    if (sec < 0.35) sub.textContent = '尚未捕获声音 · 等待开始检测';
    else sub.textContent = `已缓存 ${sec.toFixed(1)} 秒 / 180 秒 · ${S.running || S.starting ? '检测中持续滚动' : '可保存'}`;
  }
  async function loadClips(silent) {
    try {
      const r = await fetch('/api/float/clips', { cache: 'no-store' });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
      S.clips = Array.isArray(d.clips) ? d.clips : [];
      S.clipProfile = d.profile || S.clipProfile || (S.isLite ? 'lite' : 'full');
      updateArchiveBadge();
      renderClipList();
      return true;
    } catch (e) {
      if (!silent) {
        setText($('archiveFoot'), '读取列表失败：' + (e.message || e));
        showToast('读取录音档案失败', 'error');
      }
      return false;
    }
  }
  function stopClipAudio() {
    if (S.clipAudio) { try { S.clipAudio.pause(); } catch (e) { /* ignore */ } S.clipAudio = null; }
    S.clipPlayingName = '';
  }
  function toggleClipPlay(clip) {
    if (S.clipPlayingName === clip.name) { stopClipAudio(); renderClipList(); return; }
    stopClipAudio();
    try {
      const a = new Audio(clip.url + (clip.url.includes('?') ? '&' : '?') + 't=' + Date.now());
      S.clipAudio = a; S.clipPlayingName = clip.name;
      renderClipList();
      a.onended = () => { if (S.clipAudio === a) { S.clipAudio = null; S.clipPlayingName = ''; renderClipList(); } };
      a.onerror = () => { if (S.clipAudio === a) { S.clipAudio = null; S.clipPlayingName = ''; renderClipList(); } showToast('试听失败：无法读取该录音', 'error'); };
      a.play().catch(() => { if (S.clipAudio === a) { S.clipAudio = null; S.clipPlayingName = ''; renderClipList(); } showToast('未能播放该录音', 'warn'); });
    } catch (e) {
      S.clipAudio = null; S.clipPlayingName = ''; renderClipList();
      showToast('试听失败', 'error');
    }
  }
  function openClipIdentify(clip) {
    stopClipAudio();
    if (ANDROID) {
      try {
        NativeBridge.openAnalyze(clip.name);
        showToast('已送入端侧文件鉴定', '');
        return;
      } catch (e) { showToast('无法打开音频鉴定：' + (e && e.message ? e.message : e), 'error'); return; }
    }
    const base = S.clipProfile === 'lite' ? '/lite' : '/';
    const rel = base + '?clip=' + encodeURIComponent(clip.name);
    const abs = location.origin + rel;
    if (HAS_HOST) {
      postHost({ type: 'openBrowser', url: abs });
      showToast('已送到网页版音频鉴定', '');
    } else {
      const w = window.open(abs, '_blank');
      if (!w) location.href = abs;
    }
  }
  function renderClipList() {
    const box = $('archiveList');
    if (!box) return;
    box.innerHTML = '';
    if (!S.clips.length) {
      const em = document.createElement('div');
      em.className = 'archive-empty';
      em.textContent = '还没有保存的音频。开始检测后点击上方「保存最近 3 分钟音频」，或点击计时旁的「录制」「存前3分」，就会出现在这里。';
      box.appendChild(em);
      return;
    }
    S.clips.forEach((c) => {
      const row = document.createElement('div');
      row.className = 'clip-row';
      const ico = document.createElement('div'); ico.className = 'clip-ico'; ico.textContent = '♪';
      const meta = document.createElement('div'); meta.className = 'clip-meta';
      const nm = document.createElement('div'); nm.className = 'clip-name'; nm.textContent = c.name; nm.title = c.name;
      const sub = document.createElement('div'); sub.className = 'clip-sub';
      sub.textContent = `${fmtClipDur(c.duration_s)} · ${fmtClipSize(c.size)} · ${c.created_at || ''}`;
      meta.appendChild(nm); meta.appendChild(sub);
      const btns = document.createElement('div'); btns.className = 'clip-btns';
      const bPlay = document.createElement('button');
      const playing = S.clipPlayingName === c.name;
      bPlay.type = 'button'; bPlay.className = 'clip-btn' + (playing ? ' playing' : '');
      bPlay.textContent = playing ? '■ 停止' : '▶ 试听';
      bPlay.addEventListener('click', () => toggleClipPlay(c));
      const bGo = document.createElement('button');
      bGo.type = 'button'; bGo.className = 'clip-btn go'; bGo.textContent = '音频鉴定';
      bGo.title = '用网页版音频鉴定分析这份录音';
      bGo.addEventListener('click', () => openClipIdentify(c));
      btns.appendChild(bPlay); btns.appendChild(bGo);
      row.appendChild(ico); row.appendChild(meta); row.appendChild(btns);
      box.appendChild(row);
    });
  }
  function openArchiveSheet() {
    if (S.archiveOpen) return;
    if (S.sheetOpen) closeSourceSheet();
    S.archiveOpen = true;
    const sh = $('archiveSheet');
    if (sh) sh.classList.remove('hidden');
    updateArchiveBuffer();
    renderClipList();
    loadClips(true);
  }
  function closeArchiveSheet() {
    if (!S.archiveOpen) return;
    S.archiveOpen = false;
    stopClipAudio();
    const sh = $('archiveSheet');
    if (sh) sh.classList.add('hidden');
  }
  function clipStampName(prefix) {
    const d = new Date();
    const p2 = (n) => String(n).padStart(2, '0');
    return `${prefix}_${d.getFullYear()}${p2(d.getMonth() + 1)}${p2(d.getDate())}_${p2(d.getHours())}${p2(d.getMinutes())}${p2(d.getSeconds())}.wav`;
  }
  async function uploadClip(wav, prefix, okMsg) {
    const fd = new FormData();
    fd.append('file', wav, clipStampName(prefix));
    try {
      const r = await fetch('/api/float/clips', { method: 'POST', body: fd });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.detail || ('HTTP ' + r.status));
      showToast(okMsg, '');
      await loadClips(true);
      updateArchiveBuffer();
      updateRecUI();
      return true;
    } catch (e) {
      showToast('保存失败：' + (e.message || e), 'error');
      return false;
    }
  }
  function updateRecUI() {
    const btn = $('recBtn'), txt = $('recText'), qs = $('quickSaveBtn');
    if (!btn && !qs) return;
    const liveNow = !!(S.running && !S.starting);
    if (btn) {
      btn.classList.toggle('recording', S.recording);
      btn.disabled = !S.recording && !liveNow;
      if (txt) txt.textContent = S.recording ? '停止' : '录制';
      btn.setAttribute('aria-pressed', String(S.recording));
      btn.setAttribute('aria-label', S.recording ? '停止录制并存入录音档案' : '开始录制');
      if (S.recording) btn.title = `正在录制 ${((performance.now() - S.recStartedAt) / 1000).toFixed(1)} 秒 · 点击结束并存入录音档案`;
      else btn.title = liveNow ? '开始录制 · 再次点击结束并存入录音档案' : '先开始检测，再点击录制';
    }
    if (qs) {
      const sec = S.rollLen / ROLL_SR;
      qs.disabled = S.clipBusy || sec < 0.35;
      qs.title = sec >= 0.35
        ? `直接把最近 ${Math.min(ROLL_MAX_SECONDS, sec).toFixed(0)} 秒（最多 3 分钟）音频存入录音档案`
        : '开始检测捕获声音后，可一键存入最近 3 分钟音频';
    }
  }
  function startRecording() {
    if (S.recording) return;
    if (!S.running || S.starting) { showToast('请先点击「开始检测」，再开始录制', 'warn'); return; }
    S.recording = true; S.recChunks = []; S.recLen = 0; S.recStartedAt = performance.now();
    updateRecUI();
    showToast('开始录制 · 再次点击「停止」结束并存入档案', '');
  }
  function finishRecording(auto, note) {
    if (!S.recording) return;
    const chunks = S.recChunks, len = S.recLen;
    S.recording = false; S.recChunks = []; S.recLen = 0;
    updateRecUI();
    const sec = len / ROLL_SR;
    if (sec < 0.35) {
      if (!auto) showToast('录制时间太短，未保存', 'warn');
      return;
    }
    const wav = encodeWavChunks(chunks, len);
    if (!wav) { showToast('录制编码失败，未保存', 'error'); return; }
    uploadClip(wav, '浮窗录制', note || `已结束录制并存入档案（${sec.toFixed(1)} 秒）`);
  }
  async function saveRollClip() {
    if (S.clipBusy) return;
    if (S.rollLen / ROLL_SR < 0.35) { showToast('还没有捕获到声音，先开始检测', 'warn'); return; }
    const wav = encodeRollWav();
    if (!wav) { showToast('当前缓存为空', 'warn'); return; }
    S.clipBusy = true; updateArchiveBuffer(); updateRecUI();
    const btn = $('archiveSave');
    if (btn) btn.classList.add('saving');
    const savedSec = S.rollLen / ROLL_SR;
    try {
      await uploadClip(wav, '浮窗录音', `已保存最近 ${savedSec.toFixed(1)} 秒音频`);
    } finally {
      S.clipBusy = false;
      if (btn) btn.classList.remove('saving');
      updateArchiveBuffer(); updateRecUI();
    }
  }
  async function quickSaveRoll() {
    if (S.clipBusy) return;
    if (S.rollLen / ROLL_SR < 0.35) { showToast('还没有捕获到声音，先开始检测', 'warn'); return; }
    const wav = encodeRollWav();
    if (!wav) { showToast('当前缓存为空', 'warn'); return; }
    const savedSec = S.rollLen / ROLL_SR;
    S.clipBusy = true;
    const qs = $('quickSaveBtn');
    if (qs) qs.classList.add('saving');
    updateArchiveBuffer(); updateRecUI();
    try {
      await uploadClip(wav, '浮窗录音', `已存入档案 · 最近 ${savedSec.toFixed(1)} 秒音频`);
    } finally {
      S.clipBusy = false;
      if (qs) qs.classList.remove('saving');
      updateArchiveBuffer(); updateRecUI();
    }
  }
  async function openClipDir() {
    if (ANDROID) {
      try { NativeBridge.openClipDir(); } catch (e) { showToast('无法打开目录：' + (e && e.message ? e.message : e), 'error'); }
      return;
    }
    try {
      const r = await fetch('/api/float/clips/open', { method: 'POST' });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.detail || ('HTTP ' + r.status));
      showToast('已打开录音保存目录', '');
    } catch (e) {
      showToast('打开目录失败：' + (e.message || e), 'error');
    }
  }
  if ($('btnArchive')) $('btnArchive').addEventListener('click', () => { if (S.archiveOpen) closeArchiveSheet(); else openArchiveSheet(); });
  if ($('archiveClose')) $('archiveClose').addEventListener('click', closeArchiveSheet);
  if ($('archiveSheet')) $('archiveSheet').addEventListener('click', (e) => { if (e.target === $('archiveSheet')) closeArchiveSheet(); });
  if ($('archiveSave')) $('archiveSave').addEventListener('click', saveRollClip);
  if ($('archiveOpenDir')) $('archiveOpenDir').addEventListener('click', openClipDir);
  if ($('archiveRefresh')) $('archiveRefresh').addEventListener('click', () => { loadClips(false).then((ok) => { if (ok) showToast('录音列表已刷新', ''); }); });
  if ($('recBtn')) $('recBtn').addEventListener('click', () => { if (S.recording) finishRecording(false); else startRecording(); });
  if ($('quickSaveBtn')) $('quickSaveBtn').addEventListener('click', quickSaveRoll);
  setInterval(() => {
    if (S.archiveOpen) updateArchiveBuffer();
    if (S.recording || S.running) updateRecUI();
  }, 300);

  // ------------------------------------------------------------------ //
  // 热度警报：可疑度达到 70% 即报警，越高整体配色越红 + 黄色三角警示闪烁
  // ------------------------------------------------------------------ //
  function applyHeat(heat) {
    const q = Math.round(clamp(heat, 0, 1) * 100) / 100;
    if (q === lastHeatKey) return;
    lastHeatKey = q;
    S.heat = q;
    const stage = $('towerRig');
    if (stage) stage.style.setProperty('--heat', q.toFixed(2));
    const base = baseTheme || resolveTheme();
    const tP = q > 0.01 ? mixHex(base.p, '#FF2E2E', q * 0.80) : base.p;
    const tH = q > 0.01 ? mixHex(base.h, '#FF5838', q * 0.72) : base.h;
    const tS = q > 0.01 ? mixHex(base.s, '#FF2A2A', q * 0.80) : base.s;
    const st = document.body.style;
    st.setProperty('--p', tP); st.setProperty('--h', tH); st.setProperty('--s', tS);
    st.setProperty('--prgb', rgbCsv(tP)); st.setProperty('--hrgb', rgbCsv(tH)); st.setProperty('--srgb', rgbCsv(tS));
    activeRgb = { p: rgbCsv(tP), h: rgbCsv(tH), s: rgbCsv(tS) };
    const liveScore = S.hasScore && (S.stage === 'fast' || S.stage === 'model');
    const pctNow = liveScore ? S.displayPct : 0;
    const on = pctNow >= ALARM_PCT;
    const crit = pctNow >= CRIT_PCT;
    document.body.classList.toggle('threat', on);
    document.body.classList.toggle('critical', crit);
    const badge = $('alarmBadge');
    if (badge) {
      badge.classList.toggle('on', on);
      badge.classList.toggle('crit', crit);
      badge.title = on ? `警报：可疑度 ${pctNow.toFixed(1)}% · 已触发 ${ALARM_PCT}% 报警线` : `警报：可疑度达到 ${ALARM_PCT}% 时触发`;
    }
  }

  // ------------------------------------------------------------------ //
  // 屏幕音波：完全由当前实时音频采样驱动（示波波形 + 倒影 + 故障撕裂）
  // ------------------------------------------------------------------ //
  function hash01(seed) {
    let x = (seed | 0) + 0x9e3779b9;
    x = Math.imul(x ^ (x >>> 16), 0x85ebca6b);
    x = Math.imul(x ^ (x >>> 13), 0xc2b2ae35);
    return ((x ^ (x >>> 16)) >>> 0) / 4294967296;
  }
  // 指针码表：弧线刻度 -122°…+122°，70%（+48.8°）起进入红区
  function buildDialSvg() {
    const svg = $('dialSvg');
    if (!svg) return;
    const pol = (a, r) => { const rad = a * Math.PI / 180; return [50 + r * Math.sin(rad), 50 - r * Math.cos(rad)]; };
    const arc = (a0, a1, r) => {
      const p0 = pol(a0, r), p1 = pol(a1, r);
      const large = (a1 - a0) > 180 ? 1 : 0;
      return `M${p0[0].toFixed(2)} ${p0[1].toFixed(2)}A${r} ${r} 0 ${large} 1 ${p1[0].toFixed(2)} ${p1[1].toFixed(2)}`;
    };
    let h = '';
    h += `<path class="d-arc" d="${arc(-122, 122, 38)}"/>`;
    h += `<path class="d-inner" d="${arc(-122, 122, 29.5)}"/>`;
    const redStart = -122 + clamp(ALARM_PCT, 0, 100) / 100 * 244;
    h += `<path class="d-red" d="${arc(redStart, 122, 38)}"/>`;
    for (let i = 0; i <= 20; i++) {
      const a = -122 + i / 20 * 244;
      const major = i % 5 === 0;
      const p1 = pol(a, major ? 32.8 : 35.2), p2 = pol(a, 39.3);
      const cls = 'd-tick' + (major ? '' : ' minor') + ((i / 20 * 100) >= ALARM_PCT - 0.001 ? ' hot' : '');
      h += `<line class="${cls}" x1="${p1[0].toFixed(2)}" y1="${p1[1].toFixed(2)}" x2="${p2[0].toFixed(2)}" y2="${p2[1].toFixed(2)}"/>`;
    }
    svg.innerHTML = h;
  }
  const eqBars = (() => { const e = $('eq'); return e ? Array.from(e.querySelectorAll('i')) : []; })();
  let lastEqAt = 0;
  // 直接用最近 2048 个真实采样计算当前电平（dBFS 映射到 0…1），
  // 让指针码表、频率柱、粒子强度与屏幕音波使用同一份实时音频数据
  function recentLevel() {
    if (S.rollLen > 32 && (S.running || S.starting)) {
      const n = Math.min(S.rollLen, 2048);
      const d = getLatestSamples(n);
      let sum = 0;
      for (let i = 0; i < d.length; i++) sum += d[i] * d[i];
      const rms = Math.sqrt(sum / Math.max(1, d.length));
      const db = 20 * Math.log10(Math.max(rms, 1e-5));
      return clamp((db + 58) / 46, 0.02, 1);
    }
    return 0;
  }
  function updateEqBars(ts) {
    if (!eqBars.length) return;
    if (ts - lastEqAt < 45) return;
    lastEqAt = ts;
    const hasAudio = S.rollLen > 64 && (S.running || S.starting);
    const d = hasAudio ? getLatestSamples(Math.min(S.rollLen, 1536)) : null;
    for (let b = 0; b < eqBars.length; b++) {
      let v = 0.12;
      if (d && d.length >= eqBars.length * 4) {
        const seg = d.length / eqBars.length;
        const a = Math.floor(b * seg), e = Math.max(a + 1, Math.floor((b + 1) * seg));
        let sum = 0, peak = 0;
        for (let i = a; i < e && i < d.length; i++) {
          const s = d[i]; sum += s * s; const av = Math.abs(s); if (av > peak) peak = av;
        }
        const rms = Math.sqrt(sum / Math.max(1, e - a));
        v = clamp(0.14 + rms * 5.2 + peak * 1.8, 0.14, 1);
      }
      eqBars[b].style.transform = `scaleY(${v.toFixed(2)})`;
    }
  }
  function drawWave(ts, lvl) {
    const cv = $('waveCanvas');
    if (!cv) return;
    if (!waveSized) resizeWaveCanvas();
    const ctx = cv.getContext('2d');
    if (!ctx || !waveW || !waveH) return;
    ctx.setTransform(waveDpr, 0, 0, waveDpr, 0, 0);
    ctx.clearRect(0, 0, waveW, waveH);
    const w = waveW, h = waveH;
    const live = S.running || S.starting;
    const active = S.hasScore && (S.stage === 'fast' || S.stage === 'model');
    const pct = active ? S.displayPct : 0;
    const heat = clamp((pct - 35) / 65, 0, 1);
    const base = baseTheme || resolveTheme();
    const rgbHex = heat > 0.01 ? mixHex(base.p, '#FF2E2E', heat * 0.82) : base.p;
    const rgb = rgbCsv(rgbHex);
    const rgbGhost = heat > 0.01 ? '255, 96, 72' : activeRgb.s;
    const rgbRed = heat > 0.01 ? '255, 60, 46' : '255, 70, 62';
    const midY = h * 0.585;
    const amp = h * 0.165;
    const data = (live && S.rollLen > 32) ? getLatestSamples(Math.min(S.rollLen, WAVE_SPAN)) : null;
    ctx.save();
    ctx.lineJoin = 'miter';
    ctx.lineCap = 'butt';
    if (!data) {
      // 没有实时音频时只保留虚线基线，不画装饰性假波
      ctx.strokeStyle = `rgba(${rgb}, .20)`;
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 5]);
      ctx.beginPath(); ctx.moveTo(0, midY); ctx.lineTo(w, midY); ctx.stroke();
      ctx.restore();
      return;
    }
    // 真实采样分列：每列取该时间片内的峰值（保留正负方向），波形形状与振幅严格跟随当前音频
    const N = Math.max(24, Math.round(w / 2));
    const xs = new Float32Array(N + 1), ys = new Float32Array(N + 1);
    const len = data.length;
    for (let i = 0; i <= N; i++) {
      const i0 = Math.min(len - 1, Math.floor(i / N * len));
      const i1 = Math.max(i0 + 1, Math.min(len, Math.floor((i + 1) / N * len) + 1));
      let mx = -1, mn = 1;
      for (let k = i0; k < i1 && k < len; k++) {
        const s = data[k];
        if (s > mx) mx = s;
        if (s < mn) mn = s;
      }
      const peak = Math.abs(mx) >= Math.abs(mn) ? mx : mn;
      xs[i] = i / N * w;
      ys[i] = midY - clamp(peak * 0.9, -1, 1) * amp;
    }
    const trace = (dx, dy, color, lw, blur, alpha) => {
      ctx.save();
      ctx.globalCompositeOperation = 'lighter';
      ctx.globalAlpha = alpha;
      ctx.strokeStyle = color;
      ctx.lineWidth = lw;
      ctx.shadowColor = color;
      ctx.shadowBlur = blur;
      ctx.beginPath();
      let py = ys[0] + dy;
      ctx.moveTo(-4 + dx, py);
      for (let i = 1; i <= N; i++) {
        const px = xs[i] + dx, y = ys[i] + dy;
        ctx.lineTo(px, py);
        ctx.lineTo(px, y);
        py = y;
      }
      ctx.lineTo(w + 4 + dx, py);
      ctx.stroke();
      ctx.restore();
    };
    // 底部倒影：同一份真实采样，低幅镜像
    const reflY = midY + h * 0.115;
    ctx.save();
    ctx.globalAlpha = 0.24;
    ctx.strokeStyle = `rgba(${rgb}, .5)`;
    ctx.lineWidth = 1;
    ctx.beginPath();
    let pry = reflY;
    ctx.moveTo(0, pry);
    for (let i = 1; i <= N; i++) {
      const y = reflY + (midY - ys[i]) * 0.30;
      ctx.lineTo(xs[i], pry); ctx.lineTo(xs[i], y); pry = y;
    }
    ctx.stroke();
    ctx.restore();
    // 故障风格主体：RGB 分离重影 + 逐帧水平抖动 + 真实波形提亮
    const glitchAmt = 0.45 + clamp(lvl || 0, 0, 1) * 0.55 + heat * 0.45;
    const jitter = (hash01(Math.floor(ts / 70) * 17 + 3) - 0.5) * 2;
    ctx.save();
    ctx.globalCompositeOperation = 'lighter';
    trace(jitter * 2.0 - 2.0 * glitchAmt, -0.8, `rgba(${rgbGhost}, .58)`, 1, 3, 0.36);
    trace(jitter * 2.0 + 1.8 * glitchAmt, 0.8, `rgba(${rgbRed}, .54)`, 1, 3, 0.30);
    trace(0, 0, `rgba(${rgb}, .96)`, 1.35, 5, 0.88);
    ctx.restore();
    const tick = Math.floor(ts / 82);
    const rnd = (k) => hash01(tick * 7919 + k * 104729 + 13);
    const ampSpan = amp * 0.96;
    const tearCount = 3 + (heat > 0.4 ? 1 : 0);
    for (let k = 0; k < tearCount; k++) {
      const bandH = 3 + Math.floor(rnd(11 + k * 7) * 6);
      const bandY = midY - ampSpan + rnd(10 + k * 7) * (ampSpan * 2 - bandH);
      const dx = (rnd(12 + k * 7) - 0.5) * (20 + glitchAmt * 24);
      const dy = (rnd(15 + k * 7) - 0.5) * 10;
      ctx.save();
      ctx.beginPath(); ctx.rect(0, bandY, w, bandH); ctx.clip();
      // 信号丢失暗带 + 错位横移/上下跳行的真实波形亮带（VHS / 数字同步撕裂）
      ctx.fillStyle = `rgba(2, 7, 11, ${(0.28 + rnd(13 + k * 7) * 0.30).toFixed(2)})`;
      ctx.fillRect(0, bandY, w, bandH);
      trace(dx, dy, `rgba(${rgb}, .96)`, 1.6, 5, 0.9);
      if (rnd(14 + k * 7) > 0.45) trace(dx - 3.5, dy + 2, `rgba(${rgbGhost}, .72)`, 1, 1.5, 0.46);
      // 撕裂带里的坏像素块
      for (let p = 0; p < 2; p++) {
        const px = rnd(20 + k * 9 + p * 3) * w;
        ctx.fillStyle = p ? `rgba(${rgb}, .72)` : 'rgba(3, 8, 12, .88)';
        ctx.fillRect(px, bandY + (p ? 0 : 1), 3 + rnd(21 + k * 9 + p * 3) * 12, Math.max(1, bandH - 1));
      }
      ctx.restore();
    }
    // 垂直丢帧细缝：让连续波形在故障帧里断成几截
    const slitCount = 2 + (heat > 0.4 ? 1 : 0);
    for (let k = 0; k < slitCount; k++) {
      const sx = 20 + rnd(60 + k * 3) * (w - 40);
      const sw = 1 + Math.floor(rnd(61 + k * 3) * 2);
      ctx.fillStyle = `rgba(2, 7, 11, ${(0.55 + rnd(62 + k * 3) * 0.25).toFixed(2)})`;
      ctx.fillRect(sx, midY - ampSpan, sw, ampSpan * 2);
      if (rnd(63 + k * 3) > 0.4) {
        ctx.fillStyle = `rgba(${rgb}, .55)`;
        ctx.fillRect(sx + sw + 1, midY - ampSpan * 0.7, 1, ampSpan * 1.4);
      }
    }
    if (rnd(2) > 0.58) {
      const sy = midY - ampSpan + Math.floor(rnd(3) * 5) * ampSpan * 0.4;
      ctx.save();
      ctx.fillStyle = `rgba(${rgb}, ${(0.12 + heat * 0.12).toFixed(2)})`;
      ctx.fillRect(0, sy, w * (0.35 + rnd(4) * 0.65), 1);
      ctx.restore();
    }
    const blockCount = 4 + Math.floor(glitchAmt * 2.4);
    for (let k = 0; k < blockCount; k++) {
      const bx = rnd(40 + k * 5) * w;
      const by = midY + (rnd(41 + k * 5) * 2 - 1) * ampSpan;
      const bw = 2 + rnd(42 + k * 5) * 11;
      const bh = 1 + Math.floor(rnd(43 + k * 5) * 2);
      ctx.fillStyle = rnd(44 + k * 5) > 0.45 ? `rgba(${rgb}, .62)` : 'rgba(3, 8, 12, .78)';
      ctx.fillRect(bx, by, bw, bh);
    }
    ctx.restore();
  }

  // ------------------------------------------------------------------ //
  // 主循环
  // ------------------------------------------------------------------ //
  let lastTs = 0, lastDraw = 0;
  function frame(ts) {
    requestAnimationFrame(frame);
    const dt = Math.min(0.06, Math.max(0.001, (ts - lastTs) / 1000 || 0.016));
    lastTs = ts;
    const live = (S.stage === 'fast' || S.stage === 'model') && S.hasScore;
    if (live) {
      S.displayPct += (S.targetPct - S.displayPct) * (1 - Math.exp(-dt * 9.5));
      if (Math.abs(S.targetPct - S.displayPct) < 0.025) S.displayPct = S.targetPct;
    } else {
      S.displayPct *= Math.exp(-dt * 11);
      if (S.displayPct < 0.02) S.displayPct = 0;
    }
    // 指针码表与音波共用同一份实时采样电平
    if (S.rollLen > 32 && (S.running || S.starting)) S.audioLevel = recentLevel();
    const targetAngle = -122 + S.audioLevel * 244;
    S.dialAngle += (targetAngle - S.dialAngle) * (1 - Math.exp(-dt * 8));
    const scoreActive = S.hasScore && (S.stage === 'fast' || S.stage === 'model');
    applyHeat(scoreActive ? clamp((S.displayPct - 35) / 65, 0, 1) : 0);
    updateEqBars(ts);
    if (ts - lastDraw > 28) {
      lastDraw = ts;
      updateDynamicDisplay();
      drawFx(ts);
      drawWave(ts, S.audioLevel);
    }
  }

  // ------------------------------------------------------------------ //
  // 健康检查 / 预览 / 初始化
  // ------------------------------------------------------------------ //
  async function fetchHealth() {
    if (S.preview) return;
    try {
      const r = await fetch('/api/health', { cache: 'no-store' });
      if (!r.ok) return;
      const d = await r.json();
      S.edition = d && d.edition === 'lite' ? 'lite' : 'full';
      S.isLite = S.edition === 'lite';
      updateStatsUI(); updateFooter(); updateMicroUI();
    } catch (e) { /* ignore */ }
  }

  function setMockDevicesForPreview() {
    S.devices = [
      { deviceId: 'mock-vb', label: 'CABLE Output (VB-Audio Virtual Cable)' },
      { deviceId: 'mock-mixer', label: '立体声混音 (Realtek(R) Audio)' },
      { deviceId: 'mock-usb', label: '麦克风 (USB Audio Device)' },
      { deviceId: 'mock-array', label: '麦克风阵列 (Realtek(R) Audio)' },
    ];
    S.labelsReady = true; S.devicesLoaded = true;
    S.deviceId = 'mock-vb';
  }
  function startPreview(mode) {
    S.preview = true;
    S.isLite = true; S.edition = 'lite';
    if (mode === 'sheet') {
      setMockDevicesForPreview();
      updateSourceLabel(); updateStatsUI(); updateFooter(); updateMicroUI();
      refreshPrimary();
      openSourceSheet();
      return;
    }
    if (mode === 'idle') { S.stage = 'idle'; updateFooter(); updateStatsUI(); refreshPrimary(); return; }
    S.running = true; S.starting = false;
    document.body.classList.add('running');
    S.stage = 'model'; S.hasScore = true; S.targetPct = 67.4; S.displayPct = 67.4; S.fastActive = true; S.fastPct = 67.4;
    S.modelPct = 67.4; S.models = { aasist4: 74.2, spectra: 51.8 }; S.rms = -12.8; S.audioLevel = 0.62;
    S.currentKind = { active: true, kind: 'singing', label: '唱歌', confidence: 86 };
    S.counts = { real: 8, fake: 4 }; S.total = 12; S.modelCount = 12; S.fastCount = 40;
    S.startedAt = performance.now() - 42000; S.elapsedMs = 42000;
    setMockDevicesForPreview();
    updateStatsUI(); updateFooter(); updateKindUI(); updateMicroUI(); refreshPrimary(); updateSourceLabel();
    startTimer();
    S.startedAt = performance.now() - 42000;
    S.elapsedMs = 42000;
    setLive(formatLive());
    S.roll = [mockRoll(mode === 'archive' ? 96 : 36)]; S.rollLen = S.roll[0].length;
    updateRecUI();
    if (mode === 'alarm') {
      S.targetPct = 88.6; S.displayPct = 88.6; S.rms = -9.4; S.audioLevel = 0.86;
      S.fastPct = 88.6; S.counts = { real: 3, fake: 9 }; S.total = 12;
      updateStatsUI(); updateDynamicDisplay(); applyDynamicText();
    }
    if (mode === 'rec') {
      const fake = mockRoll(21);
      S.recording = true; S.recChunks = [fake]; S.recLen = fake.length; S.recStartedAt = performance.now() - 21200;
      updateRecUI();
    }
    if (mode === 'archive') {
      updateArchiveBuffer();
      openArchiveSheet();
    }
  }

  if (ANDROID) {
    androidSetBridgeCallbacks();
    ['btnRotate', 'btnPin', 'btnMin', 'btnClose'].forEach((id) => { if ($(id)) $(id).classList.add('hidden'); });
    const subEl = $('subNote');
    if (subEl) subEl.textContent = '点击下方「开始检测」，选择手机麦克风或获取本设备播放声音';
    const jack = $('btnSource') && $('btnSource').querySelector('small');
    if (jack) jack.textContent = 'INPUT JACK · 声音输入通道（手机麦克风 / 设备播放内录）';
    const ml = $('microLine');
    if (ml) ml.textContent = '端侧离线双旗舰 · 手机麦克风 / 设备播放内录 · 70% 触发报警';
    // 左下角版本与更新入口：显示当前版本，点击进入“模型”页的版本与更新面板
    try {
      const cap = JSON.parse(NativeBridge.getCapabilities() || '{}');
      if (cap.version) {
        ANDROID_VERSION = String(cap.version).replace(/-android$/i, '');
        const ft = $('footText');
        if (ft) ft.textContent = 'v' + ANDROID_VERSION + ' · 安卓离线版';
      }
    } catch (e) { /* ignore */ }
    const verBtn = $('btnVer');
    if (verBtn) verBtn.addEventListener('click', () => {
      if (S.running || S.starting) stopLive('stopped');
      try { NativeBridge.openPage('models'); } catch (e) { showToast('页面切换失败：' + (e && e.message ? e.message : e), 'error'); }
    });
    const refreshVerBadge = () => {
      fetch('/api/update/status', { cache: 'no-store' }).then((r) => r.json()).then((d) => {
        const b = $('verBadge');
        if (!b) return;
        const show = d.state === 'downloading' || d.state === 'verifying' || d.state === 'ready' || (d.available && d.state !== 'up_to_date');
        b.classList.toggle('hidden', !show);
        b.textContent = d.state === 'downloading' ? (Number(d.progress) || 0) + '%' : (d.state === 'ready' ? '装' : '新');
      }).catch(() => {});
    };
    setTimeout(refreshVerBadge, 10000);
    setInterval(refreshVerBadge, 30000);
    const launchOverlayFromUi = () => {
      if (!(S.running && !S.starting)) {
        showToast('请先点下方「开始检测」，再开启悬浮码表', 'warn');
        const tb = $('btnToggle');
        if (tb && tb.scrollIntoView) { try { tb.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch (e) { /* ignore */ } }
        return;
      }
      try { NativeBridge.launchOverlay(); } catch (e) { showToast('无法开启悬浮码表：' + (e && e.message ? e.message : e), 'warn'); }
    };
    ['btnOverlay', 'btnOverlayFab'].forEach((id) => {
      if ($(id)) $(id).addEventListener('click', launchOverlayFromUi);
    });
    document.querySelectorAll('.android-dock [data-page]').forEach((b) => {
      b.addEventListener('click', () => {
        const page = b.getAttribute('data-page');
        if (page === 'live') return;
        if (S.running || S.starting) { stopLive('stopped'); }
        try { NativeBridge.openPage(page); } catch (e) { showToast('页面切换失败：' + (e && e.message ? e.message : e), 'error'); }
      });
    });
  }
  buildDialSvg();
  layout();
  initDust();
  refreshDevices(true);
  fetchHealth();
  refreshPrimary();
  updateStatsUI();
  updateFooter();
  updateKindUI();
  updateSourceLabel();
  updateArchiveBuffer();
  loadClips(true);
  setInterval(layout, 1000);
  window.addEventListener('resize', layout);
  window.addEventListener('orientationchange', layout);
  requestAnimationFrame(frame);

  if (PREVIEW) {
    const pmode = PREVIEW === 'idle' ? 'idle' : (PREVIEW === 'sheet' ? 'sheet' : (PREVIEW === 'archive' || PREVIEW === 'alarm' || PREVIEW === 'rec' ? PREVIEW : '1'));
    setTimeout(() => startPreview(pmode), 40);
  }
})();
