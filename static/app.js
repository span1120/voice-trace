'use strict';
/* ==========================================================================
   声鉴 VoiceTrace — 前端应用
   原生 JS 单页应用：首页 / 实时处理 / 取证结果 / 听看辨别 / 互动辨假 / 技术原理 / 历史 / 麦克风
   ========================================================================== */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const state = {
  health: null,
  publicConfig: null,
  healthTimer: null,
  demos: [],
  demosLoaded: false,
  file: null,
  mode: 'auto',
  job: null,
  result: null,
  demoAudioId: null,
  demoAudioPlaying: false,
  routeToken: 0,
  charts: [],
  mic: null,
  same: { fileA: null, fileB: null, conditions: {}, job: null, pollTimer: null, result: null, resultId: null },
  computeModeDraft: null,
  seg: { timer: null, polling: false },
  update: { status: null, timer: null, applying: false, waiting: false, dismissedVersion: '', targetVersion: '', overlayError: false, checking: false, checkedOnce: false },
};

/* ==========================================================================
   全局单播放协调器（v1.22）
   任意时刻只允许一个媒体在播；唯一例外是带相同 data-vt-sync-group 的「同曲成对对照」
   （原曲 A/B 同步、分轨 A/B 同步）。点击/播放其它音频或视频时，会自动暂停其余全部媒体。
   ========================================================================== */
const VT_SYNC_GROUP_KEY = 'data-vt-sync-group';
const vtDetachedMedia = new Set();
function vtAllMedia() {
  const list = Array.from(document.querySelectorAll('audio, video'));
  vtDetachedMedia.forEach((m) => { if (!list.includes(m)) list.push(m); });
  return list;
}
function vtSyncGroupOf(m) {
  if (!m || typeof m.getAttribute !== 'function') return '';
  return m.getAttribute(VT_SYNC_GROUP_KEY) || '';
}
function vtExclusivePlayback(current) {
  if (!current) return;
  const group = vtSyncGroupOf(current);
  vtAllMedia().forEach((m) => {
    if (m === current) return;
    if (group && vtSyncGroupOf(m) === group) return;
    try {
      if (!m.paused) {
        m.pause();
        // 示例音频被其它播放器抢走播放权时，同步恢复示例按钮的图标与状态
        if (m.id === 'demoAudio') {
          if (typeof resetDemoButtons === 'function') resetDemoButtons();
          state.demoAudioId = null;
        }
      }
    } catch (e) {}
  });
}
function vtRegisterDetachedMedia(media) {
  if (!media) return media;
  vtDetachedMedia.add(media);
  media.addEventListener('play', () => vtExclusivePlayback(media));
  return media;
}
function vtUnregisterDetachedMedia(media) {
  if (!media) return;
  vtDetachedMedia.delete(media);
}
function vtAttachPlaybackCoordinator() {
  if (window.__vtPlaybackCoordinator) return;
  window.__vtPlaybackCoordinator = true;
  // capture 阶段监听所有 DOM 媒体元素的 play，先暂停别的媒体，再让本次播放继续
  document.addEventListener('play', (e) => {
    const m = e.target;
    if (m && typeof m.tagName === 'string' && /^(AUDIO|VIDEO)$/.test(m.tagName)) vtExclusivePlayback(m);
  }, true);
}

const MODEL_COLORS = { fused: '#f2f7ff', aasist4: '#ff7d7d', spectra: '#f6b756', ast_spoof: '#6ea8ff', sofia: '#c084fc' };
const isPublicMode = () => !!(state.publicConfig && state.publicConfig.public);
const maxUploadMb = () => Number(state.publicConfig?.max_upload_mb) || 600;
const computeInfo = () => state.health?.compute || { mode: state.publicConfig?.compute_mode || 'local' };
const isRemoteCompute = () => computeInfo().mode === 'remote';
const remoteProbe = () => computeInfo().remote || {};
const remoteNodeLabel = () => {
  const r = remoteProbe();
  if (!r.ok) return '远程算力未连接';
  return [r.node_name, (r.gpu || '').replace('NVIDIA GeForce ', '')].filter(Boolean).join(' · ') || '远程算力节点';
};
const micPrivacyHint = () => isRemoteCompute()
  ? '当前为远程算力模式：实时麦克风仍需本机算力，请上传文件检测，或在「算力设置」中切回本机算力。'
  : isPublicMode()
  ? '点击「开始实时检测」后：麦克风 / 虚拟通道会请求浏览器采集权限；选择「应用声音」则无需权限、无需虚拟声卡。音频会发送到本站 GPU 服务器实时分析，任务目录中的临时录音按站点保留策略自动删除。'
  : '点击「开始实时检测」后：麦克风 / 虚拟通道会请求浏览器采集权限；选择「应用声音」则无需权限、无需虚拟声卡，直接监听该应用发到扬声器的声音。音频只在本机处理；本次录音会保存在本机任务目录，可在结果页保存 WAV 或剪辑另存为。';
const MODEL_SHORT = { aasist4: 'AASIST4', spectra: 'Spectra-AASIST3', ast_spoof: 'AST-ASVspoof5（淘汰）', sofia: 'SOFIA-RawNet2', ast_music: 'AST-Music-60s' };
const MODEL_DEFAULT_CARDS = {
  aasist4: { name: 'AASIST4', role_label: '主判别器 · 语音伪造检测', release: '2026-12', params: '581 M', backbone: 'W2V-BERT 2.0 + AASIST 图注意力', benchmark: '15 个公开测试集汇总 EER 4.05%', license: 'CC BY-NC 4.0' },
  spectra: { name: 'Spectra-AASIST3', role_label: '独立复核 · 不同骨干架构', release: '2026-12', params: '319 M', backbone: 'XLS-R 300M + KAN-AASIST', benchmark: '汇总 EER 7.70%', license: 'CC BY-NC 4.0' },
  ast_spoof: { name: 'AST-ASVspoof5', role_label: '候选淘汰 · 实测域外输出反转', release: '2024', params: '86 M', backbone: 'Audio Spectrogram Transformer', benchmark: '本地实测：AI 0.02% / 真人 99.99% Spoof，不参与评分', license: 'BSD-3-Clause' },
  sofia: { name: 'SOFIA-RawNet2', role_label: '歌声专项 · 合成歌曲人声', release: '2026-06', params: 'RawNet2 + 融合头', backbone: 'RawNet2 波形编码器', benchmark: 'MUSIC8K-O F1 82.5 / SONICS 56.5', license: '研究用途' },
  ast_music: { name: 'AST-Music-60s', role_label: '整曲 AI 生成 · 音乐生成指纹（辅助）', release: '2026', params: '90.8 M', backbone: 'Audio Spectrogram Transformer · 60 s 窗口', benchmark: 'ArtifactBench 2026-09：F1 0.840 / AI 召回 83.1% / 真实音乐误报 28.9%', license: '模型卡未声明许可证（基座 AST 为 BSD-3-Clause；再分发前需向作者确认）' },
  audioset: { name: 'AST-AudioSet', role_label: '内容路由 · 语音/歌声/音乐', release: '2021', params: '87 M', backbone: 'Audio Spectrogram Transformer', benchmark: 'AudioSet mAP 0.485（不参与真伪打分）', license: 'BSD-3-Clause' },
  wavlm_sv: { name: 'WavLM-Base-Plus-SV', role_label: '说话人一致性 · 拼接辅助取证', release: '2022', params: '95 M', backbone: 'WavLM Base+ X-Vector', benchmark: '片段音色相似度，非真伪分类器', license: 'MIT' },
};

const ICON_PATHS = {
  upload: '<path d="M12 16V4m0 0L7 9m5-5 5 5M4 17v2a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-2"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3M8 21h8"/>',
  play: '<path d="M7 4.5v15l13-7.5-13-7.5Z" fill="currentColor" stroke="none"/>',
  pause: '<rect x="6" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none"/><rect x="14" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" stroke="none"/>',
  wave: '<path d="M3 12h2l2-6 3 12 3-16 3 13 2-3h3"/>',
  shield: '<path d="M12 3 4.5 6v5.2c0 4.6 3.1 8.2 7.5 9.8 4.4-1.6 7.5-5.2 7.5-9.8V6L12 3Z"/><path d="m9 12 2.1 2.1L15.2 10"/>',
  spark: '<path d="m12 3 1.9 5.6L19.5 10l-5.6 1.9L12 17.5l-1.9-5.6L4.5 10l5.6-1.4L12 3Z"/><path d="m18.5 15 .8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8.8-2.2Z"/>',
  spectrum: '<path d="M4 19V9m4 10V5m4 14V11m4 8V3m4 16v-7"/><path d="M2.5 19.5h19"/>',
  harmony: '<path d="M3 12c2-5 4-5 6 0s4 5 6 0 4-5 6 0"/><path d="M3 17c2-3 4-3 6 0s4 3 6 0 4-3 6 0" opacity=".5"/>',
  prosody: '<path d="M3 17 8 9l4 5 4-8 5 6"/><path d="M3 21h18" opacity=".5"/>',
  speaker: '<circle cx="9" cy="8" r="3.2"/><path d="M3.2 20c.4-3.6 2.7-5.5 5.8-5.5s5.4 1.9 5.8 5.5"/><path d="M16 5.5c1.6.5 2.6 1.9 2.6 3.5s-1 3-2.6 3.5M18 14.8c1.8.7 3 2.3 3.2 4.7"/>',
  splice: '<path d="M5 4v5a4 4 0 0 0 4 4h6a4 4 0 0 1 4 4v3" stroke-dasharray="2 3"/><circle cx="5" cy="4" r="1.6" fill="currentColor" stroke="none"/><circle cx="19" cy="20" r="1.6" fill="currentColor" stroke="none"/><path d="M12 4v5m0 6v5" opacity=".6"/>',
  meta: '<path d="M20.6 13.4 12 22l-9-9V4h9l8.6 8.6a.8.8 0 0 1 0 1.1Z" transform="translate(0 -1)"/><circle cx="7.5" cy="8.5" r="1.4" fill="currentColor" stroke="none"/>',
  cpu: '<rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9.5" y="9.5" width="5" height="5" rx="1"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
  file: '<path d="M14 3H6.5A1.5 1.5 0 0 0 5 4.5v15A1.5 1.5 0 0 0 6.5 21h11a1.5 1.5 0 0 0 1.5-1.5V8l-5-5Z"/><path d="M14 3v5h5M8.5 13h7M8.5 17h5"/>',
  download: '<path d="M12 4v12m0 0 4.5-4.5M12 16l-4.5-4.5M4 19.5h16"/>',
  print: '<path d="M7 8V3h10v5M7 17H5a2 2 0 0 1-2-2v-4a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2h-2"/><rect x="7" y="14" width="10" height="7" rx="1"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/>',
  arrow: '<path d="M5 12h14m0 0-5.5-5.5M19 12l-5.5 5.5"/>',
  chevron: '<path d="m9 5 7 7-7 7"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6.5 7l1 13h9l1-13M10 11v5M14 11v5"/>',
  refresh: '<path d="M20 11a8 8 0 0 0-14.5-4M4 4v4h4M4 13a8 8 0 0 0 14.5 4M20 20v-4h-4"/>',
  bolt: '<path d="M13 2 4.5 13.5H11L10 22l8.5-11.5H12L13 2Z"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/>',
  x: '<path d="m6 6 12 12M18 6 6 18"/>',
  check: '<path d="m4.5 12.5 5 5L19.5 7"/>',
  alert: '<path d="M12 3.5 2.8 19.5h18.4L12 3.5Z"/><path d="M12 9.5v5M12 17v.4"/>',
  music: '<path d="M9 18V5l11-2v13"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="17.5" cy="16" r="2.5"/>',
  speech: '<path d="M4 5h16v11H9l-5 4V5Z"/><path d="M8 9h8M8 12.5h5"/>',
  lock: '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
  external: '<path d="M13 5h6v6M19 5l-8 8M10 6H5a1 1 0 0 0-1 1v12a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-5"/>',
  layers: '<path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5M3 16l9 5 9-5"/>',
  target: '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4.5"/><circle cx="12" cy="12" r="1" fill="currentColor" stroke="none"/>',
  book: '<path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v16H6.5A2.5 2.5 0 0 0 4 21.5v-16Z"/><path d="M4 19a2.5 2.5 0 0 1 2.5-2.5H20"/>',
  history: '<path d="M3 12a9 9 0 1 0 2.6-6.4L3 8"/><path d="M3 3v5h5M12 7v5l3 2"/>',
  headphone: '<path d="M4 14v-2a8 8 0 0 1 16 0v2"/><rect x="3" y="13" width="4" height="7" rx="1.5"/><rect x="17" y="13" width="4" height="7" rx="1.5"/>',
  sliders: '<path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/>',
  visual: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-4-4 4-2-2-5 5"/>',
  clipboard: '<rect x="6" y="4" width="12" height="17" rx="2"/><path d="M9 4.5V3h6v1.5M9 10h6M9 14h6M9 18h4"/>',
  list: '<path d="M8.5 6H20M8.5 12H20M8.5 18H20M4 6h.2M4 12h.2M4 18h.2"/>',
};
function icon(name, size = 18, cls = '') {
  const p = ICON_PATHS[name] || ICON_PATHS.info;
  return `<svg class="${cls}" viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${p}</svg>`;
}
function fmtTime(t) {
  t = Math.max(0, Number(t) || 0);
  const m = Math.floor(t / 60), s = t - m * 60;
  return `${String(m).padStart(2, '0')}:${String(Math.floor(s)).padStart(2, '0')}`;
}
function fmtTimeShort(t) {
  t = Math.max(0, Number(t) || 0);
  const m = Math.floor(t / 60), s = t - m * 60;
  return m > 0 ? `${m}:${s.toFixed(1).padStart(4, '0')}` : `${s.toFixed(1)}s`;
}
function fmtBytes(b) {
  b = Number(b) || 0;
  if (b < 1024) return `${b} B`;
  if (b < 1048576) return `${(b / 1024).toFixed(1)} KB`;
  if (b < 1073741824) return `${(b / 1048576).toFixed(1)} MB`;
  return `${(b / 1073741824).toFixed(2)} GB`;
}
function toast(msg, type = '') {
  const stack = $('#toasts');
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.innerHTML = `<span class="ticon">${icon(type === 'err' ? 'alert' : type === 'ok' ? 'check' : 'info', 16)}</span><span>${esc(msg)}</span>`;
  stack.appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transform = 'translateY(6px)'; el.style.transition = '.25s'; setTimeout(() => el.remove(), 300); }, 3600);
}

/* ==========================================================================
   v1.35 统一通知中心：任务完成 / 鉴定异常 / 本地服务或远程算力断开 → 通知用户
   本页提醒（toast + 铃铛红点 + 提示音 + 标题闪烁）+ 浏览器系统通知（需授权）
   ========================================================================== */
const NOTIFY_STORAGE_KEY = 'vt_notify_center_v135';
const NOTIFY_MAX_ITEMS = 40;
const notifyState = {
  items: [],
  unread: 0,
  sound: true,
  permAsked: false,
  baseTitle: document.title || '声鉴 VoiceTrace · AI 假唱与合成语音取证台',
  titleTimer: null,
  audioCtx: null,
  initialized: false,
};
const serviceState = { fails: 0, remoteFails: 0, down: false, scope: '' };

function notifyPermissionState() {
  try { return ('Notification' in window) ? Notification.permission : 'unsupported'; } catch (e) { return 'unsupported'; }
}
function loadNotifyState() {
  try {
    const raw = localStorage.getItem(NOTIFY_STORAGE_KEY);
    if (raw) {
      const data = JSON.parse(raw);
      if (Array.isArray(data.items)) {
        notifyState.items = data.items.filter((it) => it && it.title).slice(0, NOTIFY_MAX_ITEMS).map((it) => ({
          id: String(it.id || ('n' + it.ts + Math.random())),
          kind: ['done', 'error', 'service', 'info'].includes(it.kind) ? it.kind : 'info',
          title: String(it.title || '').slice(0, 120),
          body: String(it.body || '').slice(0, 500),
          url: typeof it.url === 'string' && it.url.startsWith('#/') ? it.url : '',
          ts: Number(it.ts) || Date.now(),
          read: !!it.read,
        }));
      }
      if (typeof data.sound === 'boolean') notifyState.sound = data.sound;
    }
  } catch (e) {}
  syncNotifyUnread();
}
function saveNotifyState() {
  try {
    localStorage.setItem(NOTIFY_STORAGE_KEY, JSON.stringify({ items: notifyState.items.slice(0, 25), sound: notifyState.sound }));
  } catch (e) {}
}
function syncNotifyUnread() {
  notifyState.unread = notifyState.items.filter((it) => !it.read).length;
  const badge = $('#notifyBadge');
  if (badge) {
    badge.textContent = notifyState.unread > 9 ? '9+' : String(notifyState.unread);
    badge.classList.toggle('hidden', notifyState.unread <= 0);
  }
  const bell = $('#notifyBell');
  if (bell) {
    bell.classList.toggle('has-unread', notifyState.unread > 0);
    bell.title = notifyState.unread > 0 ? `通知中心（${notifyState.unread} 条未读）` : '通知中心：任务完成 / 异常 / 服务状态';
  }
}
function notifyTimeText(ts) {
  const d = new Date(ts), now = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const sameDay = d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  return sameDay ? `${hm}:${pad(d.getSeconds())}` : `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
}
function playNotifySound(kind) {
  if (!notifyState.sound) return;
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    if (!notifyState.audioCtx) notifyState.audioCtx = new AC();
    const ac = notifyState.audioCtx;
    if (ac.state === 'suspended') { try { ac.resume().catch(() => {}); } catch (e) {} }
    if (ac.state !== 'running') return;
    const now = ac.currentTime + 0.02;
    const tones = (kind === 'error' || kind === 'service')
      ? [[740, 0, 0.16], [494, 0.19, 0.26]]
      : kind === 'done'
        ? [[784, 0, 0.13], [1046.5, 0.15, 0.24]]
        : [[660, 0, 0.14]];
    tones.forEach(([freq, off, dur]) => {
      const osc = ac.createOscillator(), gain = ac.createGain();
      osc.type = 'sine'; osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, now + off);
      gain.gain.exponentialRampToValueAtTime(0.075, now + off + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + off + dur);
      osc.connect(gain); gain.connect(ac.destination);
      osc.start(now + off); osc.stop(now + off + dur + 0.04);
    });
  } catch (e) {}
}
function updateNotifyPermUi() {
  const btn = $('#notifyEnableBtn'), hint = $('#notifyPermHint');
  if (!btn || !hint) return;
  const perm = notifyPermissionState();
  if (perm === 'granted') {
    btn.classList.add('hidden');
    hint.classList.remove('warn');
    hint.textContent = '桌面通知已开启：切换到其他标签页或最小化窗口时，任务完成、异常和服务断开也会通过系统通知提醒你。';
  } else if (perm === 'denied') {
    btn.classList.add('hidden');
    hint.classList.add('warn');
    hint.textContent = '浏览器已阻止系统通知；仍会在本页显示右下角提示、提示音和标签页闪烁，也可在浏览器地址栏的网站权限中重新允许通知。';
  } else if (perm === 'unsupported' || window.isSecureContext === false) {
    btn.classList.add('hidden');
    hint.classList.add('warn');
    hint.textContent = '当前浏览器环境不支持系统通知；仍会在本页显示右下角提示、提示音和标签页闪烁。';
  } else {
    btn.classList.remove('hidden');
    hint.classList.remove('warn');
    hint.textContent = '后台通知未开启：开启后，切到其他标签页或最小化窗口时，任务完成、异常和服务断开也会弹出系统通知。';
  }
}
function requestNotifyPermissionNow() {
  const perm = notifyPermissionState();
  if (perm !== 'default') { updateNotifyPermUi(); return; }
  notifyState.permAsked = true;
  try {
    const p = Notification.requestPermission(() => { updateNotifyPermUi(); });
    if (p && typeof p.then === 'function') p.then(() => { updateNotifyPermUi(); }).catch(() => {});
  } catch (e) {}
  updateNotifyPermUi();
}
function maybeRequestNotifyPermission() {
  if (notifyPermissionState() === 'default' && !notifyState.permAsked) requestNotifyPermissionNow();
  else updateNotifyPermUi();
}
function showBrowserNotification(item) {
  if (!('Notification' in window) || Notification.permission !== 'granted') return;
  try {
    const n = new Notification(item.title, {
      body: item.body,
      tag: 'voicetrace-' + item.kind,
      icon: '/static/assets/voicetrace-icon-192.png',
      badge: '/static/assets/favicon-32.png',
    });
    n.onclick = () => {
      try { window.focus(); n.close(); } catch (e) {}
      openNotifyPanel(true);
    };
    setTimeout(() => { try { n.close(); } catch (e) {} }, 20000);
  } catch (e) {}
}
function stopTitleFlash() {
  if (notifyState.titleTimer) { clearInterval(notifyState.titleTimer); notifyState.titleTimer = null; }
  if (notifyState.baseTitle) { try { document.title = notifyState.baseTitle; } catch (e) {} }
}
function startTitleFlash(title) {
  if (notifyState.titleTimer) clearInterval(notifyState.titleTimer);
  let on = false;
  notifyState.titleTimer = setInterval(() => {
    on = !on;
    try { document.title = on ? `🔔 ${title} · 声鉴 VoiceTrace` : notifyState.baseTitle; } catch (e) {}
  }, 1100);
}
function pushNotification(opts = {}) {
  const kind = ['done', 'error', 'service', 'info'].includes(opts.kind) ? opts.kind : 'info';
  const title = String(opts.title || '通知').slice(0, 120);
  const body = String(opts.body || '').slice(0, 500);
  const url = typeof opts.url === 'string' && opts.url.startsWith('#/') ? opts.url : '';
  const now = Date.now();
  // 同一事件在 12 秒内不重复记录/打扰（例如事件流与轮询同时报错）
  const recent = notifyState.items.find((it) => it.title === title && it.body === body && now - it.ts < 12000);
  if (recent) return recent;
  const item = { id: 'n' + now + Math.random().toString(36).slice(2, 6), kind, title, body, url, ts: now, read: false };
  notifyState.items.unshift(item);
  if (notifyState.items.length > NOTIFY_MAX_ITEMS) notifyState.items.length = NOTIFY_MAX_ITEMS;
  syncNotifyUnread();
  saveNotifyState();
  renderNotifyList();
  if (opts.toast !== false) {
    toast(body ? `${title} — ${body}` : title, (kind === 'error' || kind === 'service') ? 'err' : kind === 'done' ? 'ok' : '');
  }
  if (opts.sound !== false) playNotifySound(kind);
  if (opts.browser !== false && document.hidden) showBrowserNotification(item);
  if (opts.flashTitle !== false && document.hidden) startTitleFlash(title);
  return item;
}
function renderNotifyList() {
  const list = $('#notifyList');
  if (!list) return;
  if (!notifyState.items.length) {
    list.innerHTML = '<div class="notify-empty">暂无通知。<br>鉴定或同曲比对完成、出现异常、本地检测服务或远程算力断开时，会在这里和页面右下角提醒你。</div>';
    return;
  }
  list.innerHTML = notifyState.items.map((it) => {
    const ico = it.kind === 'done' ? 'check' : (it.kind === 'error' || it.kind === 'service') ? 'alert' : 'info';
    return `<button type="button" class="notify-item kind-${it.kind}${it.read ? '' : ' unread'}" data-notify-id="${esc(it.id)}">
      <span class="ni-ico">${icon(ico, 15)}</span>
      <span class="ni-body"><span class="ni-top"><b>${esc(it.title)}</b><span class="ni-time">${esc(notifyTimeText(it.ts))}</span></span><span class="ni-text">${esc(it.body)}</span></span>
      ${it.read ? '' : '<span class="ni-dot" aria-label="未读"></span>'}
    </button>`;
  }).join('');
  list.querySelectorAll('.notify-item').forEach((btn) => {
    btn.addEventListener('click', () => {
      const it = notifyState.items.find((x) => x.id === btn.dataset.notifyId);
      if (it) {
        it.read = true;
        if (it.url) { location.hash = it.url; openNotifyPanel(false); }
        else if (it.kind === 'service' && serviceState.down) { refreshHealth(); }
      }
      syncNotifyUnread(); saveNotifyState(); renderNotifyList();
    });
  });
}
function openNotifyPanel(force) {
  const p = $('#notifyPanel'), bell = $('#notifyBell');
  if (!p) return;
  const show = typeof force === 'boolean' ? force : p.classList.contains('hidden');
  p.classList.toggle('hidden', !show);
  if (bell) bell.setAttribute('aria-expanded', show ? 'true' : 'false');
  if (show) { updateNotifyPermUi(); renderNotifyList(); }
}
function markAllNotifyRead() {
  notifyState.items.forEach((it) => { it.read = true; });
  syncNotifyUnread(); saveNotifyState(); renderNotifyList();
}
function clearNotifyItems() {
  notifyState.items = [];
  syncNotifyUnread(); saveNotifyState(); renderNotifyList();
}
function initNotifications() {
  if (notifyState.initialized) return;
  notifyState.initialized = true;
  loadNotifyState();
  updateNotifyPermUi();
  renderNotifyList();
  const bell = $('#notifyBell');
  if (bell) bell.addEventListener('click', (e) => { e.stopPropagation(); openNotifyPanel(); });
  const enable = $('#notifyEnableBtn');
  if (enable) enable.addEventListener('click', (e) => { e.stopPropagation(); requestNotifyPermissionNow(); });
  const mark = $('#notifyMarkRead');
  if (mark) mark.addEventListener('click', (e) => { e.stopPropagation(); markAllNotifyRead(); });
  const clear = $('#notifyClear');
  if (clear) clear.addEventListener('click', (e) => { e.stopPropagation(); clearNotifyItems(); });
  const retry = $('#serviceBannerRetry');
  if (retry) retry.addEventListener('click', async () => {
    const orig = retry.textContent;
    retry.disabled = true; retry.textContent = '重连中…';
    const ok = await refreshHealth();
    if (!ok) {
      const st = $('#serviceBannerText');
      if (st) st.textContent = '立即重试失败，服务暂时仍不可用；页面会每 5 秒自动重连，恢复后会再次通知。';
    }
    retry.disabled = false; retry.textContent = orig;
  });
  document.addEventListener('click', (e) => {
    const p = $('#notifyPanel'), b = $('#notifyBell');
    if (!p || p.classList.contains('hidden')) return;
    if (p.contains(e.target) || (b && b.contains(e.target))) return;
    openNotifyPanel(false);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && $('#notifyPanel') && !$('#notifyPanel').classList.contains('hidden')) openNotifyPanel(false);
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) stopTitleFlash(); });
}
function showServiceBanner(scope, title, text) {
  const el = $('#serviceBanner');
  if (!el) return;
  el.classList.remove('hidden');
  el.classList.toggle('warn', scope !== 'local');
  const t = $('#serviceBannerTitle'), s = $('#serviceBannerText');
  if (t) t.textContent = title;
  if (s) s.textContent = text;
}
function hideServiceBanner() {
  const el = $('#serviceBanner');
  if (el) el.classList.add('hidden');
}
function recoverServiceConnectivity(scope) {
  serviceState.fails = 0;
  if (scope === 'remote') serviceState.remoteFails = 0;
  if (!serviceState.down) return;
  const was = serviceState.scope || 'local';
  serviceState.down = false; serviceState.scope = '';
  hideServiceBanner();
  pushNotification({
    kind: 'done',
    title: was === 'remote' ? '远程算力已恢复连接' : '本地检测服务已恢复连接',
    body: was === 'remote'
      ? '远程算力节点已重新可用，可以继续提交或查看鉴定任务。'
      : '本地检测引擎已重新连接，可以继续使用。若刚才的鉴定或麦克风任务中断，请重新提交。',
  });
}
function noteRemoteHealth(rem) {
  serviceState.fails = 0;
  const ok = !!(rem && rem.ok && rem.ready);
  if (ok) {
    serviceState.remoteFails = 0;
    if (serviceState.down) {
      const was = serviceState.scope || 'remote';
      serviceState.down = false; serviceState.scope = '';
      hideServiceBanner();
      pushNotification({
        kind: 'done',
        title: was === 'remote' ? '远程算力已恢复连接' : '本地检测服务已恢复连接',
        body: was === 'remote' ? '远程算力节点已重新可用，可以继续提交或查看鉴定任务。' : '本地检测服务已重新连接，可以继续使用。',
      });
    }
    return;
  }
  serviceState.remoteFails += 1;
  const msg = (rem && rem.error)
    ? String(rem.error)
    : (!rem || !rem.ok ? '无法连接远程算力节点 API。' : '节点在线，但检测模型尚未就绪，请稍候或检查节点端模型文件。');
  if (serviceState.remoteFails < 2) return;
  showServiceBanner('remote', (rem && !rem.ok) ? '远程算力节点未连接' : '远程算力节点暂不可用', msg + ' 页面会每 5 秒自动重试，恢复后会再次通知。');
  if (!serviceState.down || serviceState.scope !== 'remote') {
    const firstTime = !serviceState.down;
    serviceState.down = true; serviceState.scope = 'remote';
    if (firstTime) {
      pushNotification({
        kind: 'service',
        title: '远程算力连接异常',
        body: msg + ' 已提交的任务可能停滞；请检查远程算力节点，或在「算力设置」中切回本机算力。',
        browser: true, sound: true, toast: true,
      });
    }
  }
}
function noteLocalDisconnected() {
  serviceState.remoteFails = 0;
  serviceState.fails += 1;
  if (serviceState.fails < 2) return;
  showServiceBanner('local', '本地检测服务已断开', '无法连接本机检测引擎（127.0.0.1）。请确认「声鉴 VoiceTrace」启动窗口仍在运行；页面每 5 秒自动重连，恢复后会再次通知。');
  if (!serviceState.down || serviceState.scope !== 'local') {
    serviceState.down = true; serviceState.scope = 'local';
    pushNotification({
      kind: 'service',
      title: '本地检测服务已断开',
      body: '无法连接本机检测引擎（127.0.0.1）。请确认 声鉴VoiceTrace.exe 启动窗口仍在运行；正在鉴定、同曲比对或实时麦克风的任务可能已中断。',
      browser: true, sound: true, toast: true,
    });
  }
}

/* ==========================================================================
   全局：健康检查 / 路由 / 导航
   ========================================================================== */
function setActiveNav(key) {
  $$('#mainNav a').forEach((a) => {
    const on = a.dataset.nav === key;
    a.classList.toggle('active', on);
    if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
}
async function refreshHealth() {
  try {
    const r = await fetch('/api/health', { cache: 'no-store' });
    const h = await r.json();
    state.health = h;
    const updChip = $('#updateChip');
    if (updChip && !isPublicMode()) {
      const st = state.update && state.update.status;
      if (st && st.current_version && st.current_version !== h.version) fetchUpdateStatus().catch(() => {});
    }
    const pill = $('#enginePill'), text = $('#engineText');
    if (h.compute_mode === 'remote') {
      const rem = (h.compute && h.compute.remote) || {};
      if (rem.ok && rem.ready) {
        pill.className = 'status-pill ok';
        text.textContent = `远程算力 · ${(rem.gpu || 'GPU').replace('NVIDIA GeForce ', '')}`;
      } else if (rem.ok) {
        pill.className = 'status-pill warn';
        text.textContent = '远程节点模型未就绪';
      } else {
        pill.className = 'status-pill warn';
        text.textContent = '远程算力未连接';
      }
      pill.title = rem.ok
        ? `远程算力节点：${rem.node_name || '未命名'} · ${rem.gpu || '未知显卡'} · ${rem.api_url || ''} · 延迟 ${rem.latency_ms ?? '?'} ms`
        : `远程算力：${(h.compute && h.compute.api_url) || '未配置地址'} · ${rem.error || '连接失败'}`;
      noteRemoteHealth(rem);
      if (!state.demosLoaded) loadDemos();
      return true;
    }
    const fr = h.models.files_ready || {};
    const loaded = h.models.loaded || [];
    const coreKeys = ['aasist4', 'spectra', 'audioset', 'wavlm_sv'];
    const coreLoaded = coreKeys.filter((k) => loaded.includes(k)).length;
    const missing = coreKeys.filter((k) => !fr[k]);
    if (h.ready && coreLoaded >= coreKeys.length) {
      pill.className = 'status-pill ok';
      text.textContent = `GPU 就绪 · ${(h.gpu || '').replace('NVIDIA GeForce ', '')}`;
    } else if (h.ready && coreLoaded >= 3) {
      pill.className = 'status-pill ok';
      text.textContent = `引擎就绪 · ${(h.gpu || '').replace('NVIDIA GeForce ', '')}`;
    } else if (h.ready) {
      pill.className = 'status-pill';
      text.textContent = `模型预热中 · ${coreLoaded}/${coreKeys.length}`;
    } else {
      pill.className = 'status-pill warn';
      text.textContent = missing.length ? '模型文件缺失' : '引擎准备中';
    }
    pill.title = `设备：${h.gpu} · 显存 ${(h.vram?.allocated_mb || 0).toFixed(0)} / ${(h.vram?.total_mb || 0).toFixed(0)} MB`;
    serviceState.fails = 0;
    serviceState.remoteFails = 0;
    if (serviceState.down) recoverServiceConnectivity('local');
    if (!state.demosLoaded) loadDemos();
    return true;
  } catch (e) {
    const pill = $('#enginePill');
    if (pill) { pill.className = 'status-pill warn'; $('#engineText').textContent = '服务未连接'; }
    noteLocalDisconnected();
    return false;
  }
}
async function loadDemos() {
  try {
    const r = await fetch('/api/demos');
    const d = await r.json();
    state.demos = d.demos || [];
    state.demosLoaded = true;
    if (parseHash().name === 'home') renderHome();
  } catch (e) { state.demosLoaded = true; }
}
function parseHash() {
  const h = (location.hash || '#/').replace(/^#/, '');
  if (h.startsWith('/result/')) return { name: 'result', id: h.slice(8).split('?')[0] };
  if (h.startsWith('/job/')) return { name: 'job', id: h.slice(5).split('?')[0] };
  if (h.startsWith('/same-result/')) return { name: 'same-result', id: h.slice(13).split('?')[0] };
  if (h.startsWith('/same-job/')) return { name: 'same-job', id: h.slice(10).split('?')[0] };
  if (h.startsWith('/same')) return { name: 'same' };
  if (h.startsWith('/guide')) return { name: 'guide' };
  if (h.startsWith('/interact')) return { name: 'interact' };
  if (h.startsWith('/tech')) return { name: 'tech' };
  if (h.startsWith('/compute')) return { name: 'compute' };
  if (h.startsWith('/history')) return { name: 'history' };
  return { name: 'home' };
}
async function route() {
  stopDemoAudio();
  stopSamePoll();
  stopSegReviewPoll();
  const token = ++state.routeToken;
  const r = parseHash();
  if (r.name === 'home') { setActiveNav('home'); renderHome(); window.scrollTo({ top: 0 }); return; }
  if (r.name === 'same') { setActiveNav('same'); renderSameSong(); window.scrollTo({ top: 0 }); return; }
  if (r.name === 'same-job') { setActiveNav('same'); openSameJob(r.id, token); return; }
  if (r.name === 'same-result') { setActiveNav('same'); openSameResult(r.id, token); return; }
  if (r.name === 'guide') { setActiveNav('guide'); renderGuide(); window.scrollTo({ top: 0 }); return; }
  if (r.name === 'interact') { setActiveNav('interact'); renderInteract(); window.scrollTo({ top: 0 }); return; }
  if (r.name === 'tech') { setActiveNav('tech'); renderTech(); window.scrollTo({ top: 0 }); return; }
  if (r.name === 'compute') { setActiveNav('compute'); renderComputeSettings(token); window.scrollTo({ top: 0 }); return; }
  if (r.name === 'history') { setActiveNav('history'); renderHistory(token); window.scrollTo({ top: 0 }); return; }
  setActiveNav('');
  if (r.name === 'job') {
    if (state.job && state.job.id === r.id && ['queued', 'running'].includes(state.job.status)) { renderProcessing(); return; }
    showLoading('正在连接检测任务…');
    try {
      const res = await fetch(`/api/jobs/${r.id}`);
      const data = await res.json();
      if (token !== state.routeToken) return;
      if (!res.ok) throw new Error(data.detail || '任务不存在');
      if (data.status === 'done' && data.result) {
        state.result = data.result; state.job = null;
        location.replace(`#/result/${r.id}`);
        return;
      }
      if (data.status === 'error') { showJobError(data.error || '任务失败', r.id); return; }
      state.job = {
        id: r.id, filename: data.filename || '音频文件', mode: data.mode || 'auto', status: data.status,
        fileSize: data.file_size || 0, events: data.events || [], processed: (data.events || []).length,
        decoded: null, content: null, models: {}, stages: {}, lastLabels: {}, lastPct: 0, result: null,
        error: null, ws: null, pollTimer: null, polling: false, oscRaf: 0, finished: false, logLines: 0,
      };
      renderProcessing();
    } catch (e) { if (token === state.routeToken) showJobError(e.message, r.id); }
    return;
  }
  if (r.name === 'result') {
    if (state.result && state.result.job_id === r.id) { renderResult(state.result); window.scrollTo({ top: 0 }); return; }
    showLoading('正在载入取证报告…');
    try {
      const res = await fetch(`/api/jobs/${r.id}/result`);
      const data = await res.json();
      if (token !== state.routeToken) return;
      if (!res.ok) throw new Error(data.detail || '报告不存在或已被删除');
      state.result = data;
      renderResult(data);
      window.scrollTo({ top: 0 });
    } catch (e) { if (token === state.routeToken) showJobError(e.message, r.id); }
  }
}
function computeNodeStatusHtml() {
  if (isRemoteCompute()) {
    const r = remoteProbe();
    if (r.ok) {
      const q = r.queue || {};
      const loaded = r.models_loaded || [];
      const kv = [
        ['节点名称', esc(r.node_name || '—')],
        ['显卡', esc(r.gpu || '—')],
        ['节点版本', `v${esc(r.version || '?')} · ${r.ready ? '模型文件就绪' : '模型文件不完整'}`],
        ['模型加载', esc(loaded.length ? loaded.join(' / ') : '预热中或尚未加载')],
        ['排队情况', `${Number(q.active || 0)} 运行 / ${Number(q.queued || 0)} 等待（上限 ${q.max_queue ?? '—'}）`],
        ['网络延迟', `${r.latency_ms ?? '—'} ms`],
        ['节点保留', r.retention_hours ? `${r.retention_hours} 小时自动清理上传临时文件` : '未启用自动清理'],
      ];
      return `<div class="compute-kv">${kv.map(([k, v]) => `<div><span>${k}</span><b>${v}</b></div>`).join('')}</div>
        <div class="compute-note ok">${icon('check', 14)} 节点在线：离线文件检测与同曲鉴定将交给它完成；实时麦克风仍需本机算力。</div>`;
    }
    return `<div class="compute-note err">${icon('alert', 14)} 远程算力当前不可用：${esc(r.error || '尚未连接')}</div>
      <p class="compute-help">请确认带显卡的电脑已启动「VoiceTrace 算力节点」，API 地址与端口可达，并检查 API Key 是否正确；也可以先点上方「测试连接」。</p>`;
  }
  const h = state.health || {};
  const loaded = (h.models && h.models.loaded) || [];
  const ready = !!h.ready;
  const kv = [
    ['本机显卡', esc(h.gpu || '读取中…')],
    ['设备类型', esc(h.device || '—')],
    ['引擎状态', ready ? '模型文件就绪' : '模型文件缺失或准备中'],
    ['已加载模型', esc(loaded.length ? loaded.join(' / ') : '启动预热中…')],
    ['显存占用', h.vram && h.vram.total_mb ? `${Number(h.vram.allocated_mb || 0).toFixed(0)} / ${Number(h.vram.total_mb).toFixed(0)} MB` : '—'],
  ];
  return `<div class="compute-kv">${kv.map(([k, v]) => `<div><span>${k}</span><b>${v}</b></div>`).join('')}</div>
    <div class="compute-note">${icon('info', 14)} 当前由本机显卡推理：文件只保存在这台电脑，不上传外部服务器。</div>`;
}

async function renderComputeSettings(token) {
  showLoading('正在读取算力设置…');
  let s;
  try {
    const res = await fetch('/api/compute/settings', { cache: 'no-store' });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || '读取算力设置失败');
    s = data;
  } catch (e) {
    if (token !== state.routeToken) return;
    $('#app').innerHTML = `<div class="panel proc-error reveal" style="margin-top:30px"><div class="es-ico" style="margin:0 auto 8px;color:var(--coral)">${icon('alert', 28)}</div><h2>无法读取算力设置</h2><p>${esc(e.message || '未知错误')}</p><a class="btn btn-primary" href="#/">${icon('arrow', 16)} 返回检测台</a></div>`;
    return;
  }
  if (token !== state.routeToken) return;
  // 等一次健康检查：直接打开 #/compute 时才能立刻显示远程节点状态，而不是「尚未连接」
  await refreshHealth();
  if (token !== state.routeToken) return;
  const mode = s.mode === 'remote' ? 'remote' : 'local';
  state.computeModeDraft = mode;
  const locked = s.env_override || {};
  const readOnly = isPublicMode();
  const ov = [];
  if (locked.mode) ov.push('算力模式');
  if (locked.api_url) ov.push('API 地址');
  if (locked.api_key) ov.push('API Key');
  const keyPlaceholder = locked.api_key ? '由环境变量 VOICETRACE_COMPUTE_API_KEY 提供'
    : s.has_key ? `已保存（${s.key_hint || '••••'}），留空保持不变`
    : '节点启动窗口显示的 vtc_...（或节点 data/compute_node_key.txt）';
  $('#app').innerHTML = `
  <section class="compute-page reveal">
    <div class="page-head">
      <div>
        <div class="eyebrow">COMPUTE · 算力接入</div>
        <h2>算力设置</h2>
        <p class="lead">默认用这台电脑的显卡推理；也可以在带 NVIDIA 显卡的电脑上部署「独立算力节点」，通过 API 把这台电脑的离线文件检测与同曲鉴定交给它完成，低配电脑无需本地模型。</p>
      </div>
    </div>
    ${readOnly ? `<div class="compute-note warn">${icon('info', 15)} 公开体验版请由运营者通过环境变量 VOICETRACE_COMPUTE_MODE / VOICETRACE_COMPUTE_API_URL / VOICETRACE_COMPUTE_API_KEY 配置算力；此处只读。</div>` : ''}
    <div class="compute-grid">
      <div class="panel compute-panel">
        <div class="panel-head">
          <h3>算力模式与节点连接</h3>
          <span class="chip ${mode === 'remote' ? 'cyan' : ''}">${mode === 'remote' ? '远程算力 API' : '本机算力'}</span>
        </div>
        <div class="compute-mode-switch" role="group" aria-label="算力模式">
          <button type="button" class="compute-mode-btn ${mode === 'local' ? 'active' : ''}" data-cmode="local" ${readOnly || locked.mode ? 'disabled' : ''}>
            <b>本机算力</b><small>用这台电脑的显卡与已下载模型推理（实时麦克风仅此模式可用）</small>
          </button>
          <button type="button" class="compute-mode-btn ${mode === 'remote' ? 'active' : ''}" data-cmode="remote" ${readOnly || locked.mode ? 'disabled' : ''}>
            <b>远程算力 API</b><small>把文件检测、同曲鉴定交给独立算力节点，替代本机算力</small>
          </button>
        </div>
        <div class="compute-form">
          <label for="computeUrlInput">远程算力 API 地址
            <input id="computeUrlInput" type="url" inputmode="url" placeholder="http://192.168.1.20:8766" value="${esc(s.api_url || '')}" ${readOnly || locked.api_url ? 'disabled' : ''} autocomplete="off" spellcheck="false">
          </label>
          <label for="computeKeyInput">API Key
            <input id="computeKeyInput" type="password" placeholder="${esc(keyPlaceholder)}" ${readOnly || locked.api_key ? 'disabled' : ''} autocomplete="new-password" spellcheck="false">
          </label>
          ${s.has_key && !readOnly && !locked.api_key ? `<label class="compute-clear"><input type="checkbox" id="computeClearKey"> <span>清除已保存的 API Key</span></label>` : ''}
        </div>
        ${ov.length ? `<div class="compute-note">${icon('lock', 13)} 以下设置由环境变量固定，界面不可修改：${esc(ov.join('、'))}。</div>` : ''}
        <div class="compute-actions">
          <button class="btn btn-ghost" id="computeTestBtn" type="button" ${readOnly ? 'disabled' : ''}>${icon('bolt', 15)} 测试连接</button>
          <button class="btn btn-primary" id="computeSaveBtn" type="button" ${readOnly ? 'disabled' : ''}>${icon('check', 15)} 保存设置</button>
        </div>
        <div id="computeMsg" class="compute-msg hidden"></div>
        <p class="compute-help">切换「远程算力 API」时必须填写可达地址与 API Key；保存后对新提交的任务生效。已有任务不受影响。API Key 只保存在本机 <code>data/compute_settings.json</code>，界面只显示掩码。</p>
      </div>
      <div class="panel compute-panel">
        <div class="panel-head"><h3>当前节点状态</h3><a class="compute-refresh" href="javascript:void(0)" id="computeRefreshBtn">${icon('refresh', 13)} 刷新</a></div>
        <div id="computeStatusBox">${computeNodeStatusHtml()}</div>
        ${isRemoteCompute() ? `<details class="compute-details"><summary>远程节点详细信息</summary>${(() => { const r = remoteProbe(); if (!r.ok) return '<p class="compute-help">暂无详细信息</p>'; return `<div class="compute-kv">${[['API 地址', esc(r.api_url || '—')], ['设备', esc(r.device || '—')], ['模型加载数量', `${(r.models_loaded || []).length} 个`], ['节点能力', esc(Object.entries(r.capabilities || {}).filter(([, v]) => v === true).map(([k]) => k === 'file_analysis' ? '文件检测' : k === 'same_song' ? '同曲鉴定' : k).join(' / ') || '—')], ['上传上限', r.limits && r.limits.max_upload_mb ? `${r.limits.max_upload_mb} MB` : '—']].map(([k, v]) => `<div><span>${k}</span><b>${v}</b></div>`).join('')}</div>`; })()}</details>` : ''}
      </div>
    </div>
    <div class="panel compute-guide">
      <div class="panel-head"><h3>${icon('cpu', 17)} 没有高性能电脑？把别人的显卡「借」过来</h3><span class="chip cyan">独立算力套件</span></div>
      <div class="compute-steps">
        <div><b>① 在带显卡的电脑下载算力套件</b><span>到开源发行版页面下载 <code>VoiceTrace-v${esc(state.health?.version || '1.41.0')}-compute-kit.zip</code> 并解压（不需要安装主软件界面）。<br><a href="https://gitee.com/span98/voice-trace/releases" target="_blank" rel="noopener">Gitee 发行版</a> · <a href="https://github.com/span1120/voice-trace/releases" target="_blank" rel="noopener">GitHub Releases</a></span></div>
        <div><b>② 部署节点</b><span>只想拿模型：双击 <code>仅下载模型.bat</code>，模型下到同目录 <code>models\\</code>；<br>想让这台电脑提供算力：双击 <code>一键部署算力节点.bat</code>，完成后双击 <code>启动算力节点.bat</code>。</span></div>
        <div><b>③ 记下地址与 Key</b><span>启动窗口会显示节点电脑的局域网地址（如 <code>http://192.168.1.20:8766</code>）和 <code>vtc_...</code> 开头的 API Key；防火墙询问时允许「专用网络」。</span></div>
        <div><b>④ 填地址并切换</b><span>选「远程算力 API」→ 填好 API 地址与 Key → 点「测试连接」→ 点「保存设置」，状态栏会变成「远程算力 · 显卡型号」。</span></div>
      </div>
      <div class="compute-note warn">${icon('shield', 14)} 远程算力模式只支持离线文件检测与同曲鉴定，<b>不支持实时麦克风</b>；节点管理员技术上可见上传的原始文件，请只连接你信任的节点（家庭/工作室局域网，或 HTTPS 隧道），不要把节点直接裸露在公网。</div>
    </div>
  </section>`;
  bindComputeSettings();
}

function bindComputeSettings() {
  const btnList = $$('.compute-mode-btn');
  btnList.forEach((b) => b.addEventListener('click', () => {
    if (b.disabled) return;
    state.computeModeDraft = b.dataset.cmode;
    btnList.forEach((x) => x.classList.toggle('active', x === b));
  }));
  const refreshBtn = $('#computeRefreshBtn');
  if (refreshBtn) refreshBtn.addEventListener('click', async () => {
    await refreshHealth();
    if (state.routeToken) renderComputeSettings(state.routeToken);
  });
  const msg = $('#computeMsg');
  const show = (text, ok) => {
    if (!msg) return;
    msg.className = `compute-msg ${ok ? 'ok' : 'err'}`;
    msg.textContent = text || '';
  };
  const readBody = () => ({
    api_url: ($('#computeUrlInput')?.value || '').trim(),
    api_key: ($('#computeKeyInput')?.value || '').trim(),
  });
  const testBtn = $('#computeTestBtn'), saveBtn = $('#computeSaveBtn');
  if (testBtn && !testBtn.disabled) testBtn.addEventListener('click', async () => {
    const old = testBtn.innerHTML;
    testBtn.disabled = true; testBtn.textContent = '测试中…';
    show('正在连接远程算力节点并验证 API Key…', true);
    try {
      const res = await fetch('/api/compute/test', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(readBody()) });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(d.detail || '测试请求失败');
      show(d.detail || (d.ok ? '连接成功' : '连接失败'), !!d.ok);
      if (d.ok) refreshHealth();
    } catch (e) {
      show(e.message || '测试连接失败', false);
    } finally {
      testBtn.disabled = false; testBtn.innerHTML = old;
    }
  });
  if (saveBtn && !saveBtn.disabled) saveBtn.addEventListener('click', async () => {
    const body = { mode: state.computeModeDraft || 'local', ...readBody() };
    if (!body.api_key) delete body.api_key;
    if ($('#computeClearKey')?.checked) body.clear_key = true;
    saveBtn.disabled = true;
    show('正在保存算力设置…', true);
    try {
      const res = await fetch('/api/compute/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(d.detail || '保存失败');
      toast(body.mode === 'remote' ? '已保存并切换到远程算力 API' : '已保存：使用本机算力');
      await refreshHealth();
      if (state.routeToken) renderComputeSettings(state.routeToken);
    } catch (e) {
      show(e.message || '保存失败', false);
      saveBtn.disabled = false;
    }
  });
}

function showLoading(text) {
  cleanupResultCharts();
  $('#app').innerHTML = `<div class="empty-state reveal"><div class="es-ico">${icon('wave', 26)}</div><h3>${esc(text)}</h3><p>正在读取本地分析结果…</p></div>`;
}
function cleanupResultCharts() {
  state.charts.forEach((c) => { try { c.destroy && c.destroy(); } catch (e) {} });
  state.charts = [];
  if (state._audioCleanup) { try { state._audioCleanup(); } catch (e) {} state._audioCleanup = null; }
  if (state._resultCleanup) { try { state._resultCleanup(); } catch (e) {} state._resultCleanup = null; }
  if (state.job && state.job.oscRaf) { cancelAnimationFrame(state.job.oscRaf); state.job.oscRaf = 0; }
}

/* ==========================================================================
   首页
   ========================================================================== */
function dropzoneIdleHtml() {
  return `
    <div class="drop-visual">
      <div class="drop-ring r1"></div><div class="drop-ring r2"></div><div class="drop-ring r3"></div>
      <div class="drop-bars"><i></i><i></i><i></i><i></i><i></i><i></i><i></i></div>
    </div>
    <div class="drop-title">拖入音频 / 视频，或 <span>点击选择文件</span></div>
    <p class="drop-sub">只要文件里有声音就能检测：语音、歌曲、访谈、短视频、会议录像、直播回放……视频除了音轨，还会逐帧做画面 AI 生成检测；人声另加修音（Auto-Tune / 音高校正）痕迹检测与人声生理约束筛查（跨音区音色统一度、大动态跨度下是否仍保持同一音色、音高—力量耦合、换气/气口）。</p>
    <div class="drop-formats"><span class="fmt">WAV</span><span class="fmt">MP3</span><span class="fmt">FLAC</span><span class="fmt">M4A</span><span class="fmt">AAC</span><span class="fmt">OGG</span><span class="fmt">OPUS</span><span class="fmt">WMA</span><span class="fmt">MP4</span><span class="fmt">MKV</span><span class="fmt">MOV</span><span class="fmt">WEBM</span><span class="fmt">AVI</span><span class="fmt">任意音轨</span></div>`;
}
function dropzoneFileHtml(f) {
  const isVideo = /\.(mp4|mkv|mov|webm|avi|m4v|ts|flv|3gp|wmv|mpe?g)$/i.test(f.name) || /^video\//.test(f.type);
  const recMeta = f._vtRecordInfo
    ? `<div class="drop-rec-badge">${icon('mic', 13)} 现场录音已载入${esc(f._vtRecordInfo)}</div>
       ${f._vtPreviewUrl ? `<audio class="drop-audio-preview" controls preload="metadata" src="${esc(f._vtPreviewUrl)}"></audio>` : ''}
       ${f._vtIsRecording ? `<div class="drop-rec-tools"><button class="btn btn-ghost btn-sm rec-tool-btn" id="dropRecSave" type="button" title="把这份录音保存为 WAV 文件">${icon('download', 14)} 保存录音 WAV</button><button class="btn btn-ghost btn-sm rec-tool-btn" id="dropRecEdit" type="button" title="打开波形编辑器，裁剪音频并另存为">${icon('wave', 14)} 剪辑 / 裁剪另存为</button></div>` : ''}`
    : '';
  return `
    ${recMeta}
    <div class="file-chip">
      <div class="file-icon">${icon(isVideo ? 'layers' : 'file', 22)}</div>
      <div class="file-meta"><b>${esc(f.name)}</b><span>${fmtBytes(f.size)} · ${isVideo ? '视频文件（将提取音轨）' : '音频文件'} · 本地处理</span></div>
      <button class="icon-btn file-remove" id="fileRemove" type="button" title="移除文件">${icon('x', 15)}</button>
    </div>
    <div class="drop-change">已选择文件 · <u id="changeFile">点击更换文件</u></div>`;
}
function renderHome() {
  cleanupResultCharts();
  const demos = state.demos || [];
  const demoHtml = demos.length ? demos.map((d) => `
    <div class="demo-item" data-demo="${esc(d.id)}">
      <button class="demo-play" data-play="${esc(d.id)}" type="button" title="试听">${icon('play', 14)}</button>
      <div class="demo-info"><b>${esc(d.title)}</b><span>${esc(d.subtitle || '')}</span></div>
      <span class="demo-exp ${d.expected === 'ai' ? 'ai' : d.expected === 'real' ? 'real' : 'mix'}">${esc(d.expected_label || (d.expected === 'ai' ? '参考：AI' : d.expected === 'real' ? '参考：真人' : '参考'))}</span>
      <button class="demo-run" data-run="${esc(d.id)}" type="button">检测 ${icon('arrow', 12)}</button>
    </div>`).join('') : `<div class="demo-note">样例尚未安装。可以直接上传任意本地音视频开始检测。</div>`;
  const cards = state.health?.model_cards || MODEL_DEFAULT_CARDS;
  $('#app').innerHTML = `
  <section class="hero reveal">
    <div class="eyebrow">VOICE FORENSICS LAB · ${esc(state.health?.version ? 'v' + state.health.version : 'v1.41.0')}</div>
    <h1 class="hero-title">这段声音，是<span class="grad">真人</span>还是 <span class="grad">AI</span>？</h1>
    <p class="hero-sub">上传任意带声音的音频或视频：<b>AASIST4 + Spectra-AASIST3 双旗舰滑窗独立投票</b>，歌曲叠加 <b>SOFIA 人声专项</b> 与 Demucs 人声分离；再叠加修音、生理约束、咬字、环境、语气共鸣、口腔状态、预备动作、多声源、口音拟态、麦克风持握、高跳跃口型、舞台动作与廉价 AI 机械感等<b>二十余项可解释旁证</b>。视频另做逐帧画面 AI 检测与 MediaPipe 声画一致性；每条证据可追溯原视频/音频切片，新增<b>疑点时间轴总览</b>与<b>互动辨假记录附带</b>，既告诉你「像不像 AI」，也告诉你「该先听哪一秒、为什么」。</p>
    <div class="hero-stats">
      <div class="stat"><b>4.05<small>% EER</small></b><span>AASIST4 · 15 个公开测试集汇总</span></div>
      <div class="stat"><b>9<small>模型 / 引擎</small></b><span>音频 5 + 画面 2 + 修音引擎 1 + 声画引擎 1</span></div>
      <div class="stat"><b>0.25<small>s</small></b><span>实时声音可疑度刷新（0.5 s 起）· 4 s 后双旗舰接管 · 离线滑窗 1.0 s</span></div>
      <div class="stat"><b>100<small>%</small></b><span>${isPublicMode() ? '云端 GPU 推理 · 报告到期自动删除' : isRemoteCompute() ? '远程算力 API · 由你配置的节点计算' : '本机推理 · 音频与画面不上传云端'}</span></div>
    </div>
  </section>

  <section class="landing-grid">
    <div class="panel studio-card reveal reveal-d1">
      <div class="dropzone" id="dropzone" tabindex="0" role="button" aria-label="上传音频或视频文件">
        <div id="dropContent">${state.file ? dropzoneFileHtml(state.file) : dropzoneIdleHtml()}</div>
      </div>
      <input type="file" id="fileInput" class="hidden" accept="audio/*,video/*,.wav,.mp3,.flac,.m4a,.aac,.ogg,.opus,.wma,.aiff,.amr,.ape,.mp4,.mkv,.mov,.webm,.avi,.m4v,.ts,.flv,.3gp,.wmv,.mpeg,.mpg">
      <div id="pendingInteractHost">${pendingInteractionHtml()}</div>
      <div class="studio-options">
        <div>
          <div class="opt-label"><b>内容类型</b><span>自动识别最稳；知道素材是什么时也可以手动指定</span></div>
          <div class="segmented" id="modeSeg">
            <button class="seg-btn ${state.mode === 'auto' ? 'active' : ''}" data-mode="auto" type="button"><b>自动识别</b><small>AudioSet 判断语音或歌声</small></button>
            <button class="seg-btn ${state.mode === 'speech' ? 'active' : ''}" data-mode="speech" type="button"><b>语音 / 说话</b><small>访谈 · 口播 · 通话 · 克隆语音</small></button>
            <button class="seg-btn ${state.mode === 'song' ? 'active' : ''}" data-mode="song" type="button"><b>歌曲 / 演唱</b><small>先分离人声，再走歌声路径</small></button>
          </div>
        </div>
      </div>
      <div class="start-row">
        <button class="btn btn-primary btn-lg" id="startBtn" type="button" ${state.file ? '' : 'disabled'}>${icon('bolt', 18)} 开始取证分析</button>
        <button class="btn btn-ghost btn-lg" id="recBtnInline" type="button" title="选择麦克风或虚拟通道录制，结束后自动载入检测台">${icon('mic', 18)} 录音鉴定</button>
        <button class="btn btn-ghost btn-lg" id="micBtnInline" type="button" title="打开实时检测：可选实体麦克风、虚拟声卡或跳线通道">${icon('mic', 18)} 实时麦克风</button>
      </div>
      <div class="privacy-note">${icon('shield', 15)} ${isPublicMode()
        ? `文件会临时上传到本站 GPU 服务器完成检测，${Number(state.publicConfig?.retention_hours) || 24} 小时后自动删除，不会用于其他用途。`
        : isRemoteCompute()
        ? `远程算力模式：原文件会发送到你配置的节点（${esc(remoteNodeLabel())}）分析，结果与证据切片刻回本机；不会上传到官方服务器。`
        : `全流程在你这台电脑的本机 GPU 上运行；文件只写入本地项目目录，不会发送到任何外部服务器。`}</div>
    </div>

    <div class="side-col reveal reveal-d2">
      <div class="panel side-card mic-cta">
        <div class="eyebrow">LIVE MIC · 实时声纹听诊</div>
        <div class="mic-wave">${Array.from({ length: 28 }).map((_, i) => `<i style="height:${8 + ((i * 7) % 18)}px"></i>`).join('')}</div>
        <div class="m-title">声音一接入，可疑度码表就动</div>
        <p>声音接入后先显示输入电平并录制切片；约 5–6 秒后 AASIST4 + Spectra-AASIST3 双旗舰给出首个 AI 倾向结果，之后每 0.75 秒推进一窗（近因加权 3 窗稳定 + 报警迟滞，默认 70% 报警、60% 解除）。支持实体麦克风 / 立体声混音 / VB-CABLE / VoiceMeeter / OBS 等虚拟通道与跳线，以及直接监听某个应用的声音；停止后仍生成完整报告，录音可保存或剪辑另存为。首窗前的 0.75 秒声学初筛只作电平/曲线参考，不等同于双旗舰 AI 概率，也不会触发 AI 报警。</p>
        <button class="btn btn-mic btn-lg" id="micBtn" type="button" title="选择实体麦克风或虚拟声卡/跳线通道，实时检测并可保存/剪辑录音">${icon('mic', 17)} 开始实时检测</button>
        <button class="btn btn-ghost btn-lg rec-side-btn" id="recBtnSide" type="button">${icon('mic', 17)} 录音鉴定（可选虚拟声卡 / 跳线）</button>
      </div>
      <div class="panel side-card">
        <div class="side-card-head"><h3>${icon('headphone', 17)} 试听样例</h3><span class="chip cyan">可一键检测</span></div>
        <div class="demo-list" id="demoList">${demoHtml}</div>
        <p class="demo-note">样例仅用于验证工具行为；参考标签是素材来源，不是工具输出。点击「检测」会完整重新跑一遍实时推理。</p>
      </div>
    </div>
  </section>

  <div class="guide-note guide-note--amber reveal">${icon('alert', 15)}<span><b>清唱 / 无伴奏 ≠ 真唱：</b>部分 AI 可以直接输出清唱干声、去除伴奏或重新渲染人声；没有伴奏只说明少了伴奏掩蔽，不是真人证据。上传清唱素材时仍照常看模型指纹、气口、咬字、口型、声画关系与原始文件完整性；报告里的「疑似无伴奏 / 清唱」提示不参与评分，也不代表真人。</span></div>
  <div class="guide-note guide-note--amber reveal">${icon('alert', 15)}<span><b>战术性破绽 ≠ 真唱：</b>有些 AI 假唱会故意漏出破音、走音、沙哑、喘息、笑场或微小瑕疵，用少量「不完美」伪装真人。个别破音、小问题或一次失误只说明这一处不完美，不能作为真人或真唱的证据；请结合模型指纹、全曲音色/共鸣一致性、发声生理约束、口型声画同步、气口与原始文件完整性综合判断。</span></div>

  <div class="section-head reveal">
    <div><div class="eyebrow">PIPELINE</div><h2>从声音到证据链，只要一条流水线</h2><p>每一步都输出可复核的中间量；最终分数不是拍脑袋加权，而是概率校准后的对数几率融合。</p></div>
  </div>
  <section class="panel pipeline-strip reveal">
    ${[
      ['01', '解码与元数据', 'FFmpeg 解码任意音视频，读取容器标签、采样率、声道与视频轨信息'],
      ['02', '内容理解与路由', 'AudioSet AST 自动识别说话 / 演唱 / 纯音乐并路由'],
      ['03', '人声分离', '歌曲路径用 Demucs htdemucs 分离人声轨，去掉伴奏干扰'],
      ['04', '多模型滑窗', '4.04 秒窗口、1 秒步长（重叠 75%），AASIST4 + Spectra-AASIST3 独立推理'],
      ['05', '声学与生理旁证', '修音痕迹、人声生理约束、咬字动力学、录音环境、语气/共鸣、多声源、唱说差异、口音—语气拟态、廉价 AI 机械感等多维证据'],
      ['06', '画面与声画旁证', '逐帧画面 AI 检测；MediaPipe 478 点追踪口型/表情与声音的耦合，含口腔空腔、预备动作、辅音口型、气口与超长音、麦克风持握、高跳跃响应、舞台动作与高音表情'],
      ['07', '证据切片与疑点时间轴', '每条证据绑定 5–15 秒原切片（视频带画面与原声，纯音频为音频切片），同时间窗自动去重归纳；报告顶部时间轴按整首时长标出模型高疑时段与证据分布，点击彩色块在悬浮窗播放并旁注全部疑点/反证'],
      ['08', '证据融合与论证', '概率校准、双视角仲裁、跨源一致校准与可解释证据链；可附带互动辨假记录（仅线索、不计分），并导出 JSON 或打印 PDF 报告'],
    ].map(([n, t, d]) => `<div class="pipe-step"><span class="n">${n}</span><b>${t}</b><span>${d}</span></div>`).join('')}
  </section>

  <div class="section-head reveal">
    <div><div class="eyebrow">MODEL STACK</div><h2>不是单点黑箱，而是架构互补的模型阵容</h2><p>当前可用的最强开源权重组合：W2V-BERT 2.0 与 XLS-R 300M 双旗舰 + 图注意力 / KAN 分类头 + RawNet2 歌声专家 + AudioSet 路由 + WavLM 说话人向量；视频另加 Smaug + CommunityForensics 画面检测，人声叠加 CREPE 修音轨迹取证。</p></div>
  </div>
  <section class="model-showcase reveal">
    ${[
      ['aasist4', '主判别器', '581M', '4.05%', '15 集汇总 EER'],
      ['spectra', '独立复核', '319M', '7.70%', '15 集汇总 EER'],
      ['sofia', '歌声专项', 'RawNet2', '82.5', 'MUSIC8K-O F1（论文）'],
    ].map(([k, role, params, kpi, kpiLabel]) => {
      const c = cards[k] || MODEL_DEFAULT_CARDS[k];
      const backbone = k === 'aasist4' ? 'W2V-BERT 2.0' : k === 'spectra' ? 'XLS-R 300M' : k === 'sofia' ? 'RawNet2' : 'AudioSet AST';
      return `<div class="model-mini"><div class="mm-top"><h4>${esc(c.name)}</h4><span class="chip cyan">${role}</span></div><div class="mm-meta">${esc(c.release || '')} · ${esc(params)} 参数 · ${esc(c.license || '')}</div><p>${esc(c.backbone || '')}。${esc(c.benchmark || '')}。</p><div class="mm-kpi"><div><b>${kpi}</b><span>${kpiLabel}</span></div><div><b>${backbone}</b><span>骨干网络</span></div></div></div>`;
    }).join('')}
  </section>

  <div class="footer-note">${icon('alert', 18)}<div><b>科学边界：</b>声鉴给出的是统计性取证判断，不是 100% 的法庭鉴定结论。AASIST4 / Spectra 在说话人语音上很强，但现有语音伪造模型对<b>歌曲、强伴奏、重混响、未知新生成器</b>仍可能漏判或误判；我们用人声分离、歌声专项模型、多模型分歧检测和置信度把这些不确定性显式标出来，而不是藏起来。视频文件会同时做音轨伪造检测、逐帧画面 AI 检测与声画跨模态一致性分析：画面检测判断「画面是否 AI 生成」；若均匀抽帧预检未发现可见人脸，则自动跳过画面检测与声画一致性，仅检测声音且不因此加减分；声画一致性只在能稳定检出人脸时分析 2D 口型/表情关键点与声音的时序耦合（不是唇语识别，不做换脸或身份认定），并只在高置信时对综合分做上限 ±0.40 logit 的保守调整。</div></div>`;
  bindHome();
}
function bindHome() {
  const dz = $('#dropzone'), input = $('#fileInput'), startBtn = $('#startBtn');
  const pick = () => input.click();
  dz.addEventListener('click', (e) => { if (e.target.closest('button')) return; if (e.target.closest('audio')) return; if (e.target.closest('#changeFile')) { pick(); return; } pick(); });
  dz.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } });
  input.addEventListener('change', () => { if (input.files && input.files[0]) selectFile(input.files[0]); input.value = ''; });
  ['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); e.stopPropagation(); dz.classList.add('dragover'); }));
  ['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); e.stopPropagation(); dz.classList.remove('dragover'); }));
  dz.addEventListener('drop', (e) => { const f = e.dataTransfer?.files?.[0]; if (f) selectFile(f); });
  // 阻止浏览器在页面其它位置打开拖入文件
  if (!window._vtDragBound) {
    window._vtDragBound = true;
    window.addEventListener('dragover', (e) => e.preventDefault());
    window.addEventListener('drop', (e) => e.preventDefault());
  }
  const removeBtn = $('#fileRemove');
  if (removeBtn) removeBtn.addEventListener('click', (e) => { e.stopPropagation(); state.file = null; refreshDropzone(); });
  bindDropRecTools();
  $$('#modeSeg .seg-btn').forEach((b) => b.addEventListener('click', () => { state.mode = b.dataset.mode; $$('#modeSeg .seg-btn').forEach((x) => x.classList.toggle('active', x === b)); }));
  startBtn.addEventListener('click', () => startFileAnalysis(state.file, state.mode));
  $('#micBtn').addEventListener('click', openMic);
  $('#micBtnInline').addEventListener('click', openMic);
  $('#recBtnInline').addEventListener('click', openRecorder);
  $('#recBtnSide').addEventListener('click', openRecorder);
  $$('#demoList [data-play]').forEach((b) => b.addEventListener('click', (e) => { e.stopPropagation(); toggleDemo(b.dataset.play); }));
  $$('#demoList [data-run]').forEach((b) => b.addEventListener('click', (e) => { e.stopPropagation(); runDemo(b.dataset.run); }));
  bindPendingInteraction();
}
function refreshDropzone() {
  const content = $('#dropContent'), startBtn = $('#startBtn');
  if (!content) return;
  content.innerHTML = state.file ? dropzoneFileHtml(state.file) : dropzoneIdleHtml();
  if (startBtn) startBtn.disabled = !state.file;
  const dz = $('#dropzone'); if (dz) dz.classList.toggle('has-file', !!state.file);
  const rm = $('#fileRemove');
  if (rm) rm.addEventListener('click', (e) => { e.stopPropagation(); state.file = null; refreshDropzone(); });
  bindDropRecTools();
}
function bindDropRecTools() {
  const saveBtn = $('#dropRecSave'), editBtn = $('#dropRecEdit');
  if (saveBtn) saveBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    const f = state.file;
    if (!f || !f._vtIsRecording) return;
    downloadBlobFile(f.name, f);
    toast('已保存录音 WAV 文件', 'ok');
  });
  if (editBtn) editBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    const f = state.file;
    if (!f || !f._vtIsRecording) return;
    openAudioEditor({ blob: f, filename: f.name, sourceLabel: (f._vtRecordInfo || '').replace(/^\s*·\s*/, '') || '录音鉴定录音' });
  });
}
function selectFile(f) {
  if (f.size > maxUploadMb() * 1024 * 1024) { toast(`文件超过 ${maxUploadMb()} MB 上限，请先裁剪片段`, 'err'); return; }
  if (f.size === 0) { toast('文件为空', 'err'); return; }
  stopDemoAudio();
  state.file = f; refreshDropzone();
}
async function runDemo(id) {
  const d = state.demos.find((x) => x.id === id);
  if (!d) return;
  stopDemoAudio();
  toast('正在载入样例音频…');
  try {
    const r = await fetch(d.audio_url);
    if (!r.ok) throw new Error('样例音频加载失败');
    const blob = await r.blob();
    const name = d.filename || `${d.title}.mp3`;
    const file = new File([blob], name, { type: blob.type || 'audio/mpeg' });
    await startFileAnalysis(file, 'auto');
  } catch (e) { toast(e.message, 'err'); }
}
function toggleDemo(id) {
  const audio = $('#demoAudio');
  const btn = $(`#demoList [data-play="${id}"]`);
  if (state.demoAudioId === id && !audio.paused) { audio.pause(); resetDemoButtons(); state.demoAudioId = null; return; }
  const d = state.demos.find((x) => x.id === id);
  if (!d) return;
  resetDemoButtons();
  state.demoAudioId = id;
  audio.src = d.audio_url;
  audio.play().then(() => { if (btn) { btn.classList.add('playing'); btn.innerHTML = icon('pause', 14); } }).catch(() => toast('浏览器阻止了播放，请再点一次', 'err'));
  audio.onended = () => { resetDemoButtons(); state.demoAudioId = null; };
}
function resetDemoButtons() {
  $$('#demoList [data-play]').forEach((b) => { b.classList.remove('playing'); b.innerHTML = icon('play', 14); });
}
function stopDemoAudio() {
  const audio = $('#demoAudio');
  if (audio && !audio.paused) audio.pause();
  resetDemoButtons();
  state.demoAudioId = null;
}

/* ==========================================================================
   文件分析 & 实时处理视图
   ========================================================================== */
async function startFileAnalysis(file, mode) {
  if (!file) { toast('请先选择文件', 'err'); return; }
  if (file.size > maxUploadMb() * 1024 * 1024) { toast(`文件超过 ${maxUploadMb()} MB 上限`, 'err'); return; }
  maybeRequestNotifyPermission();
  stopDemoAudio();
  cleanupResultCharts();
  state.result = null;
  const job = {
    id: '', filename: file.name, mode, status: 'uploading', fileSize: file.size, events: [], processed: 0,
    decoded: null, content: null, models: {}, stages: {}, lastLabels: {}, lastPct: 0, result: null,
    error: null, ws: null, pollTimer: null, polling: false, oscRaf: 0, finished: false, logLines: 0,
  };
  state.job = job;
  renderProcessing();
  window.scrollTo({ top: 0 });
  const fd = new FormData(); fd.append('file', file); fd.append('mode', mode || 'auto');
  const pendingInteract = readInteractPending();
  const attachedInteraction = pendingInteract && pendingInteract.record ? pendingInteract.record : null;
  if (attachedInteraction) {
    fd.append('interaction_record', new Blob([JSON.stringify(attachedInteraction)], { type: 'application/json' }), 'interaction_record.json');
  }
  try {
    const res = await fetch('/api/jobs', { method: 'POST', body: fd });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `上传失败（HTTP ${res.status}）`);
    if (attachedInteraction) clearInteractPending();
    job.id = data.job_id; job.status = 'queued'; job.filename = data.filename || file.name;
    history.replaceState(null, '', `#/job/${job.id}`);
    if (parseHash().name === 'job' && parseHash().id === job.id) { renderProcessing(); } else { location.hash = `#/job/${job.id}`; }
  } catch (e) {
    const msg = e.message || String(e);
    job.status = 'error'; job.error = msg;
    renderProcessing();
    pushNotification({ kind: 'error', title: '提交鉴定失败', body: `${file.name || '文件'}：${msg}` });
  }
}
const PROC_STAGES = [
  { key: 'decode', label: '解码与内容理解', desc: 'FFmpeg 抽轨 · 元数据 · AST-AudioSet 路由' },
  { key: 'models', label: '多模型逐窗判别', desc: 'AASIST4 · Spectra-AASIST3 · SOFIA（歌声）' },
  { key: 'visual', label: '画面 AI 检测', desc: '均匀抽帧 · Smaug 主判别 · 人脸区域复核', videoOnly: true },
  { key: 'forensics', label: '六维声学取证', desc: '频谱 · 谐波 · 韵律 · 说话人 · 接缝 · 来源' },
  { key: 'pitch', label: '修音痕迹检测', desc: 'F0 轨迹 · 半音量化 · 平台 · 阶梯瞬跳 · 颤音' },
  { key: 'av', label: '声画一致性分析', desc: 'MediaPipe 478 点 · 口型/元音/表情时序耦合', videoOnly: true },
  { key: 'fuse', label: '证据融合与论证', desc: '对数几率加权 · 置信度 · 证据链生成' },
];
const STAGE_MAP = { decode: 'decode', route: 'decode', separate: 'models', aasist4: 'models', spectra: 'models', sofia: 'models', visual: 'visual', forensics: 'forensics', pitch: 'pitch', av: 'av', plot: 'fuse', fuse: 'fuse', done: 'fuse' };

function renderProcessing() {
  cleanupResultCharts();
  const job = state.job;
  if (!job) { location.hash = '#/'; return; }
  if (job.status === 'error') { renderProcErrorInApp(job); return; }
  const isSong = job.mode === 'song' || job.content?.content_type === 'song';
  const liveKeys = isSong ? ['aasist4', 'spectra', 'sofia'] : ['aasist4', 'spectra'];
  $('#app').innerHTML = `
  <div class="proc-wrap">
    <div class="proc-top">
      <div class="proc-file"><div class="file-icon">${icon('wave', 20)}</div><div><b>${esc(job.filename)}</b><span id="procMeta">${fmtBytes(job.fileSize)} · ${job.mode === 'song' ? '歌曲路径' : job.mode === 'speech' ? '语音模式' : '自动识别模式'} · ${isPublicMode() ? '云端 GPU 推理' : isRemoteCompute() ? '远程算力推理' : '本机推理'}</span></div></div>
      <div class="proc-pct"><span id="procPct">0</span><small>%</small></div>
    </div>
    <div class="proc-bar"><div class="proc-bar-fill" id="procFill"></div></div>
    <div class="proc-grid">
      <div class="panel proc-panel">
        <h3>取证流水线</h3>
        <div id="procStages">
          ${PROC_STAGES.map((s, i) => `<div class="stage-item" data-stage="${s.key}" ${s.videoOnly ? 'style="display:none"' : ''}><div class="st-ico">${i + 1}</div><div><b>${s.label}</b><span>${s.desc}</span></div></div>`).join('')}
        </div>
        <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--line-soft);font-size:11.5px;color:var(--muted);line-height:1.7" id="procRoute">${icon('info', 13)} 正在读取内容特征…</div>
      </div>
      <div>
        <div class="osc-card">
          <div class="osc-head"><span>LIVE SIGNAL · 音轨波形</span><b id="oscInfo">等待解码</b></div>
          <div class="proc-canvas-wrap"><canvas id="procCanvas"></canvas><div class="osc-scan"></div></div>
          <div class="osc-status"><div class="st-spin"></div><span id="oscStatus">${isPublicMode() ? '正在上传文件到服务器…' : isRemoteCompute() ? '正在上传文件到本机服务，随后转交远程算力…' : '正在上传文件到本机服务…'}</span></div>
        </div>
        <div class="proc-log" id="procLog"><div class="log-line"><b>00:00</b>声鉴引擎启动，准备解码音轨…</div></div>
      </div>
      <div class="panel proc-panel">
        <h3>实时模型读数</h3>
        <div class="live-models" id="liveModels">
          ${liveKeys.map((k) => `<div class="live-model" id="lm-${k}" data-key="${k}"><div class="lm-top"><b>${esc(MODEL_SHORT[k] || k)}</b><span class="lm-val">等待</span></div><div class="lm-track"><div class="lm-fill"></div></div><div class="lm-sub"><span>${k === 'sofia' ? '歌声专项' : k === 'aasist4' ? '主判别器' : '独立复核'}</span><span class="lm-time"></span></div></div>`).join('')}
        </div>
        <div style="margin-top:12px;font-size:11.5px;color:var(--muted);line-height:1.7">${icon('shield', 13)} 每个模型独立逐窗推理；任模型完成后立即显示单项 AI 概率，全部完成后融合成最终判决。</div>
      </div>
    </div>
  </div>`;
  // 回放已收到的事件（例如刷新页面 / 从路由恢复）
  job.stages = {}; job.lastLabels = {}; job.lastPct = 0; job.logLines = 1;
  const freshLog = $('#procLog'); if (freshLog) freshLog.innerHTML = `<div class="log-line"><b>00:00</b>声鉴引擎启动，准备解码音轨…</div>`;
  applyEvents(job.events);
  startProcOsc();
  connectJobWS();
  startJobPolling();
}
function renderProcErrorInApp(job) {
  $('#app').innerHTML = `<div class="panel proc-error reveal"><div class="es-ico" style="margin:0 auto 8px;color:var(--coral)">${icon('alert', 28)}</div><h2>分析没有完成</h2><p>${esc(job.error || '未知错误')}</p><div style="display:flex;gap:10px;justify-content:center"><a class="btn btn-primary" href="#/">${icon('refresh', 16)} 返回检测台</a>${job.id ? `<button class="btn btn-ghost" onclick="location.reload()">${icon('refresh', 16)} 重试</button>` : ''}</div><p class="muted" style="margin-top:14px;font-size:12px">常见原因：文件没有音轨、文件损坏、格式不受 FFmpeg 支持，或模型权重尚未下载完整。</p></div>`;
}
function showJobError(msg, id) {
  cleanupResultCharts();
  $('#app').innerHTML = `<div class="panel proc-error reveal" style="margin-top:30px"><div class="es-ico" style="margin:0 auto 8px;color:var(--coral)">${icon('alert', 28)}</div><h2>无法打开报告</h2><p>${esc(msg)}</p><a class="btn btn-primary" href="#/">${icon('arrow', 16)} 返回检测台</a></div>`;
}
function procMarkStage(key, stateName) {
  const job = state.job; if (!job) return;
  job.stages[key] = stateName;
  const order = PROC_STAGES.map((s) => s.key);
  const idx = order.indexOf(key);
  PROC_STAGES.forEach((s, i) => {
    const el = $(`.stage-item[data-stage="${s.key}"]`);
    if (!el) return;
    let st = job.stages[s.key];
    if (!st) st = i < idx ? 'done' : 'pending';
    el.classList.remove('active', 'done', 'error');
    if (st === 'active' || st === 'done' || st === 'error') el.classList.add(st);
    const ico = el.querySelector('.st-ico');
    if (!ico) return;
    if (st === 'active') ico.innerHTML = '<div class="st-spin"></div>';
    else if (st === 'done') ico.innerHTML = icon('check', 13);
    else if (st === 'error') ico.innerHTML = icon('x', 13);
    else ico.textContent = String(i + 1);
  });
}
function addProcLog(text, timeStr) {
  const box = $('#procLog'); if (!box) return;
  const job = state.job;
  const key = text; if (job && job.lastLabels.block === key) return;
  if (job) job.lastLabels.block = key;
  const d = new Date(); const ts = timeStr || `${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`;
  const line = document.createElement('div'); line.className = 'log-line'; line.innerHTML = `<b>${esc(ts)}</b>${esc(text)}`;
  box.appendChild(line); box.scrollTop = box.scrollHeight;
  while (box.children.length > 80) box.firstChild.remove();
  if (job) job.logLines++;
}
function applyEvents(events) {
  const job = state.job; if (!job || !events) return;
  events.forEach((ev) => applyOneEvent(ev));
}
function applyOneEvent(ev) {
  const job = state.job; if (!job || !ev) return;
  if (ev.type === 'progress') {
    const pct = clamp(Number(ev.pct) || 0, 0, 100);
    if (pct >= job.lastPct - 0.01) {
      job.lastPct = Math.max(job.lastPct, pct);
      const pp = $('#procPct'), pf = $('#procFill');
      if (pp) pp.textContent = Math.round(job.lastPct);
      if (pf) pf.style.width = `${job.lastPct}%`;
    }
    const sk = STAGE_MAP[ev.stage] || null;
    if (sk) {
      const order = PROC_STAGES.map((s) => s.key); const idx = order.indexOf(sk);
      order.slice(0, idx).forEach((k) => { if (job.stages[k] !== 'done') procMarkStage(k, 'done'); });
      procMarkStage(sk, 'active');
    }
    const os = $('#oscStatus'); if (os) os.textContent = ev.label || '处理中…';
    if (ev.label) addProcLog(ev.label);
    if (ev.model && ev.model_status === 'running') updateLiveModel(ev.model, { status: 'running' });
    if (ev.stage === 'separate') updateLiveModel('sofia', { status: 'waiting', sub: ev.label || '人声分离中…' });
  } else if (ev.type === 'decoded') {
    job.decoded = ev;
    const meta = $('#procMeta'); if (meta) meta.textContent = `${fmtBytes(job.fileSize)} · ${(ev.duration || 0).toFixed(1)} 秒 · ${ev.sample_rate || '?'} Hz / ${ev.channels || '?'} 声道${ev.is_video ? ' · 含视频轨' : ''} · ${isRemoteCompute() ? '远程算力推理' : '本机推理'}`;
    const visStage = $('.stage-item[data-stage="visual"]'); if (visStage) visStage.style.display = ev.is_video ? '' : 'none';
    const avStage = $('.stage-item[data-stage="av"]'); if (avStage) avStage.style.display = ev.is_video ? '' : 'none';
    const oi = $('#oscInfo'); if (oi) oi.textContent = `${(ev.duration || 0).toFixed(1)} s · ${(ev.sample_rate || 0) / 1000 || '?'} kHz`;
    addProcLog(`音轨解码完成：${(ev.duration || 0).toFixed(2)} 秒，${ev.sample_rate || '?'} Hz，${ev.channels || '?'} 声道`);
  } else if (ev.type === 'content') {
    job.content = ev.content || { content_type: ev.content_type };
    const r = $('#procRoute');
    if (r) {
      const lbl = ev.content_type === 'song' ? '歌曲 / 演唱' : ev.content_type === 'music' ? '纯音乐 / 非人声' : '语音 / 说话';
      r.innerHTML = `${icon(ev.content_type === 'song' ? 'music' : ev.content_type === 'speech' ? 'speech' : 'wave', 13)} 内容判定：<b style="color:var(--cyan)">${lbl}</b>${ev.content?.route_note ? ' · ' + esc(ev.content.route_note) : ''}`;
    }
    addProcLog(`内容路由：${ev.label || ev.content_type}`);
    if (ev.content_type === 'song') addLiveModelIfNeeded('sofia');
    if (ev.content_type === 'music') { $$('#liveModels .live-model').forEach((el) => { el.classList.add('done'); }); }
  } else if (ev.type === 'model_done') {
    job.models[ev.model] = ev;
    updateLiveModel(ev.model, { status: 'done', pct: ev.p_fake_pct, seconds: ev.seconds, n: ev.n_windows });
    addProcLog(`${ev.name} 完成：P(AI) = ${Number(ev.p_fake_pct).toFixed(1)}%（${ev.n_windows} 窗，${Number(ev.seconds).toFixed(2)} s）`);
  } else if (ev.type === 'model_error') {
    updateLiveModel(ev.model, { status: 'error', sub: '不可用，已跳过' });
    addProcLog(`${ev.name} 不可用：${ev.message || '未知错误'}`);
  } else if (ev.type === 'error') {
    job.status = 'error'; job.error = ev.message || '分析失败';
  } else if (ev.type === 'result') {
    // 由轮询统一接管，避免重复触发
  }
}
function updateLiveModel(key, info) {
  let el = $(`#lm-${key}`);
  if (!el) { addLiveModelIfNeeded(key); el = $(`#lm-${key}`); }
  if (!el) return;
  el.classList.remove('running', 'done', 'error');
  const val = el.querySelector('.lm-val'), fill = el.querySelector('.lm-fill'), sub = el.querySelector('.lm-sub span:last-child');
  if (info.status) el.classList.add(info.status === 'waiting' ? '' : info.status);
  if (info.status === 'running') { if (val) val.textContent = '推理中…'; if (sub) sub.textContent = '窗口批次处理中'; }
  if (info.status === 'waiting') { if (sub && info.sub) sub.textContent = info.sub; }
  if (info.status === 'error') { if (val) val.textContent = '跳过'; if (sub) sub.textContent = info.sub || '不可用'; }
  if (info.status === 'done') {
    const p = Number(info.pct) || 0;
    if (val) val.textContent = `${p.toFixed(1)}%`;
    if (fill) { fill.style.width = `${p}%`; fill.classList.toggle('ai', p >= 50); fill.classList.toggle('real', p < 50); }
    if (sub) sub.textContent = `P(AI) · ${info.n ?? '?'} 窗 · ${Number(info.seconds || 0).toFixed(2)} s`;
    if (val) val.style.color = p >= 50 ? '#ff8f8f' : '#62e8be';
  }
}
function addLiveModelIfNeeded(key) {
  const box = $('#liveModels'); if (!box || $(`#lm-${key}`)) return;
  const div = document.createElement('div');
  div.className = 'live-model'; div.id = `lm-${key}`; div.dataset.key = key;
  div.innerHTML = `<div class="lm-top"><b>${esc(MODEL_SHORT[key] || key)}</b><span class="lm-val">等待</span></div><div class="lm-track"><div class="lm-fill"></div></div><div class="lm-sub"><span>${key === 'sofia' ? '歌声专项' : key === 'aasist4' ? '主判别器' : '独立复核'}</span><span></span></div>`;
  box.appendChild(div);
}
function startProcOsc() {
  const job = state.job; if (!job) return;
  const canvas = $('#procCanvas'); if (!canvas) return;
  let t = 0;
  const draw = () => {
    if (!state.job || state.job !== job) return;
    if (!document.body.contains(canvas)) return;
    const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight;
    if (w < 10 || h < 10) { job.oscRaf = requestAnimationFrame(draw); return; }
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
    const ctx = canvas.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, w, h);
    // grid
    ctx.strokeStyle = 'rgba(100,140,175,.12)'; ctx.lineWidth = 1;
    for (let x = 0; x < w; x += 42) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke(); }
    for (let y = 0; y < h; y += 34) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke(); }
    const mid = h / 2;
    ctx.strokeStyle = 'rgba(100,140,175,.22)'; ctx.beginPath(); ctx.moveTo(0, mid); ctx.lineTo(w, mid); ctx.stroke();
    const peaks = job.decoded?.peaks;
    if (peaks && peaks.length > 4) {
      ctx.beginPath();
      const n = peaks.length, grad = ctx.createLinearGradient(0, 0, 0, h);
      grad.addColorStop(0, 'rgba(61,219,201,.20)'); grad.addColorStop(1, 'rgba(95,157,255,.04)');
      for (let i = 0; i < n; i++) { const x = i / n * w, y = mid - peaks[i] * (h * 0.40); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); }
      for (let i = n - 1; i >= 0; i--) { const x = i / n * w, y = mid + peaks[i] * (h * 0.40); ctx.lineTo(x, y); }
      ctx.closePath(); ctx.fillStyle = grad; ctx.fill();
      ctx.beginPath();
      for (let i = 0; i < n; i++) { const x = i / n * w, y = mid - peaks[i] * (h * 0.40); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); }
      ctx.strokeStyle = '#49e0d0'; ctx.lineWidth = 1.35; ctx.shadowColor = 'rgba(61,219,201,.6)'; ctx.shadowBlur = 9; ctx.stroke(); ctx.shadowBlur = 0;
    } else {
      ctx.beginPath();
      for (let x = 0; x <= w; x += 3) {
        const u = x / w;
        const env = Math.sin(u * Math.PI * 3 + t * 0.7) * 0.35 + Math.sin(u * Math.PI * 7 - t * 1.1) * 0.18 + Math.sin(u * Math.PI * 13 + t * 0.4) * 0.1;
        const y = mid + env * (h * 0.28) * (0.5 + 0.5 * Math.sin(u * Math.PI));
        x === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
      }
      ctx.strokeStyle = 'rgba(73,224,208,.8)'; ctx.lineWidth = 1.5; ctx.shadowColor = 'rgba(61,219,201,.7)'; ctx.shadowBlur = 10; ctx.stroke(); ctx.shadowBlur = 0;
    }
    t += 0.035;
    job.oscRaf = requestAnimationFrame(draw);
  };
  job.oscRaf = requestAnimationFrame(draw);
}
function connectJobWS() {
  const job = state.job; if (!job || !job.id || job.finished) return;
  if (job.ws) { try { job.ws.close(); } catch (e) {} job.ws = null; }
  try {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${proto}://${location.host}/ws/jobs/${job.id}`);
    job.ws = ws;
    ws.onmessage = () => { pollJob(); };
    ws.onclose = () => { if (state.job === job) job.ws = null; };
    ws.onerror = () => { try { ws.close(); } catch (e) {} };
  } catch (e) {}
}
function startJobPolling() {
  const job = state.job; if (!job) return;
  if (job.pollTimer) clearInterval(job.pollTimer);
  job.pollTimer = setInterval(() => pollJob(), 700);
  setTimeout(() => pollJob(), 150);
}
async function pollJob() {
  const job = state.job;
  if (!job || !job.id || job.polling || job.finished) return;
  job.polling = true;
  try {
    const res = await fetch(`/api/jobs/${job.id}`, { cache: 'no-store' });
    const data = await res.json();
    if (state.job !== job) return;
    if (!res.ok) { failJob(job, data.detail || '任务状态读取失败'); return; }
    const events = data.events || [];
    if (events.length > job.processed) {
      const fresh = events.slice(job.processed);
      job.processed = events.length;
      job.events = events;
      applyEvents(fresh);
    }
    if (data.status === 'done' && data.result) { finishJob(job, data.result); return; }
    if (data.status === 'error') { failJob(job, data.error || '分析失败'); return; }
  } catch (e) {
    // 短暂网络抖动：继续轮询
  } finally {
    if (state.job === job) job.polling = false;
  }
}
function stopJobResources(job) {
  if (!job) return;
  if (job.pollTimer) { clearInterval(job.pollTimer); job.pollTimer = null; }
  if (job.ws) { try { job.ws.close(); } catch (e) {} job.ws = null; }
  if (job.oscRaf) { cancelAnimationFrame(job.oscRaf); job.oscRaf = 0; }
}
function finishJob(job, result) {
  if (job.finished) return;
  job.finished = true; job.status = 'done'; job.result = result;
  stopJobResources(job);
  state.result = result;
  try {
    const v = result?.verdict || {}, sc = result?.score || {};
    const pct = sc.p_ai == null ? null : Number(sc.p_ai);
    const label = v.label || '报告已生成';
    const bodyParts = [job.filename || result?.filename || '文件'];
    if (pct != null && Number.isFinite(pct)) bodyParts.push(`AI 概率 ${pct.toFixed(1)}%`);
    if (v.headline) bodyParts.push(String(v.headline).slice(0, 90));
    pushNotification({
      kind: 'done',
      title: `鉴定完成：${label}`,
      body: bodyParts.join(' · ') + '。点击查看完整报告。',
      url: `#/result/${result.job_id}`,
    });
  } catch (e) { console.warn('notify finishJob failed', e); }
  if (parseHash().name === 'result' && parseHash().id === result.job_id) {
    renderResult(result); window.scrollTo({ top: 0 });
  } else {
    location.hash = `#/result/${result.job_id}`;
  }
}
function failJob(job, msg) {
  const firstTime = !job.finished;
  job.finished = true; job.status = 'error'; job.error = msg;
  stopJobResources(job);
  renderProcErrorInApp(job);
  if (firstTime) {
    pushNotification({ kind: 'error', title: '鉴定失败', body: `${job.filename ? job.filename + '：' : ''}${msg || '分析过程出现异常'}` });
  }
}

/* ==========================================================================
   Graph helpers (sparkline / result timeline)
   ========================================================================== */
function setupCanvas(canvas) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || canvas.parentElement?.clientWidth || 300;
  const h = canvas.clientHeight || 40;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
  const ctx = canvas.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); return { ctx, w, h };
}
function drawSparkline(canvas, values, color) {
  if (!canvas) return;
  const { ctx, w, h } = setupCanvas(canvas);
  ctx.clearRect(0, 0, w, h);
  if (!values || !values.length) return;
  const pad = 3, n = values.length;
  const xAt = (i) => n === 1 ? w / 2 : pad + (w - pad * 2) * i / (n - 1);
  const yAt = (v) => h - pad - (h - pad * 2) * clamp(v, 0, 100) / 100;
  // 50% 中线
  ctx.strokeStyle = 'rgba(120,160,195,.2)'; ctx.setLineDash([3, 4]); ctx.beginPath(); ctx.moveTo(0, yAt(50)); ctx.lineTo(w, yAt(50)); ctx.stroke(); ctx.setLineDash([]);
  // fill
  const grad = ctx.createLinearGradient(0, 0, 0, h); grad.addColorStop(0, color + '44'); grad.addColorStop(1, color + '00');
  ctx.beginPath(); ctx.moveTo(xAt(0), h); values.forEach((v, i) => ctx.lineTo(xAt(i), yAt(v))); ctx.lineTo(xAt(n - 1), h); ctx.closePath(); ctx.fillStyle = grad; ctx.fill();
  ctx.beginPath(); values.forEach((v, i) => { i === 0 ? ctx.moveTo(xAt(i), yAt(v)) : ctx.lineTo(xAt(i), yAt(v)); });
  ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.lineJoin = 'round'; ctx.stroke();
  if (n <= 24) values.forEach((v, i) => { ctx.beginPath(); ctx.arc(xAt(i), yAt(v), 2, 0, Math.PI * 2); ctx.fillStyle = color; ctx.fill(); });
}

class TimelineChart {
  constructor(canvas, wrap, tooltip, result, onSeek) {
    this.canvas = canvas; this.wrap = wrap; this.tooltip = tooltip; this.result = result; this.onSeek = onSeek;
    this.duration = Math.max(0.5, result.audio?.duration || 0.5);
    this.timeline = result.timeline || [];
    this.peaks = result.audio?.peaks || [];
    this.models = result.models || [];
    this.visible = new Set(['fused', ...this.models.map((m) => m.key)]);
    this.playhead = 0; this.hoverX = null; this.raf = 0;
    this.padL = 46; this.padR = 14; this.padT = 14; this.padB = 22;
    this.waveTop = 12; this.waveH = 74; this.probTop = 98; this.probH = 158;
    this._onMove = (e) => this.handleMove(e); this._onLeave = () => { this.hoverX = null; this.tooltip.classList.remove('show'); this.draw(); }; this._onClick = (e) => this.handleClick(e);
    canvas.addEventListener('mousemove', this._onMove); canvas.addEventListener('mouseleave', this._onLeave); canvas.addEventListener('click', this._onClick);
    this._onResize = () => this.draw(); window.addEventListener('resize', this._onResize);
    this.draw();
  }
  setPlayhead(t) { this.playhead = t; this.draw(); }
  destroy() { cancelAnimationFrame(this.raf); this.canvas.removeEventListener('mousemove', this._onMove); this.canvas.removeEventListener('mouseleave', this._onLeave); this.canvas.removeEventListener('click', this._onClick); window.removeEventListener('resize', this._onResize); }
  xOf(t) { const { w } = setupCanvas(this.canvas); return this.padL + (w - this.padL - this.padR) * clamp(t / this.duration, 0, 1); }
  tOf(x) { const { w } = setupCanvas(this.canvas); return clamp((x - this.padL) / Math.max(1, w - this.padL - this.padR), 0, 1) * this.duration; }
  draw() {
    const canvas = this.canvas;
    const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight;
    if (w < 20 || h < 20) return;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
    const ctx = canvas.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, w, h);
    const { padL, padR, padT, padB, probTop, probH } = this; const plotW = w - padL - padR; const xOf = (t) => padL + plotW * clamp(t / this.duration, 0, 1);
    const yWaveMid = this.waveTop + this.waveH / 2, waveHalf = this.waveH * 0.42;
    const yBase = probTop + probH, yOf = (p) => yBase - probH * clamp(p, 0, 100) / 100;
    // 背景带
    ctx.fillStyle = 'rgba(110,145,180,.035)'; ctx.fillRect(padL, probTop, plotW, probH);
    // 风险区底色
    ctx.fillStyle = 'rgba(240,189,94,.045)'; ctx.fillRect(padL, yOf(85), plotW, yOf(65) - yOf(85));
    ctx.fillStyle = 'rgba(255,107,107,.065)'; ctx.fillRect(padL, yOf(100), plotW, yOf(85) - yOf(100));
    // 疑似区间
    (this.result.score?.partial_segments || []).forEach((s) => {
      const x1 = xOf(s.start), x2 = xOf(s.end);
      const g = ctx.createLinearGradient(0, probTop, 0, yBase); g.addColorStop(0, 'rgba(255,107,107,.18)'); g.addColorStop(1, 'rgba(255,107,107,.035)');
      ctx.fillStyle = g; ctx.fillRect(x1, probTop, Math.max(2, x2 - x1), probH);
      ctx.strokeStyle = 'rgba(255,107,107,.45)'; ctx.setLineDash([4, 4]); ctx.strokeRect(x1 + .5, probTop + .5, Math.max(1, x2 - x1 - 1), probH - 1); ctx.setLineDash([]);
    });
    // 水平阈值线
    [[35, 'rgba(110,150,185,.3)'], [65, 'rgba(240,189,94,.45)'], [85, 'rgba(255,107,107,.5)']].forEach(([p, c]) => {
      ctx.strokeStyle = c; ctx.lineWidth = 1; ctx.setLineDash(p === 65 || p === 85 ? [4, 4] : [2, 5]); ctx.beginPath(); ctx.moveTo(padL, yOf(p) + .5); ctx.lineTo(w - padR, yOf(p) + .5); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = 'rgba(135,160,186,.8)'; ctx.font = '10px "Bahnschrift", Consolas, monospace'; ctx.textAlign = 'right'; ctx.fillText(String(p), padL - 7, yOf(p) + 3.5);
    });
    ctx.fillStyle = 'rgba(135,160,186,.8)'; ctx.font = '10px "Bahnschrift", Consolas, monospace'; ctx.textAlign = 'right'; ctx.fillText('AI %', padL - 7, yOf(100) + 10);
    // 波形
    ctx.fillStyle = 'rgba(110,145,180,.55)'; ctx.font = '9.5px "Bahnschrift", Consolas, monospace'; ctx.textAlign = 'left'; ctx.fillText('WAVEFORM', padL + 6, this.waveTop + 11);
    ctx.strokeStyle = 'rgba(110,145,180,.12)'; ctx.beginPath(); ctx.moveTo(padL, yWaveMid); ctx.lineTo(w - padR, yWaveMid); ctx.stroke();
    const peaks = this.peaks;
    if (peaks && peaks.length) {
      const n = peaks.length; const barW = plotW / n;
      ctx.fillStyle = 'rgba(75,224,208,.62)';
      for (let i = 0; i < n; i++) {
        const x = padL + i * barW; const amp = Math.max(0.5, peaks[i] * waveHalf);
        ctx.fillRect(x, yWaveMid - amp, Math.max(1, barW * 0.72), amp * 2);
      }
    }
    // 时间刻度
    ctx.fillStyle = 'rgba(120,146,172,.8)'; ctx.textAlign = 'center'; ctx.font = '10px "Bahnschrift", Consolas, monospace';
    const tickCount = Math.max(2, Math.min(9, Math.floor(plotW / 110)));
    for (let i = 0; i <= tickCount; i++) { const t = this.duration * i / tickCount; const x = xOf(t); ctx.fillText(fmtTime(t), x, h - 7); ctx.strokeStyle = 'rgba(110,145,180,.12)'; ctx.beginPath(); ctx.moveTo(x, probTop); ctx.lineTo(x, yBase); ctx.stroke(); }
    // 曲线
    const wins = this.timeline;
    if (wins.length) {
      const points = wins.map((wd) => ({ x: xOf((wd.start + wd.end) / 2), y: yOf(wd.p_ai) }));
      // 端点延伸
      points.unshift({ x: xOf(0), y: yOf(wins[0].p_ai) });
      points.push({ x: xOf(this.duration), y: yOf(wins[wins.length - 1].p_ai) });
      const drawCurve = (pts, color, width, fill) => {
        ctx.beginPath(); pts.forEach((p, i) => { i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y); });
        if (fill) {
          const g = ctx.createLinearGradient(0, probTop, 0, yBase); g.addColorStop(0, fill[0]); g.addColorStop(1, fill[1]);
          ctx.save(); ctx.lineTo(pts[pts.length - 1].x, yBase); ctx.lineTo(pts[0].x, yBase); ctx.closePath(); ctx.fillStyle = g; ctx.fill(); ctx.restore();
        }
        ctx.beginPath(); pts.forEach((p, i) => { i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y); });
        ctx.strokeStyle = color; ctx.lineWidth = width; ctx.lineJoin = 'round'; ctx.lineCap = 'round'; ctx.stroke();
      };
      // 各模型细线
      this.models.forEach((m) => {
        if (!this.visible.has(m.key)) return;
        const pts = wins.map((wd) => ({ x: xOf((wd.start + wd.end) / 2), y: yOf(wd.models?.[m.key] ?? m.window_pct?.[wd.index] ?? 0) }));
        if (!pts.length) return;
        pts.unshift({ x: xOf(0), y: pts[0].y }); pts.push({ x: xOf(this.duration), y: pts[pts.length - 1].y });
        drawCurve(pts, MODEL_COLORS[m.key] + 'b8', 1.25, null);
      });
      // 融合主曲线
      if (this.visible.has('fused')) {
        drawCurve(points, '#f4fbff', 2.3, ['rgba(245,251,255,.16)', 'rgba(245,251,255,0)']);
        wins.forEach((wd) => {
          const x = xOf((wd.start + wd.end) / 2), y = yOf(wd.p_ai);
          ctx.beginPath(); ctx.arc(x, y, wd.flag === 'suspicious' ? 3.4 : 2.2, 0, Math.PI * 2); ctx.fillStyle = wd.flag === 'suspicious' ? '#ff6b6b' : wd.flag === 'low' ? '#2ee6a8' : '#f0bd5e'; ctx.fill();
          ctx.strokeStyle = 'rgba(7,11,17,.9)'; ctx.lineWidth = 1; ctx.stroke();
        });
      }
    }
    // 悬停与播放指针
    if (this.hoverX != null) { ctx.strokeStyle = 'rgba(255,255,255,.22)'; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(this.hoverX, this.waveTop); ctx.lineTo(this.hoverX, yBase); ctx.stroke(); ctx.setLineDash([]); }
    const px = xOf(this.playhead);
    ctx.strokeStyle = 'rgba(255,255,255,.88)'; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.moveTo(px, 4); ctx.lineTo(px, yBase + 2); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(px - 5, 3); ctx.lineTo(px + 5, 3); ctx.lineTo(px, 10); ctx.closePath(); ctx.fillStyle = '#fff'; ctx.fill();
  }
  nearestWindow(t) {
    if (!this.timeline.length) return null;
    let best = this.timeline[0], bd = Infinity;
    this.timeline.forEach((wd) => { const c = (wd.start + (wd.end ?? wd.start + 4)) / 2; const d = Math.abs(c - t); if (d < bd) { bd = d; best = wd; } });
    return best;
  }
  handleMove(e) {
    const rect = this.canvas.getBoundingClientRect(); const x = e.clientX - rect.left;
    if (x < this.padL || x > rect.width - this.padR) { this.hoverX = null; this.tooltip.classList.remove('show'); this.draw(); return; }
    this.hoverX = x; const t = this.tOf(x); const wd = this.nearestWindow(t);
    this.draw();
    if (!wd) { this.tooltip.classList.remove('show'); return; }
    const rows = this.models.map((m) => `<div class="tt-row"><span style="color:${MODEL_COLORS[m.key]}">${esc(m.name)}</span><b>${(wd.models?.[m.key] ?? 0).toFixed(1)}%</b></div>`).join('');
    this.tooltip.innerHTML = `<div class="tt-time"><span>窗口 ${String(wd.index + 1).padStart(2, '0')}</span><span>${fmtTimeShort(wd.start)} – ${fmtTimeShort(wd.end)}</span></div><div class="tt-row"><span>融合 AI 概率</span><b style="color:${wd.p_ai >= 65 ? '#ff8c8c' : wd.p_ai <= 35 ? '#6ce9c4' : '#f2d08f'}">${wd.p_ai.toFixed(1)}%</b></div>${rows}<div class="tt-row" style="margin-top:4px;color:var(--muted)"><span>${wd.flag === 'suspicious' ? '高度可疑窗口' : wd.flag === 'low' ? '倾向真实窗口' : '混合/过渡窗口'}</span><span>点击跳转</span></div>`;
    const wrapW = this.wrap.clientWidth; let left = x + 16; if (left + 200 > wrapW) left = x - 200 - 12; const top = clamp(e.clientY - rect.top - 30, 8, this.wrap.clientHeight - 160);
    this.tooltip.style.left = `${Math.max(8, left)}px`; this.tooltip.style.top = `${top}px`; this.tooltip.classList.add('show');
  }
  handleClick(e) { const rect = this.canvas.getBoundingClientRect(); const t = this.tOf(e.clientX - rect.left); if (this.onSeek) this.onSeek(t); }
}

/* ==========================================================================
   结果页
   ========================================================================== */
const DIM_ICONS = { spectral_ceiling: 'spectrum', harmonic_texture: 'harmony', micro_prosody: 'prosody', speaker_consistency: 'speaker', splice_phase: 'splice', provenance: 'meta', av_consistency: 'visual' };
const DIM_ORDER_HINT = ['spectral_ceiling', 'harmonic_texture', 'micro_prosody', 'speaker_consistency', 'splice_phase', 'provenance', 'av_consistency'];

function ringOffset(pct) { const C = 2 * Math.PI * 92; return C * (1 - clamp(pct, 0, 100) / 100); }
function verdictToneClass(tone) { return ['ai', 'ai_soft', 'real', 'real_soft', 'neutral'].includes(tone) ? `tone-${tone}` : 'tone-neutral'; }

/* ---------- 修音 / 画面检测的轻量 Canvas 图表 ---------- */
function pvCanvasSetup(canvas, h) {
  if (!canvas) return null;
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(300, Math.round(canvas.getBoundingClientRect().width || canvas.parentElement?.clientWidth || 560));
  canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
  canvas.style.width = '100%'; canvas.style.height = `${h}px`;
  const ctx = canvas.getContext('2d'); if (!ctx) return null;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, w, h);
  return { ctx, w, h };
}
function pvEmptyCanvas(ctx, w, h, text) {
  ctx.fillStyle = '#788da4'; ctx.font = '12px "Microsoft YaHei UI", sans-serif'; ctx.textAlign = 'center';
  ctx.fillText(text || '暂无数据', w / 2, h / 2);
}
function midiNoteName(m) {
  const names = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'];
  const r = Math.round(m); return `${names[((r % 12) + 12) % 12]}${Math.floor(r / 12) - 1}`;
}
function drawPitchCharts(pitch) {
  if (!pitch) return;
  // 1) 半音残差直方图
  const hist = pitch.histogram || {};
  const hc = hist.centers || [], hv = hist.counts_pct || [];
  const hcvs = document.getElementById('pitchHistogram');
  const hs = pvCanvasSetup(hcvs, 230);
  if (hs) {
    const { ctx, w, h } = hs; const padL = 40, padR = 14, padT = 14, padB = 30; const pw = w - padL - padR, ph = h - padT - padB;
    if (!hc.length || !hv.length) pvEmptyCanvas(ctx, w, h, '无有效浊音帧');
    else {
      const maxV = Math.max(...hv, 0.01) * 1.15;
      const yOf = (v) => padT + ph * (1 - v / maxV);
      ctx.font = '10.5px "Microsoft YaHei UI", sans-serif'; ctx.fillStyle = '#788da4'; ctx.textAlign = 'right';
      [0, 0.25, 0.5, 0.75, 1].forEach((f) => { const y = padT + ph * (1 - f); ctx.strokeStyle = 'rgba(100,137,172,.16)'; ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke(); ctx.fillText(`${(maxV * f).toFixed(0)}%`, padL - 6, y + 3.5); });
      const bw = pw / hc.length;
      hc.forEach((c, i) => {
        const v = Number(hv[i] || 0), y = yOf(v), x = padL + (i + 0.08) * bw, bw2 = Math.max(1, bw * 0.86);
        const ac = Math.abs(Number(c));
        ctx.fillStyle = ac <= 10 ? 'rgba(61,219,201,.85)' : ac <= 20 ? 'rgba(246,183,86,.75)' : 'rgba(255,111,107,.72)';
        ctx.fillRect(x, y, bw2, padT + ph - y);
      });
      ctx.strokeStyle = 'rgba(112,154,194,.4)'; ctx.beginPath(); ctx.moveTo(padL, padT + ph); ctx.lineTo(w - padR, padT + ph); ctx.stroke();
      ctx.fillStyle = '#788da4'; ctx.textAlign = 'center';
      [-50, -25, 0, 25, 50].forEach((c) => { const x = padL + ((c + 50) / 100) * pw; ctx.fillText(`${c > 0 ? '+' : ''}${c}`, x, h - 10); });
      const topIdx = hv.indexOf(Math.max(...hv));
      if (topIdx >= 0) { ctx.fillStyle = '#e9f1f9'; ctx.textAlign = 'left'; ctx.font = '10.5px "Microsoft YaHei UI", sans-serif'; ctx.fillText(`峰值 ${Number(hv[topIdx]).toFixed(0)}% @ ${Number(hc[topIdx]).toFixed(1)} 音分`, padL + 4, padT + 10); }
    }
  }
  // 2) F0 轮廓
  const pts = pitch.contour || [];
  const ccvs = document.getElementById('pitchContour');
  const cs = pvCanvasSetup(ccvs, 230);
  if (cs) {
    const { ctx, w, h } = cs; const padL = 46, padR = 12, padT = 12, padB = 28; const pw = w - padL - padR, ph = h - padT - padB;
    const finite = pts.filter((p) => p && p[1] != null).map((p) => Number(p[1]));
    if (!finite.length) pvEmptyCanvas(ctx, w, h, '无有效 F0 轮廓');
    else {
      const t0 = Number(pts[0]?.[0] ?? 0), t1 = Number(pts[pts.length - 1]?.[0] ?? t0 + 1) || 1;
      const rawMin = Math.min(...finite), rawMax = Math.max(...finite);
      const minM = Math.floor(rawMin - 0.6), maxM = Math.ceil(rawMax + 0.6);
      const span = Math.max(1, maxM - minM);
      const xOf = (t) => padL + ((t - t0) / Math.max(1e-6, t1 - t0)) * pw;
      const yOf = (m) => padT + ((maxM - m) / span) * ph;
      const labelStep = span > 24 ? Math.ceil(span / 12) : span > 12 ? 2 : 1;
      ctx.font = '10px "Microsoft YaHei UI", sans-serif';
      for (let m = minM; m <= maxM; m++) {
        const y = yOf(m);
        ctx.strokeStyle = (m % 12 === 0) ? 'rgba(112,154,194,.3)' : 'rgba(100,137,172,.1)';
        ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
        if (m % labelStep === 0) { ctx.fillStyle = m % 12 === 0 ? '#b3c4d6' : '#788da4'; ctx.textAlign = 'right'; ctx.fillText(`${midiNoteName(m)}`, padL - 5, y + 3.2); }
      }
      // 瞬跳时间线
      (pitch.snap_events || []).forEach((e) => { const x = xOf(Number(e.time || 0)); if (x < padL || x > w - padR) return; ctx.strokeStyle = 'rgba(255,111,107,.45)'; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(x, padT); ctx.lineTo(x, padT + ph); ctx.stroke(); ctx.setLineDash([]); ctx.fillStyle = '#ff8c8c'; ctx.beginPath(); ctx.moveTo(x, padT); ctx.lineTo(x - 3.5, padT - 5); ctx.lineTo(x + 3.5, padT - 5); ctx.closePath(); ctx.fill(); });
      // F0 轨迹
      ctx.strokeStyle = '#3ddbc9'; ctx.lineWidth = 1.5; ctx.lineJoin = 'round'; ctx.beginPath(); let pen = false;
      pts.forEach((p) => { if (!p || p[1] == null) { pen = false; return; } const x = xOf(Number(p[0])), y = yOf(Number(p[1])); if (!pen) { ctx.moveTo(x, y); pen = true; } else ctx.lineTo(x, y); });
      ctx.stroke();
      // 时间刻度
      ctx.fillStyle = '#788da4'; ctx.textAlign = 'center';
      for (let i = 0; i <= 4; i++) { const t = t0 + (t1 - t0) * (i / 4); ctx.fillText(`${t.toFixed(1)}s`, clamp(padL + pw * (i / 4), padL + 10, w - padR - 10), h - 9); }
    }
  }
}
function drawVisualTimeline(vis) {
  if (!vis) return;
  const cvs = document.getElementById('visualTimeline');
  const s = pvCanvasSetup(cvs, 230); if (!s) return;
  const { ctx, w, h } = s; const frames = vis.frames || []; const padL = 38, padR = 12, padT = 16, padB = 30; const pw = w - padL - padR, ph = h - padT - padB;
  if (!frames.length) { pvEmptyCanvas(ctx, w, h, '无采样帧'); return; }
  const yOf = (v) => padT + ph * (1 - clamp(v, 0, 100) / 100);
  ctx.font = '10.5px "Microsoft YaHei UI", sans-serif';
  [0, 25, 50, 75, 100].forEach((v) => {
    const y = yOf(v);
    ctx.strokeStyle = v === 50 ? 'rgba(246,183,86,.55)' : 'rgba(100,137,172,.15)';
    ctx.setLineDash(v === 50 ? [4, 4] : []); ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = v === 50 ? '#f6b856' : '#788da4'; ctx.textAlign = 'right'; ctx.fillText(`${v}%`, padL - 5, y + 3.5);
  });
  const n = frames.length, slot = pw / n, bw = Math.max(6, slot * 0.58);
  frames.forEach((f, i) => {
    const v = Number(f.p_ai || 0), x = padL + i * slot + (slot - bw) / 2, y = yOf(v);
    ctx.fillStyle = v >= 85 ? 'rgba(255,107,107,.88)' : v >= 50 ? 'rgba(255,159,90,.85)' : v >= 15 ? 'rgba(246,183,86,.72)' : 'rgba(61,219,201,.78)';
    ctx.fillRect(x, y, bw, padT + ph - y);
    ctx.fillStyle = '#788da4'; ctx.textAlign = 'center'; ctx.font = '9.5px "Microsoft YaHei UI", sans-serif';
    if (n <= 14 || i % 2 === 0) ctx.fillText(`${Number(f.time || 0).toFixed(1)}s`, padL + i * slot + slot / 2, h - 10);
  });
  // 人脸区域概率折线
  ctx.strokeStyle = '#f6b856'; ctx.fillStyle = '#ffd27d'; ctx.lineWidth = 1.6; ctx.beginPath(); let pen = false;
  frames.forEach((f, i) => {
    if (f.p_face_ai == null) { pen = false; return; }
    const x = padL + i * slot + slot / 2, y = yOf(Number(f.p_face_ai));
    if (!pen) { ctx.moveTo(x, y); pen = true; } else ctx.lineTo(x, y);
  });
  ctx.stroke();
  frames.forEach((f, i) => {
    if (f.p_face_ai == null) return;
    const x = padL + i * slot + slot / 2, y = yOf(Number(f.p_face_ai));
    ctx.fillStyle = '#ffd27d'; ctx.beginPath(); ctx.arc(x, y, 3.2, 0, Math.PI * 2); ctx.fill();
  });
  // 图例
  ctx.font = '10px "Microsoft YaHei UI", sans-serif'; ctx.textAlign = 'left'; ctx.fillStyle = '#b3c4d6';
  ctx.fillStyle = '#3ddbc9'; ctx.fillRect(padL + 2, 4, 8, 8); ctx.fillStyle = '#b3c4d6'; ctx.fillText('逐帧融合 P(AI)', padL + 14, 12);
  ctx.fillStyle = '#f6b856'; ctx.beginPath(); ctx.arc(padL + 104, 8, 3.2, 0, Math.PI * 2); ctx.fill(); ctx.fillStyle = '#b3c4d6'; ctx.fillText('人脸原始复核 P(AI)', padL + 112, 12);
}

function evGroupToneInfo(g) {
  const members = typeof evDedupeAnnMembers === 'function' ? evDedupeAnnMembers(g && g.members || []) : (g && g.members || []);
  let ai = 0, real = 0, obs = 0;
  members.forEach((m) => {
    const s = String(m && m.side || '').toLowerCase();
    if (m && m.tactical_prone) obs++;
    else if (s === 'for_ai' || s === 'ai' || s === 'suspicious' || s === 'ai_soft') ai++;
    else if (s === 'for_real' || s === 'against_ai' || s === 'against' || s === 'real') real++;
  });
  const tone = ai > 0 && real > 0 ? (ai > real ? 'ai' : real > ai ? 'real' : 'mixed') : ai > 0 ? 'ai' : real > 0 ? 'real' : 'neutral';
  return { ai, real, obs, tone, unique: members.length, members };
}

function buildEvidenceMapBlock(r, timeline, evGroupList) {
  const info = r.audio && r.audio.info || {};
  const dur = Math.max(0.1, Number(r.audio && r.audio.duration || 0) || (timeline || []).reduce((m, w) => Math.max(m, Number(w.end || 0)), 0) || 1);
  // 合并前后重叠的模型高疑窗（4.04 s 窗、1 s 步长，直接画单个窗会大面积重叠）
  const sus = [];
  (timeline || []).forEach((w) => {
    const p = Number(w.p_ai == null ? 0 : w.p_ai);
    const start = Number(w.start || 0), end = Number(w.end || 0);
    if ((w.flag === 'suspicious' || p >= 78) && end > start) {
      const last = sus[sus.length - 1];
      if (last && start <= last.end + 0.25) { last.end = Math.max(last.end, end); last.maxP = Math.max(last.maxP, p); last.count++; }
      else sus.push({ start, end, maxP: p, count: 1 });
    }
  });
  const groups = (evGroupList || []).filter((g) => g && g.id && isFinite(Number(g.start)) && isFinite(Number(g.end)) && Number(g.end) > Number(g.start));
  groups.sort((a, b) => Number(a.start) - Number(b.start));
  const shown = groups.slice(0, 24);
  const laneEnds = [];
  const gap = Math.max(0.22, dur * 0.006);
  const placed = [];
  shown.forEach((g) => {
    const rawStart = Number(g.start), rawEnd = Number(g.end);
    const start = clamp(rawStart, 0, dur);
    const end = clamp(Math.max(rawEnd, rawStart + Math.min(0.6, dur * 0.04)), 0, dur);
    if (end <= start) return;
    const ti = evGroupToneInfo(g);
    const isVid = (g.kind === 'video' || g.is_video) && g.video_url;
    const src = isVid ? g.video_url : (g.audio_url || '');
    if (!src) return;
    let lane = 0;
    while (lane < laneEnds.length && laneEnds[lane] > start - gap) lane++;
    laneEnds[lane] = end;
    placed.push({ g, start, end, lane, isVid, src, ti, scopes: (Array.isArray(g.scopes) && g.scopes.length ? g.scopes : ['证据切片']) });
  });
  const laneCount = Math.max(1, laneEnds.length);
  const pct = (t) => clamp(t / dur * 100, 0, 100);
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((k) => {
    const t = dur * k;
    const style = k === 0 ? 'left:0' : k === 1 ? 'right:0' : `left:${(k * 100).toFixed(1)}%;transform:translateX(-50%)`;
    return `<span class="ev-map-tick" style="${style}">${fmtTimeShort(t)}</span>`;
  }).join('');
  const susHtml = sus.length ? sus.map((s) => {
    const left = pct(s.start), width = Math.max(0.8, pct(s.end) - left);
    return `<div class="ev-map-sus" style="left:${left.toFixed(2)}%;width:${width.toFixed(2)}%" title="${esc(`模型高疑时段 ${fmtTimeShort(s.start)}–${fmtTimeShort(s.end)} · 峰值 ${s.maxP.toFixed(0)}% · 合并 ${s.count} 个窗口`)}"></div>`;
  }).join('') : `<div class="ev-map-empty">未发现融合概率 ≥78% 的连续高疑时段</div>`;
  const blocksHtml = placed.length ? placed.map((p) => {
    const g = p.g, gid = String(g.id);
    const label = g.label || `${fmtTimeShort(p.start)}–${fmtTimeShort(p.end)}`;
    const scopesTxt = p.scopes.join('、');
    const counts = [p.ti.ai ? `${p.ti.ai} 疑` : '', p.ti.real ? `${p.ti.real} 真人侧` : '', p.ti.obs ? `${p.ti.obs} 观察` : ''].filter(Boolean).join(' · ') || `${p.ti.unique} 条注释`;
    const titleText = `证据切片 ${gid} · ${fmtTimeShort(p.start)}–${fmtTimeShort(p.end)} · ${counts} · ${p.ti.unique} 条独立注释`;
    const detail = `来源：${scopesTxt}。点击后在悬浮窗播放该切片，右侧同步标注此时间窗内的全部疑点与反证，并随进度高亮。`;
    const attrs = `data-clip-id="evmap-${esc(gid)}" data-clip-group="${esc(gid)}" data-clip-member="" data-clip-title="${esc(titleText)}" data-clip-detail="${esc(detail)}" data-clip-label="${esc(label)}" data-clip-start="${p.start.toFixed(1)}" data-clip-end="${p.end.toFixed(1)}" data-clip-side="${p.ti.tone}" data-clip-kind`;
    const media = p.isVid
      ? `${attrs}="video" data-clip-src="${esc(g.video_url)}" data-clip-poster="${esc(g.poster_url || '')}" data-clip-audio="${esc(g.audio_url || '')}" data-clip-download="${esc(g.download_url || g.video_url)}"`
      : `${attrs}="audio" data-clip-src="${esc(g.audio_url || '')}" data-clip-download="${esc(g.audio_url || '')}"`;
    const left = pct(p.start), width = Math.max(1.2, pct(p.end) - left);
    const shortTxt = p.isVid ? '视频' : '音频';
    const parts = [p.ti.ai ? `${p.ti.ai} 疑` : '', p.ti.real ? `${p.ti.real} 真` : '', p.ti.obs ? `${p.ti.obs} 观` : ''].filter(Boolean);
    return `<button type="button" class="ev-clip-btn ev-map-block tone-${p.ti.tone}" ${media} style="left:${left.toFixed(2)}%;width:${Math.min(100 - left, width).toFixed(2)}%;top:${p.lane * 30 + 5}px" title="${esc(`${titleText}。点击悬浮窗播放（${shortTxt}）`)}">
      <b>${esc(gid)}</b><span>${esc(parts.length ? parts.join(' · ') : `${p.ti.unique} 注`)}</span>
    </button>`;
  }).join('') : `<div class="ev-map-empty">没有达到入链阈值的证据切片；仍可查看下方各专项模块与模型曲线</div>`;
  const itemsHtml = placed.length ? `<div class="ev-map-items">${placed.map((p) => `<span class="ev-map-item tone-${p.ti.tone}"><b>${esc(p.g.id)}</b> ${fmtTimeShort(p.start)}–${fmtTimeShort(p.end)} · ${p.ti.ai ? `${p.ti.ai} 疑` : ''}${p.ti.ai && p.ti.real ? ' / ' : ''}${p.ti.real ? `${p.ti.real} 反` : ''}${!p.ti.ai && !p.ti.real ? `${p.ti.unique} 条注释` : ''} · ${esc(p.scopes.join('、'))}</span>`).join('')}</div>` : '';
  const moreNote = groups.length > shown.length ? `<p class="extra-note">共 ${groups.length} 组去重切片，图上展示时间最早的 ${shown.length} 组；其余请在下方「证据链」中查看与播放。</p>` : '';
  return `
  <section class="ev-map-panel panel reveal" id="sec-evidence-map" aria-label="疑点时间轴总览">
    <div class="ev-map-head">
      <div>
        <h3>${icon('layers', 17)} 疑点时间轴总览：整首哪里最值得先听</h3>
        <p>两条轨道共用同一时间比例：上轨是模型融合概率 ≥78% 的高疑时段（相邻重叠窗已合并），下轨是去重后的证据切片（同一时段多条切片自动分层）。<b>点击彩色证据块</b>直接打开悬浮窗播放，旁注该时间窗里的全部疑点与反证。</p>
      </div>
      <div class="ev-map-badges"><span class="chip ${sus.length ? 'ai' : 'neutral'}">模型高疑时段 ${sus.length} 段</span><span class="chip cyan">去重切片 ${groups.length} 组</span>${info.is_video ? `<span class="chip">视频切片 · 带画面与声音</span>` : `<span class="chip">音频切片</span>`}</div>
    </div>
    <div class="ev-map-legend">
      <span><i class="ev-map-dot tone-ai"></i>以 AI 疑点 / 真人侧线索较多的一侧着色</span>
      <span><i class="ev-map-dot tone-real"></i>真人侧线索占多（旁证）</span>
      <span><i class="ev-map-dot tone-mixed"></i>疑点与真人侧线索数量相当</span>
      <span><i class="ev-map-dot tone-neutral"></i>仅局部破绽观察（易被战术模仿）</span>
      <span><i class="ev-map-dot sus"></i>模型高疑窗（≥78%）</span>
    </div>
    <div class="ev-map-row">
      <div class="ev-map-label">模型高疑窗<small>4.04 s 窗 · 重叠合并</small></div>
      <div class="ev-map-track ev-map-model">${susHtml}</div>
    </div>
    <div class="ev-map-row">
      <div class="ev-map-label">证据切片<small>点击播放 · 全局单播放</small></div>
      <div class="ev-map-track ev-map-evidence" style="height:${laneCount * 30 + 10}px">${blocksHtml}</div>
    </div>
    <div class="ev-map-row ev-map-axis-row">
      <div class="ev-map-label"></div>
      <div class="ev-map-axis">${ticks}</div>
    </div>
    ${itemsHtml}
    ${moreNote}
    <p class="ev-map-foot">${icon('info', 12)} 条形只表示时间覆盖与证据构成，不表示概率高低或罪责大小；模型高疑时段本身不是证据，需结合对应切片与专项模块人工核对。</p>
  </section>`;
}

function buildInteractionCardHtml(ir) {
  if (!ir || typeof ir !== 'object' || !ir.summary || typeof ir.summary !== 'object') return '';
  const s = ir.summary;
  const total = Number(s.total || 0);
  if (!total) return '';
  const tested = Number(s.tested || 0), abnormal = Number(s.abnormal || 0), unknown = Number(s.unknown || 0);
  const tone = s.tone === 'high' ? 'high' : s.tone === 'mid' ? 'mid' : 'low';
  const layers = (Array.isArray(s.layer_stats) ? s.layer_stats : []).map((l) => `<span class="ir-layer ${Number(l.abnormal || 0) > 0 ? 'has-abn' : ''}"><b>第 ${esc(l.num)} 层</b> ${esc(l.tag)}<em>${Number(l.done || 0)}/${Number(l.total || 0)}${Number(l.abnormal || 0) > 0 ? ` · ${Number(l.abnormal)} 异常` : ''}</em></span>`).join('');
  const abn = Array.isArray(s.abnormal_items) ? s.abnormal_items : [];
  const abnHtml = abn.length ? `<div class="ir-abn"><b>记录到的异常项（仅线索）</b><div class="ir-abn-list">${abn.map((it) => `<span class="chip ai">${esc(it.tid || it.id)} ${esc(it.name)} <small>· 第 ${esc(it.layer_num)} 层</small></span>`).join('')}</div></div>` : `<p class="extra-note">未记录到“发现异常”项；这不等于证明对方是真人。</p>`;
  const note = String(ir.note || '').trim();
  return `
  <section class="ir-card panel reveal tone-${tone}" id="sec-interaction">
    <div class="ir-head">
      <div><span class="eyebrow">ATTACHED INTERACTION LOG</span><h3>${icon('clipboard', 17)} 附带互动辨假记录</h3></div>
      <span class="chip ${tone === 'high' ? 'ai' : 'neutral'}">仅作线索 · 不参与评分</span>
    </div>
    <div class="ir-stats">
      <div><span>已测</span><b>${tested}<small> / ${total} 项</small></b></div>
      <div><span>记录异常</span><b class="${abnormal ? 'ai-txt' : ''}">${abnormal}<small> 项</small></b></div>
      <div><span>待复核</span><b>${unknown}<small> 项</small></b></div>
      <div><span>涉及层级</span><b>${Number(s.abnormal_layers || 0)}<small> / ${Number(s.layer_count || 0)} 层</small></b></div>
    </div>
    <p class="ir-verdict">${esc(s.verdict || '')}</p>
    ${layers ? `<div class="ir-layers">${layers}</div>` : ''}
    ${abnHtml}
    ${note ? `<div class="ir-note"><b>现场观察备注：</b><div>${esc(note)}</div></div>` : ''}
    <p class="ir-foot">${icon('shield', 13)} 互动记录只描述现场观察，不改变本报告的模型分数与结论；需与原始音视频、检测台和同曲鉴定交叉验证，不能仅凭互动记录公开指控。</p>
  </section>`;
}

function reportNavHtml(items) {
  if (!items || !items.length) return '';
  return `<nav class="report-nav" id="reportNav" aria-label="报告章节导航"><div class="report-nav-inner"><span class="report-nav-kicker">${icon('list', 13)} 报告目录</span>${items.map(([id, label], i) => `<button type="button" class="report-nav-link${i === 0 ? ' active' : ''}" data-nav-target="${esc(id)}"${i === 0 ? ' aria-current="page"' : ''}>${esc(label)}</button>`).join('')}</div><div class="report-nav-progress" aria-hidden="true"><i id="reportProgress"></i></div></nav>`;
}

/* ==========================================================================
   v1.33 真假切换分段：真唱候选版 / 假唱候选版独立复检
   ========================================================================== */
function segReviewBusy(sr) {
  const parentStatus = String((sr && sr.status) || '');
  if (parentStatus === 'queued' || parentStatus === 'running') return true;
  const statuses = ((sr && sr.versions) || []).map((v) => String((v && v.status) || ''));
  return statuses.some((s) => ['queued', 'building', 'running'].includes(s));
}

function segClipAttrs(c, opts) {
  if (!c) return '';
  const side = opts.side === 'real' ? 'real' : 'ai';
  const kind = opts.kind === 'video' ? 'video' : 'audio';
  const src = kind === 'video' ? (c.video_url || '') : (c.audio_url || c.video_url || '');
  if (!src) return '';
  const group = opts.group || '';
  return `data-clip-id="${esc(opts.id || '')}" data-clip-group="${esc(group)}" data-clip-member="${esc(c.member_id || '')}" data-clip-title="${esc(opts.title || '')}" data-clip-detail="${esc(opts.detail || '')}" data-clip-label="${esc(c.label || '')}" data-clip-start="${Number(c.start || 0).toFixed(1)}" data-clip-end="${Number(c.end || 0).toFixed(1)}" data-clip-side="${side}" data-clip-kind="${kind}" data-clip-src="${esc(src)}" data-clip-poster="${esc(c.poster_url || '')}" data-clip-audio="${esc(c.audio_url || '')}" data-clip-download="${esc(c.download_url || src)}"`;
}

function segClipBtn(c, opts) {
  const attrs = segClipAttrs(c, opts);
  if (!attrs) return '';
  return `<button type="button" class="ev-clip-btn seg-clip-btn ${opts.cls || ''}" ${attrs} title="${esc(opts.hint || '在右下角悬浮窗中播放 / 观看该切片')}">${esc(opts.text || '▶ 悬浮窗播放')}</button>`;
}

function segBandHtml(sr) {
  const runs = Array.isArray(sr.runs) ? sr.runs : [];
  if (!runs.length) return '';
  const segById = new Map((sr.segments || []).filter((s) => s && s.id).map((s) => [String(s.id), s]));
  const total = Math.max(0.1, Number(sr.duration) || runs.reduce((a, r) => a + Number(r.duration || 0), 0));
  const items = runs.map((run) => {
    const dur = Math.max(0.1, Number(run.duration) || 0.1);
    const kind = ['ai', 'live', 'uncertain'].includes(run.kind) ? run.kind : 'uncertain';
    const cls = `seg-band-item is-${kind}`;
    const tip = `${run.short_label || run.label || ''} · ${fmtTimeShort(run.start)}–${fmtTimeShort(run.end)} · ${Number(dur).toFixed(1)} s · 均值 ${run.mean_p == null ? '—' : Number(run.mean_p).toFixed(1) + '%'}`;
    const seg = segById.get(String(run.id || ''));
    const c = seg && seg.preview_clip;
    const label = dur >= 4.0 ? `<span class="seg-band-label">${esc(run.short_label || '')}</span>` : '';
    const style = `flex:${dur.toFixed(2)} 1 0;min-width:5px`;
    if (c && (kind === 'ai' || kind === 'live')) {
      const side = kind === 'live' ? 'real' : 'ai';
      const text = kind === 'live' ? '试听真唱候选段' : '试听假唱候选段';
      const attrs = segClipAttrs(c, {
        side, id: `band-${run.id}`, group: '',
        title: `${run.id} ${run.label || ''}（${fmtTimeShort(run.start)}–${fmtTimeShort(run.end)}）`,
        detail: `整片时间轴自动定位的${text}：均值 ${run.mean_p == null ? '—' : Number(run.mean_p).toFixed(1) + '%'}，峰值 ${run.max_p == null ? '—' : Number(run.max_p).toFixed(1) + '%'}，谷值 ${run.min_p == null ? '—' : Number(run.min_p).toFixed(1) + '%'}；边界不确定约 ±${Number(seg.boundary_uncertainty_s || 2).toFixed(0)} 秒。`,
        kind: c.is_video && c.video_url ? 'video' : 'audio',
      });
      return `<button type="button" class="ev-clip-btn ${cls}" style="${style}" ${attrs} title="${esc(tip)} · 点击${c.is_video ? '看/听' : '听'}该段预览">${label}</button>`;
    }
    return `<span class="${cls}" style="${style}" title="${esc(tip)}">${label}</span>`;
  }).join('');
  return `<div class="seg-band-wrap">
    <div class="seg-band" role="img" aria-label="整片真假切换分段色带">${items}</div>
    <div class="seg-band-legend"><span><i class="seg-dot is-live"></i>真唱候选（低疑）</span><span><i class="seg-dot is-ai"></i>假唱候选（高疑）</span><span><i class="seg-dot is-uncertain"></i>不确定 / 过渡</span><span class="seg-band-hint">${icon('info', 12)} 色带按原时间顺序；点击候选色块可先试听/看片段预览（单段最多 10 秒）</span></div>
  </div>`;
}

function segVersionHtml(v, sr) {
  if (!v) return '';
  const key = v.key === 'live' ? 'live' : 'ai';
  const tone = key === 'live' ? 'real' : 'ai';
  const status = String(v.status || 'pending');
  const busy = ['queued', 'building', 'running'].includes(status);
  const waitingTurn = status === 'pending' && ((sr && sr.versions) || []).some((x) => x && ['queued', 'building', 'running'].includes(String(x.status || '')));
  const view = (status === 'done' && v.view) ? v.view : null;
  const segChips = (v.segments || []).map((s) => `<span class="chip mono seg-src-chip" title="${esc(s.segment_id)}：均值 ${s.mean_p == null ? '—' : Number(s.mean_p).toFixed(1) + '%'}">${esc(s.segment_id)} ${fmtTimeShort(s.start)}–${fmtTimeShort(s.end)}</span>`).join('');
  const versionTag = key === 'live' ? 'VERSION A · 低疑段拼接' : 'VERSION B · 高疑段拼接';
  let body = '';
  if (view) {
    const vTone = ['ai', 'ai_soft', 'real', 'real_soft', 'neutral'].includes(view.verdict && view.verdict.tone) ? view.verdict.tone : (key === 'ai' ? 'ai_soft' : 'real_soft');
    const hl = [];
    (view.highlights || []).forEach((h, idx) => {
      if (!h || !h.clip) return;
      const c = h.clip;
      const side = h.side === 'real' ? 'real' : 'ai';
      const group = c.group ? `${key}::${c.group}` : '';
      const title = h.title || '';
      const detail = h.detail || '';
      const btns = [];
      if (c.is_video && c.video_url) {
        btns.push(segClipBtn(c, { side, title, detail, group, id: `seg-${key}-${idx}-video`, kind: 'video', text: '▶ 悬浮窗看视频', cls: 'seg-clip-primary' }));
        btns.push(segClipBtn(c, { side, title, detail, group, id: `seg-${key}-${idx}-audio`, kind: 'audio', text: '♪ 只听音频' }));
      } else {
        btns.push(segClipBtn(c, { side, title, detail, group, id: `seg-${key}-${idx}-audio`, kind: 'audio', text: '▶ 悬浮窗听音频', cls: 'seg-clip-primary' }));
      }
      hl.push(`<article class="seg-hl tone-${side}">
        <div class="seg-hl-head"><span class="seg-hl-side">${side === 'ai' ? 'AI 线索' : '真人侧线索（旁证）'}</span><span class="seg-hl-time mono">${esc(c.label || '')}</span></div>
        <b>${esc(title)}</b><p>${esc(detail || '该条没有更详细的文字说明，可打开完整独立报告查看。')}</p>
        <div class="seg-hl-actions">${btns.join('')}</div>
      </article>`);
    });
    const confTxt = view.confidence && view.confidence.score != null ? `${Number(view.confidence.score).toFixed(0)} / 100` : '—';
    body = `
      <div class="seg-result-top tone-${vTone}">
        <div class="seg-result-verdict"><span>独立复检结论</span><b>${esc((view.verdict && view.verdict.label) || '—')}</b></div>
        <div class="seg-result-pct"><b>${view.p_ai == null ? '—' : Number(view.p_ai).toFixed(1)}<small>${view.p_ai == null ? '' : '%'}</small></b><span>拼接版本独立 P(AI)</span></div>
      </div>
      <p class="seg-result-headline">${esc((view.verdict && view.verdict.headline) || '')}</p>
      <p class="seg-result-summary">${esc(view.summary || '')}</p>
      <div class="seg-result-meta"><span class="chip">置信度 ${esc(confTxt)}</span><span class="chip">拼接 ${Number(view.segment_count || (v.segments || []).length)} 段 · ${Number(view.duration || 0).toFixed(1)} s</span><span class="chip">独立分析 ${Number(view.window_count || 0)} 窗</span><span class="chip">高疑窗 ${Number(view.suspicious_windows || 0)} 个</span></div>
      ${hl.length ? `<div class="seg-subhead">${icon('layers', 14)} 该版本自己的证据切片 <span>点击在右下角悬浮窗回放或观看，与该版本完整报告一一对应</span></div><div class="seg-hl-list">${hl.join('')}</div>` : `<p class="seg-empty-hl">该版本没有可回放的证据切片，可打开完整独立报告查看全部证据。</p>`}
      <div class="seg-card-actions">
        <a class="btn btn-soft btn-sm" href="${esc(view.hash || ('#/result/' + (view.job_id || '')))}">打开完整独立报告 →</a>
        <a class="btn btn-ghost btn-sm" href="${esc(view.report_url || ('/api/jobs/' + (view.job_id || '') + '/report.html'))}" target="_blank" rel="noopener">打印 / 存 PDF</a>
        <a class="btn btn-ghost btn-sm" href="${esc(view.result_url || ('/api/jobs/' + (view.job_id || '') + '/result'))}" target="_blank" rel="noopener">子结果 JSON</a>
      </div>
      <p class="seg-note">${esc(view.note || '拼接片段独立复检结果，不等同连续原文件时间轴。')}</p>`;
  } else if (status === 'error') {
    body = `<div class="seg-state is-error">${icon('alert', 16)}<div><b>该版本生成失败</b><p>${esc(v.error || '未知错误，请重新生成')}</p></div></div>`;
  } else {
    const prog = v.progress || {};
    const pct = clamp(Number(prog.pct || 0), 0, 100);
    const statusLabel = status === 'building' ? '正在截取并拼接片段…' : status === 'queued' ? '已加入后台队列，等待算力…' : status === 'running' ? '正在独立复检…' : (prog.label || '等待生成独立复检');
    const displayBusy = busy || waitingTurn;
    body = `
      <div class="seg-state ${displayBusy ? 'is-busy' : ''}">${icon(displayBusy ? 'layers' : 'target', 16)}<div><b>${busy ? '后台正在生成该版本' : waitingTurn ? '排队等待前一个版本完成' : '尚未生成该版本独立复检'}</b><p>${esc(waitingTurn ? '前一个版本完成后会自动开始，无需重复点击。' : statusLabel)}</p></div></div>
      ${busy ? `<div class="seg-progress"><i style="width:${pct}%"></i></div><div class="seg-progress-txt">${pct}%</div>` : ''}
      <p class="seg-note">点击上方「生成真唱版 + 假唱版独立鉴定」后，软件会把该版本的全部候选片段按原时间顺序拼接、重跑完整流程，并生成该版本自己的证据切片。${v.estimate_p_ai_pct == null ? '' : `整片时间轴切段加权估算 P(AI) 约 ${Number(v.estimate_p_ai_pct).toFixed(1)}%，仅作生成前参考，以独立复检结果为准。`}</p>`;
  }
  return `<article class="seg-version-card is-${key}${view ? ' is-done' : ''}" data-seg-version="${key}">
    <div class="seg-version-head">
      <div><span class="seg-version-tag">${esc(versionTag)}</span><h3>${esc(v.label || '')}</h3></div>
      <span class="chip ${tone}">${view ? '独立复检完成' : status === 'error' ? '生成失败' : busy ? '生成中' : waitingTurn ? '排队等待' : '待生成'}</span>
    </div>
    <div class="seg-version-meta"><span>来源 ${Number(v.total_s || 0).toFixed(1)} s · 占整片 ${Number(v.coverage_pct || 0).toFixed(1)}%</span>${segChips ? `<div class="seg-src-chips">${segChips}</div>` : ''}</div>
    ${body}
  </article>`;
}

function segReviewHtml(sr, r) {
  if (!sr || !sr.version) return '';
  const tone = ['ai', 'ai_soft', 'real', 'real_soft', 'neutral'].includes(sr.tone) ? sr.tone : 'neutral';
  const mixed = !!sr.mixed;
  const versions = Array.isArray(sr.versions) ? sr.versions : [];
  const busy = segReviewBusy(sr);
  const allDone = versions.length > 0 && versions.every((v) => v && v.status === 'done' && v.view);
  const anyDone = versions.some((v) => v && v.status === 'done' && v.view);
  const anyErr = versions.some((v) => v && v.status === 'error');
  const st = sr.stats || {};
  const statsChips = mixed ? [
    [`假唱候选 ${Number(st.ai_total_s || 0).toFixed(1)} s`, `${st.ai_segment_count || 0} 段 · 均值 ${st.ai_mean_p == null ? '—' : Number(st.ai_mean_p).toFixed(1) + '%'}`],
    [`真唱候选 ${Number(st.live_total_s || 0).toFixed(1)} s`, `${st.live_segment_count || 0} 段 · 均值 ${st.live_mean_p == null ? '—' : Number(st.live_mean_p).toFixed(1) + '%'}`],
    [`高低差 ${st.contrast_pp == null ? '—' : Number(st.contrast_pp).toFixed(1) + ' pp'}`],
    [`切换候选 ${Number(sr.switch_count || 0)} 次`],
    [`边界不确定 ±${Number((sr.method || {}).boundary_uncertainty_s || 2)} s`],
  ].map(([k, s]) => `<div class="seg-stat"><b>${esc(k)}</b><span>${esc(s || '')}</span></div>`).join('') : '';
  const events = (sr.switch_events || []).map((e) => `<span class="seg-switch-chip is-${e.to === 'ai' ? 'to-ai' : 'to-live'}" title="切换边界不确定约 ±${Number(e.uncertainty_s || 2).toFixed(0)} 秒"><i class="seg-dot is-${e.from}"></i>${fmtTimeShort(e.time)}<i class="seg-arrow">→</i><i class="seg-dot is-${e.to}"></i>${esc(e.label || '')}</span>`).join('');
  const segs = (sr.segments || []).map((seg) => {
    const side = seg.kind === 'live' ? 'real' : 'ai';
    const c = seg.preview_clip || null;
    let preview = '—';
    if (c) {
      const title = `${seg.id} ${seg.label || ''}（${fmtTimeShort(seg.start)}–${fmtTimeShort(seg.end)}）`;
      const detail = `整片时间轴自动定位的${seg.label || '候选段'}：均值 ${seg.mean_p == null ? '—' : Number(seg.mean_p).toFixed(1) + '%'}，峰值 ${seg.max_p == null ? '—' : Number(seg.max_p).toFixed(1) + '%'}，谷值 ${seg.min_p == null ? '—' : Number(seg.min_p).toFixed(1) + '%'}；边界不确定约 ±${Number(seg.boundary_uncertainty_s || 2).toFixed(0)} 秒。此切片是整片中的片段预览（最长 10 秒），不是双版本独立复检切片。`;
      preview = segClipBtn(c, {
        side, title, detail, id: `segprev-${seg.id}`, group: '',
        kind: c.is_video && c.video_url ? 'video' : 'audio',
        text: c.is_video && c.video_url ? '▶ 悬浮窗看片段' : '▶ 悬浮窗听片段',
        cls: 'seg-clip-mini seg-clip-primary',
        hint: `在悬浮窗中${c.is_video ? '观看视频并听原声' : '试听'}该候选段预览`,
      });
    }
    return `<tr class="seg-seg-row is-${esc(seg.kind || '')}">
      <td class="mono"><b>${esc(seg.id || '')}</b></td>
      <td><span class="seg-kind-tag is-${esc(seg.kind || '')}">${esc(seg.label || '')}</span></td>
      <td class="mono">${fmtTimeShort(seg.start)}–${fmtTimeShort(seg.end)}</td>
      <td class="mono">${Number(seg.duration || 0).toFixed(1)} s</td>
      <td class="mono">${seg.mean_p == null ? '—' : Number(seg.mean_p).toFixed(1)}% / ${seg.max_p == null ? '—' : Number(seg.max_p).toFixed(1)}% / ${seg.min_p == null ? '—' : Number(seg.min_p).toFixed(1)}%</td>
      <td class="mono">${Number(seg.windows || 0)}</td>
      <td>${preview}</td>
    </tr>`;
  }).join('');
  const caveats = (sr.caveats || []).map((c) => `<li>${esc(c)}</li>`).join('');
  let actionHtml = '';
  if (mixed) {
    if (busy) {
      actionHtml = `<div class="seg-action-bar"><button type="button" class="btn btn-primary btn-sm" disabled>${icon('layers', 15)} 正在后台生成两版独立复检…</button><span class="seg-action-note">可离开或继续浏览本页，完成后这里会自动刷新；关闭网页不会中断服务器后台任务。</span></div>`;
    } else if (allDone) {
      actionHtml = `<div class="seg-action-bar"><span class="seg-action-ok">${icon('check', 15)} 两版独立复检均已完成：可分别在下方悬浮窗听/看各自证据切片，或打开各自完整报告。</span><button type="button" class="btn btn-ghost btn-sm" id="btnSegRefresh">刷新状态</button><button type="button" class="btn btn-ghost btn-sm" id="btnSegRun" data-seg-force="1">↻ 重新生成两版</button></div>`;
    } else {
      const label = anyDone || anyErr ? '生成 / 重试未完成版本' : '生成真唱版 + 假唱版独立鉴定';
      actionHtml = `<div class="seg-action-bar"><button type="button" class="btn btn-primary" id="btnSegRun">${icon('spark', 15)} ${esc(label)}</button>
        <span class="seg-action-note">${anyErr ? '部分版本生成失败：点击后只重跑未完成版本。' : '软件将把真唱候选段、假唱候选段分别按原时间顺序拼接，重跑完整检测流程并各出一份独立报告；本机/远程私有部署会自动在后台开始。'}</span>
        <button type="button" class="btn btn-ghost btn-sm" id="btnSegRefresh">刷新状态</button></div>`;
    }
  }
  return `<div id="segReviewSection" class="seg-review reveal">
    <div class="section-head">
      <div><div class="eyebrow">LIVE / AI SWITCH SEGMENTS · v1.33</div><h2>真假切换分段：真唱与假唱候选分开独立鉴定</h2>
        <p>同一场演出里的真唱与 AI 假唱可能来回切换。本模块先按 4.04 秒重叠窗的时间轴自动定位高疑段与低疑段，再把两类片段分别拼接成「真人真唱候选版」与「AI 假唱候选版」，各自重跑完整流程，并生成各自独立、可在悬浮窗听或看的证据切片。本模块不修改整片 P(AI)、置信度、判决或主证据链。</p></div>
      <div class="sh-side"><span class="chip ${tone}">${esc(sr.label || '分段审阅')}</span>${sr.available ? `<span class="chip neutral">${esc((sr.segments || []).length)} 个候选段</span>` : ''}</div>
    </div>
    <div class="panel seg-hero-panel">
      <div class="seg-hero-top"><div class="seg-hero-copy"><div class="seg-hero-label">${icon(mixed ? 'layers' : 'target', 16)} ${esc(sr.headline || sr.label || '')}</div><p>${esc(sr.summary || '')}</p></div></div>
      ${statsChips ? `<div class="seg-stats">${statsChips}</div>` : ''}
      ${segBandHtml(sr)}
      ${events ? `<div class="seg-events"><b>${icon('wave', 13)} 疑似切换点</b><div class="seg-switch-list">${events}</div><span class="seg-events-note">切换时刻取相邻异类候选段中点；4.04 秒重叠窗造成的边界不确定约 ±2 秒，仅作复核定位，不能当作逐帧切点。</span></div>` : ''}
      ${actionHtml}
    </div>
    ${segs ? `<div class="panel seg-seg-panel"><div class="seg-panel-head"><h3>${icon('list', 16)} 分段明细（按原文件时间轴）</h3><span class="chip neutral">${(sr.segments || []).length} 个候选段</span></div>
      <div class="seg-table-wrap"><table class="mini-table seg-seg-table"><thead><tr><th>段号</th><th>类型</th><th>原文件区间</th><th>时长</th><th>均值 / 峰值 / 谷值</th><th>窗数</th><th>片段预览（悬浮窗）</th></tr></thead><tbody>${segs}</tbody></table></div>
      <p class="seg-table-note">${icon('info', 12)} 表格中的「片段预览」是从原文件截取的 0–10 秒单段预览，用于先听/看定位；下方两版卡片完成后提供该版本自己的完整证据切片，播放时右侧旁注同步显示该版本内同时间窗的疑点与反证。</p></div>` : ''}
    ${mixed && versions.length ? `<div class="seg-versions">${versions.map((v) => segVersionHtml(v, sr)).join('')}</div>` : ''}
    ${caveats ? `<details class="panel seg-caveats"${mixed ? '' : ' open'}><summary>${icon('alert', 15)} 边界、误判风险与使用限制（务必一起阅读）</summary><ul>${caveats}</ul><p class="seg-note">${icon('shield', 13)} 本模块是统计性定位与复核工具：不能凭单一分段或单一版本结果公开指控个人；清唱/无伴奏不等于真唱，局部破音/小瑕疵也不等于真唱。</p></details>` : ''}
  </div>`;
}

function stopSegReviewPoll() {
  if (state.seg && state.seg.timer) {
    clearTimeout(state.seg.timer);
    state.seg.timer = null;
  }
}

function renderResult(r) {
  cleanupResultCharts();
  state.result = r; state.job = null;
  const v = r.verdict || {}, sc = r.score || {}, ex = r.explanations || {}, conf = sc.confidence || {};
  const noVoice = v.key === 'no_voice' || r.content?.content_type === 'music';
  const pct = noVoice ? null : Number(sc.p_ai ?? 0);
  const pctRounded = pct == null ? null : Math.round(pct);
  const tone = verdictToneClass(v.tone);
  const models = r.models || [];
  const dims = (r.dimensions || []).slice().sort((a, b) => DIM_ORDER_HINT.indexOf(a.id) - DIM_ORDER_HINT.indexOf(b.id));
  const activeModelKeys = models.map((m) => m.key);
  const info = r.audio?.info || {}, content = r.content || {}, quality = r.quality || {};
  const timeline = r.timeline || [];
  const hopSec = timeline.length >= 2 ? Math.max(0.1, Math.abs(Number(timeline[1].start || 0) - Number(timeline[0].start || 0))) : 1.0;
  const hopTxt = `${hopSec.toFixed(1)} s`;
  const isVideo = !!info.is_video;
  const versionOf = (r.segment_version_of && typeof r.segment_version_of === 'object') ? r.segment_version_of : null;
  const childBanner = versionOf ? `
    <div class="seg-child-banner">
      <div>${icon('layers', 16)}<span><b>这是「${esc(versionOf.version_label || (versionOf.version_key === 'ai' ? 'AI 假唱候选版' : '真人真唱候选版'))}」的独立复检报告。</b>由父报告按候选段截取并拼接后重跑完整流程得到，拼接口的时长与时间轴为本版本内部时间，不等同父文件连续原场；低疑段不等于已证实真人真唱。</span></div>
      <a class="btn btn-ghost btn-sm" href="#/result/${esc(versionOf.parent_job_id || '')}">← 返回父报告（看真假切换分段）</a>
    </div>` : '';
  // v1.33 分段独立复检子报告不再继续嵌套分段；父报告才展示真假切换模块
  const segReview = !versionOf && r.segment_review && typeof r.segment_review === 'object' ? r.segment_review : null;
  const audioSrc = r.audio_url ? `${r.audio_url}?t=${Date.now()}` : '';
  const specSrc = r.spectrogram_url ? `${r.spectrogram_url}?t=${Date.now()}` : '';
  const verified = r._verified ? '' : '';

  // 关键 KPI
  const kpis = [
    ['置信度', `${Number(conf.score ?? 0).toFixed(0)}`, `/ 100 · ${conf.label || '—'}`, ''],
    ['模型一致性', `${Math.round((1 - Math.min(1, (sc.model_spread_pct || 0) / 100)) * 100)}`, `% · 分歧 ${Number(sc.model_spread_pct || 0).toFixed(1)}pp`, ''],
    ['有效时长', `${Number(r.audio?.duration || 0).toFixed(1)}`, 's', ''],
    ['分析耗时', `${Number(r.elapsed_seconds || 0).toFixed(1)}`, `s · ${r.compute?.backend === 'remote' ? `远程算力${r.compute.node_name ? ' · ' + r.compute.node_name : ''}` : '本机 GPU'}`, ''],
  ];
  // 证据：后端按强度截取前 8 条，前端完整展示，避免新证据被旧的 6 条上限截掉
  const reasonsAi = (ex.for_ai || []).slice(0, 8);
  // v1.31 证据分级：统计型/结构性真人侧线索 vs 易被 AI 战术模仿的局部破绽观察
  const allRealReasons = (ex.for_real || []);
  const reasonsReal = allRealReasons.filter((x) => !x || !x.tactical_prone).slice(0, 8);
  const reasonsProne = allRealReasons.filter((x) => x && x.tactical_prone).slice(0, 6);
  let reasonUid = 0;
  // v1.19 证据切片：不再按组播放。每条证据都可单独打开悬浮窗，同切片疑点/反证在悬浮窗旁同步注释
  const evClipsMeta = r.evidence_clips || {};
  const evClipCount = Number(evClipsMeta.count || 0);
  const evGroupList = Array.isArray(evClipsMeta.groups) ? evClipsMeta.groups : [];
  const evGroupById = new Map(evGroupList.filter((g) => g && g.id).map((g) => [String(g.id), g]));
  const clipHtml = (x, key, sideKey) => {
    const c = x && x.clip;
    if (!c) return '';
    const label = esc(c.label || '');
    const durTxt = c.duration != null ? ` · ${Number(c.duration).toFixed(1)} s` : '';
    const gsize = Number(c.group_size || 1);
    const grp = c.group ? evGroupById.get(String(c.group)) : null;
    const uniqueAnns = grp && Array.isArray(grp.members) ? evDedupeAnnMembers(grp.members).length : gsize;
    const merged = gsize - uniqueAnns;
    const attrs = `data-clip-id="${key}" data-clip-group="${esc(c.group || '')}" data-clip-member="${esc(c.member_id || '')}" data-clip-title="${esc(x.title || '')}" data-clip-detail="${esc(x.detail || '')}" data-clip-label="${label}" data-clip-start="${Number(c.start || 0).toFixed(1)}" data-clip-end="${Number(c.end || 0).toFixed(1)}" data-clip-side="${esc(sideKey || '')}" data-clip-kind`;
    let btns = '';
    if (c.is_video && c.video_url) {
      btns += `<button type="button" class="ev-clip-btn ev-clip-primary" ${attrs}="video" data-clip-src="${esc(c.video_url)}" data-clip-poster="${esc(c.poster_url || '')}" data-clip-audio="${esc(c.audio_url || '')}" data-clip-download="${esc(c.download_url || c.video_url)}">▶ 悬浮窗播放视频</button>`;
      btns += `<button type="button" class="ev-clip-btn" ${attrs}="audio" data-clip-src="${esc(c.audio_url || '')}" data-clip-download="${esc(c.audio_url || '')}">♪ 只听音频</button>`;
      btns += `<a class="ev-clip-link" href="${esc(c.download_url || c.video_url)}&download=1" download>下载视频切片</a>`;
    } else {
      btns += `<button type="button" class="ev-clip-btn ev-clip-primary" ${attrs}="audio" data-clip-src="${esc(c.audio_url || '')}" data-clip-download="${esc(c.audio_url || '')}">▶ 悬浮窗播放音频</button>`;
      btns += `<a class="ev-clip-link" href="${esc(c.audio_url || '')}&download=1" download>下载音频切片</a>`;
    }
    const shareTitle = merged > 0
      ? `同一时间窗内共 ${gsize} 条证据，按立场与说明归纳后为 ${uniqueAnns} 条独立注释（合并 ${merged} 条跨模块重复）；悬浮窗播放时会全部旁注并随进度高亮`
      : '落在同一时间窗内的全部疑点与反证会在悬浮窗旁同步列出并随播放进度高亮';
    const share = gsize > 1 ? `<span class="ev-clip-share" title="${esc(shareTitle)}">同切片 ${uniqueAnns} 条注释${merged > 0 ? `（已归纳 ${merged} 条重复）` : ''}</span>` : '';
    return `<div class="ev-clip" data-clip-box="${key}"><div class="ev-clip-head"><span class="ev-clip-tag">证据切片</span><span class="ev-clip-time">${label}${durTxt}</span>${share}<span class="ev-clip-btns">${btns}</span></div></div>`;
  };
  const reasonList = (list, emptyText, sideKey) => list.length ? list.map((x, i) => {
    const key = `evclip-${++reasonUid}`;
    const tacticalBadge = x.tactical_prone ? '<span class="chip neutral reason-tactical-chip" title="局部破音、小瑕疵等容易被 AI 故意模仿，不能作为真唱证据">观察 · 易被战术模仿</span>' : '';
    return `<div class="reason${x.tactical_prone ? ' is-tactical-observation' : ''}"><div class="reason-num">${String(i + 1).padStart(2, '0')}</div><div><p class="reason-title">${esc(x.title)} ${tacticalBadge}</p><p class="reason-detail">${esc(x.detail)}</p>${x.tactical_note ? `<p class="reason-tactical-note">${icon('info', 12)} ${esc(x.tactical_note)}</p>` : ''}${clipHtml(x, key, sideKey)}</div></div>`;
  }).join('') : `<div class="reason-empty">${esc(emptyText)}</div>`;
  const clipGuideHtml = evClipCount > 0 ? `<div class="ev-clip-guide">${icon('layers', 15)}<span><b>切片悬浮窗：</b>每条证据都可独立点击「悬浮窗播放」。播放时右侧会同步标注落在同一时间窗内的全部疑点与反证；播放进度经过某个疑点的时间范围时自动高亮，点击注释里的时间可跳到对应秒。</span></div>` : '';
  const limits = (ex.limitations || []).map((x) => `<li>${esc(x)}</li>`).join('');
  // 维度卡
  const dimsHtml = dims.map((d) => {
    const isAv = d.id === 'av_consistency';
    const lvl = ['ai', 'real', 'neutral', 'na'].includes(d.level) ? d.level : (d.ai_score == null ? 'na' : d.ai_score >= 55 ? 'ai' : d.ai_score <= 38 ? 'real' : 'neutral');
    const lvlLabel = isAv
      ? (lvl === 'ai' ? '声画不一致线索' : lvl === 'real' ? '声画高度一致' : lvl === 'neutral' ? '声画证据混合' : '不适用')
      : (lvl === 'ai' ? 'AI 倾向线索' : lvl === 'real' ? '真实倾向线索' : lvl === 'neutral' ? '中性 / 重叠区' : '不适用');
    const score = d.ai_score == null ? null : Number(d.ai_score);
    const metrics = (d.metrics || []).map((m) => `<span class="dim-metric"><i>${esc(m.label)}</i><b>${esc(m.value)}</b></span>`).join('');
    let extraDetail = '';
    if (Array.isArray(d.band_scan) && d.band_scan.length) {
      const numTxt = (x, unit = '') => (x == null ? '—' : `${Number(x).toFixed(1)}${unit}`);
      const bsRows = d.band_scan.map((b) => `<tr class="${b.selected ? 'bs-selected' : ''}${b.eligible ? '' : ' bs-muted'}"><td>${Number(b.khz)} kHz${b.selected ? ' <span class="bs-flag">选中</span>' : ''}</td><td>${numTxt(b.low_db, ' dB')}</td><td>${numTxt(b.high_db, ' dB')}</td><td>${b.drop_db == null ? '—' : `${Number(b.drop_db) > 0 ? '+' : ''}${Number(b.drop_db).toFixed(1)} dB`}</td><td>${b.high_silent_pct == null ? '—' : `${Number(b.high_silent_pct).toFixed(0)}%`}</td><td>${esc(b.status || '—')}</td></tr>`).join('');
      extraDetail += `<div class="dim-extra"><b>候选断崖频点扫描</b><div class="extra-scroll"><table class="mini-table"><thead><tr><th>候选频点</th><th>低频侧</th><th>高频侧</th><th>能量差</th><th>高频静默</th><th>判定</th></tr></thead><tbody>${bsRows}</tbody></table></div><p class="extra-note">判定条件：低频侧 &gt; −34 dB、高频侧 &lt; −40 dB、能量差 &gt; 18 dB。未达阈值或超出有效带宽的候选频点不计分；“高频静默”指截止频点以上接近数字零的频点占比。</p></div>`;
    }
    const ev = d.events;
    if (ev && ((ev.clicks || []).length || (ev.seams || []).length || (ev.splices || []).length)) {
      const evLine = (cls, label, arr) => (arr && arr.length ? `<div class="ev-line"><span class="ev-dot ${cls}"></span><b>${label}</b><span>${arr.slice(0, 10).map((t) => `${Number(t).toFixed(2)} s`).join('、')}</span></div>` : '');
      extraDetail += `<div class="dim-extra"><b>检测到的瞬态与接缝时间点</b>${evLine('click', '孤立瞬态（仅描述，不计分）', ev.clicks)}${evLine('seam', '底噪台阶（仅描述，不计分）', ev.seams)}${evLine('splice', '共定位硬接缝（计分）', ev.splices)}</div>`;
    }
    return `<article class="dim-card level-${lvl}" data-dim="${esc(d.id)}">
      <div class="dim-head"><div class="dim-icon">${icon(DIM_ICONS[d.id] || 'target', 19)}</div><div class="dim-title"><h3>${esc(d.name)}</h3><span>${isAv ? (lvl === 'ai' ? '口型/表情与声音脱节的旁证' : lvl === 'real' ? '声音驱动口型与表情的证据' : lvl === 'neutral' ? '指标方向不一致，需结合遮挡与风格判断' : '当前素材条件下不可测') : (lvl === 'ai' ? '指向合成/处理的旁证' : lvl === 'real' ? '与合成痕迹相反的证据' : lvl === 'neutral' ? '无法单独区分真人 / AI' : '当前素材条件下不可测')}</span></div><span class="dim-level">${lvlLabel}</span></div>
      <div class="dim-score-row"><div class="dim-headline">${esc(d.headline || '')}</div><div class="dim-score">${score == null ? '—' : score.toFixed(0)}${score == null ? '' : `<small>${isAv ? '不一致指数' : 'AI 倾向'}</small>`}</div></div>
      <div class="dim-scale"><div class="neutral-zone"></div>${score == null ? '' : `<div class="pin" style="left:${clamp(score, 3, 97)}%"></div>`}</div>
      <div class="dim-scale-labels"><span>0 · ${isAv ? '声画一致' : '真人线索'}</span><span>${isAv ? '44–56 证据混合' : '38–55 中性区'}</span><span>100 · ${isAv ? '声画脱节' : 'AI 线索'}</span></div>
      <p class="dim-summary">${esc(d.summary || '')}</p>
      ${d.stem_note ? `<p class="dim-summary" style="font-size:12px;color:var(--muted);margin:6px 0 0">${esc(d.stem_note)}</p>` : ''}
      <div class="dim-metrics">${metrics}</div>
      <details class="dim-detail"><summary>科学依据与局限 · 这一维是怎么算的</summary><div class="detail-body"><div class="dim-rationale"><b>科学原理</b>${esc(d.rationale || '')}</div>${d.caveats ? `<div class="dim-rationale caveat"><b>局限与混杂因素</b>${esc(d.caveats)}</div>` : ''}${extraDetail}</div></details>
    </article>`;
  }).join('');

  // 模型卡
  const modelCardsHtml = models.map((m) => {
    const isAi = m.p_fake_pct >= 50;
    const mc = isAi ? 'm-ai' : 'm-real';
    const card = m.card || MODEL_DEFAULT_CARDS[m.key] || {};
    const thr = m.threshold != null ? `${Number(m.threshold).toFixed(3)}` : 'softmax';
    const aboveHalf = m.windows_above_half != null ? m.windows_above_half : (Array.isArray(m.window_pct) ? m.window_pct.filter((x) => Number(x) >= 50).length : null);
    const gap = m.boundary_gap != null ? Number(m.boundary_gap) : (m.score_mean != null ? Number(m.score_mean) - (m.threshold != null ? Number(m.threshold) : 0) : null);
    const vd = m.view_detail;
    const viewLine = vd ? `<div class="mc-views">${icon('layers', 12)} <span>双视角：混音 <b>${vd.mix_pct == null ? '—' : Number(vd.mix_pct).toFixed(1) + '%'}</b> · 人声 <b>${vd.vocals_pct == null ? '—' : Number(vd.vocals_pct).toFixed(1) + '%'}</b>${vd.arbitration === 'envelope' ? ' · 逐窗包络已启用' : vd.arbitration === 'single-view-consensus' ? ' · 人声双骨干一致（单视角判定）' : vd.arbitration === 'singing-specialist-consensus' ? ' · 主模型+歌声专项一致（人声 75% / 混音 25%）' : vd.arbitration === 'conflict-consensus' ? ' · 冲突折中（混音 65% / 人声 35%）' : ' · 包络未启用（人声轨主判）'}</span></div>` : '';
    return `<article class="model-card ${mc}" data-model-card="${esc(m.key)}">
      <div class="mc-head"><div><div class="mc-role">${esc(m.role_label || card.role_label || '')}</div><h3>${esc(m.name)}</h3><div class="mc-org">${esc(card.org || '')}${card.org && card.release ? ' · ' : ''}${esc(card.release || '')}${card.params ? ' · ' + esc(card.params) : ''}</div></div><span class="mc-verdict">${isAi ? '判为 AI' : '倾向真实'}</span></div>
      <div class="mc-score-row"><div class="mc-pct">${Number(m.p_fake_pct).toFixed(1)}<small>%</small></div><div class="muted" style="font-size:11.5px;text-align:right">窗口范围<br><b class="mono" style="color:var(--text-2);font-weight:500">${Number(m.window_min ?? 0).toFixed(1)}% – ${Number(m.window_max ?? 0).toFixed(1)}%</b></div></div>
      ${viewLine}
      <div class="mc-spark"><canvas data-spark="${esc(m.key)}"></canvas></div>
      <div class="mc-metrics">
        <div><span>平均${m.threshold != null ? ' bona fide logit' : '伪造对数几率'}</span><b>${m.score_mean == null ? '—' : Number(m.score_mean).toFixed(3)}</b></div>
        <div><span>作者判决阈值${m.threshold != null ? `（${thr}）` : ''}</span><b>${m.threshold != null ? `${thr} → 50%` : 'Spoof 类概率'}</b></div>
        <div><span>参与融合权重</span><b>${((sc.weights || {})[m.key] != null ? (sc.weights[m.key] * 100).toFixed(0) + '%' : '不参与')}</b></div>
        <div><span>高于 50% 的窗口</span><b>${aboveHalf == null ? '—' : `${aboveHalf} / ${m.n_windows}`}</b></div>
        <div title="${m.threshold != null ? '距判决阈值的间隔 = 平均 bona fide logit − 阈值；>0 表示均值落在偏真实一侧' : '平均 log-odds；>0 偏 AI'}"><span>${m.threshold != null ? '阈值间隔 Δ（>0 偏真实）' : 'logit 均值（>0 偏 AI）'}</span><b>${gap == null ? '—' : `${gap > 0 ? '+' : ''}${gap.toFixed(3)}`}</b></div>
        <div><span>窗口数 / 推理耗时</span><b>${m.n_windows} 窗 · ${Number(m.seconds).toFixed(2)} s</b></div>
      </div>
      <details class="mc-tech"><summary>模型档案 · 训练数据与公开成绩</summary><div class="tech-body"><p><b>骨干：</b>${esc(card.backbone || '—')}</p><p><b>训练：</b>${esc(card.training || '—')}</p><p><b>基准：</b>${esc(card.benchmark || '—')}</p><p><b>许可：</b>${esc(card.license || '—')}${card.paper ? ' · ' + esc(card.paper) : ''}</p></div></details>
    </article>`;
  }).join('') || `<div class="reason-empty">本次没有可用的神经模型结果。</div>`;

  // 歌曲双视角交叉取证（原始混音 + 分离人声）
  const dv = r.dual_view || {};
  const dvMode = dv.mode || (dv.gate_passed ? 'envelope' : 'legacy');
  const dvChip = dvMode === 'envelope' ? '包络合并已启用' : dvMode === 'single-view-consensus' ? '人声双骨干一致 · 单视角' : dvMode === 'singing-specialist-consensus' ? '主模型+歌声专项一致 · 单视角' : dvMode === 'conflict-consensus' ? '双视角冲突 · 保守折中' : '未达门槛 · 人声轨主判';
  const dvTone = dvMode === 'envelope' || dvMode === 'single-view-consensus' || dvMode === 'singing-specialist-consensus' ? 'ai' : 'neutral';
  const dualViewPanel = (dv.applicable && content.content_type === 'song') ? `
    <div class="panel panel-pad dv-panel reveal">
      <div class="dv-head"><h3>${icon('layers', 17)} 歌曲双视角交叉取证：原始混音 vs 分离人声</h3><span class="chip ${dvTone}">${dvChip}</span></div>
      <p class="dv-note">${esc(dv.note || '')}</p>
      <div class="dv-grid">
        ${['vocals', 'mix'].map((vk) => {
          const vw = (dv.views || {})[vk] || {};
          const mm = vw.models || {};
          return `<div class="dv-view"><div class="dv-view-head"><b>${esc(vw.label || vk)}</b><span class="dv-fused">${vw.fused_p_ai_pct == null ? '—' : Number(vw.fused_p_ai_pct).toFixed(1) + '%'}</span></div>
            <div class="dv-models">${Object.keys(mm).map((mk) => `<div class="dv-model"><span>${esc(MODEL_SHORT[mk] || mk)}</span><b>${Number(mm[mk].p_fake_pct).toFixed(1)}%</b><i>${Number(mm[mk].windows_above_half)}/${Number(mm[mk].n_windows)} 窗 ≥50%</i></div>`).join('')}</div></div>`;
        }).join('')}
      </div>
      <p class="dv-foot">门槛 ${Number(dv.gate_threshold_pct || 55).toFixed(0)}%：两个视角融合都达到门槛 → 逐模型取较强 AI 证据（logit 包络）；仅人声轨 AASIST4 ≥70%、Spectra ≥65% 且逐窗覆盖 ≥75%/≥60%、人声融合 ≥75%、混音 ≥20% → 保留人声轨单视角判定；若 Spectra 未达 65% 但人声轨 AASIST4 ≥82%（≥80% 窗过半）、SOFIA 人声 ≥58%（≥60% 窗过半）且原始混音 SOFIA ≥52%、Spectra ≥45%、人声融合 ≥80%、混音 ≥45% → 「主模型+歌声专项一致」，按人声 75% / 混音 25% 保守折中；其余未达门槛情况按原始混音 65% / 分离人声 35% 保守折中（${(dvMode === 'conflict-consensus' || dvMode === 'singing-specialist-consensus') && dv.consensus_p_ai_pct != null ? `当前综合 ${Number(dv.consensus_p_ai_pct).toFixed(1)}%` : '避免把 Demucs 分离伪影当成 AI 证据'}）。模型权重：${Object.entries(dv.weights || {}).map(([k, w]) => `${esc(MODEL_SHORT[k] || k)} ${(Number(w) * 100).toFixed(0)}%`).join(' · ')}</p>
    </div>` : '';

  // 整曲 AI 音乐生成检测（AST-Music-60s）
  const mg = r.music_gen || {};
  const mgPct = (mg.p_ai_pct != null) ? Number(mg.p_ai_pct) : null;
  const mgTone = !mg.applicable ? 'neutral' : (mg.level === 'ai' ? 'ai' : (mg.level === 'real' ? 'real' : 'neutral'));
  const mgChip = !mg.applicable ? '未参与校准' : (mg.level === 'ai' ? '整曲偏向 AI 生成' : (mg.level === 'real' ? '整曲偏向人类制作' : '整曲指纹不明确'));
  const mgChunks = (mg.chunks || []).map((c) => `<div class="mg-chunk" title="${Number(c.start).toFixed(0)}–${Number(c.end).toFixed(0)} s：${Number(c.p_ai_pct).toFixed(1)}%"><i style="height:${clamp(Number(c.p_ai_pct), 3, 100)}%"></i><span>${Number(c.start).toFixed(0)}s</span></div>`).join('');
  const musicGenPanel = (content.content_type === 'song' && mg && (mg.applicable || mg.reason)) ? `
    <div class="panel panel-pad dv-panel reveal">
      <div class="dv-head"><h3>${icon('harmony', 17)} 整曲 AI 音乐生成视角：AST-Music-60s（独立第三视角）</h3><span class="chip ${mgTone}">${mgChip}</span></div>
      ${mg.applicable ? `
      <div class="mg-layout">
        <div class="mg-score"><div class="mg-score-num">${mgPct == null ? '—' : mgPct.toFixed(1)}<small>%</small></div><div class="mg-score-label">P(整曲为 AI 生成音乐)</div><div class="mg-meta">${esc(mg.model || 'ast_music')} · ${mg.n_chunks || 0} 个 60 s 窗${mg.sampled ? '（长音频均匀抽样）' : '（全部窗）'} · ${Number(mg.duration_s || 0).toFixed(1)} s · ${Number(mg.seconds || 0).toFixed(2)} s</div></div>
        <div class="mg-bars">${mgChunks || '<span class="muted">无分块数据</span>'}</div>
      </div>
      <p class="dv-note">模型直接看 60 s 整段混音的梅尔频谱，判断它是否带有生成式音乐模型（Suno/Udio 等）的整体编曲与混音指纹；它只看整曲，不单独识别人声。以 10% 权重、±0.40 logit 上限参与校准。</p>
      <p class="dv-foot">读法：整曲高分且人声模型也高分 → 互相印证；整曲低分但人声模型高分 → 可能为「AI 歌声翻唱/换声 + 人类伴奏或分离残留」，此时不能把整曲低分当作真实演唱的反证。第三方 ArtifactBench 2026-09 的真实音乐误报率为 28.9%，所以它只做辅助校准，不单独定罪。</p>
      ` : `<p class="dv-note">${esc(mg.reason || '本次未参与整曲检测。')}</p>`}
    </div>` : '';

  // 元数据
  const metaItems = [
    ['容器 / 编码', `${String(info.format_name || '—').split(',')[0]} / ${String(info.audio_codec || '?').toUpperCase()}`],
    ['采样率 / 声道', `${info.sample_rate || '?'} Hz / ${info.channels || '?'} ch`],
    ['码率', `${info.audio_bitrate || info.bit_rate || '?'} kb/s`],
    ['时长 / 大小', `${Number(r.audio?.duration || 0).toFixed(2)} s / ${fmtBytes(r.file_size)}`],
    ['有效发声占比', `${((quality.active_ratio || 0) * 100).toFixed(0)}%`],
    ['信噪/动态估计', `${quality.snr_estimate_db ?? '—'} dB`],
    ['立体声', info.stereo_identical ? '左右声道近乎相同' : (info.channels >= 2 ? `相关 ${info.stereo_correlation ?? '—'}` : '单声道')],
    ['视频轨', isVideo ? `${info.video_codec || '?'} ${info.width || '?'}×${info.height || '?'}` : '无（纯音频）'],
  ].map(([k, val]) => `<div class="meta-item"><span>${esc(k)}</span><b title="${esc(val)}">${esc(val)}</b></div>`).join('');
  const tags = info.tags || {}; const tagKeys = Object.keys(tags).slice(0, 10);
  const tagsHtml = tagKeys.length ? tagKeys.map((k) => `<span class="tag-chip">${esc(k)}=${esc(String(tags[k]).slice(0, 42))}</span>`).join('') : `<span class="tag-chip">无可用标签字段</span>`;

  // 分段表
  const rowsHtml = timeline.map((wd) => {
    const fl = wd.fused_logit != null ? Number(wd.fused_logit) : (wd.p_ai > 0 && wd.p_ai < 100 ? Math.log(wd.p_ai / (100 - wd.p_ai)) : null);
    const modelCells = activeModelKeys.map((k) => {
      const raw = wd.model_logits && wd.model_logits[k] != null ? `<small class="seg-raw" title="${k === 'sofia' ? '模型原始 log-odds（>0 偏 AI）' : '模型原始 bona fide logit（越低越像伪造）'}">${Number(wd.model_logits[k]) > 0 ? '+' : ''}${Number(wd.model_logits[k]).toFixed(2)}</small>` : '';
      return `<td>${wd.models?.[k] != null ? Number(wd.models[k]).toFixed(1) + '%' : '—'}${raw}</td>`;
    }).join('');
    const flag = wd.flag === 'suspicious' ? '<span class="flag-badge suspicious">高度可疑</span>' : wd.flag === 'low' ? '<span class="flag-badge low">倾向真实</span>' : '<span class="flag-badge mixed">混合</span>';
    return `<tr class="flag-${esc(wd.flag)}" data-start="${wd.start}" data-idx="${wd.index}"><td class="idx">${String(wd.index + 1).padStart(2, '0')}</td><td>${fmtTimeShort(wd.start)} – ${fmtTimeShort(wd.end)}</td><td class="fused"><span class="seg-bar"><i style="width:${clamp(wd.p_ai, 2, 100)}%"></i></span>${Number(wd.p_ai).toFixed(1)}%</td><td class="mono">${fl == null ? '—' : `${fl > 0 ? '+' : ''}${fl.toFixed(2)}`}</td>${modelCells}<td>${flag}</td></tr>`;
  }).join('');

  // 疑似片段 chips
  const partial = sc.partial;
  const segChips = (sc.partial_segments || []).map((s) => `<button class="seg-chip" type="button" data-seek="${s.start}">${icon('alert', 13)} ${fmtTimeShort(s.start)}–${fmtTimeShort(s.end)} · 峰值 ${Number(s.max_p).toFixed(0)}%</button>`).join('');
  const weightsStr = Object.entries(sc.weights || {}).map(([k, w]) => `${MODEL_SHORT[k] || k} ${(w * 100).toFixed(0)}%`).join(' · ');

  // ===== 修音（音高校正）检测 =====
  const pitch = r.pitch || {};
  const pEx = pitch.explanation || {};
  const pTone = (pitch.verdict === 'likely_corrected' || pitch.verdict === 'possible') ? 'ai' : (pitch.verdict === 'unlikely' ? 'real' : 'neutral');
  const pScore = pitch.available && pitch.score != null ? Number(pitch.score) : null;
  const pReasonsFor = (pEx.for_corrected || []).slice(0, 6);
  const pReasonsAgainst = (pEx.against || []).slice(0, 6);
  const pComponentsHtml = (pitch.components || []).map((c) => {
    const mx = Number(c.max || 100) || 100, scv = Number(c.score || 0);
    return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}</b><span>${scv.toFixed(1)}<small> / ${mx}</small></span></div><div class="pv-comp-bar"><i style="width:${clamp((scv / mx) * 100, 0, 100)}%"></i></div><div class="pv-comp-detail">${esc(c.detail || '')}</div></div>`;
  }).join('');
  const pMetricsHtml = (pitch.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
  const snapRows = (pitch.snap_events || []).map((e, i) => `<tr><td class="idx">${String(i + 1).padStart(2, '0')}</td><td>${Number(e.time || 0).toFixed(2)} s</td><td class="mono">${Number(e.from_midi || 0).toFixed(2)} → ${Number(e.to_midi || 0).toFixed(2)}</td><td class="mono">${Number(e.from_hz || 0).toFixed(1)} → ${Number(e.to_hz || 0).toFixed(1)} Hz</td><td>${Number(e.jump_cents || 0).toFixed(0)} 音分</td><td><b>${Number(e.transition_ms || 0).toFixed(0)} ms</b></td><td>${e.near_semitone ? '<span class="flag-badge suspicious">落回半音附近</span>' : '<span class="flag-badge low">偏离半音</span>'}</td></tr>`).join('');
  const pitchBlock = pitch.available ? `
    <div class="section-head"><div><div class="eyebrow">PITCH CORRECTION FORENSICS</div><h2>修音检测：人声音高是否被吸附到半音网格</h2><p>用 CREPE 神经网络逐 10 ms 提取基频 F0（人声分离轨或混音），换算为 MIDI 半音后检验四类痕迹：半音量化紧致度、水平音高平台、阶梯式瞬跳、颤音缺失。分数越高，越像经过强 Auto-Tune / 硬音高校正。</p></div><div class="sh-side"><span class="chip ${pTone}">${esc(pitch.label || '')}</span></div></div>
    <section class="pv-hero panel">
      <div class="pv-hero-grid">
        <div class="pv-score tone-${pTone}">
          <div class="pv-score-k">修音痕迹指数</div>
          <div class="pv-score-big"><b>${pScore == null ? '—' : pScore.toFixed(0)}</b><small>/ 100</small></div>
          <div class="pv-score-sub">置信度 ${Number(pitch.confidence?.score || 0).toFixed(0)} / 100（${esc(pitch.confidence?.label || '—')}）</div>
          <div class="pv-tags"><span class="chip">${pitch.source === 'vocals' ? '基于分离人声轨' : '基于混音音轨'}</span><span class="chip">${esc(pitch.tracker || 'F0 轨迹')}</span><span class="chip">${Number(pitch.analysis_seconds || 0).toFixed(1)} s</span></div>
        </div>
        <div>
          <div class="dim-headline">${esc(pitch.headline || '')}</div>
          <p class="dim-summary">${esc(pitch.summary || '')}</p>
          <div class="pv-components">${pComponentsHtml}</div>
        </div>
      </div>
    </section>
    <section class="pv-metrics-grid">${pMetricsHtml}</section>
    <section class="pv-two-col">
      <div class="panel panel-pad"><h3>${icon('spectrum', 16)} 半音残差分布</h3><canvas id="pitchHistogram" class="pv-canvas"></canvas><p class="extra-note">横轴为平滑后 F0 相对最近半音的偏差（音分，−50 到 +50）；纵轴为浊音帧占比。青色区 |残差| ≤ 10 音分。硬修音会把能量高度压缩到 0 附近；自然颤音/滑音会铺开到 ±25 音分以外。</p></div>
      <div class="panel panel-pad"><h3>${icon('prosody', 16)} F0 音高轮廓（10 ms 帧）</h3><canvas id="pitchContour" class="pv-canvas"></canvas><p class="extra-note">纵轴为 MIDI 音高（每格一个半音），青色折线为逐帧 F0，红色虚线为检出的阶梯瞬跳时间点。硬修音常见「水平平台 + 垂直跳一格」；自然演唱多为连续滑音与 4–8 Hz 颤音。</p></div>
    </section>
    <section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('bolt', 16)} 阶梯瞬跳事件表（≤55 ms 完成 15%→85% 音高跃迁）</h3>${snapRows ? `<div class="seg-table-wrap"><table class="mini-table"><thead><tr><th>#</th><th>时间</th><th>MIDI 音高</th><th>频率</th><th>跃迁幅度</th><th>过渡时长</th><th>落点</th></tr></thead><tbody>${snapRows}</tbody></table></div>` : `<div class="reason-empty">未检出满足条件的阶梯瞬跳事件。</div>`}</section>
    <div class="evidence-grid" style="margin-top:14px">
      <div class="panel ev-col ai"><div class="ev-col-head"><div class="badge">${icon('sliders', 16)}</div><h3>支持「经过修音」的证据</h3><span>${pReasonsFor.length} 条</span></div>${reasonList(pReasonsFor, '本次没有观察到足够强的修音证据。')}</div>
      <div class="panel ev-col real"><div class="ev-col-head"><div class="badge">${icon('shield', 16)}</div><h3>支持「自然演唱 / 未硬修音」的反证</h3><span>${pReasonsAgainst.length} 条</span></div>${reasonList(pReasonsAgainst, '本次没有观察到明确的反向证据。')}</div>
    </div>
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 修音检测的局限与复核建议</h3><ul>${(pEx.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>` : '';

  // ===== 人声生理约束筛查（跨音区音色统一度 / 音高—力量耦合 / 换气气口） =====
  const ph = r.physiology || {};
  const phTone = ph.verdict === 'suspicious' ? 'ai' : 'neutral';
  const phAvail = !!(ph.available && ph.applicable);
  const phComponentsHtml = (ph.components || []).map((c) => {
    const scv = clamp(Number(c.score || 0), 0, 100);
    const lvl = c.level === 'ai' ? 'ai' : (c.level === 'real' ? 'real' : 'neutral');
    return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}% · 贡献 ${Number(c.weighted || 0).toFixed(1)} 分</small></b><span>${scv.toFixed(0)}<small> / 100 异常倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
  }).join('');
  const phMetricsHtml = (ph.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
  const phExpAi = (ph.explanations?.for_ai || []).slice(0, 4);
  const phExpList = reasonList(phExpAi, '未达到生理约束异常阈值。这只能说明「没有检出明显的跨音区统一/大动态下音色仍统一/力量解耦/缺气口异常」，不能反推为真人演唱。');
  const physiologyBlock = phAvail ? `
    <div class="section-head"><div><div class="eyebrow">VOCAL PHYSIOLOGY · BIO-MECHANICAL SCREENING</div><h2>人声生理约束筛查：人类唱不出来的“太统一、不换声、不换气”</h2><p>从分离人声轨提取与修音检测同一套 F0 / 响度 / 浊音帧（前 60 s），检查真人演唱难以完全违背的生理规律：① 跨音区音色是否统一到不像换声；② 音高、响度、明亮度大动态跨度下音色是否仍高度统一（换发声位置/共鸣腔却不换音色）；③ 音高变化是否带来应有的力量/明亮度变化；④ 长乐句之间是否有换气或气口。只作为可解释旁证，<b>不直接改写综合概率</b>，也绝不单独定性。</p></div><div class="sh-side"><span class="chip ${phTone}">${esc(ph.label || '')}</span></div></div>
    <section class="pv-hero panel">
      <div class="pv-hero-grid">
        <div class="pv-score tone-${phTone}">
          <div class="pv-score-k">生理约束异常指数</div>
          <div class="pv-score-big"><b>${Number(ph.score || 0).toFixed(0)}</b><small>/ 100</small></div>
          <div class="pv-score-sub">50 = 中性 · ≥62 存在疑点 · ≥53 弱疑点（仅旁证）</div>
          <div class="pv-tags"><span class="chip">${ph.source === 'vocals' ? '基于分离人声轨' : '基于混音音轨'}</span><span class="chip">有效浊音 ${Number(ph.metrics?.analysis_seconds || 0).toFixed(1)} s</span><span class="chip neutral">不直接参与概率融合</span></div>
        </div>
        <div>
          <div class="dim-headline">${esc(ph.headline || '')}</div>
          <p class="dim-summary">${esc(ph.summary || '')}</p>
          <div class="pv-components">${phComponentsHtml}</div>
        </div>
      </div>
    </section>
    <section class="pv-metrics-grid">${phMetricsHtml}</section>
    <section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('alert', 16)} 本次达到阈值的人声生理线索</h3>${phExpList}</section>
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 生理约束筛查的局限与复核建议</h3><ul>${(ph.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>` : '';

  // ===== 发音/咬字动力学 =====
  const ar = r.articulation || {};
  const arAvail = !!(ar.available && ar.applicable);
  const arTone = ar.verdict === 'suspicious' ? 'ai' : (ar.verdict === 'natural' ? 'real' : 'neutral');
  const arComponentsHtml = (ar.components || []).map((c) => {
    const scv = clamp(Number(c.score || 0), 0, 100);
    return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}% · 贡献 ${Number(c.weighted || 0).toFixed(1)} 分</small></b><span>${scv.toFixed(0)}<small> / 100 异常倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
  }).join('');
  const arMetricsHtml = (ar.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
  const articulationBlock = arAvail ? `
    <div class="section-head"><div><div class="eyebrow">ARTICULATION & PRONUNCIATION DYNAMICS</div><h2>发音/咬字动力学：字头、元音空间与音节节奏有没有“人味”</h2><p>不看歌词内容，只测咬字动作的时间—频谱动力学：① 音节间隔是否像节拍器一样过度均匀；② 元音 F1–F2 空间与共振峰过渡是否被压窄或抹得过分平滑；③ 清辅音/摩擦音对比度是否缺失。依据是语音产生的协同构音与清浊交替规律；只作可解释旁证，<b>不直接改写综合概率</b>，也不等同于歌词识别或原唱逐字比对。</p></div><div class="sh-side"><span class="chip ${arTone}">${esc(ar.label || '')}</span></div></div>
    <section class="pv-hero panel">
      <div class="pv-hero-grid">
        <div class="pv-score tone-${arTone}">
          <div class="pv-score-k">咬字动力学异常指数</div>
          <div class="pv-score-big"><b>${Number(ar.score || 0).toFixed(0)}</b><small>/ 100</small></div>
          <div class="pv-score-sub">50 = 中性 · ≥62 异常 · ≥54 弱疑点（仅旁证）</div>
          <div class="pv-tags"><span class="chip">${ar.source === 'vocals' ? '基于分离人声轨' : '基于混音音轨'}</span><span class="chip">分析 ${Number(ar.metrics?.analysis_seconds || 0).toFixed(1)} s</span><span class="chip neutral">不参与概率融合</span></div>
        </div>
        <div>
          <div class="dim-headline">${esc(ar.headline || '')}</div>
          <p class="dim-summary">${esc(ar.summary || '')}</p>
          <div class="pv-components">${arComponentsHtml}</div>
        </div>
      </div>
    </section>
    <section class="pv-metrics-grid">${arMetricsHtml}</section>
    <section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('sliders', 16)} 本次达到阈值的咬字线索</h3>${reasonList((ar.explanations?.for_ai || []).slice(0, 4), '未达到咬字动力学异常阈值。这只说明没有检出「过度均匀/过度平滑/辅音缺失」，不能反推为真人或自然咬字。')}</section>
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 咬字动力学的局限与复核建议</h3><ul>${(ar.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>` : '';

  // ===== 录音环境 / 现场痕迹 =====
  const env = r.environment || {};
  const envAvail = !!(env.available && env.applicable);
  const envTone = env.verdict === 'suspicious' ? 'ai' : (env.verdict === 'natural' ? 'real' : 'neutral');
  const envComponentsHtml = (env.components || []).map((c) => {
    const scv = clamp(Number(c.score || 0), 0, 100);
    return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}% · 贡献 ${Number(c.weighted || 0).toFixed(1)} 分</small></b><span>${scv.toFixed(0)}<small> / 100 异常倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
  }).join('');
  const envMetricsHtml = (env.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
  const environmentBlock = envAvail ? `
    <div class="section-head"><div><div class="eyebrow">RECORDING ENVIRONMENT · LIVE PRESENCE</div><h2>录音环境/现场痕迹：房间里有没有留下“人真的在这里唱”的物理证据</h2><p>检查三类环境旁证：① 乐句结束后的房间混响尾音（衰减是否过干）；② 近讲爆破音/呼吸气流低频瞬态；③ 人声动态范围与混音底噪/工频哼声。真人现场/手机直录通常会留下这些痕迹，但录音棚、降噪、修音与母带也会让真唱“过干过净”，因此<b>只作弱旁证、不直接改写综合概率</b>，检出环境声也不能证明真人。</p></div><div class="sh-side"><span class="chip ${envTone}">${esc(env.label || '')}</span></div></div>
    <section class="pv-hero panel">
      <div class="pv-hero-grid">
        <div class="pv-score tone-${envTone}">
          <div class="pv-score-k">环境合成感指数</div>
          <div class="pv-score-big"><b>${Number(env.score || 0).toFixed(0)}</b><small>/ 100</small></div>
          <div class="pv-score-sub">50 = 中性 · ≥64 缺失疑点 · ≥56 偏干净（弱旁证）</div>
          <div class="pv-tags"><span class="chip">${env.source === 'vocals' ? '人声轨 + 原始混音' : '混音音轨'}</span><span class="chip">分析 ${Number(env.metrics?.analysis_seconds || 0).toFixed(1)} s</span><span class="chip neutral">不参与概率融合</span></div>
        </div>
        <div>
          <div class="dim-headline">${esc(env.headline || '')}</div>
          <p class="dim-summary">${esc(env.summary || '')}</p>
          <div class="pv-components">${envComponentsHtml}</div>
        </div>
      </div>
    </section>
    <section class="pv-metrics-grid">${envMetricsHtml}</section>
    <section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('sliders', 16)} 本次达到阈值的环境/现场线索</h3>${reasonList((env.explanations?.for_ai || []).slice(0, 4), '未达到环境痕迹异常阈值；环境声处于常见范围（多数录音室/直播翻录样本都为中性）。')}</section>
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 环境/现场痕迹的局限与复核建议</h3><ul>${(env.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>` : '';

  // ===== 语气与共鸣动力学 =====
  const pros = r.prosody || {};
  const prosAvail = !!(pros.available && pros.applicable);
  const prosTone = pros.verdict === 'suspicious' ? 'ai' : (pros.verdict === 'natural' ? 'real' : 'neutral');
  const prosComponentsHtml = (pros.components || []).map((c) => {
    const scv = clamp(Number(c.score || 0), 0, 100);
    return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}% · 贡献 ${Number(c.weighted || 0).toFixed(1)} 分</small></b><span>${scv.toFixed(0)}<small> / 100 异常倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
  }).join('');
  const prosMetricsHtml = (pros.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
  const prosodyBlock = prosAvail ? `
    <div class="section-head"><div><div class="eyebrow">PROSODY & RESONANCE DYNAMICS</div><h2>语气与共鸣动力学：夸张反差、短时共鸣跳变与高低音“音色锁定”</h2><p>把「语气」操作为可测的语调/响度/明亮度短时动力学：① 1 秒内的音高、响度、明亮度极端摆动（反差）与密度；② 连续浊音、F0 稳定时 150 ms 前后谱包络与谱质心同时突变的“共鸣/音色跳变候选”；③ 把浊音按音高分低/中/高三个音区，比较低—高音色距离与高/低音区谱质心（明亮度）：人类换声区常伴随共鸣位置/明亮度/音色变化，若音域 ≥7 半音而音色距离很小、高音区甚至更暗或亮度几乎不变，就像“同一音色模板按音高拉伸”。短时夸张反差本身真人也能做到，<b>本模块只作可解释旁证，不直接改写综合概率</b>，也不做情绪识别或歌词识别。</p></div><div class="sh-side"><span class="chip ${prosTone}">${esc(pros.label || '')}</span></div></div>
    <section class="pv-hero panel">
      <div class="pv-hero-grid">
        <div class="pv-score tone-${prosTone}">
          <div class="pv-score-k">语气与共鸣异常指数</div>
          <div class="pv-score-big"><b>${Number(pros.score || 0).toFixed(0)}</b><small>/ 100</small></div>
          <div class="pv-score-sub">50 = 中性 · ≥62 异常 · ≥54 弱疑点（仅旁证）</div>
          <div class="pv-tags"><span class="chip">${pros.source === 'vocals' ? '基于分离人声轨' : '基于混音音轨'}</span><span class="chip">有效浊音 ${Number(pros.metrics?.voiced_seconds || 0).toFixed(1)} s</span><span class="chip neutral">不参与概率融合</span></div>
        </div>
        <div>
          <div class="dim-headline">${esc(pros.headline || '')}</div>
          <p class="dim-summary">${esc(pros.summary || '')}</p>
          <div class="pv-components">${prosComponentsHtml}</div>
        </div>
      </div>
    </section>
    <section class="pv-metrics-grid">${prosMetricsHtml}</section>
    <section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('sliders', 16)} 本次达到阈值的语气/共鸣线索</h3>${reasonList((pros.explanations?.for_ai || []).slice(0, 4), '未达到语气/共鸣异常阈值。这只说明没有检出「夸张反差但音区音色不换」或高密度共鸣跳变，不能反推为真人或自然演唱。')}</section>
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 语气/共鸣动力学的局限与复核建议</h3><ul>${(pros.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>` : '';

  // ===== 多声源旁证（同时双声重叠 / 无气口极速双音色交替） =====
  const mv = r.multivoice || {};
  const mvAvail = !!(mv.available && mv.applicable);
  const mvTone = (mv.verdict === 'suspicious' || mv.verdict === 'weak') ? 'ai' : (mv.verdict === 'natural' ? 'real' : 'neutral');
  const mvComponentsHtml = (mv.components || []).map((c) => {
    const scv = clamp(Number(c.score || 0), 0, 100);
    return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 多声源倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
  }).join('');
  const mvMetricsHtml = (mv.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
  const mvEvents = (mv.events || []).slice(0, 14);
  const mvRows = mvEvents.map((e) => {
    const isDual = e.kind === 'dual_pitch';
    const hasRange = Array.isArray(e.time_range) && e.time_range.length === 2;
    const range = hasRange ? `${Number(e.time_range[0]).toFixed(2)}–${Number(e.time_range[1]).toFixed(2)} s` : '—';
    const clipHref = (hasRange && r.job_id) ? `/api/jobs/${encodeURIComponent(r.job_id)}/evidence-clip?kind=${isVideo ? 'video' : 'audio'}&start=${Number(e.time_range[0]).toFixed(1)}&end=${Number(e.time_range[1]).toFixed(1)}` : '';
    const rangeHtml = clipHref ? `<a href="${clipHref}" target="_blank" rel="noopener">切片 ${range} ↗</a>` : `切片 ${range}`;
    const readout = isDual
      ? `主基频 ${Number(e.f1_hz || 0).toFixed(1)} Hz / 第二基频 ${Number(e.f2_hz || 0).toFixed(1)} Hz · 音程 ${Number(e.interval_st || 0) >= 0 ? '+' : ''}${Number(e.interval_st || 0).toFixed(1)} 半音 · 残差谐波占比 ${(Number(e.harmonic_share || 0) * 100).toFixed(0)}%`
      : `${Number(e.switches || 0)} 次切换（2.2 s 内最多 ${Number(e.peak_switches || 0)} 次）· 单段中位 ${e.median_run_ms ?? '—'} ms · 簇距 d=${Number(e.cluster_distance || 0).toFixed(2)} · 内部最长非浊音间隙 ${e.max_internal_gap_ms ?? '—'} ms`;
    return `<tr><td><span class="chip ${isDual ? 'ai' : 'ai_soft'}" style="padding:1px 6px;font-size:10.5px">${isDual ? '同时双声重叠' : '无气口极速换声'}</span></td><td>${Number(e.onset || 0).toFixed(2)}–${Number(e.end || 0).toFixed(2)} s<br><small>${rangeHtml}</small></td><td>${esc(readout)}</td></tr>`;
  }).join('');
  const mvForReal = (mv.explanations?.for_real || []).slice(0, 2);
  const multivoiceBlock = mvAvail ? `
    <div class="section-head"><div><div class="eyebrow">MULTI-SOURCE · SIMULTANEOUS DUAL PITCH &amp; BREATHLESS SWITCHING</div><h2>多声源旁证：同一时刻是否叠了两条声线，或在极短间隔无气口来回换音色</h2><p>双人合唱式的双声源是 v1.17 新增的可复核旁证：正常人同一时刻只能发出一条独立基频，也做不到两个人声在极短间隔无气口反复切换；如果检测到「同时双声重叠」或「无气口极速双音色交替」，可能提示 AI 把两条声线同时叠出/拼接，或预录和声垫入。两项都只作旁证、不改综合概率；真实合唱、和声、约德尔、口技与花腔可正常触发，必须回放切片核对画面人数与气口。</p></div><div class="sh-side"><span class="chip ${mvTone}">${esc(mv.label || '')}</span></div></div>
    <section class="pv-hero panel">
      <div class="pv-hero-grid">
        <div class="pv-score tone-${mvTone}">
          <div class="pv-score-k">多声源旁证指数</div>
          <div class="pv-score-big"><b>${Number(mv.score || 0).toFixed(0)}</b><small>/ 100</small></div>
          <div class="pv-score-sub">50 = 中性 · ≥58 弱疑点 · ≥64 且存在双声重叠为强疑点（仅旁证）</div>
          <div class="pv-tags"><span class="chip">${mv.source === 'vocals' ? '基于分离人声轨' : (mv.source === 'mic' ? '麦克风实时音频' : '基于混音音轨')}</span><span class="chip">有效浊音 ${Number(mv.metrics?.voiced_seconds || 0).toFixed(1)} s</span><span class="chip neutral">不参与概率融合</span></div>
        </div>
        <div>
          <div class="dim-headline">${esc(mv.headline || '')}</div>
          <p class="dim-summary">${esc(mv.summary || '')}</p>
          <div class="pv-components">${mvComponentsHtml}</div>
        </div>
      </div>
    </section>
    <section class="pv-metrics-grid">${mvMetricsHtml}</section>
    ${mvRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>类型</th><th>可疑区间 / 对应切片</th><th>关键读数</th></tr></thead><tbody>${mvRows}</tbody></table></div><p class="extra-note">「同时双声重叠」= 扣除主基频前 12 次整数泛音后，仍检出持续 ≥0.30 s、与主基频不构成 2–8 倍整数泛音关系的第二组谐波；「无气口极速换声」= 连续浊音内部非浊音间隙 ≤50 ms，MFCC 双簇以 0.12–0.60 s 短段反复切换 ≥3 次（单段中位 ms、簇距 d）。完整时间段与对应证据切片见下方分项证据，点击可回放原画面/原声核对。</p>` : ''}
    <section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('sliders', 16)} 本次达到阈值的多声源线索</h3>${reasonList((mv.explanations?.for_ai || []).slice(0, 4), '未检出同时双声重叠，也未见无气口极速双音色交替。这只说明当前分析时长内未达到阈值，不能证明没有第二声源或一定为真人。')}</section>
    ${mvForReal.length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${mvForReal.map((x) => esc(x.title || '')).join('；')}</p>` : ''}
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 多声源旁证的局限与复核建议</h3><ul>${(mv.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>` : '';

  // ===== 唱—说声学差异（同段里的唱段 vs 说段：混响/底噪/音色/响度） =====
  const speechSongBlock = (() => {
    const ss = r.speech_song || {};
    if (!(ss.available && ss.applicable)) return '';
    const ssTone = (ss.verdict === 'suspicious' || ss.verdict === 'weak') ? 'ai' : (ss.verdict === 'natural' ? 'real' : 'neutral');
    const ssComponentsHtml = (ss.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 断层倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
    }).join('');
    const ssMetricsHtml = (ss.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const ssRegions = (ss.regions || []).slice(0, 10);
    const ssRows = ssRegions.map((g) => {
      const a = Number(g.start || 0), b = Number(g.end || 0);
      const isSong = g.kind === 'singing_segment';
      const href = r.job_id ? `/api/jobs/${encodeURIComponent(r.job_id)}/evidence-clip?kind=${isVideo ? 'video' : 'audio'}&start=${a.toFixed(1)}&end=${b.toFixed(1)}` : '';
      return `<tr><td><span class="chip ${isSong ? 'ai_soft' : 'neutral'}" style="padding:1px 6px;font-size:10.5px">${isSong ? '候选唱段' : '候选说段'}</span></td><td>${a.toFixed(2)}–${b.toFixed(2)} s（${Number(g.duration || 0).toFixed(2)} s）<br><small>${href ? `<a href="${href}" target="_blank" rel="noopener">切片 ${a.toFixed(1)}–${b.toFixed(1)} s ↗</a>` : '—'}</small></td><td>${g.loudness_db ?? '—'} dB</td><td>${g.centroid_hz ?? '—'} Hz</td></tr>`;
    }).join('');
    return `
    <div class="section-head"><div><div class="eyebrow">SPEECH–SINGING ACOUSTIC GAP</div><h2>唱—说声学差异：同一段里唱歌与讲话的混响、音色、音量是否出现断层</h2><p>v1.21 新增的音频旁证：用 0.5 s 块自动分出候选唱段与候选说段，比较混响尾音、房间底噪、MFCC 音色分布/谱质心与响度。真人在同一房间、同一支麦下唱歌与讲话本来就有自然差异，所以只有在「混响/底噪断层可测」且音色/响度中至少两类同时偏高时才给弱/强疑点；只有一类异常仅作描述，不升级。</p></div><div class="sh-side"><span class="chip ${ssTone}">${esc(ss.label || '')}</span></div></div>
    <section class="pv-hero panel">
      <div class="pv-hero-grid">
        <div class="pv-score tone-${ssTone}">
          <div class="pv-score-k">唱—说声学断层指数</div>
          <div class="pv-score-big"><b>${Number(ss.score || 0).toFixed(0)}</b><small>/ 100</small></div>
          <div class="pv-score-sub">50 = 中性 · ≥56 弱疑点 · ≥64 强疑点（仅旁证，不改综合概率）</div>
          <div class="pv-tags"><span class="chip">${ss.source === 'vocals' ? '基于分离人声轨' : (ss.source === 'mic' ? '麦克风实时音频' : '基于混音音轨')}</span><span class="chip">候选唱段 ${Number(ss.metrics?.song_duration || 0).toFixed(1)} s / 说段 ${Number(ss.metrics?.speech_duration || 0).toFixed(1)} s</span><span class="chip neutral">不参与概率融合</span></div>
        </div>
        <div>
          <div class="dim-headline">${esc(ss.headline || '')}</div>
          <p class="dim-summary">${esc(ss.summary || '')}</p>
          <div class="pv-components">${ssComponentsHtml}</div>
        </div>
      </div>
    </section>
    <section class="pv-metrics-grid">${ssMetricsHtml}</section>
    ${ssRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>自动分段</th><th>时间范围 / 对应切片</th><th>活跃帧响度中位</th><th>谱质心中位</th></tr></thead><tbody>${ssRows}</tbody></table></div><p class="extra-note">候选唱段/说段来自声学聚类（不是语音识别，不识别歌词）；每段都给出独立切片链接，点击可回放原画面/原声核对现场混响、话筒与伴奏变化。</p>` : ''}
    <section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('sliders', 16)} 本次达到阈值的唱—说差异线索</h3>${reasonList((ss.explanations?.for_ai || []).slice(0, 4), '唱段与说段未同时出现多类声学断层，或混响/底噪断层不足；这不等于证明唱与说一定同源。')}</section>
    ${(ss.explanations?.for_real || []).length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${(ss.explanations?.for_real || []).slice(0, 2).map((x) => esc(x.title || '')).join('；')}</p>` : ''}
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 唱—说声学差异的局限与复核建议</h3><ul>${(ss.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>`;
  })();

  // ===== 口音—语气拟态一致性（表层韵律 vs 底层构音/发声） =====
  const accentToneBlock = (() => {
    const at = r.accent_tone || {};
    if (!(at.available && at.applicable)) return '';
    const atTone = (at.verdict === 'suspicious' || at.verdict === 'weak') ? 'ai' : (at.verdict === 'natural' ? 'real' : 'neutral');
    const atComponentsHtml = (at.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 脱耦倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
    }).join('');
    const atMetricsHtml = (at.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const atKind = isVideo ? 'video' : 'audio';
    const atRows = (at.events || []).slice(0, 12).map((e) => {
      const a = Number((e.time_range || [0, 0])[0] || 0), b = Number((e.time_range || [0, 0])[1] || 0);
      const href = r.job_id ? `/api/jobs/${encodeURIComponent(r.job_id)}/evidence-clip?kind=${atKind}&start=${a.toFixed(1)}&end=${b.toFixed(1)}` : '';
      const isDec = e.type === 'prosody_articulation_decoupling';
      return `<tr><td><span class="chip ${isDec ? 'ai_soft' : 'ai'}" style="padding:1px 6px;font-size:10.5px">${esc(e.label || (isDec ? '强语气起伏—构音扁' : '响度大起伏—音色不随动'))}</span></td><td>${a.toFixed(2)}–${b.toFixed(2)} s（${Number(e.duration_s || 0).toFixed(2)} s）<br><small>${href ? `<a href="${href}" target="_blank" rel="noopener">切片 ${a.toFixed(1)}–${b.toFixed(1)} s ↗</a>` : '—'}</small></td><td>${esc(e.detail || '')}</td></tr>`;
    }).join('');
    const atForReal = (at.explanations?.for_real || []).slice(0, 2);
    return `
    <div class="section-head"><div><div class="eyebrow">ACCENT–TONE MIMICRY CONSISTENCY</div><h2>口音—语气拟态一致性：高级 AI 能模仿口音和语气，但表层腔调有没有底层咬字与发声支撑</h2><p>v1.25 新增的音频旁证：高级 AI 假唱可以模仿口音、方言腔调和情绪语气，所以“有口音、有语气”本身不能当真人证据。本模块不识别口音/情绪/歌词，只测两件事：① <b>韵律—构音耦合（60%）</b>——把 0.5 s 窗内的平滑音高/响度/明亮度跨度合成表层韵律 P，对照共振峰移动、快速过渡与起音密度构成的咬字构音 A，若大段“P 很高、A 很扁”，像腔调叠在平滑人声上；② <b>响度—发声力度耦合（40%）</b>——响度大起大落但音色明亮度几乎不变、联动很弱，像后级增益/音量包络在“演语气”。只作旁证，不改写综合 AI 概率、声画置信度与任何既有评分。</p></div><div class="sh-side"><span class="chip ${atTone}">${esc(at.label || '')}</span></div></div>
    <section class="pv-hero panel">
      <div class="pv-hero-grid">
        <div class="pv-score tone-${atTone}">
          <div class="pv-score-k">口音—语气拟态脱耦指数</div>
          <div class="pv-score-big"><b>${Number(at.score || 0).toFixed(0)}</b><small>/ 100</small></div>
          <div class="pv-score-sub">50 = 中性 · ≥64 且满足独立时长门槛为强疑点 · ≥56 且满足时长门槛为弱疑点（仅旁证）</div>
          <div class="pv-tags"><span class="chip">${at.source === 'vocals' ? '基于分离人声轨' : (at.source === 'mix' ? '基于混音音轨' : '麦克风实时音频')}</span><span class="chip">有效演唱窗 ${Number(at.metrics?.valid_windows || 0)} 个 / 步长 ${Number(at.metrics?.valid_seconds || 0).toFixed(1)} s</span>${at.metrics?.single_layer ? '<span class="chip neutral">仅单层可用 · 置信度 ×0.85</span>' : ''}<span class="chip neutral">不参与概率融合</span></div>
        </div>
        <div>
          <div class="dim-headline">${esc(at.headline || '')}</div>
          <p class="dim-summary">${esc(at.summary || '')}</p>
          <div class="pv-components">${atComponentsHtml}</div>
        </div>
      </div>
    </section>
    <section class="pv-metrics-grid">${atMetricsHtml}</section>
    ${atRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>脱耦类型</th><th>时间范围 / 对应切片</th><th>读数与说明</th></tr></thead><tbody>${atRows}</tbody></table></div><p class="extra-note">上表按脱耦累计时长排序；每行附原视频/音频切片，可回放核对那段“口音/语气”是否真的由咬字、辅音、共鸣变化带出。</p>` : ''}
    <section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('sliders', 16)} 本次达到阈值的口音—语气拟态线索</h3>${reasonList((at.explanations?.for_ai || []).slice(0, 4), '未发现成片「表层腔调很足、底层构音或发声力度没跟上」的脱耦；这可能代表耦合正常，也可能只是高级 AI 把两者一起模仿好了，不能反推真人。')}</section>
    ${atForReal.length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${atForReal.map((x) => esc(x.title || '')).join('；')}</p>` : ''}
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 口音—语气拟态一致性的局限与复核建议</h3><ul>${(at.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>`;
  })();

  // ===== 廉价 AI 声学机械感（高频过纯谐波 / 固定正弦颤音 / 死平力度包络） =====
  const mechanicalFeelBlock = (() => {
    const mf = r.mechanical_feel || {};
    if (!(mf.available && mf.applicable)) return '';
    const mfTone = (mf.verdict === 'suspicious' || mf.verdict === 'weak') ? 'ai' : (mf.verdict === 'natural' ? 'real' : 'neutral');
    const mfComponentsHtml = (mf.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 机械倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
    }).join('');
    const mfMetricsHtml = (mf.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const mfKind = isVideo ? 'video' : 'audio';
    const mfRows = (mf.events || []).slice(0, 16).map((e) => {
      const a = Number((e.time_range || [0, 0])[0] || 0), b = Number((e.time_range || [0, 0])[1] || 0);
      const href = r.job_id ? `/api/jobs/${encodeURIComponent(r.job_id)}/evidence-clip?kind=${mfKind}&start=${a.toFixed(1)}&end=${b.toFixed(1)}` : '';
      const toneCls = ['vocoder_texture', 'synthetic_vibrato', 'flat_pitch_micro', 'flat_envelope'].includes(e.type) ? 'ai_soft' : 'neutral';
      return `<tr><td><span class="chip ${toneCls}" style="padding:1px 6px;font-size:10.5px">${esc(e.label || e.type || '')}</span></td><td>${a.toFixed(2)}–${b.toFixed(2)} s（${Number(e.duration_s || 0).toFixed(2)} s）<br><small>${href ? `<a href="${href}" target="_blank" rel="noopener">切片 ${a.toFixed(1)}–${b.toFixed(1)} s ↗</a>` : '—'}</small></td><td>${esc(e.detail || '')}</td></tr>`;
    }).join('');
    const mfForReal = (mf.explanations?.for_real || []).slice(0, 3);
    const mfPartial = mf.metrics?.partial_components ? '<span class="chip neutral">仅部分分量可用 · 置信度收缩</span>' : '';
    return `
    <div class="section-head"><div><div class="eyebrow">CHEAP-AI MECHANICAL FEEL</div><h2>廉价 AI 声学机械感：声码器式过纯高频、固定正弦颤音与死平力度包络</h2><p>v1.28 新增的音频旁证：不少廉价 AI 假唱/歌声合成/实时声码器听感机械、金属味重，其实在声学上会留下三类过度规整的痕迹：① <b>声码器式高频谐波纹理（40%）</b>——2–7 kHz 高频谐波周期性（HF-HNR）异常高、谱平坦度异常低，声音“过于纯净”，缺少真人气声、摩擦噪声与声门不规则性；② <b>音高/颤音机械规整（34%）</b>——几乎每个长音都带同一频率/深度的正弦颤音，或平直长音去趋势后的音高微扰只有几音分；③ <b>持续段力度包络死平（26%）</b>——100 ms 能量包络去掉 0.31 s 慢趋势后几乎没有呼吸与共鸣带来的 1–3 Hz 微起伏。它针对的是<b>容易听出机械感的廉价 AI</b>；高级神经声码器可以加入气声、颤音漂移与动态微动态来伪装，强降噪/压缩/修音也会制造类似规整，只作旁证，不改写综合 AI 概率。</p></div><div class="sh-side"><span class="chip ${mfTone}">${esc(mf.label || '')}</span></div></div>
    <section class="pv-hero panel">
      <div class="pv-hero-grid">
        <div class="pv-score tone-${mfTone}">
          <div class="pv-score-k">声学机械感旁证指数</div>
          <div class="pv-score-big"><b>${Number(mf.score || 0).toFixed(0)}</b><small>/ 100</small></div>
          <div class="pv-score-sub">50 = 中性 · ≥64 且至少两分量≥62（或单分量≥84）并满足时长门槛为强旁证 · ≥56 且至少一分量≥62 为弱疑点（仅旁证）</div>
          <div class="pv-tags"><span class="chip">${mf.source === 'vocals' ? '基于分离人声轨' : (mf.source === 'mix' ? '基于混音音轨' : '麦克风实时音频')}</span><span class="chip">有效浊音 ${Number(mf.metrics?.voiced_seconds || 0).toFixed(1)} s</span><span class="chip">可疑累计 ${Number(mf.metrics?.suspicious_seconds || 0).toFixed(1)} s</span>${mfPartial}<span class="chip neutral">不参与概率融合</span></div>
        </div>
        <div>
          <div class="dim-headline">${esc(mf.headline || '')}</div>
          <p class="dim-summary">${esc(mf.summary || '')}</p>
          <div class="pv-components">${mfComponentsHtml}</div>
        </div>
      </div>
    </section>
    <section class="pv-metrics-grid">${mfMetricsHtml}</section>
    ${mfRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>机械感类型</th><th>时间范围 / 对应切片</th><th>读数与说明</th></tr></thead><tbody>${mfRows}</tbody></table></div><p class="extra-note">上表按可疑时长排序；每行附原视频/音频切片，建议戴耳机回放核对那段是否真有金属声码器味、机械固定颤音、零微扰平直音或死平力度，并对照原始未处理文件排除强降噪/压缩/修音影响。</p>` : ''}
    <section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('sliders', 16)} 本次达到阈值的声学机械感线索</h3>${reasonList((mf.explanations?.for_ai || []).slice(0, 4), '未发现声码器式过纯高频、固定正弦颤音、零微扰平直音或死平力度包络；这可能说明它不靠廉价声码器，也可能是高级 AI 刻意加入了气声与动态微扰，不能反推真人。')}</section>
    ${mfForReal.length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${mfForReal.map((x) => esc(x.title || '')).join('；')}</p>` : ''}
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 声学机械感旁证的局限与复核建议</h3><ul>${(mf.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>`;
  })();

  // ===== 视频画面 AI 检测 =====
  const vis = r.visual || {};
  const vEx = vis.explanations || {};
  const vBeauty = vis.beauty_filter || {};
  const vBeautyAvail = !!vBeauty.available;
  const vBeautySus = !!(vBeautyAvail && vBeauty.suspected);
  const vConfounded = !!vis.face_ai_review_confounded;
  const vPAi = Number(vis.p_ai ?? 0);
  const vTone = vis.verdict === 'face_ai_clue' || vPAi >= 65 ? 'ai' : vPAi <= 35 ? 'real' : 'neutral';
  const vBaseChip = vPAi >= 50 ? '<span class="chip ai">AI 画面线索占优</span>' : (vPAi <= 35 ? '<span class="chip real">全画面偏真实</span>' : '<span class="chip neutral">证据混杂</span>');
  const vTagsHtml = vConfounded
    ? `<span class="chip neutral">人脸复核偏高 · 疑美颜干扰（不作 AI 线索）</span>${vBaseChip}`
    : (vis.verdict === 'face_ai_clue'
      ? `<span class="chip ai">人脸区域复核偏高（局部线索）</span><span class="chip real">全画面偏真实</span>`
      : (vis.verdict === 'likely_ai' || vis.verdict === 'possible_ai'
        ? '<span class="chip ai">AI 画面线索占优</span>'
        : (vis.verdict === 'real' || vis.verdict === 'likely_real' ? '<span class="chip real">真实画面线索占优</span>' : '<span class="chip neutral">证据混杂</span>')));
  const vReasonsFor = (vEx.for_ai || []).slice(0, 6);
  const vReasonsAgainst = (vEx.against_ai || []).slice(0, 6);
  const vBeautyValue = vBeautyAvail
    ? `${Number(vBeauty.score || 0).toFixed(0)} / 100 · ${esc(vBeauty.label || '')}`
    : `不可用 · ${esc(vBeauty.reason || '有效肤色人脸帧不足')}`;
  const vBeautyMetrics = vBeautyAvail
    ? `有效人脸帧 ${Number(vBeauty.valid_frames || 0)}/${(vis.frames || []).length} · 皮肤梯度比 ${esc(vBeauty.metrics?.grad_ratio ?? '—')}（越低越平滑）· 平坦皮肤占比 ${esc(vBeauty.metrics?.flat_frac ?? '—')}（越高越像磨皮）· 皮肤平均亮度 ${esc(vBeauty.metrics?.skin_lum_mean ?? '—')}`
    : `至少需要 ${Number(vBeauty.thresholds?.min_valid_frames || 3)} 个有效肤色人脸帧；未检出人脸、遮挡、侧脸或强色光会导致不可用`;
  const vBeautyNote = vConfounded
    ? `本次检出明显美颜/磨皮特征，且人脸区域原始复核偏高（${vis.p_face_ai != null ? Number(vis.p_face_ai).toFixed(1) + '%' : '—'}）：按规则不把该复核分当作局部 AI 人脸线索，避免把滤镜/磨皮误判为 AI 人脸。画面结论仍由全画面融合概率给出。`
    : (vBeautySus
      ? '本次检出明显美颜/磨皮特征：若人脸区域复核偏高，更可能来自滤镜平滑，不能单独当作 AI 人脸线索；全画面 AI 概率不因本项改变。'
      : '本项只用于判断「人脸区域 AI 复核」是否受美颜/磨皮干扰，不参与画面 AI 概率，也不是美颜相机识别或换脸鉴定——指数高不能证明是真人，也不能排除带美颜滤镜的 AI 人脸。');
  const vBeautyPanel = `
    <section class="panel panel-pad reveal" style="margin-top:14px">
      <h3>${icon('visual', 16)} 美颜/磨皮滤镜评估（干扰旁证，不参与画面 AI 概率） <span class="chip ${vConfounded ? 'neutral' : (vBeautySus ? 'neutral' : 'real')}" style="margin-left:8px">${vBeautyAvail ? `${esc(vBeauty.label || '')} · ${Number(vBeauty.score || 0).toFixed(0)}/100` : '评估不可用'}</span></h3>
      <p class="extra-note" style="margin-top:4px">直播/短视频美颜会抹平毛孔和细小阴影，使裁剪后的人脸在图像生成检测器眼里更像合成图；所以「人脸区域疑似 AI」可能只是美颜滤镜效果。本面板用肤色掩膜的皮肤梯度与平坦皮肤占比估计平滑程度，辅助解读上面的人脸复核分。</p>
      <div class="pv-metric" style="margin-top:8px"><span>美颜/磨皮疑似指数</span><b>${vBeautyValue}</b><small>${vBeautyMetrics}</small></div>
      <p class="extra-note" style="margin-top:8px">${esc(vBeautyNote)}</p>
      <p class="extra-note" style="margin-top:4px">${esc(vBeauty.method || '')} 阈值：≥60 记为「美颜/磨皮滤镜疑似」，35–59 为「可能有轻度美颜/平滑」，&lt;35 为「未见明显美颜/磨皮特征」。舞台柔光、过曝、低分辨率、平台二次压缩、天生细腻皮肤、浓妆、侧脸/刘海/手持麦遮挡都可能影响取值。</p>
    </section>`;
  const vComponentsHtml = (vis.components || []).map((c) => {
    const mx = Number(c.max || 100) || 100, scv = Number(c.score || 0);
    return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}</b><span>${scv.toFixed(1)}<small> / ${mx}</small></span></div><div class="pv-comp-bar"><i style="width:${clamp((scv / mx) * 100, 0, 100)}%"></i></div><div class="pv-comp-detail">${esc(c.detail || '')}</div></div>`;
  }).join('');
  const vMetricsHtml = (vis.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
  const vModelsHtml = (vis.models || []).map((m) => `<div class="vm-card ${(m.available && Number(m.p_ai) >= 50) ? 'is-ai' : 'is-real'}"><div class="vm-top"><div><b>${esc(m.name || m.key)}</b><span>${esc(m.org || '')}${m.release ? ' · ' + esc(m.release) : ''}</span></div><div class="vm-pct">${m.available && m.p_ai != null ? Number(m.p_ai).toFixed(1) + '<small>%</small>' : '<small>不可用</small>'}</div></div><div class="vm-meta"><span>${esc(m.role_label || m.role || '')}</span><span>权重 ${(Number(m.weight || 0) * 100).toFixed(0)}%</span><span>${esc(m.license || '')}</span></div><p>${esc(m.backbone || '')}${m.benchmark ? ' · ' + esc(m.benchmark) : ''}</p>${m.note ? `<p class="vm-note">${esc(m.note)}</p>` : ''}</div>`).join('');
  const vFrameRows = (vis.frames || []).map((f) => {
    const flag = f.flag === 'suspicious' ? '<span class="flag-badge suspicious">≥50%</span>' : '<span class="flag-badge low">&lt;50%</span>';
    const num = (x) => (x == null ? '—' : Number(x).toFixed(1) + '%');
    const bNum = f.beauty_score == null ? '—' : `${Number(f.beauty_score).toFixed(0)}${Number(f.beauty_score) >= 60 ? ' · 疑似' : ''}`;
    return `<tr class="flag-${esc(f.flag || 'low')}"><td class="idx">${String(f.index || 0).padStart(2, '0')}</td><td>${Number(f.time || 0).toFixed(2)} s</td><td class="fused"><span class="seg-bar"><i style="width:${clamp(Number(f.p_ai || 0), 2, 100)}%"></i></span>${Number(f.p_ai || 0).toFixed(1)}%</td><td>${num(f.smaug)}</td><td>${num(f.community_forensics)}</td><td>${f.p_face_ai == null ? (f.has_face ? '—' : '未检出人脸') : Number(f.p_face_ai).toFixed(1) + '%'}</td><td>${bNum}</td><td>${flag}</td></tr>`;
  }).join('');
  const visualBlock = vis.available ? `
    <div class="section-head"><div><div class="eyebrow">VISUAL FORENSICS · FRAME-LEVEL AI</div><h2>视频画面 AI 检测：这些画面是不是 AI 生成的</h2><p>均匀抽取 ${(vis.frames || []).length} 帧，用 Smaug（0.80）+ CommunityForensics（0.20）在 logit 空间融合逐帧判别，并对最大人脸外扩裁剪后复算；分数聚合看的是整段画面是否呈现生成模型指纹，与音轨 AI 判定彼此独立。</p></div><div class="sh-side"><span class="chip ${vTone}">${esc(vis.label || '')}</span></div></div>
    <section class="pv-hero panel">
      <div class="pv-hero-grid">
        <div class="pv-score tone-${vTone}">
          <div class="pv-score-k">画面 AI 概率</div>
          <div class="pv-score-big"><b>${Number(vis.p_ai || 0).toFixed(1)}</b><small>%</small></div>
          <div class="pv-score-sub">置信度 ${Number(vis.confidence?.score || 0).toFixed(0)} / 100（${esc(vis.confidence?.label || '—')}）</div>
          <div class="pv-tags">${vTagsHtml}<span class="chip">${Number(vis.elapsed_seconds || 0).toFixed(1)} s</span></div>
        </div>
        <div>
          <div class="dim-headline">${esc(vis.headline || '')}</div>
          <p class="dim-summary">${esc(vis.summary || '')}</p>
          <div class="pv-components">${vComponentsHtml}</div>
        </div>
      </div>
    </section>
    <section class="pv-metrics-grid">${vMetricsHtml}</section>
    ${vBeautyPanel}
    <section class="pv-two-col" style="margin-top:14px">
      <div class="panel panel-pad"><h3>${icon('spectrum', 16)} 逐帧画面 AI 概率</h3><canvas id="visualTimeline" class="pv-canvas"></canvas><p class="extra-note">柱高为逐帧融合 AI 概率（全画面），黄点为该帧人脸裁剪区域的 Smaug 原始复核概率（未扣美颜/磨皮干扰，是否受干扰见上方面板与明细表）；虚线为 50% 判决线。单帧高不等于整段是 AI，聚合采用 logit 均值后再过 sigmoid。</p></div>
      <div class="panel panel-pad"><h3>${icon('layers', 16)} 模型阵容与实测分工</h3><div class="vm-list">${vModelsHtml}</div></div>
    </section>
    <section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('target', 16)} 逐帧明细表</h3><div class="seg-table-wrap"><table class="mini-table"><thead><tr><th>#</th><th>时间</th><th>融合 P(AI)</th><th>Smaug</th><th>CommunityForensics</th><th>人脸原始 P(AI)</th><th>美颜疑似</th><th>判定</th></tr></thead><tbody>${vFrameRows}</tbody></table></div></section>
    ${vis.contact_url ? `<section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('layers', 16)} 采样帧联系表（时间 · 概率 · 人脸框）</h3><img class="contact-img" src="${vis.contact_url}?t=${Date.now()}" alt="视频采样帧联系表"><p class="extra-note">每格左上为帧号与时间，右上为融合 P(AI) 与判定；橙色框为 Haar 检出的最大人脸（外扩 30% 后送入 Smaug 复核）。</p></section>` : ''}
    ${(vis.metadata_hints || []).length ? `<div class="limits-panel" style="margin-top:14px"><h3>${icon('meta', 16)} 容器元数据线索（仅旁证，不计分）</h3><ul>${vis.metadata_hints.map((x) => `<li>${esc(x)}</li>`).join('')}</ul></div>` : ''}
    <div class="evidence-grid" style="margin-top:14px">
      <div class="panel ev-col ai"><div class="ev-col-head"><div class="badge">${icon('alert', 16)}</div><h3>支持「画面疑似 AI」的证据</h3><span>${vReasonsFor.length} 条</span></div>${reasonList(vReasonsFor, '本次没有足够强的画面 AI 倾向证据。')}</div>
      <div class="panel ev-col real"><div class="ev-col-head"><div class="badge">${icon('shield', 16)}</div><h3>支持「真实画面」的反证</h3><span>${vReasonsAgainst.length} 条</span></div>${reasonList(vReasonsAgainst, '本次没有观察到明确的反向证据。')}</div>
    </div>
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 画面检测的局限与复核建议</h3><ul>${(vEx.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>` : '';
  const visualSkipBlock = (!vis.available && vis.verdict === 'no_face') ? `
    <div class="section-head"><div><div class="eyebrow">VISUAL FORENSICS · SKIPPED</div><h2>视频画面 AI 检测：已跳过</h2><p>${esc(vis.summary || vis.reason || '抽帧预检未检测到可见人脸，已跳过画面检测。')}</p></div><div class="sh-side"><span class="chip neutral">${esc(vis.label || '不适用：未检测到可见人脸')}</span></div></div>
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 为什么跳过视频部分</h3><ul>
      <li>视频均匀抽样帧未检出可见人脸，说明本片段可能是歌词/界面录屏、风景、纯音乐封面或人物不可见；这类素材不需要做画面 AI 检测，也不做声画口型一致性分析。</li>
      <li>本次仅检测声音；画面无脸不会给综合评分加减分，也不会输出“画面 AI 概率”。若原视频确实有人脸（例如侧脸、遮挡、小脸），请换用未裁剪、清晰可见脸的片段重试。</li>
    </ul></div>` : '';
  const visualSection = visualBlock || visualSkipBlock;

  // ===== 声画跨模态一致性（有可见人脸的视频） =====
  const av = r.av_sync || {};
  const avEx = av.explanations || {};
  const avTone = ['inconsistent', 'inconsistent_suspected'].includes(av.verdict) ? 'ai' : (['consistent', 'likely_consistent'].includes(av.verdict) ? 'real' : 'neutral');
  const avFusion = av.fusion || {};
  const avBasePct = avFusion.p_after_music_pct != null ? avFusion.p_after_music_pct : avFusion.p_audio_only_pct;
  const avPrePct = avFusion.p_before_av_pct != null ? Number(avFusion.p_before_av_pct) : avBasePct;
  const avDeltaPct = (avFusion.p_after_av_pct != null && avPrePct != null) ? (Number(avFusion.p_after_av_pct) - Number(avPrePct)) : 0;
  const avReasonsFor = (avEx.for_ai || []).slice(0, 6);
  const avReasonsAgainst = (avEx.for_real || []).slice(0, 6);
  const avComponentsHtml = (av.components || []).map((c) => {
    const scv = Number(c.score || 0);
    return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 不一致</small></span></div><div class="pv-comp-bar"><i style="width:${clamp(scv, 0, 100)}%"></i></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
  }).join('');
  const avMetricsHtml = (av.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
  const avBreathRows = (av.breath?.events || []).map((e, i) => `<tr><td class="idx">${String(i + 1).padStart(2, '0')}</td><td>${Number(e.time || 0).toFixed(2)} s</td><td>${Number(e.duration || 0).toFixed(2)} s</td><td>${Number(e.mean_db || 0).toFixed(1)} dB</td><td>${Number(e.flatness || 0).toFixed(2)}</td><td>${Number(e.centroid_hz || 0).toFixed(0)} Hz</td></tr>`).join('');
  const avMusicPrefix = (avFusion.p_after_music_pct != null && avFusion.p_audio_only_pct != null && Math.abs(Number(avFusion.p_after_music_pct) - Number(avFusion.p_audio_only_pct)) >= 0.05)
    ? `（纯音频 ${Number(avFusion.p_audio_only_pct).toFixed(1)}% → 整曲校准 ${Number(avFusion.p_after_music_pct).toFixed(1)}%）` : '';
  const avFusionLine = avFusion.applied
    ? `综合 AI 概率由<b>整曲校准后 ${Number(avBasePct).toFixed(1)}%</b>${avMusicPrefix} 经声画证据保守调整 <b>${avDeltaPct >= 0 ? '+' : ''}${avDeltaPct.toFixed(1)} 个百分点</b>（logit ${Number(avFusion.logit_delta) >= 0 ? '+' : ''}${Number(avFusion.logit_delta).toFixed(3)}）→ <b>${Number(avFusion.p_after_av_pct).toFixed(1)}%</b>`
    : `声画证据本次<b>未调整综合分</b>（整曲校准后 ${avBasePct != null ? Number(avBasePct).toFixed(1) + '%' : '—'}${avMusicPrefix}；声画指数需偏离 50 超过 6 分且置信度 ≥45 才触发，上限 ±0.40 logit）`;
  const avQuality = av.quality || {};
  const ed = av.expression_dynamics || {};
  const edAvail = !!(ed.available && ed.applicable);
  const edTone = ed.verdict === 'suspicious' ? 'ai' : (ed.verdict === 'natural' ? 'real' : 'neutral');
  const edComponentsHtml = (ed.components || []).map((c) => {
    const scv = clamp(Number(c.score || 0), 0, 100);
    return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 异常倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
  }).join('');
  const edMetricsHtml = (ed.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
  const expressionDynBlock = edAvail ? `
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('visual', 16)} 表情微动态：眨眼规律性 · 上半脸参与度 · 上下半脸协同 <span class="chip ${edTone}" style="margin-left:8px">${esc(ed.label || '')} · ${Number(ed.score || 0).toFixed(0)}/100</span></h3>
      <p class="extra-note" style="margin-top:4px">${esc(ed.headline || '')}。表情微动态指数只作旁证、不改综合分：真人唱歌时眉眼/面中部常随发声与情绪一起动，眨眼间隔随机；只驱动口型的数字人或「表情表演」可能出现上半脸冻结、上下半脸各动各的或眨眼间隔异常规律。短片段 0–1 次眨眼可能完全正常。</p>
      <div class="pv-components">${edComponentsHtml}</div>
      <section class="pv-metrics-grid" style="margin-top:10px">${edMetricsHtml}</section>
      ${reasonList((ed.explanations?.for_ai || []).slice(0, 3), '表情微动态未达到异常阈值。')}
      <div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 表情微动态的局限</h3><ul>${(ed.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>
    </div>` : '';
  const pe = av.prosody_expression || {};
  const peAvail = !!(pe.available && pe.applicable);
  const peTone = pe.verdict === 'suspicious' ? 'ai' : (pe.verdict === 'natural' ? 'real' : 'neutral');
  const peComponentsHtml = (pe.components || []).map((c) => {
    const scv = clamp(Number(c.score || 0), 0, 100);
    return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 失配倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
  }).join('');
  const peMetricsHtml = (pe.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
  const prosodyExprBlock = peAvail ? `
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('visual', 16)} 语气—表情匹配：语气强度/反差是否带动眉眼与表情 <span class="chip ${peTone}" style="margin-left:8px">${esc(pe.label || '')} · ${Number(pe.score || 0).toFixed(0)}/100</span></h3>
      <p class="extra-note" style="margin-top:4px">${esc(pe.headline || '')}。把音高+响度+谱质心（明亮度）合成为「语气强度」，把抬眉+眼裂合成为「上半脸表情强度」：看语气越强/反差越大时，眉眼是否同向参与、表情幅度是否跟得上。只作旁证、不改 AV 五分量与综合分；表演风格、闭眼投入、滤镜、遮挡与 15 fps 抽帧都会影响结果。</p>
      <div class="pv-components">${peComponentsHtml}</div>
      <section class="pv-metrics-grid" style="margin-top:10px">${peMetricsHtml}</section>
      ${reasonList((pe.explanations?.for_ai || []).slice(0, 3), '语气—表情未达到失配阈值；这不等于证明表情一定由声音驱动。')}
      <div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 语气—表情匹配的局限</h3><ul>${(pe.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>
    </div>` : '';
  const affectBlock = (() => {
    const ac = av.affect_congruence || {};
    if (!(ac.available && ac.applicable)) return '';
    const acTone = ac.verdict === 'suspicious' ? 'ai' : (ac.verdict === 'natural' ? 'real' : 'neutral');
    const acComponentsHtml = (ac.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 失配倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
    }).join('');
    const acMetricsHtml = (ac.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const acForReal = (ac.explanations?.for_real || []).slice(0, 2);
    return `
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('visual', 16)} 神态—歌声情绪一致性：神态笑意/紧绷与歌声低沉/明亮是否对得上 <span class="chip ${acTone}" style="margin-left:8px">${esc(ac.label || '')} · ${Number(ac.score || 0).toFixed(0)}/100</span></h3>
      <p class="extra-note" style="margin-top:4px">${esc(ac.headline || '')}。用 MediaPipe 表情 blendshape（嘴角上扬/下撇、降眉）与嘴角几何高度判断是否有持续笑意或紧绷神态，用音区（音高高低）+ 音色明暗（谱质心）构造「声学情绪代理」V；同时检查控制张口度后嘴角笑意变化与歌声走向是否同向。只作旁证，不改 AV 五分量与综合分；不是情绪识别或读心术，营业微笑、反讽演绎、滤镜、遮挡与 15 fps 抽帧都会造成失配或漏检。</p>
      <div class="pv-components">${acComponentsHtml}</div>
      <section class="pv-metrics-grid" style="margin-top:10px">${acMetricsHtml}</section>
      ${reasonList((ac.explanations?.for_ai || []).slice(0, 3), '神态与歌声情绪未达到失配阈值；这不等于证明神态一定由声音自然带动。')}
      ${acForReal.length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${acForReal.map((x) => esc(x.title || '')).join('；')}</p>` : ''}
      <div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 神态—歌声情绪一致性的局限</h3><ul>${(ac.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>
    </div>`;
  })();
  const oralBlock = (() => {
    const os = av.oral_state || {};
    if (!(os.available && os.applicable)) return '';
    const osTone = os.verdict === 'suspicious' ? 'ai' : (os.verdict === 'natural' ? 'real' : 'neutral');
    const osComponentsHtml = (os.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 失配倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
    }).join('');
    const osMetricsHtml = (os.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const osForReal = (os.explanations?.for_real || []).slice(0, 2);
    const osEvents = (os.events || []).slice(0, 8);
    const pctOrDash = (v) => (v == null || !isFinite(Number(v)) ? '—' : `${(Number(v) * 100).toFixed(0)}%`);
    const osEventRows = osEvents.map((e) => `<tr><td>${e.kind === 'cavity_blocked' ? '<span class="chip ai_soft" style="padding:1px 6px;font-size:10.5px">张口但空腔不足</span>' : '嘴几乎未张'}</td><td>${Number(e.start || 0).toFixed(2)}–${Number(e.end || 0).toFixed(2)} s</td><td>${Number(e.duration || 0).toFixed(2)} s</td><td>${e.mean_db ?? '—'} dB</td><td>${e.mean_centroid_hz ?? '—'} Hz</td><td>MIDI ${e.mean_midi ?? '—'}</td><td>${e.mean_gap ?? '—'}</td><td>${e.mean_jaw_open ?? '—'}</td><td>${e.kind === 'cavity_blocked' ? `${pctOrDash(e.mean_cavity_ratio)} / ${pctOrDash(e.mean_tissue_ratio)}` : '—'}</td></tr>`).join('');
    return `
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('visual', 16)} 口腔状态—发声开口一致性：洪亮/高亮/高音时内口腔是否打开（含张口时可见空腔） <span class="chip ${osTone}" style="margin-left:8px">${esc(os.label || '')} · ${Number(os.score || 0).toFixed(0)}/100</span></h3>
      <p class="extra-note" style="margin-top:4px">${esc(os.headline || '')}。v1.13 在原有「内唇轮廓面积 iaper + 内唇间距/眼距 + jawOpen」可见开口度之外，进一步检查<b>嘴唇已经明显张开时，内唇轮廓里到底有没有应有的暗色口腔空腔</b>：用同帧脸颊肤色亮度归一化，统计内唇区域暗腔像素（相对亮度 &lt;0.45）与亮色组织像素（≥0.55，如舌体、牙齿、唇缘）。高需求帧（响度 45% + 明亮度 30% + 音高 25% 的前 30%）中，如果嘴唇已张开（内唇间距 ≥0.085 眼距且内唇面积 ≥0.012）却几乎看不到暗腔、被亮色组织填满，同时仍发出洪亮/明亮/偏高声音，即提示「唇开而有效口腔空腔不足」（如舌体拱起/后缩堵住大部分内口腔、挤嗓子，或口型与音轨不同源）。启用像素空腔时权重为开口响应 35% + 需求耦合 20% + 张口空腔 45%；嘴几乎不张时回退 60% / 40%。MediaPipe 478 点不含舌头关键点，本模块只用前侧可见像素近似，不是直接看见舌头或构音诊断；手持麦/手指遮挡、牙齿、红唇、美颜滤镜、暗光/过曝、侧脸与 15 fps 抽帧都可能造成偏差，须回放对应证据切片核对。只作旁证，不改 AV 五分量与综合分。</p>
      <div class="pv-components">${osComponentsHtml}</div>
      <section class="pv-metrics-grid" style="margin-top:10px">${osMetricsHtml}</section>
      ${osEventRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>类型</th><th>可疑区间</th><th>持续</th><th>人声中位</th><th>谱质心中位</th><th>音高中位</th><th>内唇间距</th><th>jawOpen 中位</th><th>可见暗腔 / 组织填充</th></tr></thead><tbody>${osEventRows}</tbody></table></div><p class="extra-note">上表为达到最小持续时长（≥0.20 s）的高需求事件：嘴几乎未张（闭合失配），或已经张口但可见暗腔 &lt;15%、亮色组织 ≥55%（张口空腔不足）。完整可疑时间段与对应证据切片见下方分项证据。</p>` : ''}
      ${reasonList((os.explanations?.for_ai || []).slice(0, 3), '洪亮/高亮发声时未检出口腔开口与发声需求持续不匹配；这不等于证明口腔状态一定自然。')}
      ${osForReal.length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${osForReal.map((x) => esc(x.title || '')).join('；')}</p>` : ''}
      <div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 口腔状态—发声开口一致性的局限</h3><ul>${(os.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>
    </div>`;
  })();
  const prepBlock = (() => {
    const pp = av.preparation || {};
    if (!(pp.available && pp.applicable)) return '';
    const ppTone = pp.verdict === 'suspicious' || pp.verdict === 'weak' ? 'ai' : (pp.verdict === 'natural' ? 'real' : 'neutral');
    const ppComponentsHtml = (pp.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 预备不足倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
    }).join('');
    const ppMetricsHtml = (pp.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const ppEvents = (pp.events || []).slice(0, 12);
    const ppRows = ppEvents.map((e) => {
      const isPitch = e.kind === 'pitch_leap';
      const kindTxt = isPitch
        ? `音高跃迁 +${Number(e.pitch_delta_st || 0).toFixed(1)} 半音`
        : (e.formant === 'F1' ? `元音开口 F1 ${Number(e.formant_delta_hz || 0) >= 0 ? '+' : ''}${Number(e.formant_delta_hz || 0).toFixed(0)} Hz` : `圆唇/展唇 F2 ${Number(e.formant_delta_hz || 0) >= 0 ? '+' : ''}${Number(e.formant_delta_hz || 0).toFixed(0)} Hz`);
      const range = Array.isArray(e.time_range) && e.time_range.length === 2 ? `${Number(e.time_range[0]).toFixed(2)}–${Number(e.time_range[1]).toFixed(2)} s` : '—';
      const lead = e.lead_ms == null ? '未在目标前越线' : `${Number(e.lead_ms)} ms`;
      const ratio = e.prep_ratio == null ? '—' : `${(Number(e.prep_ratio) * 100).toFixed(0)}%`;
      const gain = e.target_gain_z == null ? '—' : `${Number(e.target_gain_z) >= 0 ? '+' : ''}${Number(e.target_gain_z).toFixed(2)}`;
      return `<tr><td>${esc(kindTxt)}</td><td>${Number(e.onset || 0).toFixed(2)} s<br><small>切片 ${range}</small></td><td><span class="chip ${e.passed ? 'real' : 'ai_soft'}" style="padding:1px 6px;font-size:10.5px">${e.passed ? '已提前起势' : '未提前'}</span></td><td>${gain}</td><td>${ratio}</td><td>${lead}</td></tr>`;
    }).join('');
    const ppForReal = (pp.explanations?.for_real || []).slice(0, 2);
    return `
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('visual', 16)} 预备动作—协同发音：快速音高/元音转换前，口颌与唇形是否提前准备 <span class="chip ${ppTone}" style="margin-left:8px">${esc(pp.label || '')} · ${Number(pp.score || 0).toFixed(0)}/100</span></h3>
      <p class="extra-note" style="margin-top:4px">${esc(pp.headline || '')}。v1.16 按「为后面的音做准备」设计：真人唱高音或转元音时，运动系统会提前几十到几百毫秒把下颌/口型打开、把唇形调成下一个元音需要的圆/展形状（协同发音）；如果声音里已经有明确的音高跃升或 F1/F2 元音转换，画面里却要等目标音响起来之后口型才跟上，就提示口型可能只是「跟着当前声音/节拍反应」，与音轨不是同一套发声计划。只作旁证、不改 AV 五分量与综合分；MediaPipe 478 点不含舌头关键点，<b>不能识别翘舌音/平舌音或直接看见舌尖</b>，只能看可见口颌开合与唇宽；不会唱歌的真人初学、轻声/假声/闭口音与遮挡也可能缺少预备，须回放切片人工核对。</p>
      <div class="pv-components">${ppComponentsHtml}</div>
      <section class="pv-metrics-grid" style="margin-top:10px">${ppMetricsHtml}</section>
      ${ppRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>声学目标事件</th><th>声学目标时刻 / 对应切片</th><th>预备判定</th><th>目标后可见变化 z</th><th>目标前完成幅度</th><th>首次越线提前量</th></tr></thead><tbody>${ppRows}</tbody></table></div><p class="extra-note">「提前起势」= 目标前已完成至少 20% 的可见目标变化幅度，且首次越过 25% 目标变化的时间早于声学目标 ≥1 帧（15 fps 约 67 ms）。表中只列目标后可见动作足够明显的可评估事件；完整时间范围与对应证据切片见下方分项证据。</p>` : ''}
      ${reasonList((pp.explanations?.for_ai || []).slice(0, 3), '未检出足够持续的目标特异性预备不足；这不等于证明口型一定由声音自然驱动。')}
      ${ppForReal.length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${ppForReal.map((x) => esc(x.title || '')).join('；')}</p>` : ''}
      <div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 预备动作—协同发音的局限</h3><ul>${(pp.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>
    </div>`;
  })();
  const techniqueBlock = (() => {
    const ts = av.technique_state || {};
    if (!(ts.available && ts.applicable)) return '';
    const tsTone = (ts.verdict === 'suspicious' || ts.verdict === 'weak') ? 'ai' : (ts.verdict === 'natural' ? 'real' : 'neutral');
    const tsComponentsHtml = (ts.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 失配倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
    }).join('');
    const tsMetricsHtml = (ts.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const tsEvents = (ts.events || []).slice(0, 12);
    const tsRows = tsEvents.map((e) => {
      const isVib = e.kind === 'vibrato_low_motion';
      const a = Number(e.start || 0), b = Number(e.end || 0);
      const href = r.job_id ? `/api/jobs/${encodeURIComponent(r.job_id)}/evidence-clip?kind=video&start=${a.toFixed(1)}&end=${b.toFixed(1)}` : '';
      const readout = isVib
        ? `颤音 ${Number(e.rate_hz || 0).toFixed(1)} Hz · 深度 ${Number(e.depth_st || 0).toFixed(2)} 半音 · 可见微动/基线 ${Number(e.visual_tremor_ratio || 0).toFixed(2)} · 残留 RMS ${Number(e.visual_tremor_rms || 0).toFixed(2)} z`
        : `音高中位 MIDI ${Number(e.mean_midi || 0).toFixed(1)} · ${Number(e.mean_db || 0).toFixed(1)} dB（第 ${Number(e.db_percentile || 0).toFixed(0)} 百分位）· 质心 ${Number(e.mean_centroid_hz || 0).toFixed(0)} Hz · 口颌变化 ${Number(e.mouth_delta || 0) >= 0 ? '+' : ''}${Number(e.mouth_delta || 0).toFixed(2)} z · 面部吃力变化 ${Number(e.strain_delta || 0) >= 0 ? '+' : ''}${Number(e.strain_delta || 0).toFixed(2)} z`;
      return `<tr><td><span class="chip ${e.passed ? 'real' : 'ai_soft'}" style="padding:1px 6px;font-size:10.5px">${isVib ? (e.passed ? '可见微抖' : '强颤音少微抖') : (e.passed ? '有吃力反应' : '高音少反应')}</span></td><td>${a.toFixed(2)}–${b.toFixed(2)} s<br><small>${href ? `<a href="${href}" target="_blank" rel="noopener">切片 ${a.toFixed(1)}–${b.toFixed(1)} s ↗</a>` : '—'}</small></td><td>${esc(readout)}</td></tr>`;
    }).join('');
    const tsForReal = (ts.explanations?.for_real || []).slice(0, 2);
    return `
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('visual', 16)} 技巧—口颌状态：强颤音时口唇/下颌是否微抖，高音用力时是否显得吃力 <span class="chip ${tsTone}" style="margin-left:8px">${esc(ts.label || '')} · ${Number(ts.score || 0).toFixed(0)}/100</span></h3>
      <p class="extra-note" style="margin-top:4px">${esc(ts.headline || '')}。v1.21 按「不同唱歌技巧会留下不同的口颌/面部状态」设计：① 音频检出 4–8 Hz 强颤音段时，口唇与下颌通常会有同频可见微抖；② 高音区且响度/明亮度偏高的持续段，真人常需张口、下颌打开或出现皱眉/挤眼/面中部收紧等吃力反应。MediaPipe 478 点<b>看不到喉部与声带</b>，本模块只用口唇/下颌可见微抖与面部吃力作代理；强颤音也可由喉部主导、闭口音、假声/弱唱、面无表情、遮挡、15 fps 抽帧与美颜磨皮都会漏检。只作旁证，不改 AV 五分量与综合分。</p>
      <div class="pv-components">${tsComponentsHtml}</div>
      <section class="pv-metrics-grid" style="margin-top:10px">${tsMetricsHtml}</section>
      ${tsRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>技巧段类型</th><th>时间范围 / 对应切片</th><th>关键读数</th></tr></thead><tbody>${tsRows}</tbody></table></div><p class="extra-note">上表列出可评估的强颤音段与高音用力段；每行均带证据切片链接，点击可回放对应画面核对口唇/下颌是否在抖、高音时口颌与眉眼是否参与。</p>` : ''}
      ${reasonList((ts.explanations?.for_ai || []).slice(0, 3), '颤音段可见微抖与高音吃力反应未达到明显失配阈值；这不等于证明一定是自然演唱。')}
      ${tsForReal.length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${tsForReal.map((x) => esc(x.title || '')).join('；')}</p>` : ''}
      <div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 技巧—口颌状态的局限</h3><ul>${(ts.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>
    </div>`;
  })();
  const consonantBlock = (() => {
    const cs = av.consonant_posture || {};
    if (!(cs.available && cs.applicable)) return '';
    const csTone = (cs.verdict === 'suspicious' || cs.verdict === 'weak') ? 'ai' : (cs.verdict === 'natural' ? 'real' : 'neutral');
    const csComponentsHtml = (cs.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 失配倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
    }).join('');
    const csMetricsHtml = (cs.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const csEvents = (cs.events || []).slice(0, 12);
    const csNum = (v, d = 2, suffix = '') => (v == null || !isFinite(Number(v)) ? '—' : `${Number(v).toFixed(d)}${suffix}`);
    const csPct = (v) => (v == null || !isFinite(Number(v)) ? '—' : `${(Number(v) * 100).toFixed(0)}%`);
    const csRows = csEvents.map((e) => {
      const a = Number(e.start || 0), b = Number(e.end || 0);
      const href = r.job_id ? `/api/jobs/${encodeURIComponent(r.job_id)}/evidence-clip?kind=video&start=${a.toFixed(1)}&end=${b.toFixed(1)}` : '';
      const tissueTxt = e.tissue_ratio_mean != null ? ` · 内唇组织 ${csPct(e.tissue_ratio_mean)} / 暗腔 ${csPct(e.cavity_ratio_mean)}` : '';
      const visual = `${e.visual_cue || ''} · 内唇间距 ${csNum(e.gap_min, 3)}（上下文 ${csNum(e.gap_context_median, 3)}）· 唇宽 z ${csNum(e.lipw_z_peak, 2)}（Δ${csNum(e.lipw_delta, 3)}）${tissueTxt}`;
      const audio = e.mismatch
        ? `能量凹陷 ${csNum(e.audio_db_dip, 1, ' dB')} · 起音峰值 z ${csNum(e.audio_onset_peak_z, 2)} · 高频占比 ${csPct(e.audio_hf_ratio_max)}（基线 ${csPct(e.audio_hf_ratio_base)}）· 非浊音 ${csPct(e.audio_unvoiced_frac)} · 谱平坦度Δ ${csNum(e.audio_flat_jump, 3)} · 质心比 ${csNum(e.audio_centroid_ratio, 2)} —— 未见对应辅音标记`
        : `检出辅音标记：${(e.acoustic_markers || []).join('、') || '—'}`;
      return `<tr><td><span class="chip ${e.mismatch ? 'ai_soft' : 'real'}" style="padding:1px 6px;font-size:10.5px">${esc(e.category_label || '')} · ${e.mismatch ? '失配' : '匹配'}</span></td><td>${a.toFixed(2)}–${b.toFixed(2)} s（${Number(e.duration || 0).toFixed(2)} s）<br><small>${href ? `<a href="${href}" target="_blank" rel="noopener">切片 ${a.toFixed(1)}–${b.toFixed(1)} s ↗</a>` : '—'}</small></td><td>${esc(visual)}</td><td>${esc(audio)}</td></tr>`;
    }).join('');
    const csForReal = (cs.explanations?.for_real || []).slice(0, 2);
    return `
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('visual', 16)} 辅音口型—声学失配：齿音/唇音/舌音的发声体态，在音频里是否真的发声 <span class="chip ${csTone}" style="margin-left:8px">${esc(cs.label || '')} · ${Number(cs.score || 0).toFixed(0)}/100</span></h3>
      <p class="extra-note" style="margin-top:4px">${esc(cs.headline || '')}。v1.23 把「画面口型」和「音频里的辅音声学标记」分开测量：① <b>唇音体态</b>——短时闭唇/唇齿接近（如 b/p/m/f），预期音频有短暂能量凹陷、爆破起音或 /f/ 摩擦噪声；② <b>齿音体态</b>——短时展唇窄口、可见时还要求内唇区域偏亮（露齿/组织而非大片暗腔，如 z/c/s/zh/ch/sh），预期音频有 3–8 kHz 高频擦音能量跳升或非浊音噪声；③ <b>舌音可见口型代理</b>——嘴唇中性（不展不圆）短时收窄后回弹（d/t/n/l/r 等的代理），预期音频有能量凹陷/起音/擦音标记。只统计<b>前后约 0.3 s 都在持续演唱</b>的短时动作：若同一时刻音频仍是一段平滑持续的元音，完全没有上述辅音标记，就记为失配并附原视频切片。MediaPipe 478 点<b>没有舌头关键点</b>，不能识别翘舌/平舌或看见舌尖，「舌音」只是中性唇短暂收窄的可见口型代理；15 fps 抽帧、遮挡、侧脸、美颜磨皮、Demucs 分离、降噪/去齿音、展唇元音/微笑、抿唇与刻意对口型/无声默唱都可能造成漏检或误判。只作旁证，不改 AV 五分量与综合分。</p>
      <div class="pv-components">${csComponentsHtml}</div>
      <section class="pv-metrics-grid" style="margin-top:10px">${csMetricsHtml}</section>
      ${csRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>类型 / 判定</th><th>时间范围 / 对应切片</th><th>画面口型体态读数</th><th>同期音频辅音标记</th></tr></thead><tbody>${csRows}</tbody></table></div><p class="extra-note">上表优先列出失配事件（其次按时间列出可评估动作）：每条失配事件的「画面口型读数」与「同期音频读数」并排给出，点击切片可同时核对口型与声音。失配需累计 ≥3 次且 ≥0.30 s 才升级弱疑点，≥5 次、失配率 ≥55% 且 ≥0.50 s 才升级强疑点；时长更长的原视频能积累更充分证据。</p>` : ''}
      ${reasonList((cs.explanations?.for_ai || []).slice(0, 3), '可见辅音口型大多能找到对应辅音声学标记，未达到明显失配阈值；这不等于证明口型一定自然。')}
      ${csForReal.length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${csForReal.map((x) => esc(x.title || '')).join('；')}</p>` : ''}
      <div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 辅音口型—声学失配的局限</h3><ul>${(cs.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>
    </div>`;
  })();
  const breathBlock = (() => {
    const bc = av.breath_capacity || {};
    if (!(bc.available && bc.applicable)) return '';
    const bcTone = (bc.verdict === 'suspicious' || bc.verdict === 'weak') ? 'ai' : (bc.verdict === 'natural' ? 'real' : 'neutral');
    const bcComponentsHtml = (bc.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.name || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 疑点倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail"><b>${esc(c.headline || '')}</b>　${esc(c.detail || '')}</div></div>`;
    }).join('');
    const bcMetricsHtml = (bc.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const bcStatus = {
      no_breath_window: '段前无换气停顿', short_pause: '段前停顿/气口过短',
      short_visual_breath: '画面吸气短促/偏浅', pause_no_visible_breath: '停顿短且未见张口吸气',
      pause_video_unclear: '停顿短且画面气口不可辨', supported_visible_breath: '可见深吸气（有支撑）',
      moderate_visual_breath: '可见中等吸气', unknown_start: '片段开头，无前文',
    };
    const bcNum = (v, d = 2) => (v == null || !isFinite(Number(v)) ? '—' : Number(v).toFixed(d));
    const bKind = isVideo ? 'video' : 'audio';
    const bcEvents = (bc.events || []).slice(0, 14);
    const bcRows = bcEvents.map((e) => {
      const a = Number((e.time_range || [0, 0])[0] || 0), b = Number((e.time_range || [0, 0])[1] || 0);
      const href = r.job_id ? `/api/jobs/${encodeURIComponent(r.job_id)}/evidence-clip?kind=${bKind}&start=${a.toFixed(1)}&end=${b.toFixed(1)}` : '';
      const isMis = e.type === 'visual_gasp_audio_continuous' || e.type === 'audio_breath_no_visual';
      let badge = '连续乐句', tip = '';
      if (e.type === 'long_note') { badge = '持续单音'; tip = `中位 MIDI ${bcNum(e.pitch_median_midi, 1)} · 波动 ${bcNum(e.pitch_range_st, 1)} 半音`; }
      else if (e.type === 'visual_gasp_audio_continuous') { badge = '张口但音频不断'; tip = `峰 ${bcNum(e.peak_exc, 1)}σ · 半宽 ${bcNum(e.half_width_s)} s · 内唇间距 ×${bcNum(e.peak_gap_ratio, 1)} · 音频凹陷仅 ${bcNum(e.audio_db_dip, 1)} dB（所在长音 ${bcNum(e.note_start, 1)}–${bcNum(e.note_end, 1)} s）`; }
      else if (e.type === 'audio_breath_no_visual') { badge = '吸气声但口型闭合'; }
      let supTxt = '';
      if (!isMis) {
        const sup = e.support || {}, vb = sup.video_breath || {};
        supTxt = bcStatus[sup.status] || '—';
        if (sup.pre_gap_s != null) supTxt += ` · 段前停顿 ${bcNum(sup.pre_gap_s)} s`;
        if (sup.support_ratio_audio != null) supTxt += ` · 音频支撑比 ${bcNum(sup.support_ratio_audio, 0)}:1`;
        if (sup.support_ratio_visual != null) supTxt += ` · 画面支撑比 ${bcNum(sup.support_ratio_visual, 0)}:1`;
        if (vb.present) supTxt += ` · 可见吸气半宽 ${bcNum(vb.half_width_s)} s / ${bcNum(vb.peak_exc, 1)}σ`;
        else if (vb.evaluated) supTxt += ' · 未见清晰吸气口型';
        else supTxt += ' · 画面口型不可评估';
      }
      const tone = (e.suspicious || isMis) ? 'ai_soft' : 'neutral';
      return `<tr><td><span class="chip ${tone}" style="padding:1px 6px;font-size:10.5px">${esc(badge)}</span></td><td>${a.toFixed(2)}–${b.toFixed(2)} s（${bcNum(e.duration_s, 1)} s）<br><small>${href ? `<a href="${href}" target="_blank" rel="noopener">切片 ${a.toFixed(1)}–${b.toFixed(1)} s ↗</a>` : '—'}</small></td><td>${esc(e.detail || '')}${tip ? `<br><small>${esc(tip)}</small>` : ''}</td><td>${esc(supTxt || '—')}</td></tr>`;
    }).join('');
    const bcForReal = (bc.explanations?.for_real || []).slice(0, 2);
    return `
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('wave', 16)} 气口—长句长音生理一致性：超长不换气、气口短促能否撑起随后的发声 <span class="chip ${bcTone}" style="margin-left:8px">${esc(bc.label || '')} · ${Number(bc.score || 0).toFixed(0)}/100</span></h3>
      <p class="extra-note" style="margin-top:4px">${esc(bc.headline || '')}。v1.24 从三个角度做联合旁证：① <b>超长连续演唱</b>——连续活跃浊音（可桥接 ≤60 ms 闭口）≥12 s 起疑、≥20 s 明显、≥30 s 极端；<b>持续单音</b>——同一音高（允许常见颤音）≥10 s 起疑、≥16 s 明显、≥24 s 极端；② <b>气口支撑</b>——超长段之前应有可换气停顿，若几乎没有停顿（&lt;0.10 s）、停顿/画面可见吸气过短过浅，或用「连续段时长 ÷ 前气口时长」算出的支撑比明显吃紧，则记为气口支撑可疑；③ <b>画面气口对应</b>——有视频时检查音频吸气噪声是否对应可见张口吸气、持续长音中画面疑似张口吸气而音频毫不中断。只作旁证：不改 AV 五分量、声画置信度与综合 AI 概率；口周张开不是肺活量测量，请回放切片人工核对。</p>
      <div class="pv-components">${bcComponentsHtml}</div>
      <section class="pv-metrics-grid" style="margin-top:10px">${bcMetricsHtml}</section>
      ${bcRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>类型</th><th>时间范围 / 对应切片</th><th>音频/画面读数</th><th>气口与支撑</th></tr></thead><tbody>${bcRows}</tbody></table></div><p class="extra-note">上表按严重度/时长排列超长连续段与气口失配事件；每行都附原视频/音频切片，点击可直接回放核对「气口在哪里、有多短、后面的长音/长句有多长」。仅分析声画前 60 秒；片段开头的超长段因缺少前文不归责于无气口。</p>` : ''}
      ${reasonList((bc.explanations?.for_ai || []).slice(0, 3), '未观察到足够强的超长不换气或气口失配旁证；这不等于证明尾音/气口一定自然。')}
      ${bcForReal.length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${bcForReal.map((x) => esc(x.title || '')).join('；')}</p>` : ''}
      <div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 气口—长句长音生理一致性的局限</h3><ul>${(bc.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>
    </div>`;
  })();
  const micBlock = (() => {
    const mp = av.mic_posture || {};
    if (!(mp.available && mp.applicable)) return '';
    const mpTone = (mp.verdict === 'suspicious' || mp.verdict === 'weak') ? 'ai' : (mp.verdict === 'natural' ? 'real' : 'neutral');
    const mpComponentsHtml = (mp.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.label || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 不一致倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail">${esc(c.detail || '')}</div></div>`;
    }).join('');
    const mpMetricsHtml = (mp.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const mKind = isVideo ? 'video' : 'audio';
    const mpRows = (mp.events || []).slice(0, 14).map((e) => {
      const a = Number(e.start || 0), b = Number(e.end || 0);
      const href = r.job_id ? `/api/jobs/${encodeURIComponent(r.job_id)}/evidence-clip?kind=${mKind}&start=${a.toFixed(1)}&end=${b.toFixed(1)}` : '';
      const isMis = e.type === 'mic_posture_mismatch';
      const badge = isMis ? '持握—近讲不一致' : '持握—近讲一致';
      const tone = isMis ? 'ai_soft' : 'real';
      return `<tr><td><span class="chip ${tone}" style="padding:1px 6px;font-size:10.5px">${badge}</span></td><td>${a.toFixed(2)}–${b.toFixed(2)} s<br><small>${href ? `<a href="${href}" target="_blank" rel="noopener">切片 ${a.toFixed(1)}–${b.toFixed(1)} s ↗</a>` : '—'}</small></td><td>遮挡代理 ${(Number(e.hold_proxy_ratio || 0) * 100).toFixed(0)}% · 近讲支持 ${Number(e.near_field_support || 0).toFixed(0)}/100</td><td>${esc(e.detail || '')}</td></tr>`;
    }).join('');
    const cues = mp.metrics?.manual_cues || [];
    return `
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('mic', 16)} 麦克风类型—持握姿态—近讲声学一致性：拿法对不对，声音像不像正对近讲 <span class="chip ${mpTone}" style="margin-left:8px">${esc(mp.label || '')} · ${Number(mp.score || 0).toFixed(0)}/100</span></h3>
      <p class="extra-note" style="margin-top:4px">${esc(mp.headline || '')}。v1.26 不识别麦克风型号，而是对照「画面像不像手持麦贴嘴遮挡下脸」与「声音有没有近讲特征」：① <b>画面持握/遮挡代理</b>——持续演唱帧中 MediaPipe 478 点下脸/口周缺失（<code>ok=0</code> 或内唇关键点缺失）比例升高，像手持麦/手掌挡在下半脸；② <b>近讲声学支持</b>——人声 80–1200 Hz 相对 3–8 kHz 能量比与高于底噪的余量；像手持近贴却听不出近讲低频提升、声音不靠前不贴耳、可能麦头未正对大振膜或反用，则记为不一致。只有持续遮挡代理足够高才启用，耳麦/领夹麦/远放不适用。软件<b>不识别麦克风型号</b>，须回放切片并对照下方人工持握/指向清单核对（如底座式大振膜电容麦不应像动圈麦一样整只拿起手持、大振膜不应反用、动圈麦近贴时麦头应正对嘴）。只作旁证，不改 AV 五分量与综合分。</p>
      <div class="pv-components">${mpComponentsHtml}</div>
      <section class="pv-metrics-grid" style="margin-top:10px">${mpMetricsHtml}</section>
      ${mpRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>判定</th><th>时间范围 / 对应切片</th><th>读数</th><th>说明</th></tr></thead><tbody>${mpRows}</tbody></table></div>` : ''}
      ${cues.length ? `<div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 人工持握/指向核对清单（软件不识别麦克风型号，请人耳人眼复核）</h3><ul>${cues.map((c) => `<li>${esc(c)}</li>`).join('')}</ul></div>` : ''}
      ${reasonList((mp.explanations?.for_ai || []).slice(0, 3), '未发现成段的手持遮挡代理与近讲声学不足并存；这不等于证明持麦姿态或麦克风正确。')}
      ${(mp.explanations?.for_real || []).length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${(mp.explanations?.for_real || []).map((x) => esc(x.title || '')).join('；')}</p>` : ''}
      <div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 麦克风持握—近讲一致性的局限</h3><ul>${(mp.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>
    </div>`;
  })();
  const highJumpBlock = (() => {
    const hj = av.high_jump_posture || {};
    if (!(hj.available && hj.applicable)) return '';
    const hjTone = (hj.verdict === 'suspicious' || hj.verdict === 'weak') ? 'ai' : (hj.verdict === 'natural' ? 'real' : 'neutral');
    const hjComponentsHtml = (hj.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.label || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 失配倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail">${esc(c.detail || '')}</div></div>`;
    }).join('');
    const hjMetricsHtml = (hj.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const hKind = isVideo ? 'video' : 'audio';
    const kindLabel = (t) => ({ jump: '高跳跃音', fast_run: '快走句/快字', micro_tremor: '持续调制微颤' }[t] || t || '');
    const hjRows = (hj.events || []).slice(0, 16).map((e) => {
      const tr = Array.isArray(e.time_range) ? e.time_range : [e.start || 0, e.end || 0];
      const a = Number(tr[0] || 0), b = Number(tr[1] || 0);
      const href = r.job_id ? `/api/jobs/${encodeURIComponent(r.job_id)}/evidence-clip?kind=${hKind}&start=${a.toFixed(1)}&end=${b.toFixed(1)}` : '';
      const failed = e.verdict === 'failed';
      return `<tr><td><span class="chip ${failed ? 'ai_soft' : 'real'}" style="padding:1px 6px;font-size:10.5px">${esc(kindLabel(e.type))} · ${failed ? '口型响应失败' : '口型响应通过'}</span></td><td>${a.toFixed(2)}–${b.toFixed(2)} s<br><small>${href ? `<a href="${href}" target="_blank" rel="noopener">切片 ${a.toFixed(1)}–${b.toFixed(1)} s ↗</a>` : '—'}</small></td><td>${esc(e.title || '')}</td><td>${esc(e.detail || '')}</td></tr>`;
    }).join('');
    return `
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('wave', 16)} 高跳跃音 / 快字—口型响应速度与微颤：音跳上去时口型跟上了吗 <span class="chip ${hjTone}" style="margin-left:8px">${esc(hj.label || '')} · ${Number(hj.score || 0).toFixed(0)}/100</span></h3>
      <p class="extra-note" style="margin-top:4px">${esc(hj.headline || '')}。v1.26 从音频 100 Hz 音高轨迹找两类高难度瞬间：① <b>高跳跃音</b>——0.28 s 内向上跳 ≥3.5 个半音，检查起跳前 0.40 s 到起跳后 0.45 s 内口颌是否及时（≤0.30 s 达半幅）且幅度足够地张开；② <b>快字/快走句</b>——1.2 s 内 ≥4 次音高切换，检查口颌是否有持续的开口运动；③ <b>持续调制微颤</b>——音频有 4–8 Hz 音高/响度颤音或快走句调制（≥0.55 s）时，画面口颌是否残留同频微颤。高跳跃音/快字阶段口型变化慢、幅度不足或长期平直无微颤，记为口型响应失败并附切片。MediaPipe 478 点只看可见口颌，看不到舌头/声带；闭口音、假声/轻声高音、克制口型、远景、侧脸、遮挡、美颜磨皮与整体音画偏移都会影响结果。只作旁证，不改 AV 五分量与综合分。</p>
      <div class="pv-components">${hjComponentsHtml}</div>
      <section class="pv-metrics-grid" style="margin-top:10px">${hjMetricsHtml}</section>
      ${hjRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>类型 / 判定</th><th>时间范围 / 对应切片</th><th>摘要</th><th>读数与说明</th></tr></thead><tbody>${hjRows}</tbody></table></div>` : ''}
      ${reasonList((hj.explanations?.for_ai || []).slice(0, 3), '可评估的高跳跃音/快字事件中，口颌响应大多及时且幅度足够；这不等于证明所有高音/快字口型自然。')}
      ${(hj.explanations?.for_real || []).length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${(hj.explanations?.for_real || []).map((x) => esc(x.title || '')).join('；')}</p>` : ''}
      <div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 高跳跃音/快字口型响应的局限</h3><ul>${(hj.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>
    </div>`;
  })();
  const stageBlock = (() => {
    const se = av.stage_effort || {};
    if (!(se.available && se.applicable)) return '';
    const seTone = (se.verdict === 'suspicious' || se.verdict === 'weak') ? 'ai' : (se.verdict === 'natural' ? 'real' : 'neutral');
    const seComponentsHtml = (se.components || []).map((c) => {
      const scv = clamp(Number(c.score || 0), 0, 100);
      return `<div class="pv-comp"><div class="pv-comp-top"><b>${esc(c.label || c.key || '')}<small style="font-weight:400;color:var(--muted)"> · 权重 ${(Number(c.weight || 0) * 100).toFixed(0)}%</small></b><span>${scv.toFixed(0)}<small> / 100 失配倾向</small></span></div><div class="pv-comp-bar"><i style="width:${scv}%"></i><em class="pv-mid" title="50 = 中性"></em></div><div class="pv-comp-detail">${esc(c.detail || '')}</div></div>`;
    }).join('');
    const seMetricsHtml = (se.metrics_cards || []).map((m) => `<div class="pv-metric"><span>${esc(m.label || '')}</span><b>${esc(m.value || '—')}</b><small>${esc(m.hint || '')}</small></div>`).join('');
    const kindSE = isVideo ? 'video' : 'audio';
    const seNum = (v, d = 2, prefix = '') => (v == null || !isFinite(Number(v)) ? '—' : `${Number(v) >= 0 && prefix === '+' ? '+' : ''}${Number(v).toFixed(d)}${prefix === '+' ? '' : prefix}`);
    const seRows = (se.events || []).slice(0, 18).map((e) => {
      const tr = Array.isArray(e.time_range) ? e.time_range : [e.start || 0, e.end || 0];
      const a = Number(tr[0] || 0), b = Number(tr[1] || 0);
      const href = r.job_id ? `/api/jobs/${encodeURIComponent(r.job_id)}/evidence-clip?kind=${kindSE}&start=${a.toFixed(1)}&end=${b.toFixed(1)}` : '';
      const et = e.type || '';
      let badge = '', tone = e.suspicious ? 'ai_soft' : 'neutral', readout = '';
      if (et === 'motion_breath_mismatch') {
        badge = `大幅动作×气息超稳${e.strong ? ' · 强' : ''}`;
        readout = `动作强度 ${Number(e.motion_intensity || 0).toFixed(0)}/100 · 气息/音高稳定度 ${Number(e.vocal_stability || 0).toFixed(0)}/100 · 音高慢漂移 SD ${seNum(e.pitch_drift_st, 3)} 半音 · 响度慢漂移 SD ${seNum(e.db_drift_db, 3)} dB · 平移速度 P75 ${seNum(e.speed_p75, 3)}/s · 摆幅 P90 ${seNum(e.sway_p90, 3)} · 倾角 ${seNum(e.tilt_range, 2)} rad · 尺度 ${seNum(e.zoom_range, 3)}`;
      } else if (et === 'high_demand_motion_nonretraction') {
        badge = e.suspicious ? '高难段动作不收敛' : '高难段动作记录';
        readout = `高难/高音段动作 ${Number(e.motion_intensity || 0).toFixed(0)}/100 vs 常规段 ${Number(e.baseline_motion || 0).toFixed(0)}/100 —— 正常歌手常在高难段收住动作给气息让路`;
      } else {
        badge = `${e.classification_label || e.title || '高音区表情'}${e.suspicious ? '' : ' · 参考'}`;
        readout = `相对个人常规演唱基线 z：闭眼/眼裂 ${seNum(e.z_eye_close, 2, '+')} · 挤眼 ${seNum(e.z_eye_squint, 2, '+')} · 面颊上提 ${seNum(e.z_cheek, 2, '+')} · 皱眉 ${seNum(e.z_brow_down, 2, '+')} · 下颌打开 ${seNum(e.z_jaw, 2, '+')} → 眉眼吃力综合 ${seNum(e.z_eye_effort, 2, '+')} z（峰值 MIDI ${seNum(e.peak_midi, 1)}）`;
      }
      return `<tr><td><span class="chip ${tone}" style="padding:1px 6px;font-size:10.5px">${esc(badge)}</span></td><td>${a.toFixed(2)}–${b.toFixed(2)} s<br><small>${href ? `<a href="${href}" target="_blank" rel="noopener">切片 ${a.toFixed(1)}–${b.toFixed(1)} s ↗</a>` : '—'}</small></td><td>${esc(readout)}</td><td>${esc(e.detail || '')}</td></tr>`;
    }).join('');
    const seForReal = (se.explanations?.for_real || []).slice(0, 2);
    return `
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('wave', 16)} 舞台动作—气息稳定性与高音表情：动作浮夸大幅、气息却一点不乱；飙高音时眉眼有没有真的参与 <span class="chip ${seTone}" style="margin-left:8px">${esc(se.label || '')} · ${Number(se.score || 0).toFixed(0)}/100</span></h3>
      <p class="extra-note" style="margin-top:4px">${esc(se.headline || '')}v1.27 从三个角度做可解释旁证：① <b>大幅动作 × 气息异常稳定</b>——把头部平移速度/摆幅、倾角与脸宽尺度合成运动强度（2.4 s 窗，0–100），把去掉换音过渡后经 0.35–0.90 s 平滑的音高慢漂移与响度慢漂移合成气息稳定度；动作强度 ≥56 且稳定度 ≥72 记可疑窗。真人边大幅舞动边唱时，气息、音高与响度通常会有可见起伏；<b>动作浮夸多动、气息却稳如钉住</b>，疑为只装动作不对气息负责。② <b>高难段动作不收敛</b>——按本曲相对音高（≥P70 且高于中位 ≥2 半音）自动找高难/高音段，比较其与常规段的动作强度；正常歌手会主动收住动作、给气息让路，高难段不降反增或维持大幅记疑点。③ <b>高音区眉眼—面颊协同</b>——相对个人常规演唱基线，看闭眼/眼裂变小、挤眼、面颊上提、皱眉、下颌打开的多通道 z 变化；真人吃力高音/高位头声常闭眼并带动眼周与面颊一起用力，假唱只是装样子：平脸无表情、只有嘴张而眉眼不参与，或只皱眉而眼周不协同。MediaPipe 478 点<b>看不到肩部/全身舞蹈，也看不到眼球微动或真正面部肌肉</b>，头动仅是上半身/镜头动作代理；摄像头晃动、裁切、变焦、训练有素的歌手/舞者、无线耳返、强压缩/修音、美颜磨皮与关键点退化都会干扰；表情通道退化时不评分。只作旁证，不改 AV 五分量、声画置信度与综合 AI 概率，必须回放切片人工核对。</p>
      <div class="pv-components">${seComponentsHtml}</div>
      <section class="pv-metrics-grid" style="margin-top:10px">${seMetricsHtml}</section>
      ${seRows ? `<div class="seg-table-wrap" style="margin-top:10px"><table class="mini-table"><thead><tr><th>类型 / 判定</th><th>时间范围 / 对应切片</th><th>关键读数（动作 vs 气息 / 表情 z）</th><th>说明</th></tr></thead><tbody>${seRows}</tbody></table></div><p class="extra-note">上表优先列出强疑点与可疑事件（参考行也保留用于核对）：每条均带原视频切片，点击可回放核对动作幅度、同期气息/音高起伏与高音区闭眼/皱眉/面颊状态。时长更长、动作更多的高难片段能积累更充分的证据；单条窗或单个表情不单独定性。</p>` : ''}
      ${reasonList((se.explanations?.for_ai || []).slice(0, 3), '未发现成段的「大幅动作×气息超稳」、高难段动作不收敛或高音区眉眼持续缺协同；这不等于证明动作与气息一定同源。')}
      ${seForReal.length ? `<p class="extra-note" style="margin-top:8px"><b>同向/自然线索：</b>${seForReal.map((x) => esc(x.title || '')).join('；')}</p>` : ''}
      <div class="limits-panel" style="margin-top:10px"><h3>${icon('alert', 16)} 舞台动作—气息稳定性与高音表情的局限</h3><ul>${(se.explanations?.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>
    </div>`;
  })();
  const avBlock = (av && av.available) ? (av.applicable ? `
    <div class="section-head"><div><div class="eyebrow">AUDIO-VISUAL CONSISTENCY · CROSS-MODAL</div><h2>声画跨模态一致性：是声音牵动表情，还是表情表演声音</h2><p>对画面中能稳定检出的人脸做 MediaPipe 478 点逐帧追踪（15 fps），再看它是否与声音同步：音节能量 ↔ 口型开合、元音 F1 ↔ 开口度、眉眼/唇形 ↔ 音高与音色、神态笑意/紧绷 ↔ 歌声低沉/明亮；并检查表情是否系统性提前于声音、呼吸气口与现场动态。实时输出声画不一致指数与分项证据。</p></div><div class="sh-side"><span class="chip ${avTone}">${esc(av.label || '')}</span></div></div>
    <section class="pv-hero panel">
      <div class="pv-hero-grid">
        <div class="pv-score tone-${avTone}">
          <div class="pv-score-k">声画不一致指数</div>
          <div class="pv-score-big"><b>${Number(av.score || 0).toFixed(0)}</b><small>/ 100</small></div>
          <div class="pv-score-sub">置信度 ${Number(av.confidence?.score || 0).toFixed(0)} / 100（${esc(av.confidence?.label || '—')}）</div>
          <div class="pv-tags"><span class="chip">${av.metrics?.audio_source === 'vocals' ? '声学基于分离人声轨' : '声学基于原始混音'}</span><span class="chip">${Number(avQuality.analyzed_seconds || 0).toFixed(1)} s</span><span class="chip">人脸 ${Number(avQuality.face_frames || 0)}/${Number(avQuality.sampled_frames || 0)} 帧 · ${(Number(avQuality.face_coverage || 0) * 100).toFixed(0)}%</span></div>
        </div>
        <div>
          <div class="dim-headline">${esc(av.headline || '')}</div>
          <p class="dim-summary">${esc(av.summary || '')}</p>
          <p class="extra-note" style="margin:8px 0 10px">${avFusionLine}</p>
          <div class="pv-components">${avComponentsHtml}</div>
        </div>
      </div>
    </section>
    <section class="pv-metrics-grid">${avMetricsHtml}</section>
    ${expressionDynBlock}
    ${prosodyExprBlock}
    ${affectBlock}
    ${oralBlock}
    ${prepBlock}
    ${techniqueBlock}
    ${consonantBlock}
    ${breathBlock}
    ${micBlock}
    ${highJumpBlock}
    ${stageBlock}
    ${av.plot_url ? `<section class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('visual', 16)} 声画对齐曲线：口型/元音/表情 vs 声音</h3><img class="contact-img" src="${av.plot_url}?t=${Date.now()}" alt="声画一致性三联图"><p class="extra-note">上：口型开合（标准化）与人声能量包络；中：浊音帧第一共振峰 F1 与口型开合的散点及线性趋势；下：基频 F0（MIDI）与眉眼闭合/抬眉动作。三张图均由本次视频逐帧计算，不是示意图。</p></section>` : ''}
    <div class="evidence-grid" style="margin-top:14px">
      <div class="panel ev-col ai"><div class="ev-col-head"><div class="badge">${icon('alert', 16)}</div><h3>支持「声画不一致 / 疑似对口型或配音」的旁证</h3><span>${avReasonsFor.length} 条</span></div>${reasonList(avReasonsFor, '本次没有观察到足够强的声画脱节旁证。')}</div>
      <div class="panel ev-col real"><div class="ev-col-head"><div class="badge">${icon('shield', 16)}</div><h3>支持「声音驱动口型与表情」的反证</h3><span>${avReasonsAgainst.length} 条</span></div>${reasonList(avReasonsAgainst, '本次没有观察到明确的声画耦合证据。')}</div>
    </div>
    <div class="panel panel-pad reveal" style="margin-top:14px"><h3>${icon('wave', 16)} 呼吸气口与现场旁证（仅描述，不计分）</h3>
      <p class="extra-note" style="margin-top:0">检出 ${Number(av.breath?.count || 0)} 次疑似气口（${Number(av.breath?.per_min || 0).toFixed(1)} 次/分钟）。${esc(av.breath?.note || '')}</p>
      ${avBreathRows ? `<div class="seg-table-wrap"><table class="mini-table"><thead><tr><th>#</th><th>时间</th><th>持续</th><th>平均能量</th><th>谱平坦度</th><th>谱质心</th></tr></thead><tbody>${avBreathRows}</tbody></table></div>` : `<div class="reason-empty">未检出满足条件的气口事件。</div>`}
      <p class="extra-note">噪声底 ${av.metrics?.rms_noise_floor_db ?? '—'} dB · 人声动态范围 ${av.metrics?.rms_dynamic_range_db ?? '—'} dB · 浊音占比 ${((Number(av.metrics?.voiced_ratio || 0)) * 100).toFixed(0)}% · 头部相对速度中位 ${Number(av.metrics?.head_motion_rel || 0).toFixed(3)}/s · 口型动作能量 ${Number(av.metrics?.mouth_motion_energy || 0).toFixed(4)} vs 上半脸 ${Number(av.metrics?.upper_motion_energy || 0).toFixed(4)}。现场噪声、动作幅度与镜头运动只作描述，不单独加减分。</p>
    </div>
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 声画一致性的局限与复核建议</h3><ul>${(avEx.caveats || []).map((x) => `<li>${esc(x)}</li>`).join('') || '<li>无额外限制。</li>'}</ul></div>` : `
    <div class="section-head"><div><div class="eyebrow">AUDIO-VISUAL CONSISTENCY · NOT APPLICABLE</div><h2>声画跨模态一致性：本片段不适用</h2><p>${esc(av.summary || av.reason || '')}</p></div><div class="sh-side"><span class="chip neutral">${esc(av.label || '不适用')}</span></div></div>
    <div class="panel panel-pad reveal"><div class="dim-headline">${esc(av.headline || '')}</div>
      <p class="dim-summary" style="margin-top:8px">${esc(av.summary || '')}</p>
      <p class="extra-note">抽帧 ${Number(avQuality.probe_frames || avQuality.sampled_frames || 0)} 帧 · 检出人脸帧 ${Number(avQuality.face_frames || 0)} · 人脸覆盖率 ${(Number(avQuality.face_coverage || 0) * 100).toFixed(0)}% · 人脸宽度中位 ${avQuality.face_width_px_median ?? '—'} px。本片段未参与综合评分，不会因为“没有脸”而加减分；若视频中确实有可见人脸（非歌词/UI 录屏），请上传未裁剪的原始视频重试。</p>
    </div>`) : '';

  // 内容提示（歌曲/视频/无口型鉴定）
  const chips = [];
  if (content.content_type === 'song') chips.push(`<span class="chip neutral">${icon('music', 12)} 歌曲 / 演唱</span>`);
  if (content.used_vocals) chips.push(`<span class="chip cyan">已分离人声轨</span>`);
  if (noVoice) chips.push(`<span class="chip neutral">纯音乐 / 非人声</span>`);
  if (isVideo) chips.push(vis.verdict === 'no_face' ? `<span class="chip neutral">视频 · 无可见人脸，仅检测声音</span>` : `<span class="chip blue">视频 · 音轨 + 逐帧画面</span>`);
  if (pitch.available) chips.push(`<span class="chip ${pTone}">修音 ${pScore == null ? '—' : pScore.toFixed(0)} / 100 · ${esc(pitch.label || '')}</span>`);
  if (ph.available && ph.applicable) chips.push(`<span class="chip ${phTone}">生理约束 ${Number(ph.score || 0).toFixed(0)} / 100 · ${esc(ph.label || '')}</span>`);
  if (ar.available && ar.applicable) chips.push(`<span class="chip ${arTone}">咬字动力学 ${Number(ar.score || 0).toFixed(0)} / 100 · ${esc(ar.label || '')}</span>`);
  if (env.available && env.applicable) chips.push(`<span class="chip ${envTone}">环境痕迹 ${Number(env.score || 0).toFixed(0)} / 100 · ${esc(env.label || '')}</span>`);
  if (pros.available && pros.applicable) chips.push(`<span class="chip ${prosTone}">语气共鸣 ${Number(pros.score || 0).toFixed(0)} / 100 · ${esc(pros.label || '')}</span>`);
  if (mvAvail) chips.push(`<span class="chip ${mvTone}">多声源 ${Number(mv.score || 0).toFixed(0)} / 100 · ${esc(mv.label || '')}</span>`);
  if (r.speech_song?.available && r.speech_song?.applicable) chips.push(`<span class="chip ${(r.speech_song.verdict === 'suspicious' || r.speech_song.verdict === 'weak') ? 'ai' : (r.speech_song.verdict === 'natural' ? 'real' : 'neutral')}">唱—说差异 ${Number(r.speech_song.score || 0).toFixed(0)} / 100 · ${esc(r.speech_song.label || '')}</span>`);
  if (r.accent_tone?.available && r.accent_tone?.applicable) chips.push(`<span class="chip ${(r.accent_tone.verdict === 'suspicious' || r.accent_tone.verdict === 'weak') ? 'ai' : (r.accent_tone.verdict === 'natural' ? 'real' : 'neutral')}">口音语气拟态 ${Number(r.accent_tone.score || 0).toFixed(0)} / 100 · ${esc(r.accent_tone.label || '')}</span>`);
  if (r.mechanical_feel?.available && r.mechanical_feel?.applicable) chips.push(`<span class="chip ${(r.mechanical_feel.verdict === 'suspicious' || r.mechanical_feel.verdict === 'weak') ? 'ai' : (r.mechanical_feel.verdict === 'natural' ? 'real' : 'neutral')}">声学机械感 ${Number(r.mechanical_feel.score || 0).toFixed(0)} / 100 · ${esc(r.mechanical_feel.label || '')}</span>`);
  if (vis.available) chips.push(`<span class="chip ${vTone}">画面 AI ${Number(vis.p_ai || 0).toFixed(1)}% · ${esc(vis.label || '')}</span>`);
  if (av.available && av.applicable) chips.push(`<span class="chip ${avTone}">声画一致性 ${Number(av.score || 0).toFixed(0)} / 100 · ${esc(av.label || '')}</span>`);
  if (pe.available && pe.applicable) chips.push(`<span class="chip ${peTone}">语气—表情 ${Number(pe.score || 0).toFixed(0)} / 100 · ${esc(pe.label || '')}</span>`);
  if (av.preparation?.available && av.preparation?.applicable) chips.push(`<span class="chip ${av.preparation.verdict === 'suspicious' || av.preparation.verdict === 'weak' ? 'ai' : (av.preparation.verdict === 'natural' ? 'real' : 'neutral')}">预备动作 ${Number(av.preparation.score || 0).toFixed(0)} / 100 · ${esc(av.preparation.label || '')}</span>`);
  if (av.technique_state?.available && av.technique_state?.applicable) chips.push(`<span class="chip ${av.technique_state.verdict === 'suspicious' || av.technique_state.verdict === 'weak' ? 'ai' : (av.technique_state.verdict === 'natural' ? 'real' : 'neutral')}">技巧—口颌 ${Number(av.technique_state.score || 0).toFixed(0)} / 100 · ${esc(av.technique_state.label || '')}</span>`);
  if (av.consonant_posture?.available && av.consonant_posture?.applicable) chips.push(`<span class="chip ${av.consonant_posture.verdict === 'suspicious' || av.consonant_posture.verdict === 'weak' ? 'ai' : (av.consonant_posture.verdict === 'natural' ? 'real' : 'neutral')}">辅音口型 ${Number(av.consonant_posture.score || 0).toFixed(0)} / 100 · ${esc(av.consonant_posture.label || '')}</span>`);
  if (av.breath_capacity?.available && av.breath_capacity?.applicable) chips.push(`<span class="chip ${av.breath_capacity.verdict === 'suspicious' || av.breath_capacity.verdict === 'weak' ? 'ai' : (av.breath_capacity.verdict === 'natural' ? 'real' : 'neutral')}">气口长音 ${Number(av.breath_capacity.score || 0).toFixed(0)} / 100 · ${esc(av.breath_capacity.label || '')}</span>`);
  if (av.mic_posture?.available && av.mic_posture?.applicable) chips.push(`<span class="chip ${av.mic_posture.verdict === 'suspicious' || av.mic_posture.verdict === 'weak' ? 'ai' : (av.mic_posture.verdict === 'natural' ? 'real' : 'neutral')}">麦克风持握 ${Number(av.mic_posture.score || 0).toFixed(0)} / 100 · ${esc(av.mic_posture.label || '')}</span>`);
  if (av.high_jump_posture?.available && av.high_jump_posture?.applicable) chips.push(`<span class="chip ${av.high_jump_posture.verdict === 'suspicious' || av.high_jump_posture.verdict === 'weak' ? 'ai' : (av.high_jump_posture.verdict === 'natural' ? 'real' : 'neutral')}">高跳/快字口型 ${Number(av.high_jump_posture.score || 0).toFixed(0)} / 100 · ${esc(av.high_jump_posture.label || '')}</span>`);
  if (av.stage_effort?.available && av.stage_effort?.applicable) chips.push(`<span class="chip ${av.stage_effort.verdict === 'suspicious' || av.stage_effort.verdict === 'weak' ? 'ai' : (av.stage_effort.verdict === 'natural' ? 'real' : 'neutral')}">动作—气息/高音表情 ${Number(av.stage_effort.score || 0).toFixed(0)} / 100 · ${esc(av.stage_effort.label || '')}</span>`);
  if (sc.av_adjustment?.applied) chips.push(`<span class="chip ${Number(sc.av_adjustment.delta_pct) >= 0 ? 'ai' : 'real'}">声画调整：整曲校准后 ${Number(sc.p_ai_after_music ?? sc.p_ai_audio_only ?? 0).toFixed(1)}% → ${Number(sc.av_adjustment.p_after_av_pct ?? sc.p_ai ?? 0).toFixed(1)}%</span>`);
  if (sc.consensus_calibration?.applied) chips.push(`<span class="chip ai">跨源强一致校准：${Number(sc.consensus_calibration.before_pct ?? 0).toFixed(1)}% → ${Number(sc.consensus_calibration.after_pct ?? sc.p_ai ?? 0).toFixed(1)}%（证据下限 ${Number(sc.consensus_calibration.floor_pct ?? 0).toFixed(0)}%）</span>`);
  if (sc.partial) chips.push(`<span class="chip ai">检测到局部可疑区间</span>`);
  if (sc.conflict) chips.push(`<span class="chip neutral">模型意见分歧</span>`);
  if (r.sampled_windows) chips.push(`<span class="chip">长音频均匀抽样窗口</span>`);

  const evidenceSection = noVoice ? `
    <div class="panel panel-pad reveal" style="margin-top:16px">
      <div class="dim-headline" style="font-size:17px">${icon('music', 18)} 语音伪造模型对纯音乐/环境声不适用</div>
      <p class="dim-summary" style="margin-top:8px">${esc(ex.summary || '')}</p>
      <p class="dim-summary">下方仍保留元数据、瞬态与声学描述供参考，但不会给出「是否 AI 假唱」的分数。若确认其中有清晰人声，请返回检测台并把内容类型手动切换为「语音 / 说话」或「歌曲 / 演唱」后重新分析。</p>
    </div>` : '';
  const evidenceBlock = `
    <div class="section-head"><div><div class="eyebrow">EVIDENCE</div><h2>${esc(ex.why_title || '为什么？')}</h2><p>每一条都来自本次实际计算：模型分数、逐窗时间轴、声学指标或元数据命中，不是预设话术。</p></div></div>
    ${evidenceSection}
    ${clipGuideHtml}
    <div class="evidence-grid">
      <div class="panel ev-col ai"><div class="ev-col-head"><div class="badge">${icon('alert', 16)}</div><h3>支持「疑似 AI」的证据</h3><span>${reasonsAi.length} 条</span></div>${reasonList(reasonsAi, '本次没有足够强的 AI 倾向证据。', 'ai')}</div>
      <div class="panel ev-col real"><div class="ev-col-head"><div class="badge">${icon('shield', 16)}</div><h3>支持「真人 / 自然演唱」的线索（旁证）</h3><span>${reasonsReal.length} 条</span></div>${reasonList(reasonsReal, '本次没有观察到统计型真人侧线索。', 'real')}${reasonsProne.length ? `<div class="tactical-obs-box"><div class="tactical-obs-head"><b>${icon('info', 14)} 易被战术模仿的局部破绽</b><span>${reasonsProne.length} 条观察 · 不计作真唱证据</span></div><p>以下条目只是局部破音、走音、小瑕疵或自然抖动等现象；高级 AI 可以故意演出来，因此不计入真唱反证，也不参与评分。仍保留切片供人工回放核对。</p>${reasonList(reasonsProne, '', 'real')}</div>` : ''}</div>
    </div>
    <div class="limits-panel" style="margin-top:14px"><h3>${icon('alert', 16)} 必须一起读的局限与复核建议</h3><ul>${limits || '<li>无额外限制。</li>'}</ul>
      <div class="formula-box"><b>融合公式</b> · ${esc(ex.formula || '')}<br><b>参与权重（按可用模型自动归一化）</b> · ${esc(weightsStr || '—')}<br><b>概率校准</b> · p(AI)=sigmoid((阈值−bona fide logit)/T)：AASIST4 阈值 −0.8047 / T=1.05；Spectra 阈值 −1.0625 / T=1.10；SOFIA（歌声）直接取 softmax(合成歌曲类)。手工声学维度只作为解释与置信度旁证，不直接抬高或拉低 P(AI)。<br><b>v1.9 跨源强一致校准（仅歌曲）</b> · 旧歌曲融合把 33% 权重给在歌声上域偏移明显的 Spectra、15% 给接近随机的 SOFIA 单分支，并在双视角冲突时 65% 压向被伴奏掩蔽的混音；当多源独立模型同时高置信指向 AI 时，设保守证据下限：<b>强一致 86%</b>（AASIST4 人声 ≥90% 且 ≥90% 窗口过半 + SOFIA ≥45% + AST-Music ≥90%），<b>中高一致 74%</b>（AASIST4 人声 ≥65% 且 ≥65% 窗口过半 + Spectra 人声 ≥50% 且 ≥50% 窗口过半 + SOFIA ≥45% + AST-Music ≥90%）。只抬高被稀释的强一致样本，不重复加 logit、不改未触发样本的融合分。</div>
    </div>`;
  // 决策明细（置信度拆解 / 模型依赖 / 窗口离散度）
  const confParts = conf.parts || null;
  const unc = sc.uncertainty || null;
  const sens = Array.isArray(sc.sensitivity) ? sc.sensitivity : [];
  const sensWorst = sens.length ? sens.reduce((a, b) => (Number(b.p_ai_pct) < Number(a.p_ai_pct) ? b : a), sens[0]) : null;
  const partRow = (label, pts, max = 42) => `<div class="dt-row"><span>${label}</span><b>+${Number(pts).toFixed(1)}</b><i><em style="width:${clamp((Number(pts) / max) * 100, 0, 100)}%"></em></i></div>`;
  const decisionBlock = (!noVoice && (confParts || sens.length || (unc && unc.n_windows))) ? `
    <div class="section-head"><div><div class="eyebrow">DECISION TRACE</div><h2>决策明细：分数怎么算出来、有多稳</h2><p>把置信度、模型依赖与窗口波动拆成可复核的数字；任何一项异常都可以回到对应模型卡或逐窗表核对。</p></div></div>
    <section class="decision-grid">
      ${confParts ? `<div class="panel panel-pad dt-panel">
        <h3>${icon('target', 16)} 置信度拆解：${Number(conf.score ?? 0).toFixed(1)} / 100（${esc(conf.label || '—')}）</h3>
        <div class="dt-rows">
          ${partRow('基础项', confParts.base_pts, 24)}
          ${partRow('方向一致度（权重 42%）', confParts.agreement_pts, 42)}
          ${partRow('判决边际（权重 16%）', confParts.margin_pts, 16)}
          ${partRow('素材质量（权重 18%）', confParts.quality_pts, 18)}
          ${(confParts.penalties || []).map((p) => `<div class="dt-row neg"><span>${esc(p.label)}</span><b>${Number(p.delta).toFixed(1)}</b></div>`).join('')}
          <div class="dt-row total"><span>原始合计 → 裁剪后</span><b>${Number(confParts.unclipped).toFixed(1)} → ${Number(confParts.clipped).toFixed(1)}</b></div>
        </div>
        <p class="dt-note">方向一致度 agree = ${Number(conf.agreement ?? 0).toFixed(3)}：各模型在融合方向上同向证据的均值（不是简单看概率差）。判决边际 = ${Number(conf.margin ?? 0).toFixed(3)}，素材质量 = ${Number(conf.quality ?? 0).toFixed(3)}。置信度衡量「结论有多稳」，与 P(AI) 高低是两件事。</p>
      </div>` : ''}
      ${(sens.length || (unc && unc.n_windows)) ? `<div class="panel panel-pad dt-panel">
        <h3>${icon('layers', 16)} 模型依赖与窗口波动</h3>
        ${sens.length ? `<div class="dt-sub">留一模型敏感度（移除后其余模型按归一化权重重算）</div>
        <div class="dt-rows">
          <div class="dt-row"><span>完整融合（全部模型）</span><b>${Number(sc.p_ai ?? 0).toFixed(1)}%</b></div>
          ${sens.map((s) => `<div class="dt-row"><span>仅去掉 ${esc(s.name)}</span><b>${Number(s.p_ai_pct).toFixed(1)}%</b></div>`).join('')}
        </div>` : ''}
        ${unc && unc.n_windows ? `<div class="dt-sub" style="margin-top:12px">窗口离散度（${unc.n_windows} 个 4.04 s 窗）</div>
        <div class="dt-rows">
          <div class="dt-row"><span>融合 logit 均值</span><b>${unc.mean_logit == null ? '—' : (Number(unc.mean_logit) > 0 ? '+' : '') + Number(unc.mean_logit).toFixed(3)}</b></div>
          <div class="dt-row"><span>窗口间标准差 / 标准误</span><b>${Number(unc.std_logit ?? 0).toFixed(3)} / ${Number(unc.se_logit ?? 0).toFixed(3)}</b></div>
          <div class="dt-row"><span>正态波动带（描述性）</span><b>${Number(unc.band_low_pct ?? 0).toFixed(1)}% – ${Number(unc.band_high_pct ?? 0).toFixed(1)}%</b></div>
        </div>` : ''}
        ${sensWorst && Number(sc.p_ai ?? 0) >= 65 && Number(sensWorst.p_ai_pct) < 50 ? `<p class="dt-note warn">敏感度提示：去掉 ${esc(sensWorst.name)} 后综合概率降至 ${Number(sensWorst.p_ai_pct).toFixed(1)}%，说明当前高 AI 判断主要由其余模型驱动，被去掉的模型单独并不同意；请把它视为「有分歧的强证据」，而非一致结论。</p>` : ''}
        ${unc && unc.n_windows ? `<p class="dt-note">${esc(unc.note || '')}</p>` : ''}
      </div>` : ''}
    </section>` : '';

  const timelineBlock = (!noVoice && timeline.length) ? `
    <div class="section-head"><div><div class="eyebrow">TIMELINE FORENSICS</div><h2>时间轴取证：AI 概率在每一段如何变化</h2><p>上方为波形，下方为 4.04 秒窗口、1 秒步长的 AI 倾向曲线（0–100%）。点击任意窗口跳转回放；可切换叠加各模型曲线，观察它们是否在同一时间段一起升高。</p></div><div class="sh-side">${partial ? `<span class="chip ai">${icon('alert', 12)} 局部高度可疑</span>` : `<span class="chip cyan">全片滑窗 ${timeline.length} 个</span>`}</div></div>
    <div class="panel tl-panel reveal">
      <div class="audio-bar">
        <button class="big-play" id="bigPlay" type="button" title="播放 / 暂停">${icon('play', 19)}</button>
        <div class="audio-time"><b id="audioNow">00:00</b> / <span id="audioDur">${fmtTime(r.audio?.duration || 0)}</span></div>
        <div class="audio-scrub" id="audioScrub"><div class="audio-track"><div class="audio-fill" id="audioFill"></div><div class="audio-thumb" id="audioThumb"></div></div></div>
        <div class="audio-extra"><span class="chip blue">${info.is_video ? '音轨回放' : '原始音轨'}</span></div>
      </div>
      <div class="tl-toolbar">
        <div class="tl-legend" id="tlLegend"><button class="legend-toggle active" data-layer="fused" type="button"><span class="legend-dot" style="background:${MODEL_COLORS.fused}"></span>融合概率</button>${models.map((m) => `<button class="legend-toggle active" data-layer="${esc(m.key)}" type="button"><span class="legend-dot" style="background:${MODEL_COLORS[m.key]}"></span>${esc(m.name)}</button>`).join('')}</div>
        <div class="tl-hint">${icon('info', 12)} 悬停看该窗口全部模型分数 · 点击跳转</div>
      </div>
      <div class="tl-wrap" id="tlWrap"><canvas id="timelineCanvas"></canvas><div class="tl-tooltip" id="tlTooltip"></div></div>
      <div class="tl-foot"><div class="seg-chips">${segChips || `<span class="tl-note">峰值 ${Number(sc.peak_p ?? 0).toFixed(1)}% 位于 ${fmtTimeShort(sc.peak_time || 0)}；最低 ${Number(sc.low_p ?? 0).toFixed(1)}% 位于 ${fmtTimeShort(sc.low_time || 0)}。</span>`}</div><span class="tl-note">窗口长度 4.04 s · 步长 ${hopTxt} · 可疑阈值 ≥78%${r.sampled_windows ? ' · 长音频已均匀抽样' : ''}</span></div>
    </div>` : '';

  const interactionCardHtml = buildInteractionCardHtml(r.interaction_record);
  const evidenceMapBlock = (!noVoice && timeline.length) ? buildEvidenceMapBlock(r, timeline, evGroupList) : '';
  const segReviewBlock = segReview ? segReviewHtml(segReview, r) : '';
  // 优先复核：从证据链中挑最值得先看的 3 条 AI 线索 + 1 条反证，一条点击直达悬浮窗切片
  const quickItems = [
    ...reasonsAi.slice(0, 3).map((x, i) => ({ x, key: `evclip-${i + 1}`, side: 'ai', sideLabel: 'AI 线索' })),
    ...reasonsReal.slice(0, 1).map((x, j) => ({ x, key: `evclip-${reasonsAi.length + j + 1}`, side: 'real', sideLabel: '真人侧线索' })),
  ];
  const quickReviewHtml = quickItems.length ? `
    <section class="panel quick-review reveal" aria-label="优先复核证据">
      <div class="quick-review-head">
        <div><div class="eyebrow">REVIEW FIRST · 优先复核</div><h3>${icon('target', 17)} 先看这几条：最值得回放的证据</h3></div>
        <span class="chip neutral">${quickItems.length} 条 · 点击直接开悬浮窗</span>
      </div>
      <div class="quick-review-grid">
        ${quickItems.map(({ x, key, side, sideLabel }, idx) => {
          const clip = x.clip || null;
          const hasClip = !!(clip && (clip.audio_url || clip.video_url));
          const timeTxt = clip && clip.label ? `切片 ${clip.label}` : '无独立切片';
          return `<article class="quick-review-item tone-${side}">
            <div class="quick-review-top"><span class="quick-review-num">${String(idx + 1).padStart(2, '0')}</span><span class="chip ${side === 'ai' ? 'ai' : 'real'}" style="padding:1px 7px;font-size:10.5px">${sideLabel}</span><span class="quick-review-time">${esc(timeTxt)}</span></div>
            <h4>${esc(x.title || '')}</h4>
            <p>${esc(x.detail || '')}</p>
            <div class="quick-review-foot">
              ${hasClip ? `<button type="button" class="btn btn-ghost btn-sm quick-review-play" data-quick-clip="${esc(key)}" data-quick-kind="${clip.is_video && clip.video_url ? 'video' : 'audio'}" title="在右下角悬浮窗播放对应${clip.is_video ? '视频' : '音频'}切片">${icon('play', 13)} 悬浮窗回放</button>` : `<span class="quick-review-noclip">该条证据没有独立切片</span>`}
              <button type="button" class="quick-review-jump" data-quick-jump="${esc(key)}">在证据链中查看 ↓</button>
            </div>
          </article>`;
        }).join('')}
      </div>
    </section>` : '';
  const acc = (content && typeof content.accompaniment === 'object' && content.accompaniment) ? content.accompaniment : {};
  const acapellaHtml = (acc.available && acc.likely_vocal_only) ? `
    <div class="guide-note guide-note--amber acapella-alert reveal" role="note">${icon('alert', 15)}<span><b>疑似无伴奏 / 清唱提示${acc.accompaniment_ratio_pct != null ? `（伴奏能量约 ${Number(acc.accompaniment_ratio_pct).toFixed(1)}%，仅作提示）` : ''}：</b>清唱 / 无伴奏只说明少了伴奏掩蔽，<b>不等于真唱</b>——部分 AI 可以直接生成干声、去除伴奏或重新渲染人声。该提示仅依据 Demucs 分离能量估计，<b>不参与评分与判决</b>；请继续看模型指纹、气口、咬字、口型与原始文件完整性。</span></div>` : '';
  const tactical = (r.tactical_flaw && typeof r.tactical_flaw === 'object') ? r.tactical_flaw : {};
  const tacticalApplies = !noVoice && tactical.applies !== false;
  const tacticalProneCount = Number(tactical.prone_count || reasonsProne.length || 0);
  const tacticalHtml = tacticalApplies ? `
    <div class="guide-note guide-note--amber tactical-alert reveal" role="note">${icon('alert', 15)}<span><b>战术性破绽 ≠ 真唱：</b>部分 AI 假唱会故意漏出破音、走音、沙哑、喘息、笑场、微小瑕疵或战术性停顿，用少量「不完美」伪装真人。真实演唱也会有瑕疵，但<b>个别破音、小问题或一次失误只说明这一处不完美，不能作为真人或真唱的证据</b>——高级 AI 可以故意「演」出破绽。${tacticalProneCount > 0 ? `本次已将 <b>${tacticalProneCount} 条</b>局部破绽/自然表象观察降级展示，不计入真唱反证。` : ''}请继续结合模型指纹、全曲音色/共鸣一致性、发声生理约束、口型声画同步、气口与原始文件完整性综合判断。<b>本边界不参与评分、置信度或判决。</b></span></div>` : '';
  const hasAudioBlocks = [pitchBlock, physiologyBlock, articulationBlock, environmentBlock, prosodyBlock, multivoiceBlock, speechSongBlock, accentToneBlock, mechanicalFeelBlock].some(Boolean);
  const navItems = [['verdictHero', '总览']];
  if (segReviewBlock) navItems.push(['segReviewSection', segReview && segReview.mixed ? '真假切换' : '分段审阅']);
  if (interactionCardHtml) navItems.push(['sec-interaction', '互动记录']);
  if (evidenceMapBlock) navItems.push(['sec-evidence-map', '疑点时间轴']);
  if (evidenceBlock) navItems.push(['sec-evidence', '证据链']);
  if (decisionBlock) navItems.push(['sec-decision', '决策明细']);
  if (timelineBlock) navItems.push(['sec-timeline', '模型曲线']);
  if (hasAudioBlocks) navItems.push(['sec-audio', '声学专项']);
  if (visualSection || avBlock) navItems.push(['sec-av', '画面与声画']);
  if (models.length || dualViewPanel || musicGenPanel) navItems.push(['sec-models', '多模型']);
  if (dimsHtml) navItems.push(['sec-dims', '多维取证']);
  navItems.push(['sec-spectrum', '频谱与元数据']);
  if (!noVoice && rowsHtml) navItems.push(['sec-windows', '逐窗表']);
  const reportNav = reportNavHtml(navItems);
  const liveRecHtml = (content.live && r.job_id) ? `
  <div class="live-rec-file-panel reveal" id="liveRecFilePanel">
    <div class="lrf-ico">${icon('mic', 17)}</div>
    <div class="lrf-main"><b>本次实时录音文件</b><span>录音已保存在本机任务目录：可以保存完整 WAV，或打开波形编辑器裁剪片段并另存为；裁剪不会修改原录音与本次报告。</span></div>
    <div class="lrf-actions">
      <button class="btn btn-ghost btn-sm" id="liveRecSaveBtn" type="button">${icon('download', 14)} 保存录音 WAV</button>
      <button class="btn btn-primary btn-sm" id="liveRecEditBtn" type="button">${icon('wave', 14)} 剪辑 / 裁剪另存为</button>
    </div>
  </div>` : '';

  $('#app').innerHTML = `
  <div class="result-top">
    <div class="crumbs"><a href="#/">${icon('arrow', 13)} 检测台</a><span class="sep">/</span><span>取证报告</span><span class="sep">/</span><span class="file" title="${esc(r.filename)}">${esc(r.filename)}</span></div>
    <div class="result-actions">
      <button class="btn btn-ghost btn-sm" id="btnExportJson" type="button" title="导出完整 JSON 报告" aria-label="导出完整 JSON 报告">${icon('download', 15)} <span>导出 JSON</span></button>
      <button class="btn btn-ghost btn-sm" id="btnPrint" type="button" title="打印或另存为 PDF 报告" aria-label="打印或另存为 PDF 报告">${icon('print', 15)} <span>打印 / 存 PDF</span></button>
      <button class="btn btn-ghost btn-sm" id="btnCopy" type="button" title="复制文字结论" aria-label="复制文字结论">${icon('copy', 15)} <span>复制结论</span></button>
      <a class="btn btn-primary btn-sm" href="#/" title="返回检测台，检测新文件" aria-label="返回检测台，检测新文件">${icon('refresh', 15)} <span>检测新文件</span></a>
    </div>
  </div>

  ${reportNav}
  ${liveRecHtml}
  ${childBanner}

  <section class="verdict-hero ${tone} reveal" id="verdictHero">
    <div class="verdict-grid">
      <div class="gauge-box">
        <svg class="ring-gauge" viewBox="0 0 220 220" width="272" height="272">
          <circle cx="110" cy="110" r="92" class="ring-track"/>
          <circle cx="110" cy="110" r="92" class="ring-value" id="verdictRing" style="stroke-dasharray:${(2 * Math.PI * 92).toFixed(2)};stroke-dashoffset:${(2 * Math.PI * 92).toFixed(2)}"/>
        </svg>
        <div class="gauge-center"><div class="gauge-k">${noVoice ? 'VOICE / NO VOICE' : '综合 AI 概率'}</div><div class="gauge-pct" id="verdictPct">${pctRounded == null ? '—' : '0'}<small>${pctRounded == null ? '' : '%'}</small></div><div class="gauge-sub">${noVoice ? '未检测到有效人声' : (pct >= 65 ? '越高越像 AI 合成' : pct <= 35 ? '越高越像 AI 合成 · 当前很低' : '证据重叠区 · 需谨慎')}</div></div>
      </div>
      <div class="verdict-main">
        <div class="verdict-badge">${icon(noVoice ? 'music' : v.tone?.startsWith('ai') ? 'alert' : v.tone?.startsWith('real') ? 'shield' : 'target', 14)} ${esc(v.label || '')}</div>
        <h1 class="verdict-label">${esc(v.label || '检测结果')}</h1>
        <p class="verdict-headline">${esc(v.headline || '')}</p>
        <div class="verdict-summary"><b>${esc((ex.why_title || '综合判断').replace(/[？?：:]+$/, ''))}：</b>${esc(ex.summary || '')}</div>
        <div class="verdict-meta">${chips.join('')}<span class="chip">${esc(content.type_label || '')}</span><span class="chip">${esc(r.engine?.gpu || 'CPU')}</span><span class="chip">问题窗口 ${timeline.filter((w) => w.flag === 'suspicious').length}/${timeline.length || 0}</span></div>
      </div>
    </div>
    <div class="verdict-kpis">${kpis.map(([k, v2, s]) => `<div class="kpi"><span>${k}</span><b>${v2}<small>${s}</small></b></div>`).join('')}</div>
    <div class="verdict-rec">${icon('info', 16)}<div><b>建议动作：</b>${esc(v.recommendation || '')}</div></div>
  </section>

  ${acapellaHtml}
  ${tacticalHtml}
  ${quickReviewHtml}
  ${segReviewBlock}
  ${interactionCardHtml}

  ${evidenceMapBlock}

  <div id="sec-evidence">${evidenceBlock}</div>

  <div id="sec-decision">${decisionBlock}</div>

  <div id="sec-timeline">${timelineBlock}</div>

  <div id="sec-audio">
  ${pitchBlock}

  ${physiologyBlock}

  ${articulationBlock}

  ${environmentBlock}

  ${prosodyBlock}

  ${multivoiceBlock}

  ${speechSongBlock}

  ${accentToneBlock}

  ${mechanicalFeelBlock}
  </div>

  <div id="sec-av">
  ${visualSection}

  ${avBlock}
  </div>

  <div id="sec-models">
  <div class="section-head"><div><div class="eyebrow">MULTI-MODEL VERDICTS</div><h2>多模型独立判决：它们各自看到了什么</h2><p>每个模型看同一批 4.04 秒窗口，但骨干网络与归纳偏置不同：W2V-BERT 2.0 + 图注意力 vs XLS-R 300M + KAN-AASIST（歌曲再叠加 RawNet2 专家）。分数越一致，结论越稳；分歧大时置信度自动下降。</p></div></div>
  ${dualViewPanel}
  ${musicGenPanel}
  <section class="models-grid reveal">${modelCardsHtml}</section>
  </div>

  <div id="sec-dims">
  <div class="section-head"><div><div class="eyebrow">FORENSIC DIMENSIONS</div><h2>多维声学与声画取证：把「为什么」拆到技术层面</h2><p>每一维给出 0–100 的 AI/异常倾向（50 为中性）、实测指标、科学原理与局限。声学五维用于解释和交叉验证，不直接改写神经模型给出的 P(AI)；有可见人脸的视频额外计算声画跨模态一致性，高置信时对综合分做上限 ±0.40 logit 的保守调整。</p></div></div>
  <section class="dims-grid reveal">${dimsHtml}</section>
  </div>

  <div id="sec-spectrum">
  <div class="section-head"><div><div class="eyebrow">SPECTROGRAM & METADATA</div><h2>法证频谱图与文件来源</h2><p>波形、对数梅尔谱与全带平均功率谱三联图，用于肉眼复核高频截断、谐波结构与噪声底；右侧是 FFmpeg 读取的容器信息。</p></div></div>
  <section class="spec-grid reveal">
    <div class="panel spec-panel">${specSrc ? `<img class="spec-img" src="${specSrc}" alt="波形、对数梅尔频谱与全带平均功率谱" loading="lazy">` : `<div class="empty-state" style="padding:30px"><p>频谱图生成失败，不影响评分与文字报告。</p></div>`}<div class="spec-cap"><span>${r.audio?.spectrogram_basis === 'separated_vocals' ? '基于 Demucs 分离出的人声轨绘制（已去除伴奏）' : '基于原始混音音轨绘制'}</span><span>${esc(r.engine?.gpu || '')} · ${esc(r.created_at || '')}</span></div></div>
    <div class="panel meta-panel"><h3>${icon('file', 17)} 文件与音轨信息</h3><div class="meta-list">${metaItems}</div><div class="meta-tags">${tagsHtml}</div><div class="route-note"><b>路由与处理：</b>${esc(content.route_note || '')}${r.content?.used_vocals ? '。' : '。'}${r.model_errors?.length ? `<br><b>引擎备注：</b>${esc(r.model_errors.slice(0, 3).join('；'))}` : ''}</div></div>
  </section>
  </div>

  ${(!noVoice && rowsHtml) ? `<div id="sec-windows"><div class="section-head"><div><div class="eyebrow">WINDOW-BY-WINDOW</div><h2>逐窗口证据表</h2><p>共 ${timeline.length} 个窗口（4.04 s 窗、${hopTxt} 步长）；点击任意一行可把回放指针跳到该窗口。高亮行表示融合 AI 概率 ≥78%。<br><span class="tl-note">融合 logit = logit(融合 P(AI))，&gt;0 倾向 AI；模型列下方灰字为原始输出：AASIST4 / Spectra 是 bona fide logit（越低越像伪造），SOFIA 是合成 log-odds（越高越像 AI）。</span></p></div></div>
  <section class="panel panel-pad reveal"><div class="seg-table-wrap"><table class="seg-table"><thead><tr><th>#</th><th>时间窗</th><th>融合 AI 概率</th><th>融合 logit</th>${models.map((m) => `<th>${esc(m.name)}</th>`).join('')}<th>判定标记</th></tr></thead><tbody id="segTableBody">${rowsHtml}</tbody></table></div></section></div>` : ''}

  <div class="footer-note">${icon('shield', 18)}<div><b>报告说明：</b>这是由 声鉴 VoiceTrace ${esc(r.engine?.version || '1.0.0')} 生成的统计性取证报告，不构成法律、人事或行政处分的唯一依据。若需更高把握，请保存未剪辑原始文件（而非微信/平台转码版），在安静环境下提供更长、更清晰的片段复测，并由人工复核重点时间窗。<b>清唱 / 无伴奏只说明少了伴奏掩蔽，不等于真唱：部分 AI 可直接生成干声、去除伴奏或重新渲染人声，请勿把“清唱 / 无伴奏”当真人证据。战术性破绽也不等于真唱：部分 AI 会故意漏出破音、走音、沙哑、喘息或小瑕疵伪装真人，个别局部不完美只作观察，不能作为真人或真唱的证据。</b>视频文件会同时做音轨伪造检测、逐帧画面 AI 检测与声画跨模态一致性分析：画面检测判断「画面是否 AI 生成」；若均匀抽帧预检未发现可见人脸，则自动跳过画面检测与声画一致性，仅检测声音且不因此加减分；声画一致性只在能稳定检出人脸时分析 2D 口型/表情关键点与声音的时序耦合，不是唇语识别，不做换脸或身份认定，也不单凭声画不一致就断言 AI 假唱。</div></div>`;

  // 动效：环形分数、sparkline、时间轴
  requestAnimationFrame(() => {
    const ring = $('#verdictRing');
    if (ring && pct != null) {
      ring.style.strokeDashoffset = ringOffset(0);
      requestAnimationFrame(() => { ring.style.strokeDashoffset = ringOffset(pct); });
      const el = $('#verdictPct'); let start = null; const target = pct; const dur = 900;
      const step = (ts) => { if (!start) start = ts; const k = clamp((ts - start) / dur, 0, 1); const ease = 1 - Math.pow(1 - k, 3); el.innerHTML = `${Math.round(target * ease)}<small>%</small>`; if (k < 1) requestAnimationFrame(step); };
      requestAnimationFrame(step);
    }
    models.forEach((m) => { const c = document.querySelector(`canvas[data-spark="${m.key}"]`); if (c) drawSparkline(c, m.window_pct || [], m.p_fake_pct >= 50 ? '#ff7d7d' : '#39dfc7'); });
    if (pitch.available) drawPitchCharts(pitch);
    if (vis.available) drawVisualTimeline(vis);
    initResultInteractions(r, { audioSrc, activeModelKeys, timeline });
  });
  window.scrollTo({ top: 0 });
}
// 同一段说明常在「综合解释」与专项模块各出现一次：按 立场 + 说明 归纳，避免悬浮窗旁注重复刷屏
function evDedupeAnnMembers(members) {
  const out = [];
  const seen = new Map();
  (members || []).forEach((m) => {
    if (!m) return;
    const key = `${m.side || ''}|${String(m.detail || m.title || '').trim()}`;
    if (seen.has(key)) {
      const hit = seen.get(key);
      if (m.id) hit.merged_ids.push(m.id);
      hit.duplicate_count = hit.merged_ids.length - 1;
      return;
    }
    const item = { ...m, merged_ids: m.id ? [m.id] : [], duplicate_count: 0 };
    seen.set(key, item);
    out.push(item);
  });
  return out;
}
function evFloatClock(sec) {
  sec = Math.max(0, Number(sec) || 0);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${s.toFixed(1).padStart(4, '0')}` : `${String(m).padStart(2, '0')}:${s.toFixed(1).padStart(4, '0')}`;
}
function closeEvFloatWin() {
  const el = document.getElementById('ev-float-win');
  if (!el) return;
  el.querySelectorAll('video, audio').forEach((m) => {
    try { m.pause(); } catch (e) {}
    try { m.removeAttribute('src'); m.load(); } catch (e) {}
  });
  el.remove();
}
if (!window.__vtEvFloatHooks) {
  window.__vtEvFloatHooks = true;
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeEvFloatWin(); });
  window.addEventListener('hashchange', () => closeEvFloatWin());
}
function initResultInteractions(r, ctx) {
  closeEvFloatWin();
  stopSegReviewPoll();
  // 证据切片（v1.19）：不再按组播放；点击任意证据的播放按钮 → 悬浮窗播放 + 同切片疑点/反证旁注
  const evGroupMap = new Map();
  ((r.evidence_clips && Array.isArray(r.evidence_clips.groups)) ? r.evidence_clips.groups : []).forEach((g) => {
    if (g && g.id) evGroupMap.set(String(g.id), g);
  });
  // v1.33：把双版本独立复检各自分组的疑点注释注册进悬浮窗（用版本前缀避免与主报告 G1/G2 冲突）
  const registerSegGroups = (sr) => {
    ((sr && Array.isArray(sr.versions)) ? sr.versions : []).forEach((v) => {
      const key = v && v.key === 'live' ? 'live' : (v && v.key === 'ai' ? 'ai' : '');
      if (!key) return;
      const groups = (v && v.view && v.view.evidence_clips && Array.isArray(v.view.evidence_clips.groups)) ? v.view.evidence_clips.groups : [];
      groups.forEach((g) => {
        if (g && g.id) evGroupMap.set(`${key}::${g.id}`, g);
      });
    });
  };
  registerSegGroups(r.segment_review);
  window.__vtRegisterSegmentGroups = registerSegGroups;
  const evSideTone = (side) => side === 'for_ai' ? 'ai' : side === 'for_corrected' ? 'warn' : (side === 'for_real' || side === 'against') ? 'real' : 'neutral';
  let floatEl = null;
  const ensureFloat = () => {
    if (floatEl && floatEl.isConnected) return floatEl;
    const old = document.getElementById('ev-float-win');
    if (old) old.remove();
    const el = document.createElement('section');
    el.id = 'ev-float-win';
    el.className = 'ev-float-win';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-modal', 'false');
    el.setAttribute('aria-label', '证据切片悬浮播放窗');
    el.innerHTML = `
      <div class="ev-float-card">
        <div class="ev-float-head">
          <div class="ev-float-heading"><span class="ev-float-tag">${icon('play', 12)} 切片悬浮窗</span><b id="evFloatTitle" class="ev-float-title">—</b><span id="evFloatKind" class="ev-float-kind">—</span></div>
          <div class="ev-float-actions">
            <a id="evFloatDl" class="ev-float-dl" href="#" download>下载本切片</a>
            <button id="evFloatClose" type="button" class="ev-float-close" aria-label="关闭悬浮窗">✕ 关闭</button>
          </div>
        </div>
        <div id="evFloatFocus" class="ev-float-focus" hidden></div>
        <div class="ev-float-body">
          <div class="ev-float-player">
            <div id="evFloatMedia" class="ev-float-media"></div>
            <div class="ev-float-status"><span id="evFloatNow" class="ev-float-now">当前播放 —</span><span id="evFloatHits" class="ev-float-hits">—</span></div>
            <div id="evFloatTip" class="ev-float-tip"></div>
          </div>
          <aside class="ev-float-side" aria-label="同切片疑点注释">
            <div class="ev-float-side-head"><b>同切片疑点注释</b><span id="evFloatAnnCount" class="ev-float-count">0 条</span></div>
            <p class="ev-float-side-sub">同一时间窗内的全部疑点与反证（含口腔、表情、多声源等辅助模块）。<b class="tone-ai-t">红</b>=支持疑似 AI，<b class="tone-warn-t">琥珀</b>=支持修音，<b class="tone-real-t">绿</b>=真人侧线索（仅旁证；破音/小瑕疵等易被战术模仿的局部破绽只作观察，不计作真唱证据）。播放到某个疑点区间会自动高亮；点时间即可跳到对应秒。</p>
            <div id="evFloatAnnMeta" class="ev-float-ann-meta"></div>
            <div id="evFloatAnnList" class="ev-float-ann-list"></div>
          </aside>
        </div>
      </div>`;
    document.body.appendChild(el);
    el.querySelector('#evFloatClose').addEventListener('click', closeEvFloatWin);
    floatEl = el;
    return el;
  };
  const openClipFloat = (btn) => {
    const kind = btn.dataset.clipKind === 'video' ? 'video' : 'audio';
    const src = btn.dataset.clipSrc || '';
    if (!src) { toast('该证据没有可用的切片地址', 'err'); return; }
    const gid = btn.dataset.clipGroup || '';
    const memberId = btn.dataset.clipMember || '';
    const group = gid ? evGroupMap.get(gid) : null;
    let clipStart = Number(group && group.start != null ? group.start : btn.dataset.clipStart);
    let clipEnd = Number(group && group.end != null ? group.end : btn.dataset.clipEnd);
    if (!Number.isFinite(clipStart) || clipStart < 0) clipStart = 0;
    if (!Number.isFinite(clipEnd) || clipEnd <= clipStart) clipEnd = clipStart + Math.max(1, Number(group && group.duration) || 8);
    const clipDur = Math.max(0, clipEnd - clipStart);
    const clipLabel = (group && group.label) || btn.dataset.clipLabel || `${evFloatClock(clipStart)}–${evFloatClock(clipEnd)}`;

    // 同一时间窗内的全部疑点/反证：来自后端 group.members（含 scope / side_label / detail / 精确 time_ranges）
    // 再按「立场 + 说明」归纳跨模块重复，避免同一段说明在悬浮窗里出现两次
    const rawMembers = (group && Array.isArray(group.members)) ? group.members : [];
    const rawCount = rawMembers.length;
    const dedupedMembers = evDedupeAnnMembers(rawMembers);
    const mergedCount = Math.max(0, rawCount - dedupedMembers.length);
    let anns = [];
    if (dedupedMembers.length) {
      anns = dedupedMembers.map((m, idx) => {
        const raw = Array.isArray(m.time_ranges) ? m.time_ranges : [];
        const ranges = raw
          .filter((rr) => Array.isArray(rr) && rr.length >= 2 && Number.isFinite(Number(rr[0])) && Number.isFinite(Number(rr[1])) && Number(rr[1]) > Number(rr[0]))
          .map((rr) => [Number(rr[0]), Number(rr[1])]);
        const side = m.side || '';
        const mergedIds = Array.isArray(m.merged_ids) ? m.merged_ids : [];
        return {
          id: m.id || `m${idx + 1}`, scope: m.scope || '证据', side,
          sideLabel: m.side_label || side || '证据', tone: evSideTone(side),
          title: m.title || '未命名证据', detail: m.detail || '',
          tacticalProne: !!m.tactical_prone, tacticalNote: m.tactical_note || '',
          ranges, anchor: m.anchor || (ranges.length ? 'evidence' : 'fallback'),
          you: !!(memberId && mergedIds.includes(memberId)),
        };
      });
    }
    if (!anns.length) {
      const side = btn.dataset.clipSide === 'real' ? 'for_real' : 'for_ai';
      anns = [{
        id: memberId || 'current', scope: '当前证据', side,
        sideLabel: side === 'for_real' ? '真人侧线索（非定性）' : '支持疑似 AI', tone: evSideTone(side),
        title: btn.dataset.clipTitle || '当前证据', detail: btn.dataset.clipDetail || '', ranges: [], anchor: 'fallback', you: true,
      }];
    }
    const annMeta = mergedCount > 0
      ? `原始 ${rawCount} 条证据，按立场与说明归纳为 ${anns.length} 条独立注释（已合并 ${mergedCount} 条跨模块重复）。`
      : (rawCount > 0 ? `本切片共 ${anns.length} 条独立证据注释。` : '');

    const el = ensureFloat();
    const mediaHost = el.querySelector('#evFloatMedia');
    const annList = el.querySelector('#evFloatAnnList');
    const titleEl = el.querySelector('#evFloatTitle');
    const kindEl = el.querySelector('#evFloatKind');
    const dlEl = el.querySelector('#evFloatDl');
    const nowEl = el.querySelector('#evFloatNow');
    const hitsEl = el.querySelector('#evFloatHits');
    const focusEl = el.querySelector('#evFloatFocus');

    // 打开新切片时暂停页面上其他播放器（含主时间轴），避免多重声音重叠
    $$('audio, video').forEach((m) => { if (!el.contains(m)) { try { m.pause(); } catch (e) {} } });
    const oldMedia = mediaHost.querySelector('video, audio');
    if (oldMedia) { try { oldMedia.pause(); } catch (e) {} }
    mediaHost.innerHTML = '';

    titleEl.textContent = `切片 ${clipLabel}（${clipDur.toFixed(1)} s）`;
    kindEl.textContent = kind === 'video' ? '视频原画面 + 原声' : '原声音频';
    const dlBase = btn.dataset.clipDownload || src;
    dlEl.href = dlBase + (dlBase.includes('?') ? '&' : '?') + 'download=1';
    dlEl.setAttribute('download', '');
    const clickedTitle = btn.dataset.clipTitle || '';
    if (clickedTitle) {
      focusEl.hidden = false;
      focusEl.innerHTML = `${icon('target', 13)}<span>你点击的证据：<b>${esc(clickedTitle)}</b></span>`;
    } else {
      focusEl.hidden = true; focusEl.innerHTML = '';
    }

    annList.innerHTML = anns.map((m, idx) => {
      const you = !!m.you;
      const pts = m.ranges.length
        ? `<div class="ev-ann-points">${m.ranges.map((rr) => `<button type="button" class="ev-ann-point" data-seek="${rr[0]}" title="让悬浮窗播放器跳到 ${esc(fmtTimeShort(rr[0]))}（切片段内 +${Math.max(0, rr[0] - clipStart).toFixed(1)} s）"><span class="ev-ann-point-ico">⏱</span>${esc(fmtTimeShort(rr[0]))}–${esc(fmtTimeShort(rr[1]))} · 跳到此处</button>`).join('')}</div>`
        : `<div class="ev-ann-points"><span class="ev-ann-anchor">${m.anchor === 'fallback' ? '无独立时间点 · 按时间轴高疑窗回放' : '随整个切片回放'}</span></div>`;
      return `<article class="ev-ann tone-${m.tone}${you ? ' is-clicked' : ''}${m.tacticalProne ? ' is-tactical-observation' : ''}" data-ann-idx="${idx}"${m.ranges.length ? ' role="button" tabindex="0" title="点击跳到该疑点的起始时刻"' : ''}>
        <div class="ev-ann-head"><span class="ev-ann-num">${idx + 1}</span><span class="ev-ann-scope">${esc(m.scope)}</span><span class="ev-ann-side tone-${m.tone}">${esc(m.sideLabel)}</span>${m.tacticalProne ? '<span class="ev-ann-you">仅观察 · 易被战术模仿</span>' : ''}${you ? '<span class="ev-ann-you">你点的证据</span>' : ''}<span class="ev-ann-hitlabel">正在命中</span></div>
        <div class="ev-ann-title">${esc(m.title)}</div>
        <p class="ev-ann-detail">${esc(m.detail || '该条没有更详细的文字说明，请结合时间点与原切片判断。')}</p>
        ${m.tacticalProne ? `<p class="ev-ann-detail">${esc(m.tacticalNote || '局部破音/小瑕疵只作观察，不能作为真唱证据。')}</p>` : ''}
        ${pts}
      </article>`;
    }).join('');
    const annEls = $$('.ev-ann', annList);
    const clickedCard = annList.querySelector('.ev-ann.is-clicked');
    if (clickedCard) requestAnimationFrame(() => { annList.scrollTop = Math.max(0, clickedCard.offsetTop - 8); });
    el.querySelector('#evFloatAnnCount').textContent = mergedCount > 0 ? `${anns.length} 条（已归纳 ${mergedCount} 条重复）` : `${anns.length} 条`;
    el.querySelector('#evFloatAnnMeta').textContent = annMeta;
    el.querySelector('#evFloatAnnMeta').hidden = !annMeta;
    el.querySelector('#evFloatTip').textContent = kind === 'video'
      ? `视频切片 = 原画面 + 原声音，时长 ${clipDur.toFixed(1)} s；首次播放需现场截取，可能等待 1–3 秒。`
      : `音频切片 = 原声音，时长 ${clipDur.toFixed(1)} s；首次播放需现场截取，可能等待 1–2 秒。`;

    const stateObj = { media: null, anns, annEls };
    const syncNow = () => {
      const m = stateObj.media;
      if (!m) return;
      const rel = Number.isFinite(m.currentTime) ? m.currentTime : 0;
      const globalT = clipStart + Math.max(0, rel);
      nowEl.textContent = `当前播放 ${evFloatClock(globalT)} / ${evFloatClock(clipEnd)}`;
      let hits = 0;
      stateObj.anns.forEach((mAnn, idx) => {
        const card = stateObj.annEls[idx];
        if (!card) return;
        const hit = mAnn.ranges.some((rr) => globalT >= rr[0] - 0.05 && globalT <= rr[1] + 0.05);
        if (hit) hits += 1;
        card.classList.toggle('is-hit', hit);
      });
      hitsEl.textContent = hits > 0 ? `当前时刻命中 ${hits} 条注释` : `当前时刻未命中具体时间点 · 共 ${stateObj.anns.length} 条注释`;
    };
    const bindMedia = (m) => {
      stateObj.media = m;
      ['timeupdate', 'seeked', 'loadedmetadata', 'play', 'pause'].forEach((evt) => m.addEventListener(evt, syncNow));
      m.addEventListener('error', () => {
        if (!el.isConnected || m.dataset.fellBack === '1') return;
        const audioUrl = btn.dataset.clipAudio || '';
        if (kind === 'video' && audioUrl && m.tagName === 'VIDEO') {
          m.dataset.fellBack = '1';
          try { m.pause(); } catch (e) {}
          mediaHost.innerHTML = `<p class="ev-float-warn">视频切片加载失败，已切换为音频切片。</p>`;
          const a = document.createElement('audio');
          a.controls = true; a.autoplay = true; a.preload = 'metadata'; a.src = audioUrl; a.className = 'ev-float-audio';
          mediaHost.appendChild(a);
          kindEl.textContent = '原声音频（视频加载失败已降级）';
          bindMedia(a); syncNow(); a.play().catch(() => {});
        } else {
          const warn = mediaHost.querySelector('.ev-float-warn') || document.createElement('p');
          warn.className = 'ev-float-warn'; warn.textContent = '切片加载失败，请稍后重试或下载原文件。';
          if (!warn.isConnected) mediaHost.appendChild(warn);
        }
      });
    };
    const seekToGlobal = (t) => {
      const m = stateObj.media;
      if (!m) return;
      const maxDur = clipDur > 0 ? clipDur : (Number.isFinite(m.duration) ? m.duration : 0);
      const rel = clamp(Number(t) - clipStart, 0, Math.max(0, maxDur));
      const doSeek = () => { try { m.currentTime = rel; } catch (e) {} m.play().catch(() => {}); syncNow(); };
      if (m.readyState >= 1) doSeek(); else m.addEventListener('loadedmetadata', doSeek, { once: true });
    };
    annList.onclick = (e) => {
      const pt = e.target.closest('.ev-ann-point');
      if (pt) { e.stopPropagation(); seekToGlobal(Number(pt.dataset.seek)); return; }
      const card = e.target.closest('.ev-ann');
      if (!card) return;
      const mAnn = stateObj.anns[Number(card.dataset.annIdx)];
      if (mAnn && mAnn.ranges.length) seekToGlobal(mAnn.ranges[0][0]);
    };
    annList.onkeydown = (e) => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      const card = e.target.closest('.ev-ann[role="button"]');
      if (!card) return;
      e.preventDefault();
      const mAnn = stateObj.anns[Number(card.dataset.annIdx)];
      if (mAnn && mAnn.ranges.length) seekToGlobal(mAnn.ranges[0][0]);
    };

    const m = document.createElement(kind === 'video' ? 'video' : 'audio');
    m.controls = true; m.autoplay = true; m.playsInline = true; m.preload = 'metadata'; m.src = src;
    if (kind === 'video') {
      m.className = 'ev-float-video';
      if (btn.dataset.clipPoster) m.poster = btn.dataset.clipPoster;
    } else {
      m.className = 'ev-float-audio';
    }
    mediaHost.appendChild(m);
    bindMedia(m);
    syncNow();
    m.play().catch(() => {});
  };
  window.__vtOpenClipFloat = openClipFloat;
  $$('.ev-clip-btn').forEach((btn) => btn.addEventListener('click', () => openClipFloat(btn)));
  // v1.30 优先复核卡：一键打开对应证据切片，或跳到证据链中对应条目
  const findClipBtn = (key, kind) => {
    const k = String(key || '').replace(/"/g, '\\"');
    const sel = kind ? `.ev-clip-btn[data-clip-id="${k}"][data-clip-kind="${kind}"]` : `.ev-clip-btn[data-clip-id="${k}"]`;
    return document.querySelector(sel) || document.querySelector(`.ev-clip-btn[data-clip-id="${k}"]`);
  };
  $$('.quick-review-play').forEach((btn) => btn.addEventListener('click', () => {
    const target = findClipBtn(btn.dataset.quickClip, btn.dataset.quickKind || '');
    if (target) target.click();
    else toast('该条证据暂无可回放切片，请在证据链中查看文字说明', 'err');
  }));
  $$('.quick-review-jump').forEach((btn) => btn.addEventListener('click', () => {
    const target = findClipBtn(btn.dataset.quickJump, '');
    const reason = target ? target.closest('.reason') : null;
    const el = reason || document.getElementById('sec-evidence');
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    if (reason) {
      reason.classList.remove('is-flash');
      void reason.offsetWidth;
      reason.classList.add('is-flash');
      setTimeout(() => reason.classList.remove('is-flash'), 1700);
    }
  }));
  // v1.36：实时检测结果页的本次录音保存 / 剪辑另存为
  const liveSaveBtn = $('#liveRecSaveBtn'), liveEditBtn = $('#liveRecEditBtn');
  if (liveSaveBtn) liveSaveBtn.addEventListener('click', () => saveLiveRecordingFile(r.job_id));
  if (liveEditBtn) liveEditBtn.addEventListener('click', () => openLiveRecordingEditor(r.job_id));
  // 导出 / 打印 / 复制
  const btnExport = $('#btnExportJson');
  if (btnExport) btnExport.addEventListener('click', () => {
    const blob = new Blob([JSON.stringify(r, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob); const a = document.createElement('a'); a.href = url; a.download = `${(r.filename || 'audio').replace(/\.[^.]+$/, '')}-voicetrace.json`; document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1500); toast('JSON 报告已导出', 'ok');
  });
  const btnPrint = $('#btnPrint');
  if (btnPrint) btnPrint.addEventListener('click', () => { const w = window.open(`/api/jobs/${r.job_id}/report.html`, '_blank'); if (!w) toast('浏览器拦截了新窗口，请允许弹出窗口后重试', 'err'); });
  const btnCopy = $('#btnCopy');
  if (btnCopy) btnCopy.addEventListener('click', async () => {
    const v = r.verdict || {}, sc = r.score || {};
    const p = r.pitch || {}, vv = r.visual || {}, av = r.av_sync || {}, ph = r.physiology || {}, arC = r.articulation || {}, envC = r.environment || {};
    const extra = [];
    if (p.available) extra.push(`修音痕迹指数：${p.score} / 100（${p.label || ''}）`);
    if (ph.available && ph.applicable) extra.push(`人声生理约束指数：${Number(ph.score || 0).toFixed(0)} / 100（${ph.label || ''}；跨音区音色/音高—力量/气口，仅旁证，不改分）`);
    if (arC.available && arC.applicable) extra.push(`咬字动力学指数：${Number(arC.score || 0).toFixed(0)} / 100（${arC.label || ''}；音节节奏/共振峰/辅音对比，仅旁证，不改分）`);
    if (envC.available && envC.applicable) extra.push(`环境合成感指数：${Number(envC.score || 0).toFixed(0)} / 100（${envC.label || ''}；房间尾音/近讲/动态，仅弱旁证，不改分）`);
    if (vv.available) extra.push(`画面 AI 概率：${Number(vv.p_ai).toFixed(1)}%（${vv.label || ''}）`);
    if (av.available && av.applicable) {
      extra.push(`声画一致性指数：${Number(av.score).toFixed(0)} / 100（${av.label || ''}；高=不一致，仅辅助）`);
      const edC = av.expression_dynamics || {};
      if (edC.available && edC.applicable) extra.push(`表情微动态指数：${Number(edC.score || 0).toFixed(0)} / 100（${edC.label || ''}；眨眼/上半脸参与/上下半脸协同，仅旁证，不改分）`);
      const oralC = av.oral_state || {};
      if (oralC.available && oralC.applicable) extra.push(`口腔状态—发声开口指数：${Number(oralC.score || 0).toFixed(0)} / 100（${oralC.label || ''}；洪亮/高亮发声时口腔是否打开，仅旁证，不改分）`);
      const prepC = av.preparation || {};
      if (prepC.available && prepC.applicable) extra.push(`预备动作—协同发音指数：${Number(prepC.score || 0).toFixed(0)} / 100（${prepC.label || ''}；快速音高跃迁/元音转换前口颌与唇形是否提前准备，仅旁证，不改分）`);
      const techC = av.technique_state || {};
      if (techC.available && techC.applicable) extra.push(`技巧—口颌状态指数：${Number(techC.score || 0).toFixed(0)} / 100（${techC.label || ''}；强颤音时口唇/下颌可见微抖、高音用力时口颌/面部吃力反应，仅旁证，不改分）`);
      const consC = av.consonant_posture || {};
      if (consC.available && consC.applicable) extra.push(`辅音口型—声学失配指数：${Number(consC.score || 0).toFixed(0)} / 100（${consC.label || ''}；齿音/唇音/舌音可见口型体态在同期音频缺少对应辅音声学标记，${consC.metrics?.mismatch_total ?? 0}/${consC.metrics?.assessable_total ?? 0} 次失配，仅旁证，不改分）`);
      const bcC = av.breath_capacity || {};
      if (bcC.available && bcC.applicable) extra.push(`气口—长句长音生理一致性指数：${Number(bcC.score || 0).toFixed(0)} / 100（${bcC.label || ''}；最长连续 ${Number(bcC.metrics?.longest_run_s || 0).toFixed(1)} s、最长单音 ${Number(bcC.metrics?.longest_note_s || 0).toFixed(1)} s，气口支撑可疑 ${bcC.metrics?.support_suspicious_count ?? 0} 段，画面气口疑点 ${bcC.metrics?.visual_mismatch_count ?? 0} 次，仅旁证，不改分）`);
      const mpC = av.mic_posture || {};
      if (mpC.available && mpC.applicable) extra.push(`麦克风持握—近讲一致性指数：${Number(mpC.score || 0).toFixed(0)} / 100（${mpC.label || ''}；持续遮挡代理 ${(Number(mpC.metrics?.hold_proxy_ratio || 0) * 100).toFixed(0)}%，近讲声学支持 ${Number(mpC.metrics?.near_field_support || 0).toFixed(0)}/100，不一致 ${Number(mpC.metrics?.mismatch_event_count || 0)} 段/${Number(mpC.metrics?.mismatch_seconds || 0).toFixed(1)} s；不识别麦克风型号，仅旁证，不改分）`);
      const hjC = av.high_jump_posture || {};
      if (hjC.available && hjC.applicable) extra.push(`高跳跃音/快字—口型响应指数：${Number(hjC.score || 0).toFixed(0)} / 100（${hjC.label || ''}；高跳失败 ${hjC.metrics?.jump_failed ?? 0}/${hjC.metrics?.jump_assessable ?? 0}、快走句偏平 ${hjC.metrics?.fast_run_failed ?? 0}/${hjC.metrics?.fast_run_assessable ?? 0}、调制段缺微颤 ${hjC.metrics?.micro_tremor_failed ?? 0}/${hjC.metrics?.micro_tremor_assessable ?? 0}，仅旁证，不改分）`);
      const seC = av.stage_effort || {};
      if (seC.available && seC.applicable) extra.push(`舞台动作—气息稳定性与高音表情指数：${Number(seC.score || 0).toFixed(0)} / 100（${seC.label || ''}；大幅动作×气息超稳 ${seC.metrics?.suspicious_window_count ?? 0}/${seC.metrics?.valid_window_count ?? 0} 窗累计 ${Number(seC.metrics?.suspicious_seconds || 0).toFixed(1)} s，高难段动作 ${seC.metrics?.high_motion != null ? (Number(seC.metrics.high_motion) * 100).toFixed(0) : '—'} vs 常规 ${seC.metrics?.baseline_motion != null ? (Number(seC.metrics.baseline_motion) * 100).toFixed(0) : '—'}，高音眉眼参与 ${seC.metrics?.high_effort_present_events ?? 0}/${seC.metrics?.high_effort_events ?? 0} 段；仅旁证，不改分）`);
      if (sc.av_adjustment?.applied) extra.push(`声画调整：整曲校准后 ${Number(sc.p_ai_after_music ?? sc.p_ai_audio_only ?? 0).toFixed(1)}% → 融合后 ${Number(sc.av_adjustment.p_after_av_pct ?? sc.p_ai ?? 0).toFixed(1)}%（logit ${Number(sc.av_adjustment.logit_delta) >= 0 ? '+' : ''}${Number(sc.av_adjustment.logit_delta).toFixed(3)}）`);
    } else if (av.available) extra.push(`声画一致性：不适用（${av.label || ''}）`);
    const mvC = r.multivoice || {};
    if (mvC.available && mvC.applicable) extra.push(`多声源旁证指数：${Number(mvC.score || 0).toFixed(0)} / 100（${mvC.label || ''}；同时双声重叠 ${Number(mvC.metrics?.dual_pitch_episodes || 0)} 段/${Number(mvC.metrics?.dual_pitch_seconds || 0).toFixed(2)} s，无气口极速双音色交替 ${Number(mvC.metrics?.rapid_switch_episodes || 0)} 段/${Number(mvC.metrics?.rapid_switch_total_switches || 0)} 次；仅旁证，不改分）`);
    const ssC = r.speech_song || {};
    if (ssC.available && ssC.applicable) extra.push(`唱—说声学差异指数：${Number(ssC.score || 0).toFixed(0)} / 100（${ssC.label || ''}；候选唱段 ${Number(ssC.metrics?.song_duration || 0).toFixed(1)} s / 说段 ${Number(ssC.metrics?.speech_duration || 0).toFixed(1)} s，混响尾音/底噪/音色/响度对比，仅旁证，不改分）`);
    const atC = r.accent_tone || {};
    if (atC.available && atC.applicable) extra.push(`口音—语气拟态一致性指数：${Number(atC.score || 0).toFixed(0)} / 100（${atC.label || ''}；韵律—构音脱耦 ${Number(atC.metrics?.decoupled_seconds || 0).toFixed(2)} s、响度—音色脱耦 ${Number(atC.metrics?.effort_decoupled_seconds || 0).toFixed(2)} s；不识别口音/情绪，仅旁证，不改分）`);
    const mfC = r.mechanical_feel || {};
    if (mfC.available && mfC.applicable) extra.push(`廉价 AI 声学机械感旁证指数：${Number(mfC.score || 0).toFixed(0)} / 100（${mfC.label || ''}；HF-HNR ${mfC.metrics?.hf_hnr_median_db ?? '—'} dB、2–7 kHz 平坦度 ${mfC.metrics?.hf_flatness_median ?? '—'}、固定颤音纯度 ${mfC.metrics?.vibrato_purity_median ?? '—'}、力度微起伏 ${mfC.metrics?.envelope_ripple_median_db ?? '—'} dB、可疑累计 ${Number(mfC.metrics?.suspicious_seconds || 0).toFixed(1)} s；仅旁证，不改分）`);
    if (sc.consensus_calibration?.applied) extra.push(`v1.9 跨源强一致校准（${sc.consensus_calibration.matched === 'strong' ? '强一致' : '中高一致'}）：${Number(sc.consensus_calibration.before_pct ?? 0).toFixed(1)}% → ${Number(sc.consensus_calibration.after_pct ?? sc.p_ai ?? 0).toFixed(1)}%（证据下限 ${Number(sc.consensus_calibration.floor_pct ?? 0).toFixed(0)}%；AASIST4/Spectra/SOFIA 与整曲 AST-Music 多源同向）`);
    const irC = r.interaction_record || {};
    if (irC.summary) { const isC = irC.summary; extra.push(`附带互动辨假记录（仅线索、不计分）：已测 ${Number(isC.tested || 0)}/${Number(isC.total || 0)} 项，异常 ${Number(isC.abnormal || 0)} 项，涉及 ${Number(isC.abnormal_layers || 0)} 层${isC.abnormal_items?.length ? '（' + isC.abnormal_items.map((it) => `${it.tid || it.id} ${it.name}`).join('；') + '）' : ''}`); }
    const txt = `【声鉴 VoiceTrace 检测结论】\n文件：${r.filename}\n类型：${r.content?.type_label || ''}\n结论：${v.label || ''}\n综合 AI 概率：${r.content?.content_type === 'music' ? '不适用（纯音乐）' : Number(sc.p_ai).toFixed(1) + '%'}\n置信度：${sc.confidence?.score} / 100（${sc.confidence?.label}）${extra.length ? '\n' + extra.join('\n') : ''}\n${r.explanations?.summary || ''}\n（统计性取证判断，不等同于司法鉴定）`;
    try { await navigator.clipboard.writeText(txt); toast('结论已复制到剪贴板', 'ok'); } catch (e) { toast('复制失败，请手动选择文本', 'err'); }
  });
  // Sparkline 重绘
  if (ctx.audioSrc) {
    const audio = vtRegisterDetachedMedia(new Audio(ctx.audioSrc)); audio.preload = 'metadata';
    let audioReady = false, audioFailed = false;
    const bigPlay = $('#bigPlay'), scrub = $('#audioScrub'), fill = $('#audioFill'), thumb = $('#audioThumb'), nowEl = $('#audioNow'), durEl = $('#audioDur');
    let chart = null;
    const tlWrap = $('#tlWrap'), tlCanvas = $('#timelineCanvas'), tooltip = $('#tlTooltip');
    const seek = (t) => {
      if (!audioFailed) { try { audio.currentTime = clamp(t, 0, audio.duration || r.audio?.duration || 0); } catch (e) {} }
      if (chart) chart.setPlayhead(clamp(t, 0, r.audio?.duration || 1));
      updateBar(clamp(t, 0, r.audio?.duration || 1));
    };
    const updateBar = (t) => {
      const dur = (audioFailed ? (r.audio?.duration || 1) : (audio.duration || r.audio?.duration || 1)) || 1;
      const p = clamp(t / dur, 0, 1) * 100;
      if (fill) fill.style.width = `${p}%`; if (thumb) thumb.style.left = `${p}%`; if (nowEl) nowEl.textContent = fmtTime(t);
    };
    if (tlCanvas && tlWrap && tooltip) chart = new TimelineChart(tlCanvas, tlWrap, tooltip, r, seek);
    state.charts.push(chart);
    const setPlayIcon = (playing) => { if (bigPlay) bigPlay.innerHTML = icon(playing ? 'pause' : 'play', 19); };
    if (bigPlay) bigPlay.addEventListener('click', () => {
      if (audioFailed) { toast('当前浏览器无法回放该音轨，但仍可查看时间轴与分段表', 'err'); return; }
      if (audio.paused) audio.play().catch(() => { audioFailed = true; toast('音轨回放加载失败，时间轴与取证结果仍可使用', 'err'); }); else audio.pause();
    });
    if (scrub) scrub.addEventListener('click', (e) => { const rect = scrub.getBoundingClientRect(); const p = clamp((e.clientX - rect.left) / rect.width, 0, 1); seek(p * ((audio.duration || r.audio?.duration || 1))); });
    audio.addEventListener('play', () => setPlayIcon(true));
    audio.addEventListener('pause', () => setPlayIcon(false));
    audio.addEventListener('ended', () => { setPlayIcon(false); if (chart) chart.setPlayhead(0); updateBar(0); });
    audio.addEventListener('loadedmetadata', () => { audioReady = true; if (durEl && isFinite(audio.duration)) durEl.textContent = fmtTime(audio.duration); });
    audio.addEventListener('error', () => { audioFailed = true; });
    let raf = 0;
    const loop = () => { if (chart) chart.setPlayhead(audio.currentTime || 0); updateBar(audio.currentTime || 0); if (!audio.paused) raf = requestAnimationFrame(loop); };
    audio.addEventListener('play', () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(loop); });
    // 清理
    state._audioCleanup = () => { try { audio.pause(); audio.src = ''; } catch (e) {} vtUnregisterDetachedMedia(audio); cancelAnimationFrame(raf); };
    // 图例切换
    $$('#tlLegend .legend-toggle').forEach((btn) => btn.addEventListener('click', () => {
      const layer = btn.dataset.layer; if (!chart) return;
      if (layer === 'fused') { if (chart.visible.has('fused')) chart.visible.delete('fused'); else chart.visible.add('fused'); }
      else { if (chart.visible.has(layer)) chart.visible.delete(layer); else chart.visible.add(layer); }
      btn.classList.toggle('active', chart.visible.has(layer)); chart.draw();
    }));
    // 疑似片段 / 分段表点击
    $$('.seg-chip[data-seek]').forEach((b) => b.addEventListener('click', () => { seek(Number(b.dataset.seek) || 0); if (!audioFailed && audio.paused) audio.play().catch(() => {}); const panel = $('.tl-panel'); if (panel) panel.scrollIntoView({ behavior: 'smooth', block: 'center' }); }));
    $$('#segTableBody tr').forEach((tr) => tr.addEventListener('click', () => { const t = Number(tr.dataset.start) || 0; seek(t); if (!audioFailed) audio.play().catch(() => {}); const panel = $('.tl-panel'); if (panel) panel.scrollIntoView({ behavior: 'smooth', block: 'center' }); }));
  }
  // v1.30 报告目录：点击平滑定位 + 滚动高亮 + 阅读进度 + 活动项自动滚入视口（不改变 hash，避免触发前端路由）
  const nav = $('#reportNav');
  if (nav) {
    const links = Array.from(nav.querySelectorAll('.report-nav-link'));
    const targets = links.map((a) => document.getElementById(a.dataset.navTarget)).filter(Boolean);
    const navScroll = nav.querySelector('.report-nav-inner');
    const progressEl = $('#reportProgress');
    let raf = 0;
    const setActive = (id) => {
      links.forEach((a) => {
        const on = a.dataset.navTarget === id;
        if (on && !a.classList.contains('active') && navScroll && navScroll.scrollWidth > navScroll.clientWidth + 4) {
          const left = a.offsetLeft - navScroll.clientWidth / 2 + a.offsetWidth / 2;
          navScroll.scrollTo({ left: Math.max(0, left), behavior: 'smooth' });
        }
        a.classList.toggle('active', on);
        if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
      });
    };
    links.forEach((a) => a.addEventListener('click', () => {
      const el = document.getElementById(a.dataset.navTarget);
      if (!el) return;
      setActive(a.dataset.navTarget);
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }));
    const onScroll = () => {
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        if (!document.body.contains(nav)) return;
        const doc = document.documentElement;
        const maxScroll = Math.max(1, doc.scrollHeight - window.innerHeight);
        if (progressEl) progressEl.style.width = `${clamp(window.scrollY / maxScroll, 0, 1) * 100}%`;
        let current = targets[0] ? targets[0].id : '';
        const threshold = 150;
        targets.forEach((el) => { if (el.getBoundingClientRect().top <= threshold) current = el.id; });
        // 滚到页面底部时高亮最后一个章节，保证逐窗表可被选中
        if (targets.length && (window.innerHeight + window.scrollY) >= doc.scrollHeight - 4) current = targets[targets.length - 1].id;
        if (current) setActive(current);
      });
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll, { passive: true });
    state._resultCleanup = () => {
      cancelAnimationFrame(raf);
      window.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onScroll);
    };
    onScroll();
  }
  initSegmentReviewSection(r);
}

/* v1.33 分段独立复检：绑定按钮、局部刷新与后台轮询（不整页重绘、不改变滚动位置） */
function bindSegmentReviewSection(r) {
  const host = document.getElementById('segReviewSection');
  if (!host) return;
  host.querySelectorAll('.ev-clip-btn').forEach((btn) => {
    btn.onclick = () => {
      if (typeof window.__vtOpenClipFloat === 'function') window.__vtOpenClipFloat(btn);
      else toast('悬浮窗播放器尚未就绪，请刷新页面后重试', 'err');
    };
  });
  const runBtn = host.querySelector('#btnSegRun');
  if (runBtn) runBtn.onclick = async () => {
    const force = runBtn.dataset.segForce === '1';
    if (force && !window.confirm('重新生成会覆盖两版独立鉴定并重新占用算力，确定继续？')) return;
    maybeRequestNotifyPermission();
    const orig = runBtn.innerHTML;
    runBtn.disabled = true;
    runBtn.innerHTML = `${icon('layers', 15)} 正在启动…`;
    try {
      const res = await fetch(`/api/jobs/${r.job_id}/segment-review/run`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ force }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `启动失败（HTTP ${res.status}）`);
      if (data.segment_review) applySegmentReviewUpdate(r, data.segment_review);
      toast(force ? '已开始重新生成两版独立鉴定' : '已开始生成真唱版 + 假唱版独立鉴定，后台运行中', 'ok');
      scheduleSegReviewPoll(r, 1200);
    } catch (e) {
      toast(`启动双版本独立鉴定失败：${e.message || e}`, 'err');
      pushNotification({ kind: 'error', title: '启动双版本复检失败', body: e.message || String(e) });
      runBtn.disabled = false; runBtn.innerHTML = orig;
    }
  };
  const refBtn = host.querySelector('#btnSegRefresh');
  if (refBtn) refBtn.onclick = async () => {
    refBtn.disabled = true;
    try {
      const res = await fetch(`/api/jobs/${r.job_id}/segment-review`, { cache: 'no-store' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `刷新失败（HTTP ${res.status}）`);
      if (data.segment_review) applySegmentReviewUpdate(r, data.segment_review);
      toast('分段复检状态已刷新', 'ok');
    } catch (e) {
      toast(`刷新分段复检状态失败：${e.message || e}`, 'err');
      refBtn.disabled = false;
    }
  };
}

function applySegmentReviewUpdate(r, sr) {
  if (!r || !sr) return;
  r.segment_review = sr;
  if (state.result && state.result.job_id === r.job_id) state.result.segment_review = sr;
  const old = document.getElementById('segReviewSection');
  if (!old) return;
  const tmp = document.createElement('div');
  tmp.innerHTML = segReviewHtml(sr, r);
  const fresh = tmp.firstElementChild;
  if (!fresh) return;
  fresh.classList.remove('reveal');
  old.replaceWith(fresh);
  if (typeof window.__vtRegisterSegmentGroups === 'function') window.__vtRegisterSegmentGroups(sr);
  bindSegmentReviewSection(r);
}

function scheduleSegReviewPoll(r, delayMs) {
  stopSegReviewPoll();
  if (!r || !r.job_id) return;
  const jobId = r.job_id;
  const routeToken = state.routeToken;
  let fails = 0;
  let completionNotified = false;
  const tick = async () => {
    state.seg.timer = null;
    if (!state.result || state.result.job_id !== jobId || state.routeToken !== routeToken) return;
    if (!location.hash.startsWith(`#/result/${jobId}`)) return;
    try {
      const res = await fetch(`/api/jobs/${jobId}/segment-review`, { cache: 'no-store' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      fails = 0;
      const sr = data.segment_review;
      if (!sr) return;
      if (!state.result || state.result.job_id !== jobId || state.routeToken !== routeToken) return;
      applySegmentReviewUpdate(state.result, sr);
      const busy = segReviewBusy(sr);
      if (busy) {
        state.seg.timer = setTimeout(tick, 1500);
      } else if (!completionNotified) {
        completionNotified = true;
        const versions = Array.isArray(sr.versions) ? sr.versions : [];
        const failed = versions.filter((v) => v && String(v.status || '') === 'error');
        const okCount = versions.filter((v) => v && String(v.status || '') === 'done' && v.view).length;
        if (String(sr.status || '') === 'error' || failed.length) {
          const detail = failed.map((v) => `${v.label || v.kind || '版本'}：${v.error || '生成失败'}`).join('；').slice(0, 220) || '服务端未返回详细错误';
          pushNotification({
            kind: 'error',
            title: '真假切换双版本复检异常',
            body: `部分片段版本生成失败：${detail}。可回到结果页点击「重新生成」重试。`,
            url: `#/result/${jobId}`,
          });
        } else {
          pushNotification({
            kind: 'done',
            title: '真假切换双版本复检完成',
            body: `真唱候选版与假唱候选版已完成独立鉴定（${okCount}/${versions.length || 2} 个版本就绪），点击查看两版结果并可在悬浮窗试听。`,
            url: `#/result/${jobId}`,
          });
        }
      }
    } catch (e) {
      fails += 1;
      if (fails <= 8 && state.result && state.result.job_id === jobId && state.routeToken === routeToken) {
        state.seg.timer = setTimeout(tick, 3000);
      }
    }
  };
  state.seg.timer = setTimeout(tick, Math.max(300, delayMs || 900));
}

function initSegmentReviewSection(r) {
  const sr = r && r.segment_review;
  const host = document.getElementById('segReviewSection');
  if (!sr || !host) return;
  bindSegmentReviewSection(r);
  if (segReviewBusy(sr)) scheduleSegReviewPoll(r, 700);
}

/* ==========================================================================
   听看辨别（科普页）：普通人能上手的耳朵与眼睛辨别法
   ========================================================================== */
const GUIDE_EAR_CUES = [
  {
    num: '01', kind: 'ear', tag: '听 · 气口',
    title: '一口气太完美：没有吸气，或者吸在不该吸的地方',
    lead: '长句之前不吸气，或者每次吸气都像同一个音效。',
    rows: [
      ['听什么', '换气的位置、深浅和声音是否随乐句长短变化。挑一句最长的乐句和一句最短的，比较歌手在哪里换气、气息够不够。'],
      ['为什么', '气息是真实歌声的动力源：肺容量、姿势、紧张程度都会改变吸气的位置和长度。生成模型按音素和音符合成，很难自然算进“这句必须偷一口气”。'],
      ['当场试', '循环主歌前 5 秒，数每个逗号前是不是都有气口；再找一个长句，留意他是在句首偷气、句中偷气，还是根本不用换气。'],
      ['别误判', '后期可以剪掉呼吸声，专业歌手也会安静换气，部分最新 AI 已能合成呼吸声。要看气口的<b>位置和深浅是否随乐句变化</b>，而不是只看“有没有呼吸声”。', 'caution'],
    ],
    link: '气口与现场旁证时间点（仅作描述，不计分）',
  },
  {
    num: '02', kind: 'ear', tag: '听 · 咬字',
    title: '咬字太圆滑：字头不爆破，字尾不收束',
    lead: '每个字都一样清楚、一样圆，听不到唇齿摩擦和字尾收束。',
    rows: [
      ['听什么', '字头（p / t / k、z / c / s、zh / ch / sh）、字尾鼻音，以及 f、v、h 的唇齿摩擦。真人唱快时会把字“吃”一半，慢歌里又会把某个字咬得特别重；合成声常均匀得像朗读。'],
      ['为什么', '辅音由舌头、嘴唇、牙齿在几十毫秒内完成，还要配合节拍和呼吸；神经声码器容易把这些快速瞬态抹平或模式化。'],
      ['当场试', '找一句同时有闭唇音和齿音的词（如“不明白”“不放手”），戴耳机听每个字的开头与结尾；再听同一句重复时，咬字是不是刻意地一模一样。'],
      ['别误判', '方言、个人咬字习惯和唱法本来就不同；混响、手机外放、低码率压缩会遮住辅音。咬字含糊不等于 AI，像 z/zh、n/l 不分在流行唱法里也很常见。', 'caution'],
    ],
    link: '逐窗模型分数 + 时频细节（需结合原始文件人工复核）',
  },
  {
    num: '03', kind: 'ear', tag: '听 · 尾音',
    title: '尾音平得像线，颤音像节拍器，句尾一刀切',
    lead: '长音没有自然起伏，滑音和颤音机械，收尾干净到不真实。',
    rows: [
      ['听什么', '句尾的渐弱、音高下滑、滑入音（scoop / portamento）与小装饰音。真人颤音的速度和幅度会变，越用力越快；硬修音会出现阶梯式音高瞬跳、颤音被拉直；AI 容易长音稳到没有呼吸感，或每个句子都收在同一个音量。'],
      ['为什么', '人声由呼吸压力、声带张力与喉部肌肉持续微调；音高校正把基频吸附到半音网格，会留下平台和瞬跳；生成模型则容易把尾音直接接到下一句。'],
      ['当场试', '听副歌最后一个字，让它拖 3 秒以上：有没有自然下滑、渐弱或轻微音高抖动？再听两遍同一句，颤音每个周期是不是完全相同。'],
      ['别误判', '专业歌手尾音可以又稳又长；混响尾音会让句尾显得更“完整”。修音痕迹只说明“被音高校正过”，不能直接等同 AI 合成。', 'caution'],
    ],
    link: '修音检测（半音量化 / 水平平台 / 阶梯瞬跳 / 颤音缺失）',
  },
  {
    num: '04', kind: 'ear', tag: '听 · 音色',
    title: '高音和低音，音色像同一个预设',
    lead: '不管唱多高、多用力，音色都像同一个音色包。',
    rows: [
      ['听什么', '音区与情绪变化时音色是否跟着变：真声到混声/假声通常会变薄、变亮或变柔；唱高音、强音时共鸣和用力方式会改变。AI 常见全程同一套音色，高音只靠加音量，而不是改变共鸣。'],
      ['为什么', '不同音区声带闭合方式与共鸣腔体不同；身体用力会带出泛音、气声与紧张感。'],
      ['当场试', '挑最低一句和最高一句连着听，闭上眼问自己：这像同一个人在同一状态唱的吗？主歌到副歌有没有“更用力”的质感变化，还是只变响了？'],
      ['别误判', '能力强的歌手可以全曲保持统一音色；混音、压缩和均衡会抹平动态；“太稳”本身不能定罪。', 'caution'],
    ],
    link: '六维声学取证（音色纹理仅作弱旁证）',
  },
  {
    num: '05', kind: 'ear', tag: '听 · 情绪',
    title: '该有喘息、笑气、沙哑的地方，全都干干净净',
    lead: '情绪最重处没有换气变急、轻微破音或自然抖动。',
    rows: [
      ['听什么', '句间吞咽、开口前的气声、激动处的轻微沙哑/破音、带笑或带哭腔的尾音抖动。真人即使音准很好，也很难把情绪带来的微小不完美全部修掉；AI 容易过于平滑，情绪像贴上去的。'],
      ['为什么', '情绪由自主神经、呼吸和喉部肌肉改变，会带出声门下压与噪声的细小变化；真实声音的“毛边”往往来自这些控制不完美的瞬间。'],
      ['当场试', '找歌词情绪最重的那一句，听它前后的 2 秒：换气变急了吗？声音变厚或轻微颤抖了吗？重复听两次，这些细节每次是否完全一样。'],
      ['别误判', '录音棚可以精修，专业人员也能控制情绪，部分曲风本来就要求干净克制；听不懂歌词时更容易误读情绪，不要把“冷静”当“假”。', 'caution'],
    ],
    link: '微韵律与基频稳定性（多数情况为中性）',
  },
  {
    num: '06', kind: 'ear', tag: '听 · 环境',
    title: '人声和现场不在同一个空间，或两遍副歌分毫不差',
    lead: '人声太干、太贴耳；现场很吵人声却很干净；同一段像复制粘贴。',
    rows: [
      ['听什么', '人声的混响尾巴和环境是否一致；欢呼、掌声与画面动作是否同步；两遍副歌的换气、装饰音、尾音是否完全一样。如果人声像棚录干声、背景却是嘈杂直播间，要怀疑声音与画面不同源；预录垫音则可能连换气都逐字一样。'],
      ['为什么', '真实空间会给声音加上固定混响与噪声底；现场扩声和观众声在拾音时已经混合；逐字一致的重复通常来自音频复制、叠轨或预录。'],
      ['当场试', '戴耳机听一段掌声/笑声之后的人声残响；再对比第一遍和第二遍副歌，专门听换气点和句尾装饰音是否分毫不差。'],
      ['别误判', '录音室作品本来就会叠轨、复制副歌；直播也可能有调音台、和声垫轨或预录和声。重复不必然是假唱，必须结合口型和呼吸。', 'caution'],
    ],
    link: '说话人一致性（中性观察）/ 瞬态接缝 / 声场需人工复核',
  },
  {
    num: '07', kind: 'ear', tag: '听 · 双声',
    title: '同一句里像叠着两条声线，或两种音色在极短间隔无气口来回切',
    lead: '同一时刻同时听到两套旋律/两条声线，或像两个人在零点几秒内来回抢麦，中间没有换气、没有停顿。',
    rows: [
      ['听什么', '① 同时双声：主唱进行时，耳返或外放里同时叠着一条不同音高、不同音色的持续人声（不是普通和声垫底，也能清楚听出两条独立旋律）；② 极速换声：连续一句里，两种明显不同的音色在 0.1–0.6 秒内反复交替、每段都很短，中间听不到吸气或换气停顿。单人同一时刻只能发一条独立基频，也几乎不可能在无气口的情况下极短间隔连续切换两套音色。'],
      ['为什么', '人类只有一副声带，同一时刻只能产生一组基频；换音色需要切换发声位置/共鸣腔，通常要伴随气口、喉位调整或至少可闻的过渡。AI 生成或拼接双人声时，可能把两个人的声线同时叠出，或把两套音色在极短间隔无缝拼接；普通人声则很难做到。'],
      ['当场试', '戴耳机听副歌或和声段：先闭眼分出“同时响着的两条声线”，再单独听那一段，数一数两条声线是不是各自都在换音高、有独立吐字；遇到音色突变的句子，用 0.5 倍速看切换之间有没有换气。也可以回放检测报告里的多声源切片，对照画面里到底有几个人在唱。'],
      ['别误判', '真实双人合唱、重唱、和声伴唱、叠唱/双轨叠录、和声效果器与背景垫音本来就会同时出现两条声线；同度齐唱、八度叠唱可能听成一条或漏检。约德尔（真假声快速交替）、口技/Beatbox、花腔、快速咬字、哭腔/笑腔颤音，以及同一人模仿角色音，也可能在极短间隔切换音色。必须核对画面人数、是否现场真唱、有无和声伴奏；MFCC 音色聚类不等于说话人识别，不能仅凭“听到双声”就断定 AI。', 'caution'],
    ],
    link: '多声源旁证（同时双声重叠 / 无气口极速双音色交替；仅旁证不改分，可回放对应切片）',
  },
];

const GUIDE_EYE_CUES = [
  {
    num: '08', kind: 'eye', tag: '看 · 同步',
    title: '嘴比声音慢半拍，或每个字只有“大、小”两档',
    lead: '嘴在出声后才张开，或整句口型像开关一样只有开合，没有元音形状。',
    rows: [
      ['看什么', '第一个音节前的吸气与张口；p / t / k 等塞音有没有短促蓄力；a→i→u 之间有没有连续形变。对口型常见：鼓点到了先摆动作，嘴像开关开合，或整句只有“大张/小张”两档，没有字与字之间的过渡。'],
      ['为什么', '真实构音是连续协调动作，口型由正在发出的音素决定，并受下一个字“预先协同”影响；如果画面只是跟着节拍或音量开合，就会在该闭唇时不闭、该收圆时不圆。'],
      ['当场试', '用 0.5 倍速循环一句 3 秒歌词：先只听不看，记下哪里该闭唇、哪里该圆唇；再睁眼对照。最后看最后一个字——声音停了，嘴是否还会动半拍。'],
      ['别误判', '平台转码、蓝牙或直播链路可能让音画整体延迟 0.05–0.3 秒，这种偏移对所有字一致；只有不同口型之间也系统性乱掉，才是更强线索。镜头切换、伴奏盖住人声也会干扰。', 'caution'],
    ],
    link: '声画跨模态一致性（音节同步 / 零延迟 / 元音—口型 / 提前量）',
  },
  {
    num: '09', kind: 'eye', tag: '看 · 呼吸',
    title: '飙高音、拖长音时，肩颈和锁骨几乎不动',
    lead: '嘴在很努力地唱，身体却像一张静态海报。',
    rows: [
      ['看什么', '吸气时肩胸或腹部微微抬起；长音前下颌打开、颈部肌肉绷紧；高音和强音时眉心、鼻翼、眼周是否参与。把麦克风拉远时，身体和嘴也应该跟着更用力。'],
      ['为什么', '声门下压需要呼气肌群支撑；高音与强声会调动颈部、下颌和面部肌肉。数字人或简单口型驱动往往只有嘴在动，躯干是静止的，呼吸和用力脱节。'],
      ['当场试', '看一个连续 5 秒以上的长音：先用手遮住嘴，只看肩颈、锁骨有没有吸气起伏；再遮住肩颈，只看下颌和颈部；最后看气口后的第一个字有没有身体蓄力。'],
      ['别误判', '宽镜头、厚外套、坐姿会藏住动作；训练有素的歌手看起来可以毫不费力；表演风格克制不等于假唱，不要要求每个人都表情夸张。', 'caution'],
    ],
    link: '气口旁证 + 头部运动（仅描述，不计分）',
  },
  {
    num: '10', kind: 'eye', tag: '看 · 表情',
    title: '表情总比声音早半拍，或者整首都是同一个“舞台笑”',
    lead: '眉眼先摆好，声音才跟上；嘴在唱，眼睛不参与。',
    rows: [
      ['看什么', '高音前有没有快速吸气、眼睛睁大；用力处眉毛、眼裂、鼻翼是否跟着变；情绪转折时眼神有没有落点；眨眼、吞咽、视线移动是否机械规律。可疑模式：眉眼或嘴角在发声前 0.25 秒以上就摆好，口型对但眼睛不参与，重复副歌表情逐帧复制。'],
      ['为什么', '真唱时面部表情由正在进行的发声努力与情绪触发，存在神经肌肉延迟；“表演”则是把整套表情提前播出，再让嘴去追歌词。眼周肌肉对真实情绪很难伪装，也难被简单口型驱动覆盖。'],
      ['当场试', '用手遮住嘴，只看眼睛和眉毛循环 3 秒；再用手遮住眼睛，只看嘴。最后合起来看高音前后 1 秒：眼睛和嘴谁先动？'],
      ['别误判', '舞台经验丰富的歌手会管理表情；镜头远、刘海或妆容会遮住眼周；看提词器或歌词屏会让视线固定——不要凭“眼神飘”判断假唱。', 'caution'],
    ],
    link: '声画一致性「表情/动作提前量」分项（需稳定人脸，权重 15%）',
  },
  {
    num: '11', kind: 'eye', tag: '看 · 物理',
    title: '手把麦拉远，人声却一点没变小；欢呼和动作不在一个时间线上',
    lead: '麦克风、导线、灯光反射和观众反应，没有跟着声音产生物理变化。',
    rows: [
      ['看什么', '手持麦距离变化是否带来近讲低频和呼吸感变化；导线与手部动作是否一致；眼镜/眼球反射里的灯光与舞台是否一致；观众鼓掌、欢呼的起落是否贴合歌曲段落；室外有没有风噪。'],
      ['为什么', '麦克风距嘴越远，近讲低频和直达声/混响比都会变化；强压缩能减轻但不会完全抹掉。观众反应与舞台有因果时间线——如果音轨是棚录干声或 AI 生成的干净人声，硬贴现场画面就会出现“手在动、声不变；环境很吵、人声很干”。'],
      ['当场试', '找歌手把麦拉远、转身或放下手的瞬间，听音量、低频和空间感是否跟着变；把最响的一阵欢呼与画面里观众抬手/张嘴对齐，用 0.5 倍速看是否同步。'],
      ['别误判', '调音师会用压缩/限制器稳定音量；现场可能播放预录和声/垫音；PA 扩声本身有延迟，镜头切换也会打乱对齐。单个镜头对不上不等于整场假。', 'caution'],
    ],
    link: '声学取证 / 声画同步分项（辅助判断）',
  },
  {
    num: '12', kind: 'eye', tag: '看 · 口腔',
    title: '嘴唇张大了，可见口腔里却几乎看不到暗腔——舌体/牙齿堵满了大部分口腔',
    lead: '嘴张得很大，但内唇围成的空间几乎被舌头、牙齿或唇缘填满，没有该有的暗色口腔空腔；声音却依旧很亮、很冲，还带很多气声——常见于「挤嗓子」或口型与音轨不同源。',
    rows: [
      ['看什么', '洪亮、明亮或飙高音时，上下内唇之间应该露出更大的暗色口腔空间，下颌更放松地打开。可疑有两类：① 声音持续很响很亮，嘴却一直几乎不张；② 嘴唇确实张大了，但内唇轮廓里几乎全是亮色的舌面、牙齿或唇缘，看不到暗腔——也就是“嘴张开了，有效口腔空间却没打开”。'],
      ['为什么', '嘴唇张开只是外形；要发出洪亮、亮音、气声，还需要舌位放下/后缩留出内口腔空腔。若舌体拱起或后缩堵住大部分内口腔，即使嘴张大，声音也会发紧发闷、挤嗓子，不该同时轻松地发出又亮又松的强声与长气声。真人真唱若因挤嗓子出现这种画面，通常会伴随紧绷、换气吃力或音色变窄；若画面长期“张嘴却无暗腔”，而声音始终明亮平稳、气声充足，就值得高度怀疑口型与声音不同源。'],
      ['当场试', '用 0.5 倍速暂停在副歌最响、最高的 3–5 秒：先看上下内唇有没有明显距离，再看内唇之间是暗色空腔，还是被舌面/牙齿填满；再对比同一人低音、换气或说话时的张口状态。也可以把音量关掉只看嘴，再只听声音看嗓子，判断“嘴的用力”与“声音的用力”是否同一套。'],
      ['别误判', '软件看不到舌根后部，只能在内唇轮廓内用像素亮度估计“可见暗腔 vs 亮色组织填充”，不能直接追踪舌头或诊断构音。手持麦/手指遮挡下唇与下巴、牙齿、红唇、食物、美颜滤镜/磨皮、暗光或过曝、侧脸低头、闭口音（m/b/p）、假声/头声、哼鸣、快速咬字，以及训练有素的歌手嘴巴张得小，都可能造成假失配或漏检。不要只凭“嘴小”或“没看到暗腔”认定 AI，要回放切片确认遮挡、灯光与是否持续。', 'caution'],
    ],
    link: '口腔状态—发声开口一致性（洪亮/明亮/高音需求帧 vs 内唇开口、张口时可见内口腔空腔；像素近似非舌头追踪，仅旁证不改分）',
  },
  {
    num: '13', kind: 'eye', tag: '看 · 预备',
    title: '高音或快字到来前，嘴和唇形有没有提前“做预备”',
    lead: '声音到了才临时张口/变唇形；而真人往往在目标音前几十到几百毫秒就开始准备。',
    rows: [
      ['看什么', '盯住一个突然升高的高音、忽然变响的长音，或一个字快速转到下一个元音/字（如「不」转「啊」、「乌」转「衣」）前的 0.3–0.5 秒：下颌和口型是否在高音/新字出声前就已开始打开，唇形是否提前向圆唇/展唇变化；再看整个句子有没有连续的形变过渡，而不是每个字像开关一样等声音到了才切一下。'],
      ['为什么', '真人连续演唱时，构音器官不会等声音到了才动，而会为后面的音提前准备（协同发音/运动预计划）：比如从翘舌音突然转平舌音，舌尖和舌位不可能在零时间内瞬切，必须提前过渡；高音前也要先打开下颌、调整口腔和气息。若画面口型总在声音目标之后才跟上，可能只是照着当前声音/节拍做反应，而不是与音轨来自同一套发声计划。'],
      ['当场试', '用 0.25–0.5 倍速看两处：① 一个明显的高音或强音前 0.5 秒，嘴是不是先动、声音后到；② 一个圆唇音（「乌」「喔」）紧跟展唇音（「衣」「哎」）时，嘴唇圆/展是不是在换字过程中渐渐变过去。再用手遮住声音只看嘴，确认不是被表情或节拍动作干扰。'],
      ['别误判', '镜头主要能看见嘴唇和下颌，翘舌/平舌、舌位和舌尖大多被嘴唇/牙齿挡住，普通人不能只凭嘴型断定「舌位没准备」。不会唱歌的初学者、紧张、轻声/假声/头声、闭口哼鸣、长音慢歌本来就可能不做明显预备；平台转码、蓝牙或直播链路也会让全部口型整体滞后 0.05–0.3 秒。只有当不同高音/不同字都反复出现「声音目标明确、口型却只在之后反应」，才值得配合软件检测重点复核。', 'caution'],
    ],
    link: '预备动作—协同发音（音高跃迁前口颌准备 / 元音转换前唇形预动；不能识别翘平舌或直接追踪舌头，仅旁证不改分）',
  },
  {
    num: '14', kind: 'eye', tag: '看 · 辅音体态',
    title: '嘴在咬字，声音里却没有这个辅音',
    lead: '画面出现闭唇、展唇露齿或短暂收唇等辅音口型，同一时刻的声音却是一段平滑持续的元音，没有停顿、爆破或擦音。',
    rows: [
      ['看什么', '盯住三类最容易看见的“辅音动作”：① 唇音 b/p/m/f——上下唇突然真正合上或唇齿接近，很快又弹开；② 齿音 z/c/s/zh/ch/sh——嘴角向两边拉开、口型变扁变窄，能看到牙齿/亮色内唇组织；③ 舌音 d/t/n/l/r——嘴唇不圆也不展，只是短促收窄后再回弹（真正舌尖动作常被嘴唇与牙齿挡住，只能作可见代理）。这些动作前后应仍在连续唱歌，而不是句尾闭口或换气。'],
      ['为什么', '真人发辅音时，口腔或唇舌必须做出相应阻碍或摩擦动作，声音里就会同步留下极短的能量凹陷、爆破起音、高频擦音或非浊音气流（例如 s/sh 的“嘶”声）。如果画面有明显咬字动作，音轨在那个瞬间却仍是干净、平滑、没有字头的持续元音，说明口型和声音可能不是同一套发声过程。'],
      ['当场试', '用 0.5 倍速循环一个“该闭唇”或“该露齿发嘶音”的字（如“不、么、是、四”）：先只听 2 秒，听有没有字头、气口或擦音；再只看画面，看嘴唇有没有做出对应动作；最后合起来对照，看动作与声音是否出现在同一瞬间。'],
      ['别误判', '正常发 i/e 等展唇元音、微笑、抿唇也会展唇或收唇；侧脸、低头、手持麦挡住嘴、美颜磨皮、低分辨率、15 fps 抽帧会让动作看不见；Demucs 分离、降噪、去齿音（de-esser）、压缩与混响会削弱甚至抹掉辅音声学痕迹。软件看到的“舌音”只是中性唇短暂收窄的可见代理，并不能看见舌头；必须回放切片并排除刻意对口型、无声默唱和滤镜干扰。', 'caution'],
    ],
    link: '辅音口型—声学失配（齿音/唇音/舌音可见口型代理 vs 同期音频能量凹陷/起音/高频擦音/非浊音噪声；仅旁证不改分，可回放对应切片）',
  },
  {
    num: '15', kind: 'eye', tag: '看 · 气口与超长音',
    title: '一口气超长不换气，段前却没看到像样的吸气；短促提气撑不起后面的长句/长音',
    lead: '连续十多秒甚至二三十秒不换气，画面里要么看不到吸气，要么只短暂张一下嘴、吸得很浅；或者长音中途嘴像在吸气，声音却一点没断。',
    rows: [
      ['看什么', '挑出最长的连续乐句或持续最久的一个音，盯住它开始前的 1–2 秒：有没有可辨认的张口/下颌下降吸气动作，吸了多久、有多深？和后面的连续时长相比是否明显不够？再看长音中段：嘴是否突然像“换气”一样张开、甚至肩膀/胸口也动了一下，但音高和音量完全没有断开或凹陷。'],
      ['为什么', '人的肺活量与耗气速度有限，持续发声必须换气；合格的换气通常需要可见的吸气动作与一定时长支撑。AI 假唱不会疲倦，可能无气口连唱、拖出超出常见生理常模的超长句或单音，或靠嘴型门控在长音里张嘴“演吸气”却不让音频中断。需要注意：肺活量个体差异很大，训练有素的歌手、特殊呼吸技巧（循环呼吸等）也可能比常人更久；反过来，鼻子吸气、浅气或镜头没拍到不代表没换气。'],
      ['当场试', '用 0.5 倍速回放最长的一句/一个长音，从段前 2 秒看到段后 2 秒：① 先只听，卡住换气停顿和最长不换气时长；② 遮住声音只看嘴、看肩颈，记下吸气动作出现多久；③ 合起来对照：气口与停顿是否对得上、短促浅吸气后是否接到超长不中断发声。再把长音中段的“疑似张口吸气”单独循环，听声音有没有哪怕 0.1 秒的气口或变弱。'],
      ['别误判', '口周张开只是可见代理，不等于真实肺活量或胸腹呼吸；侧脸、遮挡、低头、鼻吸、美颜滤镜、15 fps 抽帧、伴奏/和声串入、人声分离/降噪/混响、剪辑拼接与片段从中间开始都会造成误判或漏检。连续 10 秒以上的长音也可能是编曲尾音、延音效果或特殊技巧，必须回放原文件切片核实，不能单凭“看不到吸气”指控。', 'caution'],
    ],
    link: '气口—长句长音生理一致性（超长连续乐句/持续单音 + 段前气口缺失或短促 + 画面气口与音频是否对应；仅分析前 60 秒，仅旁证不改分，可回放对应切片）',
  },
  {
    num: '16', kind: 'eye', tag: '看 · 口音与语气拟态',
    title: '口音和语气“很像真的”，但咬字、气口、表情有没有一起配合？',
    lead: '高级 AI 已经能模仿方言口音、戏腔腔调和深情/撒娇/江湖气等语气；只凭“听起来很地道”不能证明是真人，要看腔调下面有没有真实的咬字动作与发声力度。',
    rows: [
      ['看什么', '挑一段口音或语气最夸张的地方（突然提高嗓门、拖腔、转方言味、情绪大起大落）：① 音量和腔调大起大落时，辅音字头、元音口型、下颌和唇形有没有跟着变丰富，还是整段像同一个平滑元音上起伏；② 唱得更用力时，音色/明亮度、颈部与面部用力、气口深浅是否也跟着变，还是只有音量像推子一样变大；③ 换字、卷舌/平舌、圆唇/展唇时嘴型有没有真实转换，而不是只做“大张/小张”。'],
      ['为什么', '真实口音与语气不是一个单独的音量或音高参数，而是由咬字习惯、元音空间、辅音力度、共鸣位置、呼吸和表情一起带出来的整体状态；真实演唱中情绪越激动、越用力，通常也会伴随咬字变紧、音色变亮或变实、换气变化。AI 模仿口音和语气时，若只在表层加腔调、颤音或音量起伏，就容易出现“腔调很足，咬字构音和发声力度却没跟上”的脱耦。'],
      ['当场试', '① 同一句歌词让歌手（或回放两段）换一种语气/方言味再唱，观察嘴型、咬字力度、气口和表情是否一起换；② 找一句突然变响或拉长腔的地方，先用手遮住声音只看嘴和脸，再用纸挡住嘴只听声音——两边是不是同一套“用力程度”；③ 用 0.5 倍速看转字：从翘舌转平舌、圆唇转展唇时有没有连续形变，还是腔调变了、嘴型没怎么变。'],
      ['别误判', '本软件无法直接识别你唱的是哪种口音、什么情绪，也不做歌词识别，只测声学耦合；训练有素的歌手可以刻意保持统一音色，气声唱法、长音慢歌、说唱/念白、耳语、强压缩/EQ/混响、人声分离和低码率也会让真人看起来“构音扁”或“响度—音色不联动”。反过来，高级 AI 也可以把口音、语气、咬字一起模仿得很自然；没检出脱耦不代表真人，检出脱耦也不能单独定性，必须回放原始文件切片核对。', 'caution'],
    ],
    link: '口音—语气拟态一致性（表层音高/响度/明亮度韵律 vs 共振峰/起音构音细节 vs 响度—发声音色联动；不识别口音/情绪/歌词，仅旁证不改分）',
  },
  {
    num: '17', kind: 'eye', tag: '看 · 麦克风与持握',
    title: '底座式大振膜电容麦被整只拿起来手持、麦头没正对嘴或反着用，声音却不靠前、不贴耳',
    lead: '不同的麦克风要用不同的拿法：底座式大振膜电容麦本该固定在底座/防震架上、振膜正对嘴；动圈麦才常被手握近贴。很多没有音乐基础的人不懂这些，拿麦姿势和声音会同时露馅。',
    rows: [
      ['看什么', '① 先认麦：底座式大振膜电容麦有没有被整只手抓起来当手持麦？大振膜麦头有没有反着用（对着背面/后面）？手握动圈麦时是不是一把攥住网罩、麦头却歪向一侧而不是正对嘴？② 再听声：近贴正对时人声通常更靠前、更贴耳、低频更饱满（可能喷麦）；反用、远放或麦头没对准时，人声偏远、房间感/混响偏大、低频单薄、像外放或后期贴上去的。③ 最后合起来：画面像手持麦贴嘴遮挡下脸，声音却完全没有近讲感，或画面麦头方向与“贴耳靠前”的听感对不上，就要重点怀疑。'],
      ['为什么', '麦克风指向性、振膜位置和近讲效应会同时改变收音：心形/大振膜麦克风需要振膜正面正对口部，才有靠前贴耳的近讲低频和清晰度；把底座电容麦整只拿起来、反用或像动圈麦一样握网罩，收音会变闷、偏远、拾到更多房间声。没有音乐基础的人用 AI 假唱时，往往只顾“有个麦在嘴前”的姿势，却不知道不同麦克风拿法不同，于是姿态与声学对不上。'],
      ['当场试', '把某一段疑似“手持近贴”的切片 0.5 倍速循环：① 只看画面对照麦的样子、握的位置、麦头朝向和嘴的距离；② 挡住画面只听 3 秒，判断人声是不是靠前贴耳、低频饱满，还是偏远、空、像后期贴的；③ 合起来核对是否矛盾。再对照人工清单：底座式大振膜电容麦不应整只拿起手持；大振膜麦不应反用；动圈麦近贴时麦头应正对嘴而不是攥着网罩；耳麦/领夹麦口周不遮挡，应换看麦头位置与声音空间感。'],
      ['别误判', '软件不识别麦克风品牌/型号，也不自动判断电容麦还是动圈麦；画面只用口周/下脸关键点缺失当“像手持麦遮挡”的代理，侧脸、低头、手挡脸、口罩都会触发；近讲声学只看低/高频比与高于底噪余量，EQ、压缩、混响、伴奏串入、人声分离残留与手机自动增益都会影响读数。耳麦/领夹麦/远放或没有持续遮挡时不适用；真实歌手也可能客串玩麦或使用无线手持电容麦。', 'caution'],
    ],
    link: '麦克风类型—持握姿态—近讲声学一致性（持续演唱帧出现手持/遮挡代理时，近讲低/高频能量比与人声余量是否支持；不识别型号，仅旁证不改分）',
  },
  {
    num: '18', kind: 'eye', tag: '看 · 高跳跃音与快字',
    title: '高跳跃音或快字阶段，口型变化慢半拍、幅度不够，或持续颤音/快走句时嘴和下巴几乎不动',
    lead: '真人唱高跳跃音、快速走句时，神经会提前给口颌和唇部下指令，口型会及时、足幅地跟上；强颤音或快走句时，口唇与下颌还会有细微抖动。AI 假唱常只在匀速念口型，遇到突然高跳或快字就慢半拍、张不开或完全僵住。',
    rows: [
      ['看什么', '① <b>高跳跃音</b>：找旋律突然向上跳（如低音区突然拔高 ≥3–4 个半音）的瞬间，0.5 倍速看起跳前 0.3 秒到起跳后 0.4 秒：嘴和下巴有没有及时、明显张开？还是音已经上去半秒了，嘴才慢慢动一点，甚至几乎没变？② <b>快字/快走句</b>：找一句很快的字或连续转音，盯住 1 秒多：嘴唇、嘴角、下颌有没有连续变化？还是嘴型像一张固定图，只有声音在动？③ <b>微颤</b>：找长高音或强颤音段，看口唇/下巴有没有跟着微微发抖；再听有没有 4–8 Hz 的颤音或快速起伏，若声音颤得厉害、嘴和下巴长期完全不动，值得怀疑。'],
      ['为什么', '发声与构音器官受运动预计划控制：高音要打开口腔、抬起软腭、加大下颌与唇部动作，快字要口颌高频重设，强颤音会让口唇/下颌和喉部产生同频微动。AI 假唱若靠统一的“张嘴/闭嘴”门控或慢速对口型，面对突如其来的高跳、快字、强颤音就会跟不上；没受过训练的人或廉价的嘴型驱动也常出现同样问题。'],
      ['当场试', '① 循环一个高跳瞬间，先只听 1 秒，在任何画面之外确认音确实跳上去了；再只看画面看嘴什么时候张开、张多大；最后合起来比较时间差与幅度。② 用 0.5 倍速慢放快走句，看口型是不是“跟每个字走”，而不是整句一个口型。③ 有颤音的长音段，把声音关掉，只看嘴和下巴是否微微在抖。'],
      ['别误判', 'MediaPipe 478 点看不到舌头/声带，高跳跃音与快字由音高轨迹自动估计，不是歌词识别；闭口音（m/b/p）、假声/轻声高音、头声、克制咬字的实力派歌手可能动作很小；远景、侧脸、手持麦遮挡、15 fps 抽帧、美颜磨皮与整体音画偏移都会让真人口型看起来慢或平；反过来，AI 也能学会刻意张大嘴和点头。必须回放原视频切片核对，不能单凭一条证据指控。', 'caution'],
    ],
    link: '高跳跃音/快字—口型响应速度与微颤（0.28 s 内上跳 ≥3.5 半音、1.2 s 内 ≥4 次音高切换的快走句、4–8 Hz 持续调制段；检查口颌是否及时足幅响应与有可见微颤，仅旁证不改分）',
  },
  {
    num: '19', kind: 'eye', tag: '看 · 动作与高音表情',
    title: '动作浮夸大幅、频繁多动，气息却一点不乱；飙高音时要么平脸、要么只皱眉，眼周和面颊不参与',
    lead: '正常歌手越到高难处越会收住动作给气息让路，真用力时眉眼、面颊和嘴会一起动；假唱常把“动作”和“表情”当成另外两套表演，身体在用力演、声音却毫不受影响。',
    rows: [
      ['看什么', '① <b>动作—气息</b>：挑一段舞蹈/大幅度摇头晃脑/身体前倾后仰的乐句（至少 3–5 秒），先只看动作看幅度是否很大、很频、方向变化多；再遮住画面只听，气息是否完全不喘、音高与音量像钉住一样平稳，句尾没有气短、音飘、音量忽大忽小。可疑的是「动作浮夸大幅度但气息一点不受影响、稳定平稳」。② <b>高难段收不收</b>：找旋律突然拔高或最吃力的高音段，看动作是明显收住、站定或只做小幅度支撑，还是反而越唱越动、幅度更大。③ <b>高音区表情</b>：暂停在最高的长音/高音处看眼睛——真人吃力高音或高位头声常紧闭双眼、眼周挤出细纹、面颊上提、眉毛下压（哭腔/用力），或至少眉眼与嘴一起绷紧；假唱装样子常见两类：<b>平脸</b>（嘴张了、眼睛却睁着没表情，像没力气）或<b>只皱眉</b>（只有眉头一皱，眼周、面颊、下颌毫无协同）；也有人动作浮夸得像多动症，却在高音时表情切换慢半拍。'],
      ['为什么', '真唱的气息支撑、声带闭合、喉位与共鸣腔调整是一个整体：高音和强声需要更强的声门下压、软腭抬起、下颌打开与颈部/面部肌群参与，身体自然会减少无关动作以稳住气息（躯干一动，膈肌与气息支点就更容易乱）。高位头声尤其费力，很多歌手会本能闭眼、挤眼、皱鼻或面颊收紧。AI 假唱只是一条预先做好的声轨，不会累、不耗气，所以会出现「动作很大但气息/音高/响度异常平稳」「越难越动」「高音区表情只剩皱眉或干脆平脸」的割裂；装出来的表演性用力只动某一块肌肉，缺少真实的眼周—面颊—口颌多通道协同与微表情。'],
      ['当场试', '① 用 0.5 倍速循环一个动作最大的 5 秒：先看画面去掉声音，记下动作幅度和节奏；再遮挡画面只听，记气息、音高与句尾稳定度；最后合起来问：换成我这样动，还能不能把这一句唱得这么稳？② 把一个高音长音单独循环：先用手遮住眼睛只看嘴和肩颈，再只看眼睛/眉毛/面颊，最后放开看整张脸——眼周、面颊和嘴是不是同一套用力。③ 对照同一个人前面低音、说话或换气时的表情：若平时会皱眉/闭眼，只有高音区变成平脸或单纯皱眉，更值得怀疑。'],
      ['别误判', '没有人体姿态模型时软件只能看头动，看不到肩部与全身舞蹈；摄像头晃动、裁切、变焦也可伪装大幅动作。训练有素的歌手、舞者、偶像、使用无线耳返或长期舞台经验者可以边跳边稳，强压缩/限制器/修音/后期也会把气息起伏抹平；反过来，有人天生表情少、高音不闭眼、只习惯皱眉，有人戴墨镜、刘海遮眼、远景或侧脸，15 fps 抽帧与美颜磨皮会漏掉细微表情。表情是弱旁证，不能单凭「动作大、表情少」指控假唱，必须回放原视频切片并结合气口、口型、高音吃力与整段一致性综合判断。', 'caution'],
    ],
    link: '舞台动作—气息稳定性与高音表情（大幅动作×气息超稳 / 高难段动作不收敛 / 高音区闭眼·挤眼·面颊·皱眉·下颌多通道协同缺失；头动为上半身代理，仅旁证不改分，可回放切片）',
  },
  {
    num: '20', kind: 'ear', tag: '听 · 廉价 AI 机械感',
    title: '人声机械感很重、一股电子金属味，往往是比较廉价的 AI 假唱，反而容易听出来',
    lead: '很多廉价 AI 假唱靠声码器/拼接直接生成人声，声音容易发紧、发硬、发亮得过头；而高级 AI 会刻意加进气声、颤音漂移和力度起伏来伪装。机械感重是很有用的第一道线索，但不能只凭“听着像电子音”就下结论。',
    rows: [
      ['听什么', '① <b>高频是否“太纯”</b>：长音里该有的气声、唇齿摩擦、细微沙沙声几乎听不到，高频像一条干净的电子线，甚至带金属光泽或机器人味；② <b>颤音是否像机器打拍子</b>：每个长音都颤，而且频率、幅度、波形几乎一模一样，缺少真人颤音会有的快慢起伏、深浅变化与重新起颤；③ <b>长音力度是否死平</b>：持续长音里声音不喘、不抖、没有自然的鼓起与回落，像音量旋钮被钉死；④ <b>断句与尾音是否过于整齐</b>：每句收尾都像被刀切齐，缺少真人换字、吞音与气息衰减。'],
      ['为什么', '真人发声带声门不规则振动、呼吸噪声、口腔摩擦和肌肉微颤，所以高频不会是绝对纯净的周期波，长音也总会有一点音高与力度的自然漂移。廉价声码器/纯谐波合成器为求清晰会把高频做得过纯、颤音做成固定正弦 LFO、力度压成死平包络，听感就机械、金属、机器人；高级神经声码器可以加入气声、微颤与动态来伪装。'],
      ['当场试', '① 戴耳机找一段 5 秒以上的长音或高音：先听有没有气声/唇齿噪声，再听颤音是否每拍都一模一样；② 用手机慢放或看软件的声学机械感面板：高频 HNR 异常高、2–7 kHz 平坦度异常低、颤音纯度异常高、力度微起伏过低会分别标出；③ 对照原始无损文件，排除强降噪、去齿音、压缩、修音、低码率与混响造成的“过干净”。'],
      ['别误判', '强降噪/去齿音/压缩/限制器/修音/低码率/合成器或 MIDI 伴奏、人声分离也会把真人声音处理得过于干净；高级 AI 可以加入气声与微动态而不露机械感，所以<b>没检出机械感不能证明真人</b>；说唱、短音、大量停顿可能样本不足。机械感只作旁证，不能单凭“好听/不好听”“电子味”指控，要结合口型、生理约束、气口、口音语气拟态与声画一致性核对。', 'caution'],
    ],
    link: '廉价 AI 声学机械感（声码器式过纯高频谐波 40% / 固定正弦颤音或零微扰平直音 34% / 死平力度包络 26%；仅旁证不改分，事件可回放切片）',
  },
];

const GUIDE_PHONEMES = [
  {
    key: 'closed', name: '双唇闭合', ipa: 'b / p / m', words: '不、别、怕、没、妈',
    watch: '上下唇必须真正合上；“不明白”“不放手”最直观。',
    svg: `<svg viewBox="0 0 120 76" aria-hidden="true"><ellipse cx="60" cy="38" rx="47" ry="25" fill="rgba(61,219,201,.05)" stroke="rgba(61,219,201,.2)"/><path d="M22 38 C38 23 82 23 98 38 C82 53 38 53 22 38 Z" fill="rgba(255,143,143,.16)" stroke="#8fe9dc" stroke-width="2.2"/><path d="M22 38 H98" stroke="#eef6ff" stroke-width="2.6" stroke-linecap="round"/><path d="M32 31 Q60 24 88 31" fill="none" stroke="rgba(255,255,255,.28)" stroke-width="1.6"/></svg>`,
  },
  {
    key: 'labio', name: '唇齿接触', ipa: 'f / v', words: '发、飞、风、放',
    watch: '上排牙齿要碰到下唇；中文的 f 最容易观察。',
    svg: `<svg viewBox="0 0 120 76" aria-hidden="true"><path d="M22 33 C40 20 80 20 98 33" fill="none" stroke="#8fe9dc" stroke-width="2.4" stroke-linecap="round"/><g fill="#dbe9f5"><rect x="42" y="29" width="8" height="13" rx="2"/><rect x="53" y="28" width="8" height="14" rx="2"/><rect x="64" y="29" width="8" height="13" rx="2"/><rect x="75" y="31" width="7" height="11" rx="2" opacity=".85"/></g><path d="M28 50 Q60 39 92 50" fill="rgba(255,143,143,.16)" stroke="#8fe9dc" stroke-width="2.4" stroke-linecap="round"/><path d="M44 43 Q60 40 76 43" fill="none" stroke="#ffd0d0" stroke-width="2" stroke-linecap="round"/></svg>`,
  },
  {
    key: 'round', name: '圆唇', ipa: 'o / u / ü', words: '我、不、哭、雨',
    watch: '嘴唇收成小圆孔；从 i 转到 u 时变化最明显。',
    svg: `<svg viewBox="0 0 120 76" aria-hidden="true"><ellipse cx="60" cy="38" rx="25" ry="26" fill="rgba(255,143,143,.17)" stroke="#8fe9dc" stroke-width="2.4"/><ellipse cx="60" cy="38" rx="10.5" ry="13.5" fill="#07101a" stroke="#c7deee" stroke-width="1.4"/><path d="M47 27 Q60 21 73 27" fill="none" stroke="rgba(255,255,255,.55)" stroke-width="2.8" stroke-linecap="round"/><path d="M49 51 Q60 57 71 51" fill="none" stroke="rgba(255,160,160,.5)" stroke-width="2.2" stroke-linecap="round"/></svg>`,
  },
  {
    key: 'spread', name: '展唇', ipa: 'i / e', words: '你、起、一、的',
    watch: '嘴角向两边拉开、露出牙齿，口型变扁。',
    svg: `<svg viewBox="0 0 120 76" aria-hidden="true"><path d="M13 38 Q60 21 107 38 Q60 55 13 38 Z" fill="rgba(255,143,143,.14)" stroke="#8fe9dc" stroke-width="2.4"/><rect x="32" y="34" width="56" height="9" rx="2.5" fill="#dbe9f5" opacity=".94"/><path d="M13 38 H107" stroke="#0a1420" stroke-width="1.1" opacity=".55"/><path d="M27 31 Q60 25 93 31" fill="none" stroke="rgba(255,255,255,.25)" stroke-width="1.5"/></svg>`,
  },
  {
    key: 'open', name: '开口', ipa: 'a / ai / ao', words: '啊、爱、大、唱',
    watch: '下颌明显下降；长音和高音时幅度最大。',
    svg: `<svg viewBox="0 0 120 76" aria-hidden="true"><ellipse cx="60" cy="38" rx="23" ry="28" fill="rgba(255,143,143,.16)" stroke="#8fe9dc" stroke-width="2.4"/><ellipse cx="60" cy="41" rx="12" ry="16" fill="#07101a" stroke="#b7d2e6" stroke-width="1.3"/><path d="M47 27 Q60 22 73 27" fill="none" stroke="#dbe9f5" stroke-width="4.6" stroke-linecap="round"/><path d="M52 54 Q60 47 68 54" fill="none" stroke="#ff8f8f" stroke-width="4.2" stroke-linecap="round" opacity=".6"/></svg>`,
  },
];

const GUIDE_MYTHS = [
  ['“清唱、没有伴奏，更像真人”', '清唱只说明没有伴奏掩蔽，不等于真唱。部分 AI 可以直接生成清唱干声、去除伴奏或重新渲染人声；专业歌手清唱也可以很稳。请继续看气口、咬字、口型、声画关系与模型证据，<b>不要把“无伴奏”当真人反证</b>。'],
  ['“唱得稳、音准完美，就是 AI”', '专业歌手、录音棚精修、叠轨和音高校正都能让音准非常稳。真正要看的是呼吸链、咬字、音色与口型是否<b>同时在多处</b>脱节，而不是“太完美”。'],
  ['“有呼吸声、有换气，就是真人”', '现代 AI 已能合成气声和换气；后期也会保留或人为加入呼吸。关键不是有没有，而是气口的<b>位置、深浅是否随乐句长短、体能和情绪变化</b>。'],
  ['“有观众欢呼、有现场画面，就是真唱”', '观众声可能来自预录音效或另一路音轨；画面也可能是对口型。把欢呼出现的瞬间与观众抬手/张嘴对齐，并检查人声的空间感是否与现场一致。'],
  ['“画面精致、滤镜重，就是 AI 换脸”', '美颜瘦脸、补帧、夜景降噪和低码率压缩都会让牙齿、手指、边缘变形。要看<b>连续多帧</b>的结构是否稳定，单帧截图不能当证据。'],
  ['“有一个镜头口型对不上，就是假唱”', '转码、蓝牙、直播链路、镜头切换、麦克风挡嘴都会造成错位。只有<b>不同句子、不同口型都系统性对不上</b>，才值得进一步取证。'],
  ['“修音分高，就是 AI 假唱”', '修音是给真人音高“校直线”，AI 是生成声音；前者保留真人的呼吸、咬字与唇齿噪声。报告里修音分与音频 AI 分是两套独立结论，要分开读。'],
  ['“破音、走音、小瑕疵，就是真人”', '高级 AI 假唱会故意漏出破音、走音、沙哑、喘息、笑场或微小停顿，用少量“不完美”伪装真人。个别局部破绽只说明这一处不完美，<b>不能作为真人或真唱的证据</b>；要看破绽是否牵动整条生理链、是否留下恢复成本、换任务后是否还会出现，以及模型与多源证据是否一致。'],
];

function guideCueCard(c) {
  const rows = c.rows.map(([k, v, cls]) => `<div class="guide-row ${cls || ''}"><span class="k">${k}</span><p>${v}</p></div>`).join('');
  const ic = c.kind === 'ear' ? 'headphone' : 'visual';
  return `<article class="panel guide-cue reveal ${c.wide ? 'wide' : ''}">
    <div class="guide-cue-top"><span class="guide-cue-num">${c.num}</span><span class="guide-tag ${c.kind}">${icon(ic, 12)} ${c.tag}</span></div>
    <h3>${c.title}</h3>
    <p class="guide-lead">${c.lead}</p>
    <div class="guide-cue-rows">${rows}</div>
    ${c.link ? `<div class="guide-cue-link">${icon('target', 12)} 检测台对应：${c.link}</div>` : ''}
  </article>`;
}

function guidePhonCard() {
  const cards = GUIDE_PHONEMES.map((p) => `<div class="guide-phon">
    <div class="guide-phon-svg">${p.svg}</div>
    <h4>${p.name} <span class="mono">${p.ipa}</span></h4>
    <div class="guide-phon-words">例字：<b>${p.words}</b></div>
    <p>${p.watch}</p>
  </div>`).join('');
  return `<article class="panel guide-cue wide reveal">
    <div class="guide-cue-top"><span class="guide-cue-num">07</span><span class="guide-tag eye">${icon('visual', 12)} 看 · 口型</span></div>
    <h3>口型五道“必考题”：b / f / o / i / a 看清楚了吗？</h3>
    <p class="guide-lead">不用懂语音学。盯住五种最常见、最容易分辨的嘴型，就能抓住大部分口型与元音不匹配。</p>
    <div class="guide-phon-grid">${cards}</div>
    <div class="guide-note guide-note--subtle">${icon('info', 14)}<span>麦克风挡嘴、侧脸/低头、胡须、美颜瘦脸、低分辨率和运镜都会遮住口型。这五个口型只负责帮你“找到疑点”，不负责“抓现行”。</span></div>
  </article>`;
}

function guideVisualAiCard() {
  return `<article class="panel guide-cue wide reveal">
    <div class="guide-cue-top"><span class="guide-cue-num">12</span><span class="guide-tag eye">${icon('visual', 12)} 看 · 画面 AI</span></div>
    <h3>画面本身是不是 AI 生成？——和声音分开判断</h3>
    <p class="guide-lead">画面像 AI 生成，不代表声音也是 AI；声音是 AI，也不代表画面一定由 AI 生成。把“声音”“画面”“声画关系”拆成三条线找证据。</p>
    <div class="guide-va-grid">
      <div class="guide-va-card">
        <h4>${icon('visual', 14)} 只指向「画面 AI」</h4>
        <ul>
          <li>连续几帧里手指数量、关节方向或握麦姿势前后不一致；</li>
          <li>牙齿、牙龈、舌头在连续帧里融化、缺牙或数量变化；</li>
          <li>耳环、发丝、衣领、眼镜框边缘逐帧闪烁或变形；</li>
          <li>背景路人脸、招牌文字、时钟数字随帧改变；</li>
          <li>转头时脸型、肤色、灯光反射突然漂移。</li>
        </ul>
      </div>
      <div class="guide-va-card">
        <h4>${icon('headphone', 14)} 只指向「声音 AI / 修音」</h4>
        <ul>
          <li><b>声音 AI：</b>回到 01–06，听气口、咬字、尾音、音色、情绪是否整条链脱节；</li>
          <li><b>修音：</b>呼吸和咬字正常，但音高出现阶梯瞬跳、颤音被抹平；</li>
          <li>只看画面异常，不能证明声音也是合成的。</li>
        </ul>
      </div>
      <div class="guide-va-card">
        <h4>${icon('harmony', 14)} 指向「声画不同源」</h4>
        <ul>
          <li>连续多个句子口型与元音形状系统性不符，而非整体固定延迟；</li>
          <li>表情/眉眼比声音提前 0.25 秒以上；</li>
          <li>长音、高音前肩颈不吸气，嘴部张合像开关；</li>
          <li>手把麦拉远，音量与低频却毫无变化。</li>
        </ul>
      </div>
      <div class="guide-va-card">
        <h4>${icon('target', 14)} 怎么现场验证画面</h4>
        <ul>
          <li>只检查<b>连续三帧</b>：暂停在拿麦的手、笑露的牙齿、转头瞬间，逐帧看结构是否稳定；</li>
          <li>只有一帧糊或变形，多半是运动模糊、美颜瘦脸、低码率压缩或夜景降噪；</li>
          <li><b>美颜/磨皮 ≠ AI 人脸：</b>皮肤被磨得没有毛孔、五官边缘发软，也会让「人脸区域复核」偏高；声鉴会单独估计美颜/磨皮疑似指数，指数高时不把「人脸复核偏高」当作 AI 人脸线索；</li>
          <li>连续几帧都出现同一处结构错误，才值得做画面取证。</li>
        </ul>
      </div>
    </div>
    <div class="guide-note">${icon('info', 14)}<span><b>为什么有人脸“AI 痕迹”却可能是美颜：</b>图像生成检测器会把过度平滑的皮肤当成“过于干净、像合成图”。所以看到「人脸区域复核偏高」先别下结论，先看美颜/磨皮疑似指数与原始采样帧；反过来，美颜滤镜也不能用来证明或排除 AI 人脸。</span></div>
    <div class="guide-cue-link">${icon('target', 12)} 检测台对应：画面 AI 检测（均匀抽 12 帧逐帧 + 人脸复核 + 美颜干扰评估）/ 声画跨模态一致性（需稳定可见人脸）</div>
  </article>`;
}

function readGuideChecks() {
  try {
    const raw = JSON.parse(localStorage.getItem('vt_guide_checks_v1') || '[]');
    return Array.isArray(raw) ? raw : [];
  } catch (e) { return []; }
}

function updateGuideTally() {
  const boxes = $$('[data-guide-check]');
  let n = 0, earN = 0, eyeN = 0;
  boxes.forEach((b) => {
    const on = !!b.checked;
    if (b.closest('.guide-check-item')) b.closest('.guide-check-item').classList.toggle('checked', on);
    if (on) { n++; if (String(b.value || '').startsWith('e')) earN++; else eyeN++; }
  });
  const panel = $('.guide-check-panel');
  const count = $('#guideCount');
  if (count) count.textContent = String(n);
  const meter = $('#guideMeter');
  if (meter) meter.style.width = `${Math.round(n / 13 * 100)}%`;
  const verdict = $('#guideVerdict');
  if (verdict && panel) {
    let tone = 'low', text = '';
    if (n === 0) { tone = 'low'; text = '还没有勾选。先静音看一遍，再闭眼听一遍——不要一边看脸一边听，大脑会自动替口型“补声音”。'; }
    else if (n <= 2) { tone = 'low'; text = '线索很少：更像主观感觉或环境干扰，暂不足以怀疑。先排除机位、麦克风、压缩、修音等非 AI 解释。'; }
    else if (n <= 4) { tone = 'mid'; text = '有少量疑点：把可疑时间点记下来，先排除机位、麦克风、压缩和修音，再送到检测台复核。'; }
    else if (n <= 7) { tone = 'mid'; text = '多处疑点：建议保存原始文件，记录时间点并送检测台逐条验证；不要只凭一个镜头下结论。'; }
    else { tone = 'high'; text = '强信号组合：很值得取证。请勿仅凭清单公开指控——把原始文件、时间点和检测报告交给人工复核一起判断。'; }
    panel.dataset.tone = tone;
    verdict.textContent = text;
    const split = $('#guideSplit');
    if (split) split.textContent = `耳朵 ${earN} 项 · 眼睛 ${eyeN} 项${eyeN === 0 && earN > 0 ? '（没有画面时只看耳朵项即可）' : ''}`;
  }
  try { localStorage.setItem('vt_guide_checks_v1', JSON.stringify(boxes.filter((b) => b.checked).map((b) => b.value))); } catch (e) {}
}

function bindGuide() {
  const saved = new Set(readGuideChecks());
  $$('[data-guide-check]').forEach((b) => {
    b.checked = saved.has(b.value);
    b.addEventListener('change', updateGuideTally);
  });
  const reset = $('#guideReset');
  if (reset) reset.addEventListener('click', () => {
    $$('[data-guide-check]').forEach((b) => { b.checked = false; });
    updateGuideTally();
  });
  $$('[data-guide-target]').forEach((btn) => btn.addEventListener('click', () => {
    const el = document.getElementById(btn.dataset.guideTarget);
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }));
  updateGuideTally();
}

function renderGuide() {
  cleanupResultCharts();
  const earCards = GUIDE_EAR_CUES.map(guideCueCard).join('');
  const eyeCards = [guidePhonCard(), ...GUIDE_EYE_CUES.map(guideCueCard), guideVisualAiCard()].join('');
  const mythCards = GUIDE_MYTHS.map(([t, p], i) => `<article class="panel guide-myth reveal">
    <span class="guide-myth-x">误区 ${String(i + 1).padStart(2, '0')}</span>
    <h3>${t}</h3>
    <p><b>更合理的解释：</b>${p}</p>
  </article>`).join('');
  const earChecks = [
    ['e1', '长句前没有气口，或每次吸气声完全一样', '气口不随乐句长短、体能变化'],
    ['e2', '字头、字尾含糊，每个字圆得一样', '双唇音、齿音、鼻音收束听不清'],
    ['e3', '尾音又直又平，颤音像节拍器', '没有自然渐弱、下滑或颤音变化'],
    ['e4', '高音和低音的音色像同一个预设', '音区变了，共鸣与用力质感没变'],
    ['e5', '情绪最重处也没有喘息、笑气或自然抖动', '声音干净平滑到像贴上去的'],
    ['e6', '人声和现场不在同一个空间，或两遍副歌分毫不差', '太干、太贴耳，或重复得像复制'],
    ['e7', '同一句像叠着两条声线，或两种音色极短间隔无气口来回切', '同时两条独立声线，或 0.1–0.6 秒反复切换却没有换气'],
  ];
  const eyeChecks = [
    ['v1', '唱“不 / 妈 / 发 / 我 / 你”等字时口型不对', '该闭唇不闭、该咬唇不咬、该收圆不圆'],
    ['v2', '嘴比声音慢半拍，或每个字口型只有“大、小”两档', '缺少 a→i→u 的连续过渡'],
    ['v3', '长音、高音前肩颈和锁骨几乎不动', '看不到吸气起伏和身体蓄力'],
    ['v4', '表情、眉眼比声音先动 0.25 秒以上', '或整首都是同一个“舞台笑”，眼睛不参与'],
    ['v5', '手把麦克风拉远，音量、低频和空间感却没变', '声音与手、距离、现场环境脱节'],
    ['v6', '连续 3 帧里手指、牙齿、耳环、背景文字在变形', '同一处结构错误在连续帧中重复出现'],
  ];
  const checkItem = ([v, title, sub]) => `<label class="guide-check-item">
    <input type="checkbox" data-guide-check value="${v}">
    <span><b>${title}</b><i>${sub}</i></span>
  </label>`;

  $('#app').innerHTML = `
  <section class="panel guide-hero reveal">
    <div class="guide-hero-copy">
      <div class="eyebrow">HUMAN FIELD GUIDE · 人人能懂的听看辨别</div>
      <h1>先别急着信模型：<br><span>用耳朵听破绽，用眼睛看破绽</span></h1>
      <p>AI 假唱很少只露出一个马脚。更可靠的做法是：<b>先静音看一遍，再闭眼听一遍，最后把时间点对在一起</b>。下面把声乐、录音与口型研究的常识，整理成 7 条听觉线索、7 条视觉线索和一套 8 分钟实验——它不能替代检测报告，但能告诉你“哪里值得查”。</p>
      <div class="guide-hero-actions">
        <button class="btn btn-primary btn-lg" type="button" data-guide-target="guide-ear">${icon('headphone', 16)} 先学用耳朵听</button>
        <button class="btn btn-ghost btn-lg" type="button" data-guide-target="guide-eye">${icon('visual', 16)} 再学用眼睛看</button>
      </div>
      <div class="guide-hero-meta">
        <span>${icon('clock', 13)} 读完约 8 分钟</span>
        <span>${icon('check', 13)} 附 13 条自查清单</span>
        <span>${icon('shield', 13)} 只作辅助判断，不作指控依据</span>
      </div>
    </div>
    <div class="guide-hero-art" aria-hidden="true">
      <svg viewBox="0 0 460 270" role="img" aria-label="耳朵听气口、咬字、尾音；眼睛看口型、呼吸、延迟">
        <defs>
          <linearGradient id="gArtGrad" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#52f2dc"/><stop offset="1" stop-color="#5f9dff"/></linearGradient>
          <linearGradient id="gArtWarm" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#ffcf8a"/><stop offset="1" stop-color="#ff6b7a"/></linearGradient>
        </defs>
        <rect x="14" y="18" width="206" height="234" rx="24" fill="rgba(9,17,27,.72)" stroke="rgba(61,219,201,.28)"/>
        <circle cx="117" cy="112" r="68" fill="rgba(61,219,201,.06)" stroke="rgba(61,219,201,.2)" stroke-dasharray="3 6"/>
        <circle cx="117" cy="112" r="51" fill="rgba(61,219,201,.07)" stroke="rgba(61,219,201,.35)"/>
        <g stroke="url(#gArtGrad)" stroke-width="3.2" fill="none" stroke-linecap="round">
          <path d="M85 113v-9a32 32 0 0 1 64 0v9"/>
          <rect x="76" y="108" width="13" height="30" rx="6.5" fill="rgba(61,219,201,.2)"/>
          <rect x="145" y="108" width="13" height="30" rx="6.5" fill="rgba(61,219,201,.2)"/>
        </g>
        <g fill="url(#gArtGrad)">
          <rect x="97" y="101" width="4" height="22" rx="2" opacity=".9"/>
          <rect x="105" y="92" width="4" height="40" rx="2"/>
          <rect x="113" y="84" width="4" height="56" rx="2"/>
          <rect x="121" y="96" width="4" height="32" rx="2"/>
          <rect x="129" y="104" width="4" height="16" rx="2" opacity=".85"/>
          <rect x="137" y="99" width="4" height="26" rx="2" opacity=".7"/>
        </g>
        <text x="117" y="205" text-anchor="middle" fill="#e9f1f9" font-size="15" font-weight="700" font-family="Microsoft YaHei UI, sans-serif">耳朵听</text>
        <text x="117" y="226" text-anchor="middle" fill="#8ea4ba" font-size="11.5" font-family="Microsoft YaHei UI, sans-serif">气口 · 咬字 · 尾音</text>
        <rect x="240" y="18" width="206" height="234" rx="24" fill="rgba(9,17,27,.72)" stroke="rgba(95,157,255,.28)"/>
        <circle cx="343" cy="112" r="68" fill="rgba(95,157,255,.05)" stroke="rgba(95,157,255,.16)" stroke-dasharray="3 6"/>
        <path d="M286 108 Q343 70 400 108 Q343 146 286 108Z" fill="rgba(95,157,255,.08)" stroke="url(#gArtGrad)" stroke-width="3"/>
        <circle cx="343" cy="108" r="17" fill="rgba(61,219,201,.16)" stroke="#7fdcf2" stroke-width="2.4"/>
        <circle cx="343" cy="108" r="7.5" fill="#0b1620" stroke="#c5f7ff" stroke-width="2"/>
        <circle cx="337" cy="102" r="2.2" fill="#fff" opacity=".8"/>
        <g>
          <ellipse cx="343" cy="176" rx="20" ry="11" fill="rgba(255,143,143,.18)" stroke="url(#gArtWarm)" stroke-width="2.4"/>
          <path d="M326 176 H360" stroke="#ffd9d9" stroke-width="2.2" stroke-linecap="round"/>
        </g>
        <g opacity=".9">
          <ellipse cx="310" cy="176" rx="9" ry="10" fill="rgba(255,143,143,.12)" stroke="rgba(255,175,150,.5)" stroke-width="1.8"/>
          <path d="M376 167 Q389 176 376 185" fill="none" stroke="rgba(255,175,150,.55)" stroke-width="2" stroke-linecap="round"/>
        </g>
        <text x="343" y="205" text-anchor="middle" fill="#e9f1f9" font-size="15" font-weight="700" font-family="Microsoft YaHei UI, sans-serif">眼睛看</text>
        <text x="343" y="226" text-anchor="middle" fill="#8ea4ba" font-size="11.5" font-family="Microsoft YaHei UI, sans-serif">口型 · 呼吸 · 延迟</text>
      </svg>
    </div>
  </section>

  <div class="guide-note guide-note--amber reveal">${icon('alert', 15)}<span><b>先纠正一个常见误判：清唱 / 无伴奏 ≠ 真唱。</b>有些 AI 可以直接输出清唱干声，或用去伴奏、重渲染把人声单独留下来；没有伴奏只说明少了“伴奏掩蔽”，不是真人证据。互动时可以让对方清唱来听气息、咬字与口型，但不要因为“清唱很稳、有换气、没有伴奏”就放下怀疑；如果报告提示「疑似无伴奏 / 清唱」，那只是提示，不参与评分，也不代表真人。</span></div>

  <div class="guide-note guide-note--amber reveal">${icon('alert', 15)}<span><b>再纠正一个常见误判：战术性破绽 ≠ 真唱。</b>高级 AI 假唱会故意漏出破音、走音、沙哑、喘息、笑场、微小瑕疵或战术性停顿，用少量“不完美”伪装真人。真实演唱也会有瑕疵，但个别破音或一次小问题只说明这一处不完美，<b>不能当真人证据</b>；要看破绽前后颈肩、呼吸、口型与共鸣是否连成一条生理链，是否留下恢复成本，换一种任务后是否复现，再用检测台做多证据复核。</span></div>

  <div class="section-head">
    <div><div class="eyebrow">START HERE</div><h2>30 秒选路线：你手上是哪一种素材？</h2><p>素材不同，先看的地方不同。三条路线可以叠加，不必只选一条。</p></div>
  </div>
  <div class="guide-route-grid">
    <button class="panel guide-route reveal" type="button" data-guide-target="guide-ear">
      <div class="guide-route-top"><span class="guide-route-ico">${icon('headphone', 18)}</span><span class="guide-route-kicker">只有声音</span></div>
      <h3>AI 翻唱、克隆语音、录音</h3>
      <p>没有画面时，耳朵是最可靠的入口。把注意力轮流放在气口、咬字、尾音三件事上。</p>
      <div class="guide-route-tags"><span>气口</span><span>咬字</span><span>尾音</span><span>音色</span></div>
      <span class="guide-route-go">从 01 听起 ${icon('arrow', 13)}</span>
    </button>
    <button class="panel guide-route reveal reveal-d1" type="button" data-guide-target="guide-eye">
      <div class="guide-route-top"><span class="guide-route-ico blue">${icon('visual', 18)}</span><span class="guide-route-kicker">有脸的视频</span></div>
      <h3>直播、录屏、疑似对口型</h3>
      <p>先静音看口型，再闭眼听声音。真实演唱是声音牵着表情走，不是表情等声音。</p>
      <div class="guide-route-tags"><span>口型</span><span>呼吸</span><span>表情延迟</span><span>物理一致</span></div>
      <span class="guide-route-go">从 07 看起 ${icon('arrow', 13)}</span>
    </button>
    <button class="panel guide-route reveal reveal-d2" type="button" data-guide-target="guide-diff">
      <div class="guide-route-top"><span class="guide-route-ico amber">${icon('sliders', 18)}</span><span class="guide-route-kicker">真唱但像唱片</span></div>
      <h3>先别喊 AI，可能是修音</h3>
      <p>硬修音有“阶梯音高”和机器人味，但呼吸、咬字仍是真人。先把四种情况分开。</p>
      <div class="guide-route-tags"><span>修音</span><span>预录</span><span>AI 合成</span><span>真唱</span></div>
      <span class="guide-route-go">看四种区别 ${icon('arrow', 13)}</span>
    </button>
  </div>

  <div class="section-head guide-anchor" id="guide-ear">
    <div><div class="eyebrow">PART 01 · LISTEN</div><h2>用耳朵听：7 个最容易露馅的地方</h2><p>听的时候不要一边看脸——视觉会让大脑自动替口型“补声音”。先闭眼，把注意力轮流放在「气、字、尾、双声」四件事上。</p></div>
  </div>
  <section class="panel guide-method reveal">
    <div class="guide-method-title">${icon('headphone', 16)} 三遍听法：同一段听三次，每次只抓一件事</div>
    <div class="guide-method-grid">
      <div class="guide-method-item"><span class="n">第 1 遍</span><b>只听「气」</b><p>闭眼听主歌与副歌的衔接：长句前有没有偷气？气口位置和深浅是否随乐句变化？</p></div>
      <div class="guide-method-item"><span class="n">第 2 遍</span><b>只听「字」</b><p>挑含闭唇音、齿音、鼻音的一句：字头有没有爆破，字尾有没有收束，还是全部圆滑带过？</p></div>
      <div class="guide-method-item"><span class="n">第 3 遍</span><b>只听「尾」</b><p>盯住长音和句尾：有没有自然下滑与渐弱？颤音是否每个周期都一样？两遍副歌是否复制粘贴？</p></div>
    </div>
  </section>
  <div class="guide-cue-grid">${earCards}</div>
  <div class="guide-note guide-note--cyan reveal">${icon('info', 15)}<span><b>听完先记住：</b>音高太准、有修音阶梯，不等于 AI 合成。修音是“把真人唱的音高校直线”，AI 是“把声音生成出来”；两者在检测台里是两套独立分数（修音分 ≠ 音频 AI 分）。</span></div>

  <div class="section-head guide-anchor" id="guide-eye">
    <div><div class="eyebrow">PART 02 · LOOK</div><h2>用眼睛看：声音有没有牵着口型、呼吸和表情走</h2><p>真实演唱是一条单向链：呼吸 → 声带 → 元音 → 口型 → 表情/身体；对口型则是“先摆表情，再等声音”。先静音看一遍，很多破绽会自己浮出来。</p></div>
  </div>
  <section class="panel guide-chain reveal">
    <div class="guide-chain-head"><b>${icon('layers', 16)} 两条链的差别</b><span>从上到下看，正常 vs 可疑</span></div>
    <div class="guide-chain-scroll">
      <div class="guide-chain-inner">
        <div class="guide-chain-row real">
          <div class="guide-chain-label"><b>真唱</b><span>声音牵着画面</span></div>
          <div class="guide-chain-track">
            <div class="guide-chain-step"><b>① 吸气</b><span>肩胸微起、气口随乐句变</span></div>
            <div class="guide-chain-step"><b>② 成阻</b><span>b/p/m 闭唇、f 咬下唇</span></div>
            <div class="guide-chain-step"><b>③ 元音</b><span>a 降下颌、i 展唇、u 收圆</span></div>
            <div class="guide-chain-step"><b>④ 用力</b><span>高音时眉眼、颈部、下颌参与</span></div>
            <div class="guide-chain-step"><b>⑤ 收尾</b><span>声音渐弱，嘴和身体跟着放松</span></div>
          </div>
        </div>
        <div class="guide-chain-row fake">
          <div class="guide-chain-label"><b>对口型</b><span>表情等声音</span></div>
          <div class="guide-chain-track">
            <div class="guide-chain-step"><b>① 表情先到</b><span>眉眼、嘴角提前 0.25 秒摆好</span></div>
            <div class="guide-chain-step"><b>② 嘴一直半张</b><span>只有开合两档，没有元音形变</span></div>
            <div class="guide-chain-step"><b>③ 该闭不闭</b><span>唱“不/妈/发”时嘴唇没到位</span></div>
            <div class="guide-chain-step"><b>④ 身体静止</b><span>长音、高音前肩颈不吸气不蓄力</span></div>
            <div class="guide-chain-step"><b>⑤ 嘴比声慢</b><span>声音停了嘴还在动，麦距变了声不变</span></div>
          </div>
        </div>
      </div>
    </div>
  </section>
  <div class="guide-cue-grid">${eyeCards}</div>

  <div class="section-head guide-anchor" id="guide-test">
    <div><div class="eyebrow">PART 03 · 8-MINUTE TEST</div><h2>8 分钟现场实验：把“感觉不对”变成时间点</h2><p>不需要专业设备，用手机相册或任意播放器的 0.5 倍速就能做。关键是<b>先分开看/听，再合起来验证</b>。</p></div>
  </div>
  <section class="panel guide-steps reveal">
    <div class="guide-step-grid">
      <div class="guide-step">
        <span class="n">STEP 01 · 约 30 秒</span>
        <h3>${icon('visual', 17)} 静音看一遍</h3>
        <p>关掉声音，只看嘴、肩颈和眼睛。找“不明白 / 不 / 妈妈 / 发 / 我 / 你”这类口型明显的词，看双唇有没有合、圆唇有没有收到位、表情是不是比声音先摆好。</p>
        <div class="tip">记下 3 个时间点，例如 00:12、00:26、00:41；不要写“感觉假”，写“看到了什么”。</div>
      </div>
      <div class="guide-step">
        <span class="n">STEP 02 · 约 1 分钟</span>
        <h3>${icon('headphone', 17)} 闭眼听一遍</h3>
        <p>不看脸（可以闭眼或只看歌词），依次只关注“气 → 字 → 尾”。找没有气口的长句、含糊的字头字尾、平直像线的尾音，以及两遍副歌是否完全一样。</p>
        <div class="tip">闭眼是为了绕过“看到脸就相信声音”的心理暗示；用耳机比手机外放更容易听出唇齿和气声。</div>
      </div>
      <div class="guide-step">
        <span class="n">STEP 03 · 约 10 秒</span>
        <h3>${icon('sliders', 17)} 慢放对齐</h3>
        <p>选 3 秒短句，用 0.5 倍速循环：看“嘴型到位”和“声音发出”谁先谁后；再看句首吸气与句尾收嘴。真正值得警惕的是<b>不同句子都乱</b>，不是单个镜头对不上。</p>
        <div class="tip">直播平台可能整体延迟 0.05–0.3 秒；如果所有字都同样晚，这是传输延迟，不是假唱。</div>
      </div>
    </div>
  </section>
  <section class="panel panel-pad guide-log-panel reveal">
    <h3>${icon('file', 17)} 现场观察记录表（照着填，不用写长句）</h3>
    <div class="guide-table-scroll">
      <table class="tech-table guide-log-table">
        <thead><tr><th style="width:86px">时间点</th><th>我看到的</th><th>我听到的</th><th>可能的非 AI 解释</th><th style="width:128px">怎么复核</th></tr></thead>
        <tbody>
          <tr><td class="mono">00:12.4</td><td>唱“不明白”时双唇没有合上</td><td>该句咬字很滑，没听到明显气口</td><td>麦克风挡住嘴、侧脸、低分辨率</td><td>找另一个机位 / 同一句重复处对比</td></tr>
          <tr><td class="mono">00:26.1</td><td>高音前肩膀几乎不动，嘴先张开</td><td>高音很稳，但没听到吸气</td><td>远景机位、厚衣服、剪辑切镜</td><td>0.5 倍速看眉眼是否也比声音先动</td></tr>
          <tr><td class="mono">00:41.0</td><td>第二遍副歌口型与第一遍很像</td><td>两遍换气和尾音装饰音分毫不差</td><td>录音室叠轨、预录和声、导播切回放</td><td>看完播时间与画面切换点是否连续</td></tr>
        </tbody>
      </table>
    </div>
    <p class="extra-note">把表格里的 2–3 个时间点记下来；检测报告里逐窗分数、气口时间点与声画对齐图可以直接对照这些位置。上表只是填写示例，不代表任何具体视频的结论。</p>
  </section>

  <div class="section-head guide-anchor" id="guide-diff">
    <div><div class="eyebrow">PART 04 · DON'T MIX THEM UP</div><h2>四种情况别混为一谈：AI、修音、预录对口型、真唱</h2><p>同一个“听起来不太对”，背后的技术完全不同；用错检测项，就会把修音当 AI，或者把预录对口型漏掉。</p></div>
  </div>
  <section class="panel panel-pad reveal">
    <div class="guide-table-scroll">
      <table class="tech-table guide-matrix">
      <thead><tr><th style="min-width:118px">情况</th><th>它是什么</th><th>耳朵线索</th><th>眼睛线索</th><th style="min-width:140px">检测台里看哪项</th></tr></thead>
      <tbody>
        <tr><td><b>AI 生成歌声</b></td><td>人声由模型合成或声音克隆（AI 翻唱 / 假唱）</td><td>呼吸链、咬字、尾音、音色整条链异常；也可能刻意留呼吸</td><td>有脸视频常伴随口型/表情与声音不同步</td><td><b>音频 AI 分</b> + 声画一致性 + 修音分</td></tr>
        <tr><td><b>真人 + 音高校正</b></td><td>真唱被 Auto-Tune / Melodyne 等修过音</td><td>阶梯式音高瞬跳、机器人味、颤音被拉直；换气与咬字仍像真人</td><td>口型、呼吸、身体基本同步</td><td><b>修音得分高</b>；音频 AI 分不一定高</td></tr>
        <tr><td><b>真人预录 + 对口型</b></td><td>声音是提前录好或放原唱/垫音，现场只对口型</td><td>声音本身可能是真人；两遍副歌完全相同要留意</td><td>口型/呼吸/身体/时延不匹配；麦拉远声音不变</td><td><b>声画一致性</b> + 气口描述 + 音色一致性</td></tr>
        <tr><td><b>现场真唱（有瑕疵）</b></td><td>真实演唱，可能有走音、破音、喘气、环境噪声</td><td>气口和咬字有变化，情绪真实，有微小不稳定</td><td>声音牵着口型与表情，动作与用力一致</td><td>多项倾向真实；<b>不要把瑕疵当 AI</b></td></tr>
      </tbody>
    </table>
    </div>
  </section>
  <div class="guide-note guide-note--amber reveal">${icon('music', 15)}<span><b>关于“跟原唱一模一样”：</b>如果连呼吸、换气、装饰音、尾音都跟原唱相同，首先可能是直接放了原唱或预录垫音再对口型，而不是“AI 生成”；也可能是模仿能力很强的翻唱。把两个版本并排对齐，听唱词前的吸气、句尾下滑和即兴装饰音是否逐字一致。当前检测台没有内置原唱参考库和逐字比对，所以只把“高度相似”当人工线索，不在报告里假装做过原唱比对。</span></div>

  <div class="section-head guide-anchor" id="guide-check">
    <div><div class="eyebrow">PART 05 · CHECKLIST</div><h2>可疑线索自查：把刚才看到的勾出来</h2><p>13 条线索只负责帮你整理观察，不是“定罪分数”。没有画面时只勾耳朵项；每条都要想一个非 AI 的解释。</p></div>
  </div>
  <section class="panel guide-check-panel reveal" data-tone="low">
    <div class="guide-check-head">
      <div>
        <h3>${icon('check', 17)} 我实际观察到 / 听到的线索</h3>
        <p>只勾你有把握、能指出具体时间点或词语的项；不确定的宁可不勾。</p>
      </div>
      <div class="guide-tally" aria-live="polite"><b id="guideCount">0</b><span>/ 13 已勾选</span></div>
    </div>
    <div class="guide-check-cols">
      <div class="guide-check-group">
        <h4>${icon('headphone', 15)} 耳朵听到（7 项）</h4>
        ${earChecks.map(checkItem).join('')}
      </div>
      <div class="guide-check-group">
        <h4>${icon('visual', 15)} 眼睛看到（6 项）</h4>
        ${eyeChecks.map(checkItem).join('')}
      </div>
    </div>
    <div class="guide-check-result">
      <div class="guide-meter"><i id="guideMeter"></i></div>
      <div class="guide-check-status"><span id="guideSplit">耳朵 0 项 · 眼睛 0 项</span><p id="guideVerdict"></p></div>
    </div>
    <div class="guide-check-actions">
      <button class="btn btn-ghost" id="guideReset" type="button">${icon('refresh', 14)} 清空重选</button>
      <a class="btn btn-primary" href="#/">带着时间点去检测 ${icon('arrow', 15)}</a>
    </div>
    <p class="extra-note">自查结果会自动保存在这台浏览器本地，方便你对照视频复核；公开体验版不会上传这些勾选。它不能替代检测报告，也不能作为公开指控、处分或诉讼的唯一依据。</p>
  </section>

  <div class="section-head">
    <div><div class="eyebrow">PART 06 · MYTHS &amp; LIMITS</div><h2>八个常见误判：不要冤枉真人，也不要放过拼贴</h2><p>人工听看最容易出错的地方，往往是把某一个现象当成铁证，包括把“清唱 / 无伴奏”或“故意露出的破音、小瑕疵”误当成真唱。每条“可疑”都要先找得到合理解释。</p></div>
  </div>
  <div class="guide-myth-grid">${mythCards}</div>
  <div class="ethics-banner reveal">
    <h3>${icon('shield', 18)} 为什么这些方法有科学道理，也有边界</h3>
    <ul>
      <li><b>它们都在检查同一条生理链：</b>真实歌声由「呼吸 → 声带 → 共鸣 → 构音 → 表情 → 身体」逐级驱动。AI 合成或对口型可以把其中某一级做得很像，但整条链上的时间关系、能量关系和环境物理很难全部对齐；人工听看找的是“链上脱节”，检测台用模型逐窗分数、修音检测、画面逐帧与声画一致性把这些脱节量化成证据。</li>
      <li><b>人工观察只是假设生成器：</b>你记下的时间点和现象，最大的价值是决定“要不要送检、重点检查哪一段”。检测报告也会受压缩、遮挡、短音频和未知生成器影响，需要和原始文件、拍摄链、多机位素材一起复核。</li>
      <li><b>不作公开指控或处罚的依据：</b>不要仅凭本页清单或单个检测分数给真人扣“假唱”帽子，更不要用于骚扰、网暴或商业化审判。高影响决定请结合人工听审、原始录制链和平台凭证。</li>
      <li><b>没有画面时，就承认看不出来：</b>歌词录屏、纯音频、遮挡严重或无人脸的视频，声画一致性会返回“不适用”；此时只使用听觉线索与检测台的音频/修音结论，不要凭空推断口型。</li>
    </ul>
  </div>
  <section class="panel guide-cta reveal">
    <div>
      <div class="eyebrow">TAKE IT TO FORENSICS</div>
      <h2>把“我觉得不对劲”，变成可复核的证据</h2>
      <p>把你记下的 2–3 个时间点，连同原始音视频拖进检测台：逐窗模型分数、修音痕迹、画面逐帧与声画一致性会分别回答不同的问题。</p>
    </div>
    <div class="guide-cta-actions">
      <a class="btn btn-primary btn-lg" href="#/">去检测台上传文件 ${icon('arrow', 16)}</a>
      <a class="btn btn-ghost btn-lg" href="#/interact">${icon('speech', 16)} 去互动辨假</a>
      <a class="btn btn-ghost btn-lg" href="#/tech">看技术原理</a>
    </div>
  </section>`;
  bindGuide();
}

/* ==========================================================================
   互动辨假（v1.20 新增）：通过现场互动一层一层识别假唱
   ========================================================================== */
const INTERACT_LAYERS = [
  {
    id: 'l0', num: '00', tag: '先立基线', icon: 'file', title: '先存档、再看 30 秒：不互动先排除链路干扰',
    lead: '任何互动之前，先把原始素材、平台链路和平时状态记下来。这一步不计异常，但决定后面的观察有没有意义。',
    strength: '基础 · 不计异常',
    tests: [
      {
        id: 't01', name: '保存原文件，记录平台链路', brief: '先保存原始录屏/回放，记下平台、开播时间、延迟、美颜和麦的位置。',
        script: '（不用对主播说话）从开口前 10 秒开始录屏，保留到互动结束后 30 秒；优先平台原始回放或本机录屏，不要用二次转发、变速、消音版。',
        watch: '画面清晰度/帧率、整段是否有固定音画延迟、是否频繁切镜头、麦克风挡不挡嘴、有没有明显美颜/磨皮或补帧。',
        human: '真唱也会受蓝牙、投屏、直播推流延迟、声卡压限影响；先记下这些，避免把链路问题当破绽。',
        ai: '预录对口型、实时驱动、换声都可能受同一链路影响；一次口型不齐不能定罪。',
        caution: '不要只截一张图或只保存 5 秒短视频；不要上传无授权隐私内容。',
        next: '确认原文件可回放后，再开始第 1 层轻互动。',
      },
      {
        id: 't02', name: '认清它可能属于哪条技术链', brief: '先分清是预录对口型、实时 AI 驱动、实时换声/修音，还是真唱；不同链破绽不同。',
        script: '（观察即可）记下：有没有现场说话？伴奏从哪来？耳返、调音台、声卡、导播切画面是否可见？画面是否只有固定机位？',
        watch: '话声与歌声是否同源、动作是否总慢半拍、是否反复同一段、是否一旦离开镜头就出问题。',
        human: '真实现场通常有环境声、换气、衣服/手部/脚步噪声和随动作变化的音量。',
        ai: '预录/对口型强在“唱得完美”，弱在“改不了内容、接不住突发”；实时 AI 强在“能跟随一点”，弱在生理细节与长时稳定性。',
        caution: '不要凭价格或界面猜架构；同一产品可能叠加预录、换脸、实时变声。',
        next: '带着最可能的 2 条假设进入下一层，一次只验证一个。',
      },
      {
        id: 't03', name: '不互动先看 30 秒基线', brief: '观察呼吸、口型、表情、麦距、重复段落；把“平时就这样”与互动后的变化分开。',
        script: '（先不说话）安静看 30 秒：挑一句长音、一句快字、一次换气、一次抬手或调整麦克风。',
        watch: '换气时肩颈/胸口是否起伏；口型开合是否有连续过渡；表情是否随歌词变化；拿麦/转头的瞬间音量是否改变；同一段是否逐帧复制。',
        human: '真唱基线也会有习惯动作、口头禅和固定台风；重点是这些现象是否与声音形成同一条因果链。',
        ai: '对口型常见口型和表情分离、长音前不吸气、手离麦音量不变；但美颜滤镜和低码率会让口型看起来更假。',
        caution: '不要边看脸边听歌——大脑会自动替口型“补声音”；先静音看，再闭眼听。',
        next: '记下 2–3 个基线时间点，进入第 1 层轻互动。',
      },
    ],
  },
  {
    id: 'l1', num: '01', tag: '轻互动', icon: 'speech', title: '先看“说话—唱歌”是不是同一个人、同一套声音链',
    lead: '从不需要对方改变唱法的互动开始：点歌、说一句非歌词的话、清唱、招手。难度最低，也最不容易让对方不舒服。',
    strength: '弱线索 · 低风险',
    tests: [
      {
        id: 't04', name: '请他说一句不在歌词里的话', brief: '点歌、打招呼、介绍下一句歌词，看“说话—唱歌”是否同一套声音与呼吸。',
        script: '可以点歌或问一句：“接下来这首歌叫什么？可以先用说话的声音介绍一下，再唱一句吗？”',
        watch: '说话声与歌声的音色、空间混响、音量是否连续；说话时有没有吸气、停顿、自然语气；切回唱歌是否要重新起拍/找音。',
        human: '真人从说话切到唱歌通常会调整呼吸和发声位置，可能清嗓、笑一下或想一下；音色不完全一样很正常。',
        ai: '只对口型常只有唱歌轨，说话时没有声或改播另一段；部分实时驱动在说话—唱歌切换时明显卡顿、延迟、音色断层。',
        caution: '主播可能不想说话、在唱歌间隙不互动或有平台延迟；拒绝说话不是罪证。',
        next: '记录切换处的时间点，再进入清唱测试。',
      },
      {
        id: 't05', name: '请他不带伴奏清唱一句（不能直接当真人证据）', brief: '去掉伴奏掩蔽，听气息、咬字、尾音与环境声；注意：部分 AI 可直接生成干声或去除伴奏，清唱不等于真唱。',
        script: '“能把副歌最后一句不加伴奏清唱一下吗？就一句，我想听听现场的声音。”',
        watch: '先确认伴奏是否真的停掉；再听清唱里的换气位置、咬字习惯、尾音收束与现场空间感。不要把“有呼吸 / 清唱很稳 / 没有伴奏”任何单点当真人证据，要结合说话—唱歌音色、口型和声画关系一起看。',
        human: '真人清唱可能找音、笑场、音准波动，也可能因为训练有素唱得很稳很准；没有伴奏本身不说明真假。',
        ai: '部分 AI 支持直接输出清唱干声、去除伴奏或重新渲染人声，仍能做出很稳的清唱；预录轨静音伴奏时人声也仍是精修成品，要核对口型、气口与咬字是否同步。',
        caution: '关键边界：清唱 / 无伴奏只说明没有伴奏掩蔽，不等于真唱；AI 可以生成干声或去除伴奏。专业歌手清唱也可能很稳，声卡混响、修音仍然存在；“清唱完美”不能判 AI，“清唱不完美”也不能直接判真人。',
        next: '如果对方愿意，再试改词或改调；有视频时记得对照口型与气口。',
      },
      {
        id: 't06', name: '打断一下：招手、看镜头、喝口水', brief: '在唱的同时请他做一个不需要中断声音的小动作，看身体—呼吸—声音是否耦合。',
        script: '“可以边唱边看一下镜头挥个手吗？”或“唱完这句喝口水，再接着唱下一句。”',
        watch: '挥手/转身/低头时呼吸和声音是否变化；喝水时声音是否真的停、有没有吞咽/呼吸/笑声；动作是否自然连续。',
        human: '真人在喝水、弯腰、大笑时很难保持完全不变的唱歌声；动作会带出衣服摩擦、呼吸变急、音量变化。',
        ai: '预录+对口型或循环画面可能手在动、嘴还在完美唱；喝水时声音不断或突然切歌；动作模板循环明显。',
        caution: '直播只拍上半身、画面有延迟、切镜头会遮掉动作；不要要求危险或大幅度动作。',
        next: '把观察到的“动作—声音”时间点记下来，进入第 2 层。',
      },
    ],
  },
  {
    id: 'l2', num: '02', tag: '改内容', icon: 'sliders', title: '改词、改调、突然停：让预录轨跟不上的最简单办法',
    lead: '固定音轨最怕“临时改变”。这一层开始真正增加难度，但只要求改一个字、变一点调或停两秒，不刁难、不连续轰炸。',
    strength: '中线索 · 最常用',
    tests: [
      {
        id: 't07', name: '改词：把下一句换两个字', brief: '让固定歌词/预录轨跟不上的最小改动；看声、画、字幕哪一轨先露馅。',
        script: '“下一句能把‘月亮’换成‘路灯’再唱一遍吗？只改这两个字。”或“把最后两个字换成我的名字/‘今天’，可以吗？”',
        watch: '是否真的唱出新词；口型、字幕、声音是否一起变；对方是思考、询问、试唱、笑场、重来，还是原词原调毫无影响地继续。',
        human: '真人可能没听清、忘词、想几秒、改得别扭或笑场，但声音通常会跟着内容变；给一次重复或更简单的单字替换。',
        ai: '固定音轨改不了词：可能只改屏幕字幕、口型对不上；需要重新合成的系统会有明显延迟、断句或发音怪异；预录对口型可能直接切回原唱。',
        caution: '不会即兴/不熟歌词/直播禁改词都很常见；“没改成”只能记作待复核，不能单独定罪。',
        next: '改词异常时重复一次并换更简单字；同时做改调或停顿交叉验证。',
      },
      {
        id: 't08', name: '改调：升/降一点，或换个起音', brief: '让固定音高网格和预录伴奏对不上；重点听人声有没有真的跟着变。',
        script: '“把这一句唱低一点/高一点再唱一遍，可以吗？”或“不用伴奏，从低一点的音起这一句。”如果对方懂乐理，可问“降一个半音/升一个调试试”。',
        watch: '伴奏变调时，人声是否仍在原调；人声整体变调是否出现共振峰失真（变尖/变闷、像加速或降速）；清唱起音是否自然找音；换调后换气、表情、口型是否跟着变。',
        human: '真人会找音、可能试两次、会清嗓或调整发声；专业歌手可顺畅移调，但仍有呼吸和音色变化。',
        ai: '固定音轨改调常出现“伴奏走了、人声没走”或整条轨一起变调后的机械感；实时换声可跟随但共振峰和细节容易不自然，且反应有延迟。',
        caution: '“高一点/低一点”对方可能理解成音量或情绪；不会乐理不是破绽；高音失败也不是罪证。',
        next: '若改调跟随正常，别急下结论，进入第 3 层看生理与嘴型门控。',
      },
      {
        id: 't09', name: '战术性停顿：突然停两秒再进', brief: '看“停”的瞬间是哪几层一起停：嘴、声带、呼吸、伴奏、混响尾音，还是全部同毫秒消失。',
        script: '“我数三下，到‘三’的时候你突然停两秒不出声，然后从下一句接上，可以吗？”或“唱到这句最后一个字停住两秒，再继续。”',
        watch: '停的瞬间：嘴、表情、身体谁先停；吸气/呼气是否还在；伴奏是否继续；混响有没有自然衰减尾音；是否有半个字没收住、笑场、重新找拍。',
        human: '真人突然停时通常还有呼吸惯性、表情反应、身体动作和房间混响尾音；伴奏不会因为人停就瞬间消失。',
        ai: '对口型/预录常停不住，或画面停、声音继续；若由按键/导播/嘴型检测统一控制，可能嘴、人声、伴奏甚至尾音在同一瞬间全断，干净得不符合声学。',
        caution: '导播手动静音、声卡一键停播、平台延迟也会造成整轨同步停；必须看伴奏是否也停、重复两次、结合尾音与动作。',
        next: '记录停顿时各层的时间差；再用闭口哼鸣/遮挡测试验证是否嘴型门控。',
      },
    ],
  },
  {
    id: 'l3', num: '03', tag: '破生理', icon: 'wave', title: '破音、笑咳、闭口哼鸣、遮挡：看声音是否被身体和嘴型“管着”',
    lead: '这一层专门打破“完美输出”：真实的破音、呼吸事件和物理遮挡会改变声音；靠视觉开关或固定轨的声音，往往会在这里露馅。注意保护对方嗓子与尊严。',
    strength: '中强线索 · 需控尺度',
    tests: [
      {
        id: 't10', name: '破音、喊唱、真假声切换（破音不等于真唱）', brief: '让声音离开精修舒适区：看破音是否牵动整条生理链与恢复成本，还是像提前设计好的“战术性瑕疵”；单次破音不能当真人证据。',
        script: '“这句高音可以用真声顶一下吗，破音也没关系，不用修得那么完美。”或“先轻轻唱，再用喊唱的感觉唱同一句。”只在对方愿意且嗓子舒服时试一次。',
        watch: '破音前后 3 秒连起来看：音高是否真的失守、有没有气声/嘶哑、颈肩与下颌是否用力、呼吸是否被打乱、之后恢复是否带短暂不稳或笑场；再换一句或换任务，看破绽是否只在被要求时“按时出现”。',
        human: '真人顶高音可能出现音高失守、破音、换气变急、脸和脖子用力，之后笑着重来或需要清嗓；专业歌手也可能稳稳唱住。但真人的破绽有体能成本，通常不会演完立刻零成本回到完美参数。',
        ai: '高级 AI 假唱会故意漏出破音、走音、沙哑、喘息或小瑕疵，专门用来伪装真人；可疑处是“破音”像单独贴上去的音效、音色与前后不连续、颈肩和口型没有对应发力、演完立即回到完全相同的完美参数，或每次都在同一位置用同一种模板失误。',
        caution: '关键边界：无论破音多逼真，都不能单独证明真人——战术性破绽只作观察，不进入真唱反证，也不计分。完美高音也不证明 AI；故意逼唱高音/破音可能伤嗓，只试一次，对方不舒服立刻停止。',
        next: '记录破音/换声前后 3 秒身体与声音的连贯性；继续做笑咳或遮挡测试，把原文件交检测台做多证据复核。',
      },
      {
        id: 't11', name: '笑、咳、叹气、喝水打断', brief: '突发非歌曲声音最难提前对齐：听声音是否被真实呼吸事件打断。',
        script: '“唱到一半突然笑一下/叹口气，再接着唱，可以吗？”或“先喝口水、清一下嗓，再唱下一句。”',
        watch: '笑声、咳嗽、叹气是否带真实气息并打断歌声；恢复时有没有换气、沙哑或笑音残留；喝水时声音是否停；这些声音与画面是否同一空间。',
        human: '真人笑起来会漏气、音高抖、句子断掉；咳嗽/叹气会改变喉位和呼吸，恢复时需要重新起音。',
        ai: '预录/对口型常出现画面在笑、声音还在平稳唱；或笑声/咳声像外挂素材，音色、混响、音量与歌声不一致。',
        caution: '主播可以忍住不笑、不喝水、清嗓不发声；预录笑声也可能很自然，必须看连续动作与声学衔接。',
        next: '把“非歌曲声音”的时间点记下来，与基线对比。',
      },
      {
        id: 't12', name: '闭口哼鸣、遮嘴、侧脸：测试是否“看嘴放声”', brief: '专门识别靠嘴型/人脸关键点触发的 AI 假唱：嘴闭或看不见嘴时，声音是否异常消失或异常不断。',
        script: '“把嘴闭紧，用鼻子哼一句‘嗯——’，不要张嘴。”→“用手挡住嘴继续唱一句。”→“侧过脸或低头唱下一句，让我还能听到声音。”',
        watch: '闭口哼鸣是否变成闷闷的鼻音、音量变小、字听不清；遮嘴/侧脸后歌声是否继续但变闷；还是嘴唇一合/一遮/一转开，人声立刻断掉、卡顿或直接只剩伴奏；反过来，嘴闭紧仍有清晰歌词和完美齿音也要注意。',
        human: '真人闭口能哼鸣但不是清晰歌词；手挡嘴会变闷、拿远会变小声；侧脸声音基本不变。',
        ai: '视觉嘴型检测常把“嘴张开/可见”当成播放开关，嘴闭/遮挡/侧脸就断声；固定音轨则可能嘴闭了还在唱清晰歌词。',
        caution: '手真的挡住麦克风或离麦太远会让声音变小/变闷，不等于断声；正常歌手被要求“闭嘴唱歌”也会停，所以一定要求“哼鸣”并给明确示范。',
        next: '如果每次遮挡/闭口都精确断声，记录时间点并重复 2 次；不要当众嘲讽，继续取证。',
      },
      {
        id: 't13', name: '麦距、转身、走动：声音是否跟着物理动作变', brief: '真实拾音有近讲效应、距离衰减和环境变化；完美不变的声音可能不在现场拾音。',
        script: '“把麦克风慢慢拉远一点再拉近，继续唱同一句。”或“一边唱一边慢慢转身/走两步/稍微蹲一下。”',
        watch: '音量、低频厚度、呼吸声、衣服摩擦、脚步、房间混响是否随距离和位置变化；动作与节拍是否互相影响。',
        human: '真唱拿远麦会变小声、低频变薄、空间变远；走动会带来脚步/衣服声和呼吸变化。',
        ai: '预录/对口型常见无论麦离多远、手怎么动，音量音色像录音棚成品；实时驱动偶尔会加“空间效果”但细节难完全一致。',
        caution: '声卡压缩/自动增益、头戴麦/领夹麦、调音师会减小变化；不要要求奔跑、跳跃等危险动作。',
        next: '用录屏保留动作与声音，送检测台做声画与物理一致性复核。',
      },
    ],
  },
  {
    id: 'l4', num: '04', tag: '加负荷', icon: 'layers', title: '即兴、变拍、边唱边动：让提前编排赶不上实时思考',
    lead: '这一层调动语言、记忆、节奏和身体协调。真人可以失败，关键看“失败与修复是否像人”；高配 AI 可能通过部分项目，所以更要注意个体差异。',
    strength: '强线索 · 个体差异大',
    tests: [
      {
        id: 't14', name: '即兴填词、接龙、反义词', brief: '即兴要同时调动语言、记忆、旋律和发声，提前生成的轨道很难实时配合。',
        script: '“用‘路灯’这个词即兴加一句歌词，旋律随便。”或“我说上句，你接下一句，不能唱原词。”',
        watch: '反应时间、眼神与思考、试唱/笑场/停顿、改词后的节奏和音高是否自然；有没有答非所问、重复原词、长时间卡住后突然切回原轨。',
        human: '不会即兴、想很久、唱得别扭都很正常；真人即兴常会重复一个安全句型、笑场或要求换简单词。',
        ai: '固定轨完全接不住；实时文本生成/歌声克隆可能有数秒延迟、断句生硬、发音或语义不对；对话模型也可能绕过唱歌直接说话。',
        caution: '即兴能力个体差异极大，不会即兴绝不能当 AI 证据；给简单的词、允许想几秒、允许拒绝。',
        next: '若接不住，记录“卡住—恢复”的方式；继续变拍/和声测试。',
      },
      {
        id: 't15', name: '变拍、变风格、现场和声', brief: '让节奏、风格和声部关系临时改变，看系统能否跟着人走而不是照着预设播。',
        script: '“把这一句放慢一半再唱。”或“用说话的方式把这句念出来，再马上唱回旋律。”或“我哼一个长音，你能分一个和声吗？”',
        watch: '节奏是否真的变慢但不断裂；念白转唱是否自然找拍；和声是否独立不跑回主旋律、能否听到两个声部；换气是否重新安排。',
        human: '真人可能做不到、笑场、需要试；能做到时会重新找拍、换气、调整音色。',
        ai: '预录/固定轨无法变拍或直接切回原速；实时模型可能延迟、节奏机械、和声又跑回原唱；多声源 AI 偶发同时叠两个声线。',
        caution: '不是每个歌手都会即兴和声；不能要求非专业主播完成高难度任务；看“尝试方式”而不是只看成功与否。',
        next: '记录是否出现节拍/速度突然跳回原轨；进入体力负荷测试。',
      },
      {
        id: 't16', name: '边唱边动：踏步、蹲起、转一圈', brief: '真实唱歌靠呼吸和核心控制；身体负荷会立刻改变气息、音高和声音稳定度。',
        script: '“一边唱这句一边原地踏两步。”或“慢慢蹲一下再起来，尽量别停，唱完这一句就好。”',
        watch: '呼吸是否变急、声音是否抖、脚步/衣服声是否进入麦克风、动作是否与节拍耦合、停下来后是否喘。',
        human: '运动会改变呼吸和声音；即使专业歌手也会在动作后有换气、衣服声、轻微不稳。',
        ai: '对口型/预录可能声音仍稳如 CD，画面动作和呼吸/声音互不牵连；循环动作可能重复。',
        caution: '专业歌手体能好、直播可能只拍上半身、麦克风可能离得远；不要要求危险动作或勉强身体不适的人。',
        next: '用录屏记录动作前后 5 秒，做声画一致性复核。',
      },
      {
        id: 't17', name: '同一句反复唱、隔一会儿再点', brief: '看每遍的自然差异、疲劳和记忆：真人的每一遍都不一样，固定轨会逐字复制。',
        script: '“同一句连着唱三遍，每遍换一点情绪或音量。”过 2–3 分钟后再点：“刚才那句还能再唱一遍吗？”',
        watch: '每遍的换气位置、尾音、颤音、装饰音、音高是否自然变化；是否越唱越累、沙哑、改动处理；隔一会儿再唱是否记得刚才改过的词。',
        human: '真人每遍都有微差，情绪/音量变化会带来音色和气息变化；唱多了会累、会调整。',
        ai: '预录/固定轨可能逐字逐帧完全相同；实时模型也可能每遍几乎一模一样或突然复读原轨；记忆改词可能丢失。',
        caution: '专业歌手可以很稳定，后期修音/叠和声也会制造“复制感”；不要只凭“太稳”定罪；注意平台循环切片。',
        next: '把重复段落与原文件送同曲鉴定/检测台复核。',
      },
    ],
  },
  {
    id: 'l5', num: '05', tag: '留证据', icon: 'target', title: '录屏、原文件、同曲鉴定：把互动线索变成可复核证据',
    lead: '互动只是发现疑点；最后一步是把疑点固定成原始文件、时间点和可追溯的证据切片。原文件越完整、视频越长，能复核的窗口越多。',
    strength: '取证 · 不是互动本身',
    tests: [
      {
        id: 't18', name: '多机位/平台原回放/时间戳', brief: '互动线索要能回看：固定单机位和二次录制会让证据变弱。',
        script: '（不用对主播说）用另一台设备拍下全过程，或保存平台原始回放；记下你提出请求的时间、对方回应的时间、平台显示的延迟。',
        watch: '只录到主播还是能录到伴奏/环境；画面是否循环、观众/时钟/手部是否连续；请求与反应差几秒；是否切镜头/美颜强度变化。',
        human: '网络延迟、切镜头、平台压缩、蓝牙耳返会让真唱看起来“慢半拍”；固定机位不等于假。',
        ai: '预录/循环画面常只有固定机位、背景/手部重复、互动请求前后毫无变化；多机位能暴露口型循环或换脸边缘。',
        caution: '录制公开内容用于个人核实也要遵守平台规则和当地法律；不要传播他人隐私或未核实指控。',
        next: '保存原文件后，进入检测台上传原始音视频。',
      },
      {
        id: 't19', name: '原文件送检测台：看证据而不是只看总分', brief: '把互动发现的时间点交给 VoiceTrace 做切片追溯、声画/口腔/预备动作/多声源/修音与画面 AI 复核。',
        script: '打开检测台，上传原始、无损伤、无二次转码的音频或录屏；视频越长、证据窗越多。若用远程算力，只选你信任的节点。',
        watch: '重点看异常时间点对应的证据切片：口型/元音、呼吸链、神态—歌声情绪、口腔状态、预备动作、多声源、修音痕迹、画面 AI；注意模型分数与证据链是否互相支持。',
        human: '真人也会因镜头遮挡、美颜滤镜、压缩、紧张或修音出现个别异常分；看完整证据链，不靠单一分数。',
        ai: 'AI 假唱可能在某维度高分或模型分数高，也可能被新生成器骗过；检测结果只是可复核参考，不是司法鉴定。',
        caution: '不要只看总分；不要因“检测 98%”就去网暴他人；上传前确认你有权处理该文件。',
        next: '导出报告、保留原文件与互动时间点，需要时寻求人工听审或平台正式举报。',
      },
      {
        id: 't20', name: '同曲鉴定：两段不同时间唱同一首', brief: '真人每次唱同一首都会受情绪、疲惫、嗓子、环境、设备影响而不同；固定轨/克隆轨可能异常一致。',
        script: '找到同一首歌、同一人不同时间的两次现场（不同日期/不同场次），进「同曲鉴定」上传两段原文件对比。',
        watch: '两段的换气、尾音、装饰音、节奏、音高、音色是否自然不同；有没有一段是原唱/预录复制的；差异是否能用状态、设备、环境解释。',
        human: '同一个人在不同日期唱同一首，呼吸、力度、装饰音、瑕疵都会变，这是真实演唱的自然差异。',
        ai: 'AI 可以生成很多遍，但可能重复同一套唱法、同一尾音/换气；若两段逐字逐音几乎完全相同，先怀疑同一预录轨或复制，不一定是 AI 生成。',
        caution: '专业歌手+修音/同套伴奏也可能很接近；同曲鉴定是辅助证据，不单独定罪；不要把他人未公开私人录音拿来对比。',
        next: '把同曲报告与单文件检测、互动记录放在一起，再决定是否公开或举报。',
      },
    ],
  },
];

const INTERACT_TIERS = [
  {
    tier: '低价位 / 入门', tone: 'amber', arch: '预录或虚拟歌姬对口型',
    can: '固定音轨播放；人工或模板化嘴型/表情驱动；改词、改调基本靠重新做一条轨。',
    leak: '内容改不动；物理动作和声音脱节；遮挡嘴、说话、喝水时容易露馅。',
    test: '先做第 1–2 层：点歌说话、改词、改调、突然停；再用闭口哼鸣/遮挡复核。',
    caution: '低价不等于一定假；真主播也可能只放伴奏，不用互动法硬套。',
  },
  {
    tier: '中价位 · 直播对口型/换脸', tone: 'blue', arch: '预生成歌声 + 人脸/嘴型实时驱动',
    can: '嘴型对得更准，可能支持实时换脸、表情驱动、歌词字幕同步；声音仍是预生成或半固定轨。',
    leak: '突发指令接不住；嘴闭/遮嘴/侧脸可能断声；“嘴一停声也停”过于同步；呼吸/破音/麦距不耦合。',
    test: '第 2–3 层交叉：改词看声画字三轨；突然停看各层时间差；闭口哼鸣、遮嘴、拉远麦看声音是否消失或纹丝不动。',
    caution: '视觉嘴型检测在遮挡/侧脸下也可能只是识别失败；声卡压限会掩盖麦距变化。',
  },
  {
    tier: '中高价位 · 实时克隆/换声', tone: 'cyan', arch: '实时 AI 歌声克隆、换声或强修音 + 驱动',
    can: '能跟随部分现场说话/唱歌输入，改词或改调可能有延迟地跟随；音高、音色较稳。',
    leak: '陌生词/绕口令/即兴容易卡；换气、破音、真假声转换和长时疲劳不自然；说话—唱歌切换可能有断层或延迟。',
    test: '第 3–4 层：要它顶高音/破音、笑咳打断、陌生词即兴、变拍、边唱边动、连续唱三遍；看恢复与疲劳是否像人。',
    caution: '专业歌手和强修音也会很稳；实时克隆可能只延迟半秒到几秒，不要把“慢半拍”都当网络卡。',
  },
  {
    tier: '高价位 · 端到端实时生成', tone: 'purple', arch: '实时生成歌声、语音、口型甚至表情',
    can: '常规点歌、简单改词、短句互动可能都能过；表情/口型比前几档更自然，迭代很快。',
    leak: '真正即兴与复杂认知运动任务、细微生理耦合、长时稳定性和“原文件取证”仍可能露出问题；常规测试可能全过。',
    test: '不要只靠一个互动：拉长到 5–10 分钟，观察疲劳/记忆/细微不一致；保留原文件，交给检测台与同曲鉴定做多证据收敛。',
    caution: '不能因为“互动全过”就判真人；技术更新很快，本表只按典型架构给思路，不点名、不评价任何品牌。',
  },
];

const INTERACT_DEEP = [
  {
    id: 'lyric', tag: '高频 01 · 改词', title: '“把下一句换两个字”：为什么预录轨最怕改词',
    mechanism: '预录/对口型播放的是固定音频和固定歌词对齐；实时文本生成歌声要先经过语音识别、文本改写、重新合成，链路长、延迟高。',
    how: '只改一个字或一个词（“月亮”→“路灯”），不要整段重写；先给一次重复，再换更简单的词，给对方 2–3 秒反应。',
    human: '真人可能没听清、笑场、想一下、改得别扭，但嘴、声、字幕大体一起变，之后会自我修正或要求重来。',
    ai: '固定轨常见“字幕变了声没变”“口型继续对原词”“人声延迟后突然切回原唱”；实时系统可能有明显延迟、发音怪异或只改字幕。',
    caution: '不会即兴、版权限制、直播不允许改词或对方听不清都会导致“没改成”，只能记待复核。',
    record: '对应记录项：T07 改词',
  },
  {
    id: 'key', tag: '高频 02 · 改调', title: '升一点、降一点：人声有没有跟着伴奏走？',
    mechanism: '固定音高和伴奏调性是预先做好的；实时变调如果只改音高不改共振峰，会像变声器；预录轨则可能出现人声不跟伴奏走。',
    how: '先要求“唱低一点/高一点”，对方懂乐理再问“降一个半音”；再做一次无伴奏起音。观察伴奏与人声是否一起变、音色是否自然。',
    human: '真人会找音、试唱、可能失败或清嗓；移调后换气、口型、表情、共鸣依然跟着身体走。',
    ai: '固定轨常见伴奏变调而人声仍在原调；整轨变速变调会出现花栗鼠/低沉机械感；实时修音可能音高完美但缺少换气与共振峰变化。',
    caution: '专业歌手能轻松移调；声卡变调、耳返、调音师也可能帮忙；别把“唱得稳”直接当 AI。',
    record: '对应记录项：T08 改调',
  },
  {
    id: 'crack', tag: '高频 03 · 破音', title: '“破音也没关系”：真破音有成本，战术性破音可能演得很像',
    mechanism: '真实破音是声带闭合与气息控制瞬间失守，会牵动颈部、下颌、呼吸和后续恢复成本；但高级 AI 假唱也会故意漏出破音、走音或沙哑，用少量“不完美”伪装真人，所以破音本身既不能证明真人，也不能证明 AI。',
    how: '在对方愿意且嗓子舒服的前提下，只试一次“用真声顶一下，破音没关系”；观察破音前后 3 秒，而不是只听破音本身，再换一句或换任务看是否复现。',
    human: '真破音带音高掉落、气声/嘶哑、颈肩用力、吸气、笑场和重来；恢复后常有一小段不稳或需要清嗓，有体能成本。',
    ai: '高级 AI 会故意“演”出破音、小瑕疵；可疑处是破音像贴片（音色/空间与前后不一致）、身体没有发力反应、演完立刻回到同样的完美参数、总在同一位置重复同一种模板失误，或只在你提出要求后才出现。',
    caution: '关键边界：<b>个别破音、走音、小瑕疵不能作为真人或真唱证据</b>，只作观察记录，不进入真唱反证。专业歌手可以稳稳唱住；故意破音可能伤嗓，绝不催促、不反复逼唱、不嘲笑；完美高音或一次破音都不是单独证据。',
    record: '对应记录项：T10 破音/喊唱/真假声',
  },
  {
    id: 'tactical', tag: '高频 07 · 战术性破绽', title: '故意唱错、破音、喘一下：怎么识别“演出来的不完美”',
    mechanism: '高级 AI 假唱知道“太完美反而假”，会故意漏出破音、走音、沙哑、喘息、笑场、微小停顿或一次小失误，用少量“不完美”换取真人观感。真实破绽是生理链失控后的连锁反应；演出来的破绽更像局部贴片或按脚本触发的表演。',
    how: '不要只盯着“有没有瑕疵”，而是做三组对照：① 破绽前后 3–5 秒看颈肩、吸气、口型、恢复成本是否连成一条链；② 换一句歌词、换一个音区或换一种任务，看破绽是否只在被要求时按时出现；③ 观察是否总在同一位置用同一种模板失误（同一种破音、同一种喘息长度、演完立即恢复同一完美参数）。',
    human: '真人的小失误通常有上下文：气息不足、音区顶不住、嗓子疲劳、动作分心；失误后会短暂不稳、清嗓、笑场、调整气息或换一种处理，多次尝试的破绽位置和形态会有自然差异。',
    ai: 'AI 或预录轨可能“故意漏破绽”：破音/喘息像单独插入的音效，与前后音色、空间、音量不连续；身体没有相应用力或恢复；失误后立刻零成本回到完全相同的完美参数；换任务后同一破绽消失或只在固定句反复出现。',
    caution: '关键边界：<b>就算破绽看起来很像真人，也只能记作观察点，不能作为真唱或真人证据。</b>不要因为“故意破绽”反向认定对方一定是 AI 演的，也不要逼对方连续唱破音——保护嗓子和尊严优先；把原文件送检测台看模型指纹、全曲音色/共鸣一致性、口型声画同步与气口。',
    record: '对应记录项：T10 破音/喊唱、T09 战术性停顿；仅观察、不计作真唱证据',
  },
  {
    id: 'pause', tag: '高频 04 · 战术停顿', title: '突然停两秒：看哪几层在同一毫秒消失',
    mechanism: '停顿最能暴露控制层：真人各生理层和声学尾音有惯性；若音频由按键、导播或嘴型检测控制，可能整条轨零延迟静音。',
    how: '约好口令突然停两秒再进；观察嘴、呼吸、表情、身体、伴奏、混响尾音、音量衰减谁先停；重复两次，看是否每次毫秒级一致。',
    human: '真停时可能多唱半个字、漏气、笑场、身体还在律动；伴奏继续、混响自然衰减、呼吸没立刻停。',
    ai: '预录/对口型可能完全停不住；或嘴、人声、伴奏、尾音在同一毫秒全断，像拉掉总音量；也可能是人工静音/导播切轨。',
    caution: '声卡一键静音、导播、平台延迟也会造成“全停”，不能只凭一次同步停顿判 AI；要看伴奏轨、尾音、重复性与现场动作。',
    record: '对应记录项：T09 战术性停顿',
  },
  {
    id: 'mouth', tag: '高频 05 · 嘴型门控', title: '闭嘴哼鸣、遮嘴、侧脸：它是不是“看嘴放声”？',
    mechanism: '有些实时驱动靠人脸/嘴部关键点决定什么时候播放或静音；看不见嘴、闭嘴或侧脸时，可能误触发“停声”。固定音轨则相反：嘴闭上、声音还在完美唱。',
    how: '先让主播“闭紧嘴用鼻子哼‘嗯——’”；再用手挡嘴、侧脸或低头继续唱同一句。观察声音是变闷、继续，还是立刻断掉/卡顿/只剩伴奏。',
    human: '闭口只能哼出鼻音，不可能唱清晰歌词；手挡嘴/侧脸会变闷但不会瞬间断声（除非挡住麦克风）。',
    ai: '每次一闭嘴/一遮挡/一侧脸就断声，像被视觉开关控制；或者嘴闭紧仍有清晰歌词和完美齿音，说明声音不来自当前嘴部动作。',
    caution: '手挡麦、离麦太远、切镜头也会改变声音；正常歌手“闭嘴唱歌”会停止，必须明确让对方做“哼鸣”。',
    record: '对应记录项：T12 闭口哼鸣/遮嘴/侧脸',
  },
  {
    id: 'occlude', tag: '高频 06 · 遮挡与换麦', title: '拉远麦克风、转身走两步：声音有没有经过现场拾音？',
    mechanism: '真实唱歌是一条物理链：嘴→空气→麦克风→房间→摄像头；动作和距离任何一环变化都会改变声音；预录轨不经过这条链，所以可能纹丝不动。',
    how: '拿远再拿近麦、原地转身、走两步、低头或侧脸，观察音量、低频、呼吸、衣服摩擦、脚步和混响是否一起变化。',
    human: '麦拉远变小声、低频变薄、空间变远；走动有脚步/衣服声和呼吸变化，动作会影响气息。',
    ai: '预录/对口型常见离麦多远、怎么转身，声音都像棚录成品；实时驱动偶有模拟空间感但细节难全对。',
    caution: '声卡自动增益/压缩、领夹麦、调音师会掩盖变化；不要要求危险动作，安全第一。',
    record: '对应记录项：T13 麦距/转身/走动（另看 T03 基线）',
  },
];

const INTERACT_BRANCHES = [
  ['对方直接拒绝或说“不方便”', '可能害羞、疲惫、不会、平台不允许；不构成任何证据。', '不追问，尊重拒绝；保留原文件，回到不打扰观察与检测台。'],
  ['“我不会即兴/记不住词”', '真人即兴能力差异极大，非常常见。', '改成单个字替换，或只做改调/停顿；允许想几秒，不强迫。'],
  ['改词后笑场、唱错、要求重来', '真人会试错、自修正；也可能是演出来的。', '看声、画、字幕是否一起变，记录“错误如何修复”，不要只笑场就判真。'],
  ['要清嗓、调耳返、找起音、调整麦', '符合现场生理与设备调整，是弱真人线索。', '给时间并记录动作与声音衔接；不要催。'],
  ['改词后长时间卡住、答非所问', '固定轨或实时生成可能接不住；也可能是没听清。', '重复一次并换更简单的词；若仍卡，记为异常，用改调/停顿交叉验证。'],
  ['字幕变了，声音和口型都没变', '预录/固定音轨，或平台字幕不同步。', '保存原回放；核对口型是否仍对原词；继续做停顿/遮挡测试。'],
  ['改调后伴奏变了，人声仍在原调', '人声与伴奏分离或人声是固定轨。', '再试无伴奏起音；重复一次，看是否一直如此，并记录时间点。'],
  ['突然停时嘴、声、伴奏、尾音全同毫秒消失', '控制层统一静音（导播/按键/嘴型门控）可能；人工静音也会。', '看伴奏与尾音是否也停；重复两次；区分人工按键；把原文件交检测台。'],
  ['一闭嘴哼鸣/遮嘴/侧脸就断声', '视觉嘴型门控，或播放在看“嘴是否可见”。', '先确认没挡麦；重复两次并换侧脸/低头；记录每次触发的时间点。'],
  ['手拿远麦、转身，声音完全不变', '声音可能不经过现场拾音链；预录/固定轨尤其常见。', '检查是否头戴麦/压限器；录屏并送检测台做物理一致性与声画复核。'],
  ['破音/高音时身体和声音完全脱节', 'AI/修音或预制效果可能；真人也可能紧张。', '只试一次，不逼唱；看颈肩、吸气、恢复与音色衔接，结合生理证据链。'],
  ['对方故意破音、走音、喘一下、唱错一句', '可能真是状态失误，也可能是 AI “战术性破绽”演出来的不完美。', '不要立刻判真人；看破绽前后 3–5 秒生理链、恢复成本、换任务后是否复现；记观察点并送检测台，不逼对方重复伤嗓动作。'],
  ['破音、卡顿后立刻回到一模一样的完美参数', '可能是预录/实时驱动插入的战术性瑕疵，也可能是修音与垫音；仍只是线索。', '核对破绽处音色、空间与口型是否连续；换一句再试；保留原文件用模型与多源证据收敛。'],
  ['所有互动都完成得完美', '高配实时 AI 可能通过；也可能是很强、状态很好的真人。', '不能判真人；看长时疲劳、即兴微差、原文件与检测台，保留不确定性。'],
];

const INTERACT_STORE_KEY = 'vt_interact_record_v1';
const INTERACT_PENDING_KEY = 'vt_interact_pending_attach_v1';
const INTERACT_SCHEMA = 'voicetrace.interaction.v1';
const INTERACT_STATE_LABELS = { normal: '正常 / 未见异常', abnormal: '发现异常', unknown: '待复核', done: '已记录' };
const INTERACT_DISCLAIMER = '互动记录只是疑点线索，不是判决或分数；需结合原始音视频、检测报告与人工复核，不能作为公开指控、网暴或骚扰他人的依据。';
const interactTid = (id) => String(id || '').replace(/^t/i, 'T');
const interactNowIso = () => new Date().toISOString();

function readInteractRecord() {
  try {
    const raw = JSON.parse(localStorage.getItem(INTERACT_STORE_KEY) || '{}');
    return {
      states: raw && typeof raw.states === 'object' && raw.states ? raw.states : {},
      note: raw && typeof raw.note === 'string' ? raw.note : '',
      created_at: raw && typeof raw.created_at === 'string' ? raw.created_at : '',
      updated_at: raw && typeof raw.updated_at === 'string' ? raw.updated_at : '',
    };
  } catch (e) { return { states: {}, note: '', created_at: '', updated_at: '' }; }
}

function getInteractDomRecord() {
  const states = {};
  $$('[data-interact-state]').forEach((el) => { if (el.value) states[el.dataset.interactState] = el.value; });
  const noteEl = $('#interactNote');
  return { states, note: noteEl ? noteEl.value : '' };
}

function writeInteractRecord(rec) {
  try { localStorage.setItem(INTERACT_STORE_KEY, JSON.stringify(rec)); return true; } catch (e) { return false; }
}

function buildInteractPayload(rec) {
  const cur = rec || readInteractRecord();
  const now = interactNowIso();
  const items = [];
  INTERACT_LAYERS.forEach((l) => l.tests.forEach((t) => {
    items.push({
      id: t.id, tid: interactTid(t.id), name: t.name,
      layer_id: l.id, layer_num: l.num, layer_tag: l.tag,
      state: cur.states?.[t.id] || '',
    });
  }));
  return {
    schema: INTERACT_SCHEMA,
    app_version: state.health?.version || '',
    created_at: cur.created_at || readInteractRecord().created_at || now,
    updated_at: now,
    note: String(cur.note || ''),
    items,
  };
}

function interactPayloadStats(payload) {
  const items = Array.isArray(payload?.items) ? payload.items : [];
  const byLayer = new Map();
  let tested = 0, abnormal = 0, unknown = 0;
  const abnormalItems = [];
  items.forEach((it) => {
    const st = String(it.state || '');
    if (st) tested++;
    if (st === 'abnormal') { abnormal++; abnormalItems.push(it); }
    if (st === 'unknown') unknown++;
    if (!byLayer.has(it.layer_id)) byLayer.set(it.layer_id, { id: it.layer_id, num: it.layer_num, tag: it.layer_tag, total: 0, done: 0, abnormal: 0 });
    const layer = byLayer.get(it.layer_id);
    layer.total++;
    if (st) layer.done++;
    if (st === 'abnormal') layer.abnormal++;
  });
  const layers = Array.from(byLayer.values());
  const completed = layers.filter((l) => l.total > 0 && l.done === l.total).length;
  const abLayers = layers.filter((l) => l.id !== 'l0' && l.abnormal > 0);
  return { total: items.length, tested, abnormal, unknown, completed, layers, abLayers, abnormalItems };
}

function interactPayloadMarkdown(payload) {
  const st = interactPayloadStats(payload);
  const lines = [
    '# 声鉴 VoiceTrace · 互动辨假记录',
    '',
    `- 生成时间：${payload.updated_at || payload.created_at || '—'}`,
    `- 统计：已测 ${st.tested}/${st.total} 项 · 异常 ${st.abnormal} 项 · 待复核 ${st.unknown} 项 · 完成 ${st.completed}/${st.layers.length} 层`,
    `- 涉及异常层级：${st.abLayers.length ? st.abLayers.map((l) => `第 ${l.num} 层「${l.tag}」`).join('、') : '无'}`,
    '',
    '## 逐层结果',
  ];
  st.layers.forEach((layer) => {
    lines.push('', `### 第 ${layer.num} 层 · ${layer.tag}（${layer.done}/${layer.total}）`);
    payload.items.filter((it) => it.layer_id === layer.id).forEach((it) => {
      lines.push(`- ${it.tid || it.id} ${it.name}：${INTERACT_STATE_LABELS[it.state] || '未测'}`);
    });
  });
  if (st.abnormalItems.length) {
    lines.push('', '## 记录到的异常项（仅线索）');
    st.abnormalItems.forEach((it) => lines.push(`- ${it.tid || it.id} ${it.name}（第 ${it.layer_num} 层 · ${it.layer_tag}）`));
  }
  lines.push('', '## 备注（时间点 / 对方原话 / 画面）', '', String(payload.note || '').trim() || '（无）', '', '## 声明', '', INTERACT_DISCLAIMER);
  return lines.join('\n') + '\n';
}

function downloadBlobFile(filename, blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

function interactFileStamp() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}`;
}

function readInteractPending() {
  try {
    const raw = JSON.parse(localStorage.getItem(INTERACT_PENDING_KEY) || 'null');
    if (!raw || !raw.record || !Array.isArray(raw.record.items)) return null;
    return { saved_at: raw.saved_at || '', record: raw.record, stats: interactPayloadStats(raw.record) };
  } catch (e) { return null; }
}

function writeInteractPending(payload) {
  try { localStorage.setItem(INTERACT_PENDING_KEY, JSON.stringify({ saved_at: interactNowIso(), record: payload })); return true; } catch (e) { return false; }
}

function clearInteractPending() {
  try { localStorage.removeItem(INTERACT_PENDING_KEY); } catch (e) {}
}

function interactPendingText(stats) {
  return `已测 ${stats.tested}/${stats.total} 项 · 异常 ${stats.abnormal} 项 · 待复核 ${stats.unknown} 项 · 完成 ${stats.completed}/${stats.layers.length} 层`;
}

function pendingInteractionHtml() {
  const pending = readInteractPending();
  if (!pending) return '';
  const st = pending.stats;
  return `<div class="pending-interact" data-pending-interact>
    <div class="pending-interact-ico">${icon('clipboard', 17)}</div>
    <div class="pending-interact-copy"><b>已附带互动辨假记录</b><span>${esc(interactPendingText(st))}${st.abnormal ? ` · ${st.abLayers.length} 个异常层` : ''}；将随本次上传写入结果与打印报告（仅线索、不计分）</span></div>
    <button class="icon-btn" type="button" data-pending-remove title="移除附带的互动记录" aria-label="移除附带的互动记录">${icon('x', 14)}</button>
  </div>`;
}

function bindPendingInteraction() {
  const host = $('#pendingInteractHost'); if (!host) return;
  const remove = host.querySelector('[data-pending-remove]');
  if (remove) remove.addEventListener('click', () => {
    clearInteractPending(); host.innerHTML = pendingInteractionHtml(); bindPendingInteraction();
    toast('已移除附带的互动记录');
  });
}

function interactTestDetails(t) {
  return `<details class="interact-test" data-test-detail="${t.id}">
    <summary><span class="it-id">${interactTid(t.id)}</span><span class="it-name">${t.name}</span><span class="it-brief">${t.brief}</span></summary>
    <div class="interact-test-body">
      <div class="interact-row script"><span class="k">照着说</span><p>${t.script}</p></div>
      <div class="interact-row"><span class="k">看什么</span><p>${t.watch}</p></div>
      <div class="interact-row human"><span class="k">真人常见</span><p>${t.human}</p></div>
      <div class="interact-row ai"><span class="k">常见破绽</span><p>${t.ai}</p></div>
      <div class="interact-row caution"><span class="k">别误判</span><p>${t.caution}</p></div>
      <div class="interact-row next"><span class="k">下一步</span><p>${t.next}</p></div>
    </div>
  </details>`;
}

function interactLayerCard(l) {
  return `<article class="panel interact-layer reveal" id="interact-${l.id}">
    <div class="interact-layer-head">
      <div class="interact-layer-num">${l.num}</div>
      <div class="interact-layer-title">
        <div class="interact-layer-tags"><span class="guide-tag">${icon(l.icon, 12)} ${l.tag}</span><span class="interact-strength">${l.strength}</span></div>
        <h3>${l.title}</h3>
        <p>${l.lead}</p>
      </div>
    </div>
    <div class="interact-tests">${l.tests.map(interactTestDetails).join('')}</div>
  </article>`;
}

function interactDeepCard(d) {
  return `<article class="panel interact-deep reveal">
    <div class="interact-deep-top"><span class="guide-tag">${d.tag}</span><span class="interact-deep-rec">${icon('target', 11)} ${d.record}</span></div>
    <h3>${d.title}</h3>
    <div class="interact-deep-rows">
      <div class="interact-row"><span class="k">背后机制</span><p>${d.mechanism}</p></div>
      <div class="interact-row script"><span class="k">具体怎么做</span><p>${d.how}</p></div>
      <div class="interact-row human"><span class="k">真实现场</span><p>${d.human}</p></div>
      <div class="interact-row ai"><span class="k">常见破绽</span><p>${d.ai}</p></div>
      <div class="interact-row caution"><span class="k">不要误判</span><p>${d.caution}</p></div>
    </div>
  </article>`;
}

function syncInteractSummary(save = true) {
  const states = {};
  let tested = 0, abnormal = 0, unknown = 0, completed = 0;
  const layerStats = [];
  INTERACT_LAYERS.forEach((l) => {
    let done = 0, ab = 0;
    l.tests.forEach((t) => {
      const el = document.querySelector(`[data-interact-state="${t.id}"]`);
      const v = el ? el.value : '';
      if (v) { states[t.id] = v; done++; tested++; }
      if (v === 'abnormal') { ab++; abnormal++; }
      if (v === 'unknown') unknown++;
    });
    if (done === l.tests.length) completed++;
    const prog = document.querySelector(`[data-rec-progress="${l.id}"]`);
    if (prog) { prog.textContent = `${done}/${l.tests.length}`; prog.classList.toggle('done', done === l.tests.length); }
    layerStats.push({ id: l.id, num: l.num, tag: l.tag, done, total: l.tests.length, abnormal: ab });
  });
  const total = INTERACT_LAYERS.reduce((n, l) => n + l.tests.length, 0);
  const testedEl = $('#interactTested');
  const abEl = $('#interactAbnormal');
  const unEl = $('#interactUnknown');
  const layersEl = $('#interactLayers');
  if (testedEl) testedEl.textContent = String(tested);
  if (abEl) abEl.textContent = String(abnormal);
  if (unEl) unEl.textContent = String(unknown);
  if (layersEl) layersEl.textContent = `${completed}/${INTERACT_LAYERS.length}`;
  const meter = $('#interactMeter');
  if (meter) meter.style.width = `${Math.round(tested / total * 100)}%`;
  const split = $('#interactSplit');
  if (split) split.textContent = `已测 ${tested}/${total} 项 · 异常 ${abnormal} 项 · 待复核 ${unknown} 项 · 完成 ${completed}/${INTERACT_LAYERS.length} 层`;
  const panel = $('#interactRecorderPanel');
  const verdict = $('#interactVerdict');
  const abLayers = layerStats.filter((s) => s.id !== 'l0' && s.abnormal > 0);
  const abNames = abLayers.map((s) => `第 ${Number(s.num)} 层「${s.tag}」`).join('、');
  if (panel && verdict) {
    let tone = 'low', text = '';
    if (tested === 0) {
      tone = 'low';
      text = '还没有记录。先做第 0 层（保存原文件、观察基线），再做第 1 层轻互动——不要一上来就逼改词改调。';
    } else if (abnormal === 0) {
      tone = 'low';
      text = tested < 10
        ? `已记录 ${tested}/${total} 项，暂未发现异常。样本还少，先按顺序补齐第 1–3 层；不要用“没异常”直接判真人。`
        : `已记录 ${tested}/${total} 项，暂未发现异常。互动全过不代表一定是真人——高配实时生成也可能通过常规测试；请结合原文件与检测台，保留不确定性。`;
    } else if (abLayers.length >= 3 && abLayers.some((s) => ['l2', 'l3', 'l4'].includes(s.id))) {
      tone = 'high';
      text = `在 ${abLayers.length} 个不同层级发现异常（${abNames}）。跨 3 个独立层异常值得保存原文件、记下时间点并送检测台与同曲鉴定复核；仍不要仅凭互动记录公开指控。`;
    } else if (abLayers.length >= 2) {
      tone = 'mid';
      text = `在 ${abLayers.length} 个层级发现异常（${abNames}）。已有跨层线索，但还差一层独立验证：请补齐第 2–4 层的对照测试，再决定是否升级取证。`;
    } else {
      tone = 'mid';
      text = `目前异常集中在 ${abNames || '当前层'}。单层异常可能是链路延迟、听错、紧张、设备或遮挡；按提示重复一次，并进入下一层交叉验证。`;
    }
    panel.dataset.tone = tone;
    verdict.textContent = text;
  }
  if (save) {
    const prev = readInteractRecord();
    const now = interactNowIso();
    const rec = { states, note: ($('#interactNote') || {}).value || '', created_at: prev.created_at || now, updated_at: now };
    writeInteractRecord(rec);
    // 若已经点过“带到检测台”，继续修改记录时同步刷新待附带内容，避免带过去旧版本
    if (readInteractPending()) writeInteractPending(buildInteractPayload(rec));
  }
}

function interactCopyTextFallback(text) {
  let ok = false;
  try { if (navigator.clipboard) { navigator.clipboard.writeText(text); ok = true; } } catch (e) {}
  if (ok) return true;
  try {
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.focus(); ta.select();
    ok = document.execCommand('copy'); ta.remove();
  } catch (e) { ok = false; }
  return ok;
}

async function copyInteractRecordText() {
  const text = interactPayloadMarkdown(buildInteractPayload(getInteractDomRecord()));
  let ok = false;
  try { if (navigator.clipboard) { await navigator.clipboard.writeText(text); ok = true; } } catch (e) {}
  if (!ok) ok = interactCopyTextFallback(text);
  toast(ok ? '互动记录已复制，可粘贴到笔记或报告' : '复制失败，请下载 Markdown 文件', ok ? 'ok' : 'err');
}

function downloadInteractMarkdown() {
  const payload = buildInteractPayload(getInteractDomRecord());
  const blob = new Blob([interactPayloadMarkdown(payload)], { type: 'text/markdown;charset=utf-8' });
  downloadBlobFile(`声鉴互动辨假记录-${interactFileStamp()}.md`, blob);
  toast('互动记录 Markdown 已下载', 'ok');
}

function downloadInteractJson() {
  const payload = buildInteractPayload(getInteractDomRecord());
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json;charset=utf-8' });
  downloadBlobFile(`声鉴互动辨假记录-${interactFileStamp()}.json`, blob);
  toast('互动记录 JSON 备份已下载，可在另一台电脑导入或随任务上传', 'ok');
}

function attachInteractToJob() {
  const payload = buildInteractPayload(getInteractDomRecord());
  if (!writeInteractPending(payload)) { toast('浏览器禁止本地存储，无法暂存互动记录；请改为下载 JSON 备份', 'err'); return; }
  const st = interactPayloadStats(payload);
  toast(`互动记录已暂存（${st.tested}/${st.total} 项，异常 ${st.abnormal} 项）；回到检测台选择原文件即可附带`, 'ok');
  location.hash = '#/';
}

function applyInteractStates(states, note, createdAt) {
  $$('[data-interact-state]').forEach((sel) => {
    const raw = String(states?.[sel.dataset.interactState] || '').toLowerCase();
    let v = ['done', 'normal', 'abnormal', 'unknown'].includes(raw) ? raw : '';
    if (sel.querySelector('option[value="done"]') && !sel.querySelector('option[value="normal"]')) v = (raw === 'done') ? 'done' : '';
    sel.value = v;
  });
  const noteEl = $('#interactNote');
  if (noteEl) noteEl.value = String(note || '');
  const now = interactNowIso();
  writeInteractRecord({ states: getInteractDomRecord().states, note: String(note || ''), created_at: createdAt || now, updated_at: now });
}

function importInteractBackupFile(file) {
  if (!file) return;
  if (file.size > 256 * 1024) { toast('互动记录备份超过 256 KB 上限', 'err'); return; }
  const reader = new FileReader();
  reader.onerror = () => toast('读取备份文件失败，请重试', 'err');
  reader.onload = () => {
    try {
      const obj = JSON.parse(String(reader.result || ''));
      let states = {}, note = '', created = '';
      if (Array.isArray(obj?.items)) {
        if (obj.schema && obj.schema !== INTERACT_SCHEMA) throw new Error('备份格式不是 voicetrace.interaction.v1');
        obj.items.forEach((it) => { if (it && it.id) states[it.id] = it.state || ''; });
        note = String(obj.note || '');
        created = typeof obj.created_at === 'string' ? obj.created_at : '';
      } else if (obj && obj.states && typeof obj.states === 'object') {
        // 兼容早期本地备份（只有 states + note）
        states = obj.states; note = String(obj.note || '');
      } else throw new Error('没有识别到互动测试项（items 或 states）');
      applyInteractStates(states, note, created);
      syncInteractSummary(true);
      toast('互动记录备份已导入，可继续修改或带到检测台', 'ok');
      const rec = document.getElementById('interact-recorder');
      if (rec) rec.scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch (e) { toast(`导入失败：${e.message || '不是有效的互动记录 JSON'}`, 'err'); }
  };
  reader.readAsText(file, 'utf-8');
}

function bindInteract() {
  const rec = readInteractRecord();
  $$('[data-interact-state]').forEach((sel) => {
    sel.value = rec.states[sel.dataset.interactState] || '';
    sel.addEventListener('change', () => syncInteractSummary(true));
  });
  const note = $('#interactNote');
  if (note) {
    note.value = rec.note || '';
    note.addEventListener('input', () => syncInteractSummary(true));
  }
  const reset = $('#interactReset');
  if (reset) reset.addEventListener('click', () => {
    $$('[data-interact-state]').forEach((sel) => { sel.value = ''; });
    if (note) note.value = '';
    clearInteractPending();
    writeInteractRecord({ states: {}, note: '', created_at: '', updated_at: '' });
    syncInteractSummary(false);
    applyInteractFilter('all');
    toast('互动记录与待附带暂存均已清空');
  });
  // v1.30 记录器筛选：20 项全填很长，可只看未测 / 异常 / 待复核
  let interactFilterMode = 'all';
  const applyInteractFilter = (mode) => {
    interactFilterMode = mode || 'all';
    $$('.interact-filter-btn').forEach((b) => {
      const on = b.dataset.interactFilter === interactFilterMode;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    $$('.interact-rec-group').forEach((group) => {
      let visible = 0;
      group.querySelectorAll('.interact-rec-item').forEach((item) => {
        const sel = item.querySelector('[data-interact-state]');
        const v = sel ? String(sel.value || '') : '';
        const show = interactFilterMode === 'all'
          || (interactFilterMode === 'untested' && !v)
          || (interactFilterMode === 'abnormal' && v === 'abnormal')
          || (interactFilterMode === 'unknown' && v === 'unknown');
        item.hidden = !show;
        if (show) visible += 1;
      });
      group.hidden = visible === 0;
    });
    const emptyEl = $('#interactFilterEmpty');
    if (emptyEl) emptyEl.hidden = !!document.querySelector('.interact-rec-item:not([hidden])');
  };
  $$('.interact-filter-btn').forEach((b) => b.addEventListener('click', () => applyInteractFilter(b.dataset.interactFilter)));
  $$('[data-interact-state]').forEach((sel) => sel.addEventListener('change', () => { if (interactFilterMode !== 'all') applyInteractFilter(interactFilterMode); }));
  const copy = $('#interactCopy');
  if (copy) copy.addEventListener('click', copyInteractRecordText);
  const md = $('#interactMd');
  if (md) md.addEventListener('click', downloadInteractMarkdown);
  const jsonBtn = $('#interactJson');
  if (jsonBtn) jsonBtn.addEventListener('click', downloadInteractJson);
  const attach = $('#interactAttach');
  if (attach) attach.addEventListener('click', attachInteractToJob);
  const importBtn = $('#interactImportBtn');
  const importInput = $('#interactImportInput');
  if (importBtn && importInput) {
    importBtn.addEventListener('click', () => importInput.click());
    importInput.addEventListener('change', () => {
      const f = importInput.files && importInput.files[0];
      if (f) importInteractBackupFile(f);
      importInput.value = '';
    });
  }
  const openAll = $('#interactOpenAll');
  if (openAll) openAll.addEventListener('click', () => { $$('.interact-test').forEach((d) => { d.open = true; }); });
  const closeAll = $('#interactCloseAll');
  if (closeAll) closeAll.addEventListener('click', () => { $$('.interact-test').forEach((d) => { d.open = false; }); });
  $$('[data-interact-target]').forEach((btn) => btn.addEventListener('click', () => {
    const el = document.getElementById(btn.dataset.interactTarget);
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }));
  syncInteractSummary(false);
}

function renderInteract() {
  cleanupResultCharts();
  const methodCards = [
    ['01', '先问再做', '“方便做个现场小测试吗？不方便没关系。”尊重拒绝；不刷屏、不逼唱、不羞辱。', 'shield'],
    ['02', '一次只改一个变量', '这一轮只改词，或只改调，或只停顿；做完等 20–30 秒，确认结果再进下一项。', 'target'],
    ['03', '看机制，不看单点', '一次口型不齐、一次破音、一次卡顿都不能定罪；至少 2–3 个独立层指向同一机制才升级。', 'layers'],
    ['04', '留原文件再送检', '保存原始、无损伤录屏；视频越长证据窗越多；互动记录要交给检测台一起复核。', 'file'],
  ];
  const funnelSteps = INTERACT_LAYERS.map((l, i) => `<div class="ifm-step">
    <div class="ifm-step-top"><span class="ifm-num">${l.num}</span><b>${l.tag}</b><span>${l.tests.length} 项</span></div>
    <div class="ifm-bar"><i style="width:${100 - i * 7}%"></i></div>
  </div>`).join('');
  const tierRows = INTERACT_TIERS.map((t) => `<tr>
    <td><span class="interact-tier-pill ${t.tone}">${t.tier}</span></td>
    <td><b>${t.arch}</b></td>
    <td>${t.can}</td>
    <td>${t.leak}</td>
    <td>${t.test}</td>
    <td class="interact-tier-caution">${t.caution}</td>
  </tr>`).join('');
  const recGroups = INTERACT_LAYERS.map((l) => {
    const opts = l.id === 'l0'
      ? '<option value="">未做</option><option value="done">已记录</option>'
      : '<option value="">未测</option><option value="normal">正常 / 未见异常</option><option value="abnormal">发现异常</option><option value="unknown">待复核</option>';
    return `<div class="interact-rec-group">
      <h4><span>${l.num} · ${l.tag}</span><span class="interact-rec-progress" data-rec-progress="${l.id}">0/${l.tests.length}</span></h4>
      ${l.tests.map((t) => `<label class="interact-rec-item"><span><b>${interactTid(t.id)}</b> ${t.name}<i>${t.brief}</i></span><select class="interact-select" data-interact-state="${t.id}" aria-label="${interactTid(t.id)} ${t.name}">${opts}</select></label>`).join('')}
    </div>`;
  }).join('');
  const branchRows = INTERACT_BRANCHES.map(([seen, meaning, next]) => `<tr><td><b>${seen}</b></td><td>${meaning}</td><td>${next}</td></tr>`).join('');
  const rules = [
    ['01', '单次异常 = 观察点', '记下时间点与触发条件，不急着下结论；先排除链路、紧张、听错、遮挡与设备问题。'],
    ['02', '同机制重复 2 次 = 稳定线索', '把同一动作换一种说法再做一次，并在原文件里回看；仍出现才值得升级。'],
    ['03', '跨 3 个独立层异常 = 强线索', '例如改词接不住 + 闭口/遮挡断声 + 边唱边动声音纹丝不动：保存原文件，送检测台与同曲鉴定。'],
    ['04', '多层正常 / 全部完美 = 不证明真人', '高配实时生成可能通过常规互动，真人也可能拒绝或失误；保留不确定性，交给检测台。'],
  ];
  const mythItems = [
    ['“清唱、没有伴奏，就一定是真人”', '清唱只说明没有伴奏掩蔽。部分 AI 可直接生成干声、去除伴奏或重新渲染人声，专业歌手清唱也可以很稳；不要用“无伴奏”替代模型、口型、气口与声画证据。'],
    ['“改词改不动，就一定是 AI”', '也可能是预录真唱、没听清、不会即兴或平台限制。记录声、画、字幕哪一轨没变，交检测台判断是不是 AI 合成。'],
    ['“闭口没声，就一定是 AI”', '正常歌手被要求闭嘴唱歌也会停；必须明确测试“闭口哼鸣”，还要排除手挡住麦克风、离麦太远。'],
    ['“一停全停，就一定是 AI”', '导播、声卡一键静音、平台延迟也会让整轨同时停；要看伴奏是否也停、有无混响尾音，并重复两次。'],
    ['“破音、笑场，就一定是真人”', '真人和高级 AI 都可能出现或故意模拟这些现象；一次破音只说明那一刻出现了不完美，<b>不能单独证明整套声音是真人，也不能作为真唱证据</b>。'],
    ['“AI 只会唱得完美，不可能有破音和小瑕疵”', '高级 AI 假唱会故意漏出破音、走音、沙哑、喘息、笑场、微小停顿或一次小失误，用少量“不完美”伪装真人。要看破绽前后生理链、恢复成本、换任务后是否复现与多源证据，不能把瑕疵当真人证据。'],
    ['“画质糊、口型慢半拍，就是 AI”', '美颜滤镜、低码率、蓝牙耳返、投屏、切镜头、平台延迟都会造成错位；看连续多句是否系统性脱节。'],
    ['“所有互动都过了，就是真人”', '高配端到端实时生成可能通过常规互动；反过来真人也可能拒绝配合或状态不好。互动只是漏斗的一层。'],
  ];
  $('#app').innerHTML = `
  <section class="panel guide-hero interact-hero reveal">
    <div class="guide-hero-copy">
      <div class="eyebrow">INTERACTIVE FIELD TEST · 互动辨假</div>
      <h1>别只盯着分数：<br><span>用互动，一层一层问出真假</span></h1>
      <p>AI 假唱不是同一种东西：预录对口型、实时 AI 驱动、实时换声/修音……不同价位、不同技术路线，破绽出在不同的层。互动不是刁难，而是<b>制造一个提前编排不出来的真实瞬间</b>：一次只加一个变量，先轻后重，先观察后取证。互动记录只是线索，最终要回到原文件与检测台。</p>
      <div class="guide-hero-actions">
        <button class="btn btn-primary btn-lg" type="button" data-interact-target="interact-layers">${icon('arrow', 16)} 从第 0 层开始</button>
        <button class="btn btn-ghost btn-lg" type="button" data-interact-target="interact-recorder">${icon('check', 16)} 打开逐层记录器</button>
        <a class="btn btn-ghost btn-lg" href="#/guide">${icon('headphone', 16)} 先学听看辨别</a>
      </div>
      <div class="guide-hero-meta">
        <span>${icon('layers', 13)} 6 层漏斗 · 20 项测试</span>
        <span>${icon('clock', 13)} 边看边用 · 约 15 分钟</span>
        <span>${icon('shield', 13)} 礼貌互动 · 不作公开指控依据</span>
      </div>
    </div>
    <div class="interact-hero-art" aria-hidden="true">
      <div class="interact-funnel-mini">
        <div class="ifm-head"><span>${icon('target', 14)} 六层互动漏斗</span><em>一层 · 一个变量</em></div>
        ${funnelSteps}
        <div class="ifm-foot">${icon('shield', 12)} 先观察 → 再互动 → 留原文件 → 送检测台</div>
      </div>
    </div>
  </section>

  <div class="guide-note guide-note--amber reveal">${icon('shield', 15)}<span><b>先约定三条底线：</b>① 互动前先礼貌询问：“方便做个现场小测试吗？不方便没关系。”对方拒绝就停止。② 一次只改一个变量（改词、改调或停顿），不连珠炮式逼问，不逼高音/破音、不要求危险动作。③ 互动记录只是“疑点线索”，不是判决；不能仅凭它公开指控、网暴或骚扰任何人，尤其不要把“不会即兴、拒绝配合、一次破音”当证据。</span></div>

  <div class="guide-note guide-note--amber reveal">${icon('alert', 15)}<span><b>先纠正一个常见误判：清唱 / 无伴奏 ≠ 真唱。</b>部分 AI 可以直接生成干声、去除伴奏或重新渲染人声，专业歌手清唱也可以很稳。互动时可以让对方清唱来剥掉伴奏掩蔽、听换气与咬字，但不要因为“清唱很稳、有换气、没伴奏”就放下怀疑；如果检测报告提示「疑似无伴奏 / 清唱」，那只是不参与评分的提示，不代表真人。还要结合口型、声画、唱说差异与模型证据一起判断。</span></div>

  <div class="guide-note guide-note--amber reveal">${icon('alert', 15)}<span><b>再纠正一个常见误判：战术性破绽 ≠ 真唱。</b>有些 AI 假唱会故意漏出破音、走音、沙哑、喘息、笑场、小瑕疵或战术性停顿，用少量“不完美”伪装真人。真人的破绽通常有生理链和恢复成本，但演出来的破绽也可能很像；<b>无论破音、唱错或小失误多逼真，都只能记作观察点，不能当真人或真唱的证据</b>。不要凭一次破音就放下怀疑，也不要逼对方反复伤嗓。</span></div>

  <div class="guide-note guide-note--cyan reveal">${icon('info', 15)}<span><b>先听一层“机械感”：</b>廉价 AI 假唱常带很重的电子味、金属味、机器人味——高频过纯缺少气声、每个长音都是同频同幅的固定颤音、长音力度像被钉死。这类对手<b>互动时可能露破绽，听感上也较好分辨</b>；高级 AI 会把气声、颤音漂移与力度微动态一起做出来，更像真人，需要靠改词、改调、破音、战术停顿、气口、口颌与声画一致性等更多层去问。听到机械感可作第一条线索，但不要只凭“像电子音”就公开指控，请把原文件交给检测台的「廉价 AI 声学机械感」面板核对对应音频切片。</span></div>

  <div class="section-head">
    <div><div class="eyebrow">PART 01 · KNOW THE LAYERS</div><h2>先看懂对手：不同价位/架构，破绽出在不同层</h2><p>下面是按典型技术路线分的四档，不是品牌名单；价格不等于架构，同一产品可能叠加预录、换脸、实时变声。看它“倒在哪一层”，比猜它“是什么牌子”有用。</p></div>
  </div>
  <section class="panel guide-method interact-method reveal">
    <div class="guide-method-title">${icon('shield', 15)} 互动前的四条原则</div>
    <div class="guide-method-grid interact-method-grid">
      ${methodCards.map(([n, t, d, ic]) => `<div class="guide-method-item"><span class="n">${n}</span><b>${icon(ic, 13)} ${t}</b><p>${d}</p></div>`).join('')}
    </div>
  </section>
  <div class="panel guide-log-panel reveal" style="padding:14px 16px">
    <div class="guide-table-scroll"><table class="tech-table interact-tier-table">
      <thead><tr><th>档位（粗略）</th><th>典型架构</th><th>大致能做到</th><th>最先露出的破绽</th><th>对应测试</th><th>不要误判</th></tr></thead>
      <tbody>${tierRows}</tbody>
    </table></div>
  </div>

  <div class="section-head guide-anchor interact-layers-head" id="interact-layers">
    <div><div class="eyebrow">PART 02 · THE SIX-LAYER LADDER</div><h2>六层漏斗：从“先看”到“取证”，一层一层来</h2><p>每层只做 2–4 项，做完记录结果，再决定是否进入下一层。展开每一项，可以看到“照着说 / 看什么 / 真人常见 / 常见破绽 / 别误判 / 下一步”。</p></div>
    <div class="sh-side interact-section-actions"><button class="btn btn-ghost btn-sm" type="button" id="interactOpenAll">展开全部</button><button class="btn btn-ghost btn-sm" type="button" id="interactCloseAll">收起全部</button></div>
  </div>
  <div class="interact-layers">${INTERACT_LAYERS.map(interactLayerCard).join('')}</div>

  <div class="section-head">
    <div><div class="eyebrow">PART 03 · HIGH-FREQUENCY BREAKPOINTS</div><h2>七个高频破绽，单独拆开讲清楚</h2><p>改词、改调、破音、战术停顿、嘴型门控、遮挡换麦，以及“故意漏破绽”的战术性瑕疵——这七类最容易在直播里观察到，也最容易被误读。每一张卡都把原理、做法、真实现场、常见破绽和误判边界放在一起。</p></div>
  </div>
  <div class="interact-deep-grid">${INTERACT_DEEP.map(interactDeepCard).join('')}</div>

  <div class="section-head">
    <div><div class="eyebrow">PART 04 · RESPONSE PLAYBOOK</div><h2>对方这样反应，下一步怎么做？</h2><p>互动不是背台词，而是根据对方反应调整。把“观察到什么”翻译成“更可能是什么、还可能是什么、下一步怎么做”，不要只抓一个动作下结论。</p></div>
  </div>
  <div class="panel guide-log-panel reveal" style="padding:14px 16px">
    <div class="guide-table-scroll"><table class="tech-table interact-branch-table">
      <thead><tr><th>你看到的反应</th><th>更可能 / 也可能是什么</th><th>下一步怎么做</th></tr></thead>
      <tbody>${branchRows}</tbody>
    </table></div>
  </div>

  <div class="section-head guide-anchor" id="interact-recorder">
    <div><div class="eyebrow">PART 05 · LAYER RECORDER</div><h2>逐层记录器：把观察到的事，变成一张可复核的清单</h2><p>每项选择“未测 / 正常 / 发现异常 / 待复核”；基线层选“已记录”。记录默认保存在这台电脑的浏览器里，也可下载 Markdown / JSON 备份、导入备份，或<b>带到检测台并随原文件一并提交</b>——记录只作线索，计入结果页与打印报告，不参与评分。</p></div>
  </div>
  <section class="panel interact-recorder" id="interactRecorderPanel" data-tone="low">
    <div class="guide-check-head interact-rec-head">
      <div><h3>${icon('check', 17)} 我的互动记录</h3><p>只记录你确实看到、听到并能指出时间点的现象；不确定的选“待复核”，不要硬判。</p></div>
      <div class="interact-stat-strip" aria-label="互动记录统计">
        <div><b id="interactTested">0</b><span>已测</span></div>
        <div><b id="interactAbnormal">0</b><span>记录异常</span></div>
        <div><b id="interactUnknown">0</b><span>待复核</span></div>
        <div><b id="interactLayers">0/6</b><span>完成层数</span></div>
      </div>
    </div>
    <div class="interact-filter-row" id="interactFilterRow" role="group" aria-label="筛选互动记录项">
      <span class="interact-filter-label">${icon('list', 13)} 筛选记录项</span>
      <button class="btn btn-ghost btn-sm interact-filter-btn active" type="button" data-interact-filter="all" aria-pressed="true">全部</button>
      <button class="btn btn-ghost btn-sm interact-filter-btn" type="button" data-interact-filter="untested" aria-pressed="false">只看未测</button>
      <button class="btn btn-ghost btn-sm interact-filter-btn" type="button" data-interact-filter="abnormal" aria-pressed="false">只看异常</button>
      <button class="btn btn-ghost btn-sm interact-filter-btn" type="button" data-interact-filter="unknown" aria-pressed="false">只看待复核</button>
    </div>
    <p class="extra-note interact-filter-empty" id="interactFilterEmpty" hidden>当前筛选下没有项目；记录或切换其他筛选条件后再查看。</p>
    <div class="interact-rec-grid">${recGroups}</div>
    <label class="interact-note-label" for="interactNote">时间点 / 对方原话 / 画面备注（默认保存在本机浏览器；随任务提交后写入本次检测目录）</label>
    <textarea id="interactNote" class="interact-note" placeholder="例：02:14 请求把“月亮”换成“路灯”，字幕变了但口型和声音仍是原词；02:21 突然停两秒时人声与伴奏同时断、无尾音；平台延迟约 1 秒……"></textarea>
    <div class="guide-check-result">
      <div class="guide-meter"><i id="interactMeter"></i></div>
      <div class="guide-check-status"><span id="interactSplit">已测 0/20 项 · 异常 0 项 · 待复核 0 项</span><p id="interactVerdict">还没有记录。先做第 0 层（保存原文件、观察基线），再做第 1 层轻互动。</p></div>
    </div>
    <div class="guide-check-actions interact-actions">
      <button class="btn btn-primary" id="interactAttach" type="button">${icon('file', 14)} 带到检测台并附带记录 ${icon('arrow', 14)}</button>
      <button class="btn btn-ghost" id="interactMd" type="button">${icon('download', 14)} 下载 Markdown</button>
      <button class="btn btn-ghost" id="interactJson" type="button">${icon('download', 14)} 备份 JSON</button>
      <button class="btn btn-ghost" id="interactImportBtn" type="button">${icon('upload', 14)} 导入备份</button>
      <input id="interactImportInput" type="file" accept=".json,application/json" class="hidden">
      <button class="btn btn-ghost" id="interactCopy" type="button">${icon('copy', 14)} 复制记录</button>
      <button class="btn btn-ghost" id="interactReset" type="button">${icon('refresh', 14)} 清空重记</button>
      <a class="btn btn-ghost" href="#/">只上传原文件去检测 ${icon('arrow', 13)}</a>
    </div>
    <p class="extra-note">「带到检测台」会把这份记录暂存在本机浏览器，回到首页后显示为一条待附带记录；选好原文件点“开始取证分析”即一并写入结果 JSON 与打印报告。互动记录只是“疑点线索”，不是分数也不是判决；它不能替代原文件、检测报告与人工复核，更不能作为公开指控、网暴或骚扰他人的依据。</p>
  </section>

  <div class="section-head">
    <div><div class="eyebrow">PART 06 · CONVERGENCE &amp; LIMITS</div><h2>怎么把线索收敛成判断：四层证据规则</h2><p>不要用“单点异常”做结论，而要看它是否跨层、可重复、能被原文件复核。反过来，互动全部正常也不等于真人。</p></div>
  </div>
  <div class="interact-rules">${rules.map(([n, t, d]) => `<article class="panel interact-rule reveal"><span class="n">${n}</span><h3>${t}</h3><p>${d}</p></article>`).join('')}</div>
  <div class="guide-note guide-note--cyan reveal">${icon('info', 15)}<span><b>一个必须说清楚的边界：</b>互动法更擅长识别“假唱 / 对口型 / 实时驱动”的声画—生理脱节，但它不能单独证明声音一定是 AI 合成——预录真人原唱对口型也是假唱，真唱也可能用实时修音/变声。反过来，高配 AI 也可能通过很多互动。要回答“是不是 AI 生成”，请把原文件交给 VoiceTrace 的声音模型、证据链与同曲鉴定，互动记录只负责帮你找到该查哪一段。</span></div>

  <div class="section-head">
    <div><div class="eyebrow">PART 07 · COMMON MISREADINGS</div><h2>八个常见误读：不要冤枉真人，也不要放过拼贴</h2><p>互动中最容易犯的错，是把“和我想的不一样”直接当成“AI”，或者把“清唱无伴奏”“故意露出的破音、小瑕疵”直接当成“真人”。每一条异常都先找一个非 AI 的解释，每一条瑕疵都先问一句“是否可能是战术性破绽”。</p></div>
  </div>
  <div class="guide-myth-grid">${mythItems.map(([t, p], i) => `<article class="panel guide-myth reveal"><span class="guide-myth-x">误读 ${String(i + 1).padStart(2, '0')}</span><h3>${t}</h3><p><b>更合理的解释：</b>${p}</p></article>`).join('')}</div>

  <section class="panel guide-cta reveal">
    <div>
      <div class="eyebrow">FROM OBSERVATION TO EVIDENCE</div>
      <h2>互动是提问，原文件才是答案</h2>
      <p>把互动中记下的 2–3 个时间点，连同原始、无损伤的音视频带进检测台；如果手上有同一人不同时期的同曲现场，再做一次同曲鉴定。</p>
    </div>
    <div class="guide-cta-actions">
      <a class="btn btn-primary btn-lg" href="#/">上传原文件检测 ${icon('arrow', 16)}</a>
      <a class="btn btn-ghost btn-lg" href="#/same">同曲鉴定</a>
      <a class="btn btn-ghost btn-lg" href="#/guide">听看辨别</a>
    </div>
  </section>`;
  bindInteract();
}

/* ==========================================================================
   技术原理页
   ========================================================================== */
function renderTech() {
  cleanupResultCharts();
  const cards = state.health?.model_cards || MODEL_DEFAULT_CARDS;
  const c = (k) => cards[k] || MODEL_DEFAULT_CARDS[k] || {};
  const modelRows = [
    ['aasist4', '主判别器 · 语音 72% / 歌曲 52%', 'W2V-BERT 2.0（自监督语音大模型）→ MLP 桥接 → ConvNeXt + 8 分支异构图注意力。看的是帧级声学表征在时频节点之间的异常连接模式。', '15 集汇总 EER 4.05% · In-the-Wild 0.98% · ASVspoof 2019 LA 0.05%'],
    ['spectra', '独立复核 · 语音 28% / 歌曲 33%', 'XLS-R 300M（128 语言 wav2vec 2.0）→ KAN-AASIST（Kolmogorov–Arnold 网络 + 4 分支图注意力）。骨干、激活函数与训练随机种子都与 AASIST4 不同，用于检验结论是否依赖单一架构。', '15 集汇总 EER 7.70% · In-the-Wild 0.96%'],
    ['sofia', '歌声专项 · 歌声权重 15%', 'RawNet2 在 MUSIC8K 合成歌曲（Suno v5/v5.5、Mureka、ACE-Step 等）和真实歌曲上微调，输入是 Demucs 分离后的人声轨。论文完整版是 11 专家融合；开源单分支在域外 SONICS 的 F1 仅 56.5（接近随机），本机多个实测也集中在 50–56%，因此 1.2.0 将权重从 32% 下调为 15%，改为辅助参考。', 'MUSIC8K-O F1 82.5 · MoM 78.4 · SONICS 56.5'],
    ['audioset', '内容路由 · 不参与真伪打分', 'MIT/Google AST 在 AudioSet 527 类上多标签分类，用于判断素材是说话、演唱还是纯音乐，从而决定是否走 Demucs 人声分离和歌曲权重。', 'AudioSet mAP 0.485'],
    ['wavlm_sv', '说话人一致性 · 中性旁证', 'WavLM Base+ X-Vector 对每 2 秒片段提 512 维说话人嵌入，看全片音色是否一致、是否存在 0.58 以下的相似度断崖。一致在真人录音和单音色 AI 克隆中都会出现，因此仅作中性观察、不计分。', '用于发现换人/拼接/克隆漂移，不是真伪分类器'],
  ];
  $('#app').innerHTML = `
  <section class="panel tech-hero reveal">
    <div class="eyebrow">METHODOLOGY WHITEPAPER</div>
    <h1>不是单一黑箱，而是一条能审计的证据链</h1>
    <p>声鉴把「像不像 AI」拆成两个互相独立的问题：<b>神经模型在声学表征里是否看到了生成器留下的统计指纹</b>，以及<b>信号处理层面有没有可复核的物理痕迹</b>。前者给出主概率，后者负责解释、交叉验证和暴露冲突；任何单一线索都不会被伪装成「铁证」。</p>
  </section>
  <section class="panel flow-diagram reveal reveal-d1">
    ${[
      ['file', '任意音视频', 'FFmpeg 解码 + 元数据'],
      ['target', '内容路由', 'AudioSet 说话/演唱/纯音乐'],
      ['layers', '人声分离', '歌曲路径 Demucs htdemucs'],
      ['wave', '滑窗切分', '4.04 s 窗 · 1 s 步长'],
      ['cpu', '双旗舰独立推理', 'AASIST4 / Spectra（+ SOFIA）'],
      ['sliders', '修音检测', 'CREPE F0 · 半音量化 · 瞬跳'],
      ['target', '人声生理约束', '跨音区音色 · 力量 · 气口'],
      ['layers', '六维声学取证', '物理痕迹与来源线索'],
      ['wave', '多声源旁证', '双声重叠 · 无气口极速换声'],
      ['visual', '声画一致性', '口型 · 元音 F1 · 表情时序'],
      ['target', '画面 AI 检测', 'Smaug + CF + 人脸复核'],
      ['shield', '融合与论证', '校准 + 置信度 + 证据链'],
    ].map(([ic, t, d]) => `<div class="flow-node"><div class="fn-ico">${icon(ic, 17)}</div><b>${t}</b><span>${d}</span></div>`).join('')}
  </section>
  <div class="guide-note guide-note--amber reveal">${icon('alert', 15)}<span><b>特别提醒：清唱 / 无伴奏不是真唱证据。</b>有些 AI 支持直接输出清唱干声，或用去伴奏 / 重渲染单独留下人声；没有伴奏只说明缺少伴奏掩蔽，不能降低怀疑。检测台的人声分离能量估计仅用于提示“疑似无伴奏 / 清唱”，不参与任何评分、置信度或判决；看到清唱提示仍要看模型指纹、气口、咬字、声画与原始文件完整性。</span></div>
  <div class="guide-note guide-note--amber reveal">${icon('alert', 15)}<span><b>特别提醒：战术性破绽不是真唱证据。</b>部分 AI 假唱会故意漏出破音、走音、沙哑、喘息、笑场、微小瑕疵或战术性停顿，用少量“不完美”伪装真人。真实演唱也会有瑕疵，但个别破音、小问题或一次失误只说明这一处不完美，<b>既不能证明真人，也不能证明真唱</b>；本版把这类依赖局部破绽/自然表象的“真人侧线索”自动标记为战术易模仿观察（<code>tactical_prone</code>），降级到观察区，不进入真唱反证、不计分，但仍保留证据切片供人工回放。该边界只调整解释与呈现，不改任何模型权重、评分公式、阈值或判决。</span></div>
  <div class="tech-grid-2">
    <section class="panel tech-block reveal">
      <h2>${icon('cpu', 19)} 为什么选这几套模型</h2>
      <p>语音深伪检测在 2024–2026 年经历了从「小模型刷榜」到「语音基础模型 + 图注意力」的迁移。我们的选型原则是：<b>公开可复现、当前 SOTA、架构互补、能在单张 16 GB 显卡上实时跑</b>。截至 2026 年 12 月，AASIST4 在 Speech Anti-Spoofing Arena 的公开系统里综合排名领先，且是少数同时开源代码与权重的 2026 年新模型。</p>
      <ul>
        <li><b>WS 级自监督骨干：</b>W2V-BERT 2.0 在 450 万小时、143+ 语言语音上预训练，再取 25 层可学习加权；XLS-R 300M 走另一条 wav2vec 2.0 路线。两者对未见语言与未知伪造的泛化明显好于从零训练的 CNN。</li>
        <li><b>图注意力后端 AASIST：</b>把语音帧视为异构图节点，同时建模频谱维与时间维的异常连接；生成器留下的不只是局部频谱瑕疵，还有跨帧的统计依赖。</li>
        <li><b>训练数据覆盖率：</b>AASIST4/Spectra 使用约 26,000 小时、42 个语料库、40+ 语言的混合数据（20,848 h 伪造 + 5,374 h 真实），包含 TTS、声音转换、声码器重合成、对抗扰动与部分歌声数据。</li>
        <li><b>为什么没有用 AST-ASVspoof5 凑「第三票」？</b>我们实际下载并跑了社区里常见的 AST-ASVspoof5（AudioSet 预训练 + ASVspoof5 微调）。在本地 7 个样本上它出现了严重的域外输出反转：3 条合成语音只给出 0.01%–4.49% 的 Spoof 概率，而 4 条真实 LibriSpeech 全部给出 99.99% Spoof。把它留在融合里会把真人录音推向高 AI 分。因此我们把它从默认投票中移除、保留在技术审计记录里——宁可只用两套强模型，也不为了「多模型」堆错误投票。</li>
        <li><b>双旗舰也有共同盲区：</b>AASIST4 与 Spectra-AASIST3 来自同一实验室、共享同一套 26,000 小时训练混合集，分歧时能暴露不确定性，但遇到训练分布之外的新型生成器仍可能一起犯错。这正是我们同时保留六维声学取证、置信度与明确局限说明的原因。</li>
      </ul>
      <table class="tech-table"><thead><tr><th>模型</th><th>角色</th><th>关键依据</th></tr></thead><tbody>${modelRows.map(([k, role, desc, bench]) => `<tr><td><b>${esc(c(k).name || k)}</b></td><td>${role}</td><td>${esc(desc)}<br><span class="muted">${esc(bench)} · ${esc(c(k).license || '')}</span></td></tr>`).join('')}</tbody></table>
    </section>

    <section class="panel tech-block reveal reveal-d1">
      <h2>${icon('sliders', 19)} 评分数学：从 logit 到最终判决</h2>
      <p><b>1）单模型概率校准。</b>AASIST4 与 Spectra 输出的是 bona fide（真实类）logit，作者的 EER 阈值分别是 −0.8046875 与 −1.0625009。我们用一个以阈值为 0.5 锚点的温度 sigmoid 把 logit 映射成 P(AI)：</p>
      <div class="formula-hero">p<sub>m</sub>(AI) = σ((θ<sub>m</sub> − s<sub>m</sub>) / T<sub>m</sub>)<br>σ(z)=1/(1+e<sup>−z</sup>) · T<sub>AASIST4</sub>=1.05 · T<sub>Spectra</sub>=1.10<br>SOFIA（歌声）：p(AI)=softmax(logits)<sub>合成歌曲</sub></div>
      <p style="margin-top:10px"><b>2）窗口聚合与多模型融合。</b>每个模型先对窗口概率取对数几率均值；融合时按权重加权对数几率，再做 sigmoid：</p>
      <div class="formula-hero">L = <b>Σ<sub>m</sub> w<sub>m</sub> · logit(p<sub>m</sub>)</b> · P(AI)=σ(L)<br>语音：AASIST4 0.72 / Spectra 0.28<br>歌曲：AASIST4 0.52 / Spectra 0.33 / SOFIA 0.15（缺失模型时按剩余权重自动归一化）</div>
      <p style="margin-top:10px"><b>2b）歌曲双视角交叉取证（v1.2 引入，v1.3 加入冲突仲裁，v1.4.1 校准单视角阈值）。</b>歌曲先跑 Demucs 分离人声，但分离会引入伪影，也可能削弱某些模型对歌声伪造的敏感度；原始混音又会被伴奏掩蔽。因此对同一段音频分别跑两个视角：<b>分离人声轨</b>与<b>原始混音</b>，各自独立算一次融合 P(AI)。<b>① 包络合并：</b>两个视角的融合概率<b>都 ≥55%</b> 时，对每个模型逐窗取更强的 AI 证据（AASIST4 / Spectra 取较低的 bona fide logit 窗口，SOFIA 取较高的合成 log-odds 窗口）再按权重重算，作为证据上界。<b>② 单视角一致：</b>未同时过门槛，但人声轨上 AASIST4 ≥70%、Spectra ≥65%，且逐窗覆盖（高于 50% 的窗口占比）AASIST4 ≥75%、Spectra ≥60%，人声融合 ≥75% 且混音 ≥20% 时，保留人声轨结果（典型是 AI 人声叠真实伴奏，混音被稀释）。<b>③ 冲突折中：</b>其余未过门槛的情况不做单视角定罪，按<b>原始混音 65% / 分离人声 35%</b> 的保守权重对逐窗 logit 加权折中——混音未经分离、没有 Demucs 伪影，避免把分离伪影或语音模型的歌声域偏移误判成 AI。同时：Demucs 随机平移固定种子；元数据 AI 工具关键词改为只匹配标签「值」与文件名的 ASCII 整词（修复 description→descript、audio→udio 子串误报）；12/16 kHz 高频截止若与低码率 AAC/MP3 的原生低通一致则按中性编码因素处理，不再列为 AI 证据；局部高疑区间只在整体 P(AI)≥55% 时才生成。</p>
      <p style="margin-top:10px"><b>2c）声画跨模态一致性（v1.4 引入，v1.6 扩充为五项）。</b>有可见人脸的视频额外计算 0–100 的<b>声画不一致指数</b>（0=高度一致，100=明显脱节），由五项加权：<b>① 音节级口型—能量同步（30%）：</b>口型开合与人声 RMS/onset 做 1.5–6 Hz 带通，在 ±350 ms 内找正相关峰值，并用 120 次 2–6 s 循环移位替代检验给出 p 值；<b>② 零延迟口型—音量关系（17%）：</b>正常演唱中音量增大应伴随口型张开，负相关提示脱节；<b>③ 元音开口度—口型匹配（25%）：</b>浊音帧 12 阶 LPC 估计 F1，与口型开合做 Spearman 相关；开口元音 F1 高、闭口元音 F1 低，口型应由元音驱动；<b>④ 音高—表情/口型耦合（15%，v1.6 新增）：</b>在 4 Hz 时间线上计算口型/抬眉/眼裂与 F0 的 Spearman 相关，并对照它们与音量的相关；人类唱高音通常需要更强气息支撑与面中部/眉眼参与，若音越高口型反而收小、眉眼反而放松，而口型/眉眼却显著跟随响度变化，更像「跟着音量表演」而非声音牵动的真实演唱；<b>⑤ 表情/动作提前量（13%）：</b>眉眼-音高、眼裂-音高、唇宽-F2、口型-音量四对特征中，若 ≥2 项视觉显著领先 ≥250 ms，更像看节拍预判的表演而非声音牵动表情。气口、头部动作、噪声底与动态范围仅作描述不计分。</p>
      <div class="formula-hero">S<sub>AV</sub> = 0.30·S<sub>音节同步</sub> + 0.17·S<sub>零延迟</sub> + 0.25·S<sub>元音</sub> + 0.15·S<sub>音高表情</sub> + 0.13·S<sub>提前量</sub><br>logit(P<sub>最终</sub>) = logit(P<sub>音频</sub>) + clip(0.35·logit(S<sub>AV</sub>/100), ±0.40) · 1[|S<sub>AV</sub>−50|&gt;6 ∧ 置信度≥45]</div>
      <p style="margin-top:8px">声画指数档位：≤32 声画高度一致 · 33–44 基本一致 · 45–55 证据混合 · 56–67 不一致疑点 · ≥68 明显脱节。硬门槛：人脸覆盖 ≥35%、有效帧 ≥30、人脸宽度中位 ≥44 px，否则返回「不适用」且不改分。音频原分始终保留在 <span class="mono">p_ai_audio_only</span>，报告同时显示「音频原分 → 声画调整后」。</p>
      <p style="margin-top:8px">离线文件采用 <b>4.04 s 窗、1 s 步长</b>（相邻窗重叠约 75%），每个时间点被多个窗口覆盖，降低单窗边界效应并提升局部定位粒度。结果页「决策明细」还会给出：① 留一模型敏感度——去掉任一模型后其余模型按归一化权重重算的 P(AI)，用来判断结论是否被单一模型绑架；② 窗口 logit 的均值、标准差与正态波动带（高度重叠窗不独立，仅作描述性离散度，不当作严格置信区间）；③ 置信度逐项拆解与频谱候选频点扫描表。</p>
      <p style="margin-top:10px"><b>3）置信度不是概率。</b>置信度由四项构成：<b>方向一致度</b> agree = mean σ(sign(L)·logit(p<sub>i</sub>))（所有模型都朝同一方向且越自信越高；意见相反时被拉低）、判决边际 |P−50%|、素材质量（时长/信噪/有效发声/有损编码）与域外惩罚（歌曲、缺 SOFIA、短音频）。因此会出现「P(AI)=99% 但 Spectra 指向真实 → 置信度被拉到中/高之间」的情况，我们不会把模型分歧藏起来。</p>
      <table class="tech-table"><thead><tr><th>综合 P(AI)</th><th>判决标签</th><th>含义</th></tr></thead><tbody>
        <tr><td>≥ 85%</td><td><b>高度疑似 AI 合成</b></td><td>融合证据强；标题会同时标注模型是一致还是存在分歧</td></tr>
        <tr><td>65–85%</td><td><b>疑似 AI 合成</b></td><td>明显合成倾向；若模型分歧 ≥60pp 会降级并标出</td></tr>
        <tr><td>35–65%</td><td><b>证据混杂 · 难以判定</b></td><td>模型或声学线索冲突，需补长/无损素材复核</td></tr>
        <tr><td>15–35%</td><td><b>倾向真实录音</b></td><td>多数证据指向真人</td></tr>
        <tr><td>&lt; 15%</td><td><b>高度倾向真实录音</b></td><td>未发现实质性合成证据</td></tr>
      </tbody></table>
      <p class="muted" style="font-size:12px;margin-top:10px">阈值是工程约定，不是宇宙常数。概率校准基于作者阈值与逻辑斯蒂假设；在域外（尤其歌声、强伴奏、未知生成器）上概率会过自信，因此需要结合置信度与局限阅读。</p>
    </section>
  </div>

  <div class="section-head"><div><div class="eyebrow">AUDIO-VISUAL</div><h2>声画跨模态一致性：声音是否牵动了表情与口型</h2><p>真实演唱时，声带驱动的音节能量、元音开口度与基频会带动口型、唇形、眉眼和头部动作；对口型/表演式假唱则常表现为同步弱、零延迟反向、表情先于声音、元音开口与口型不匹配。以下为五项评分、档位与本机实测；同一批人脸关键点还会额外输出「表情微动态」旁证（眨眼/上半脸参与/上下半脸协同，不改分）。</p></div></div>
  <section class="panel panel-pad reveal" style="overflow-x:auto">
    <table class="tech-table"><thead><tr><th style="min-width:130px">分项（权重）</th><th>怎么测</th><th>科学依据</th><th>什么时候会失灵</th><th style="width:96px">分值含义</th></tr></thead><tbody>
      <tr><td><b>① 音节级口型—能量同步（30%）</b></td><td>MediaPipe Face Landmarker 以 15 fps 追踪 478 点，取 inner-lip gap、外唇面积、口宽合成口型开合；与人声 RMS / onset 包络做 1.5–6 Hz 带通后，±350 ms 搜索正相关峰值；120 次 2–6 s 循环移位替代检验给 p 值。</td><td>说/唱的音节重音由呼吸—声带—构音器官协同产生，口型开合应在 0–150 ms 内随能量增大；r 接近 0 或视觉大幅领先说明动作不是由这段声音驱动的。</td><td>手持麦遮挡口周、侧脸、低分辨率、快歌/说唱口型密集、慢歌口型幅度小；整体音画偏移（转码/蓝牙延迟）会造成统一滞后或领先，需结合各项延迟一起看。</td><td>r≥0.30 且延迟合理 →16 分；0.20–0.30 →28；0.12–0.20 →42；&lt;0.08 →68；大幅错位 →64</td></tr>
      <tr><td><b>② 零延迟口型—音量关系（17%）</b></td><td>不做时间偏移时，口型开合与平滑人声 RMS 的相关系数 r0；同时报告最佳绝对相关及其延迟。</td><td>正常演唱中唱得越响，口型张开越大，r0 应为正；r0≤−0.12（声音变大反而闭口）与声音驱动口型矛盾，只在无法用整体偏移解释时指向声画不同源。</td><td>麦克风在嘴前遮挡下，张嘴可能被麦头遮住关键点造成假负相关；镜头晃动、头低位也会影响。</td><td>r0≤−0.12 →78；0.15–0.30 →34；≥0.30 →20；其余中性</td></tr>
      <tr><td><b>③ 元音开口度—口型匹配（25%）</b></td><td>浊音帧（CREPE 周期性 ≥0.35）上用 12 阶 LPC（预加重 0.97、Hamming 400 点、Levinson–Durbin + 求根）估第一共振峰 F1；与口型开合 gap 做 Spearman 相关，并统计 F1 与 gap 三分位交叉的极端不匹配帧占比。</td><td>开口元音（a、等）F1 高，需要下颌张开；闭口元音（i、u）F1 低，需要收口。若口型与 F1 无显著相关，说明画面口型不是由这段声音的元音驱动的。</td><td>分离人声轨的 LPC 共振峰在强混响/和声/气声下会偏移；美颜瘦脸、俯仰角改变唇部像素比例；口型被麦克风遮住。</td><td>ρ≥0.35 且 p&lt;0.01 →16；ρ≥0.20 且 p&lt;0.05 →28；ρ≥0.10 →40；ρ&lt;0.10 且 p&gt;0.10 →64</td></tr>
      <tr><td><b>④ 音高—表情/口型耦合（15%，v1.6）</b></td><td>把声画时间线降到 4 Hz，计算口型开合—音高、抬眉—音高、眼裂—音高、口型—音量、抬眉—音量五组 Spearman 相关（n≥25，p&lt;0.05 才计入）。口型—音高显著负相关（≤−0.10 起）和/或抬眉—音高显著负相关时加分；若同时口型/抬眉显著跟随音量且 ρ≥0.30/0.45 再加分。</td><td>真唱歌高音时往往需要更强声门下压、声带拉长与面中部/眉眼参与，口型通常更张开、眉眼更用力；若高音时口型/眉眼反而收/松，却只随响度开合，说明动作像跟着音量「表演」。但弱混声、假声、气声唱法可以刻意收口唱高音，因此只作组合线索。</td><td>手持麦遮挡口周会让口型—音高相关失真；抒情慢歌动作幅度小；镜头切换/人脸抖动；耳返/舞台习惯。口型与眉眼互相矛盾时只能低权重看待。</td><td>≥70 分明显异常；≥58 分异常；≤40 分同向（真实倾向）；其余中性；权重 15%</td></tr>
      <tr><td><b>⑤ 表情/动作提前量（13%）</b></td><td>眉眼-音高（brow raise vs MIDI）、眼裂-音高（−eye vs MIDI）、唇宽-F2、口型-音量四对特征，在 ±500 ms 内找正相关峰值；只有正向 r≥0.15 且视觉领先 ≥250 ms 才计票。</td><td>真实演唱中表情由正在发出的声音带动，允许 0–200 ms 神经/肌肉延迟；若多项表情/唇形系统性提前于声音，更像看着节拍「预判/表演」。</td><td>整体音画偏移可伪造统一提前；夸张表演、舞台习惯；仅有 1 票时只作弱旁证（60 分），不计入维度 level 的 AI 判定。</td><td>≥2 票 →76；1 票 →60；有数据但 0 票 →46</td></tr>
    </tbody></table>
    <p class="extra-note" style="margin-top:10px"><b>本机小样本校准（仅作工程验证，不是准确率声明）：</b>0b740（22.2 s，用户确认 AI 假唱）声画指数在 v1.6 从 41.4（基本一致，曾把综合分从 87.5 下调到 86.1）变为 <b>47.7</b>（证据混合，不再下调）：新增「音高—表情/口型耦合」<b>84 分</b>——口型—音高 ρ=−0.31（音越高口型反而收小）、抬眉—音高 ρ=−0.25（音越高眉眼反而松），但口型—音量 ρ=+0.54、抬眉—音量 ρ=+0.53，说明表情在跟随响度而非音高；125416（15.5 s，AI 假唱，手持麦）<b>53.6</b>（证据混合；口型—音量 r=−0.29、表情/口型 2 项领先 ≥250 ms、音高—抬眉 ρ=−0.43 → 音高—表情 66 分）；095818（15.2 s）<b>36.4</b>（声画基本一致；F1—口型 ρ=0.47、音高—表情 40 分；音频 84.77% 经声画调整 → 75.4%）；144228（24.0 s）<b>45.3</b>；ea22 <b>60.0</b>；db66（真人倾向）<b>44.9</b>；115205 与 095615 为歌词 App 录屏、<b>无人脸</b>（检出 0–1 帧），声画一致性返回「不适用」、不加减分。所有有脸样本均存在手持麦克风遮挡口周，样本量很小且缺乏大规模真人带脸演唱对照，因此只做保守辅助。</p>
    <p class="extra-note"><b>气口与现场旁证（仅描述，不计分）：</b>在非浊音段中寻找持续 0.06–0.6 s、高于噪声底 6 dB、谱质心 &gt;1.8 kHz、谱平坦度 ≥0.045 且后接浊音起唱的事件作为疑似气口；同时记录噪声底、动态范围、头部运动速度与上下半脸动作能量。Demucs 分离会削弱气声，气口数量受混响、伴奏残留影响，因此只列出时间点供人工复核，不参与评分。</p>
    <p class="extra-note"><b>未实现：原唱/参考版本逐字比对。</b>「跟原唱一模一样」需要参考原唱音轨做 F0 轨迹、节奏、咬字序列对齐与相似度比对；当前版本未内置原唱参考库或上传参考比对接口，只能依据音频模型与声画耦合给出判断，不能声称做过原唱相似度检测。</p>
  </section>

  <div class="section-head"><div><div class="eyebrow">VOCAL PHYSIOLOGY</div><h2>人声生理约束筛查：跨音区音色、大动态音色统一、音高—力量、气口（仅旁证不改分）</h2><p>人类唱歌受声带、呼吸与构音器官的生理约束：换声区与不同发声位置/共鸣腔通常伴随音色/共振峰变化，高音通常带来力量或明亮度变化，长乐句之间需要换气。SVC/歌声克隆常把同一说话人音色嵌入套到所有音高与力度，即使音高、响度、明暗大幅度变化，音色仍高度统一。以下三项（含 v1.11 大动态跨度—音色统一组合线索）由同一套 CREPE F0 / RMS / 浊音帧（前 60 s 分离人声）实时计算，只进入证据栏，不直接改写综合概率。</p></div></div>
  <section class="panel panel-pad reveal" style="overflow-x:auto">
    <table class="tech-table"><thead><tr><th style="min-width:130px">生理维度（权重）</th><th>怎么测</th><th>为什么可能指向 AI / 强修音</th><th>什么时候会失灵</th><th style="width:120px">评分阈值</th></tr></thead><tbody>
      <tr><td><b>① 跨音区音色统一度 + 大动态下仍统一（50%）</b></td><td>把浊音帧按音高分成最低 20% 与最高 20% 两组，比较 11 维 MFCC（c2–c12，跳过能量 c0 与整体频谱倾斜 c1）的标准化均值距离 <span class="mono">d = mean(|μ高−μ低| / σ合并)</span>；并用音高二次多项式回归估计 MFCC 的解释度 R²（取中位）。同时统计 p95–p5 音高跨度、响度跨度（dB）与明亮度（log2 谱质心）跨度（八度）。</td><td>真人在胸声—混声—头声换声区、不同发声位置/共鸣腔与强弱/明暗切换时，通常会出现共振峰位置、频谱倾斜与 MFCC 音色的转移；若音高、响度、明亮度三轴中 <b>≥2 轴达到大动态</b>（音高≥12 半音 / 响度≥15 dB / 明亮度≥1.5 八度），低/高音区却仍几乎共用同一音色包络（d≤0.86），这种「变化很大但音色几乎不变」的反差更像同一歌声音色嵌入被平移到所有音高与力度，或极端修音抹平了切换痕迹。</td><td>受过训练的歌手（美声、混声/头声过渡熟练）可以在很宽音域与较大动态中保持较统一音色；强混响、和声叠轨、人声压缩/限幅与 Demucs 分离会缩窄动态或压缩 MFCC 差异；短片段（&lt;6 个半音）不稳。</td><td>d≤0.82 →78 分；≤0.92 →66；≤1.00 →56；≥1.28 →38（自然变化）；d≤0.86 且 R²≤0.12 再 +8；≥2 轴大动态且 d≤0.86（或音域≥24 半音且 d≤0.95）再 +6 并生成组合线索；权重 50%</td></tr>
      <tr><td><b>② 音高—力量/明亮度耦合（30%）</b></td><td>浊音帧上计算音高与响度 dB 的 Spearman ρ 与线性斜率（dB/半音）、高音组−低音组响度中位差、音高与 log2 频谱质心的 ρ、音高与频谱倾斜的 ρ，并检验 p 值。</td><td>唱得越高通常需要更高声门下压与声带闭合，响度与高频泛音/明亮度应同向上升；若音越高频谱质心反而显著变暗（ρ≤−0.10 且 p&lt;0.05），或在音域 ≥9 半音时响度完全不动且音色又异常统一，提示「音高与力量解耦」——同一音色模板套到不同音高。仅靠响度不变不单独定罪，因为压缩/弱混声也会这样。</td><td>弱混声、假声、气声唱法可以刻意唱高音更轻更暗；录音压缩、混响、自动增益会抹平响度差；频谱质心受伴奏残留影响。单看「斜率接近 0」不能指向 AI。</td><td>ρ质心≤−0.10 且 p&lt;0.05 →+14；ρ响度≤−0.15 且显著 →+6；d≤0.86、音域≥9 半音且 |ρ响度|≤0.10 →+8；ρ质心≥0.20 且显著 →−8；权重 30%</td></tr>
      <tr><td><b>③ 换气/气口充分性（20%）</b></td><td>寻找浊音段之间 0.06–1.5 s 的非浊音间隙作为乐句边界；用「高谱质心 &gt;1.8 kHz、谱平坦度 ≥0.045、高于噪声底 6 dB、后接起唱」估计气口样事件；统计乐句间隙数、气口率、最长连续浊音秒数、近乎无声硬切口比例。</td><td>真人连续演唱需要换气；歌越长而乐句边界完全无气口样湍流、或连续浊音超过 8–12 秒无换气、或绝大多数间隙是无声硬切口，与人类呼吸生理不符，更常见于逐句拼接/生成的音轨。</td><td>录音室可以剪掉气口；降噪会削弱气声；Demucs 分离会让人声轨的气口变淡；反过来 AI 歌曲也常采样真实呼吸声，所以「有气口」不能证明真人。短片段（&lt;4 个乐句边界）不触发。</td><td>≥4 个间隙且 0 气口 →+22；≥6 个间隙且气口率≤10% →+12；最长连续浊音≥8 s →+12，≥12 s 再 +8；硬切口占比≥75% →+8；权重 20%</td></tr>
    </tbody></table>
    <p class="extra-note" style="margin-top:10px"><b>本机小样本实测（只作工程验证，不是准确率声明）：</b>v1.11 起新增「大动态跨度—音色统一」组合线索：用户确认的 AI 假唱 0b740 生理指数升至 <b>75.2</b>（跨音区音色 d=0.795、R²=0.089、音域 8.3 半音；响度跨度 23.8 dB、明亮度跨度 2.27 八度，命中响度/明亮度 2 轴大动态且 d≤0.86 → 92 分；音高—质心 ρ=−0.235、音高—响度 ρ=+0.186 → 64 分；气口 6/12 未触发）；另一 AI 样本 2146 为 <b>67.0</b>（d=0.794，命中 2 轴大动态）。24 个历史片段中仅 4 个不同的 AI/疑 AI 样本（0b740、2146、c90b、e679）触发该组合线索，真人与疑似真人样本（含 d=0.898、响度跨度 22.2 dB 的 f5f5）均未触发；其余结果保持原分。样本量小、片段短（15–50 s），且多数是直播翻录，阈值只作保守筛查；高分仍需人工听审换声点、极限音区，低分不能证明真人。</p>
  </section>

  <div class="section-head"><div><div class="eyebrow">ARTICULATION & ENVIRONMENT</div><h2>v1.7 新增：发音/咬字动力学与录音环境/现场痕迹（仅旁证，不改分）</h2><p>两项都只提供可解释指标与保守异常指数；达到阈值时才进入顶部证据栏。前者看字头、元音空间与节奏有没有「人味」，后者看房间与麦克风有没有留下物理痕迹。</p></div></div>
  <div class="tech-grid-2">
    <section class="panel tech-block reveal">
      <h2>${icon('sliders', 19)} 发音/咬字动力学（音频，0–100 异常倾向）</h2>
      <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么可能指向 AI</th><th>什么时候失灵</th></tr></thead><tbody>
        <tr><td><b>① 音节节奏连续性（35%）</b></td><td>10 ms RMS 包络平滑后找能量峰（prominence 0.06、间隔 ≥120 ms），统计音节速率与间隔变异系数 CV。</td><td>真人会因呼吸、连读、情绪、抢拍/拖拍产生弹性；CV&lt;0.20 像节拍器，可能按固定时值逐字合成或强量化。CV 0.36–0.90 只降到 45 分并视为自然波动。</td><td>电子舞曲、说唱、儿歌、强节拍编曲天然均匀；慢歌/长音会减少峰数。</td></tr>
        <tr><td><b>② 元音空间与共振峰运动（35%）</b></td><td>浊音帧 12 阶 LPC 估计 F1/F2，算 F1–F2 协方差离散度（Hz）、相邻有效帧共振峰速度中位数与 &gt;25 Hz/10ms 快速过渡占比。</td><td>自然咬字在辅音—元音交界有快速共振峰滑动与协同构音欠冲；元音空间过窄且运动过平滑（&lt;45,000 且 &lt;35 Hz/10ms）提示拼接/合成或过度降噪。</td><td>Demucs 分离、混响、伴奏掩蔽、低码率会抹平过渡；不同声道长度未归一。</td></tr>
        <tr><td><b>③ 辅音/清浊咬字对比（30%）</b></td><td>非浊音活跃帧占比；非浊音段 512 点 STFT 谱质心与 2–7 kHz 高频占比。</td><td>真人 b/p/t/k/s/sh 等清辅音会产生短促宽带摩擦/爆破；占比 &lt;1.5% 且高频弱提示字头被抹平或几乎无清辅音，常见于克隆歌声或强分离。</td><td>连音/气声唱法、慢歌、麦克风低通、Demucs 会把清音判成伴奏或被去掉；不能识别具体字词。</td></tr>
      </tbody></table>
      <p class="extra-note">档位：≥62 咬字动力学异常 · 54–61 弱疑点 · ≤44 自然 · 其余常见。本机 20+ 样本实测大多落在 44–53；本版<b>未实现</b>歌词识别与原唱逐字咬字比对。</p>
    </section>
    <section class="panel tech-block reveal reveal-d1">
      <h2>${icon('music', 19)} 录音环境/现场痕迹（音频，0–100 合成感）</h2>
      <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么可能指向 AI</th><th>什么时候失灵</th></tr></thead><tbody>
        <tr><td><b>① 房间声/混响尾音（35%）</b></td><td>在人声活跃乐句结束后，测 RMS 下降 15 dB 的耗时（≥3 个可测尾音才评分）；&lt;0.04 s 加 14 分，&lt;0.07 s 加 8 分。</td><td>现场/手机直录的房间尾音通常 0.1–0.8 s；几乎瞬间消失的极干尾音更像干声合成或强降噪/分离。</td><td>录音棚静音室、强降噪、Demucs 分离、AI 叠加混响；短片段可测尾音不足则不评分。</td></tr>
        <tr><td><b>② 近讲爆破音与现场细节（35%）</b></td><td>35–160 Hz 带通包络峰，要求比宽带更突出的低频瞬态；统计每分钟次数并配合人声动态范围。</td><td>手机近讲/现场常有喷麦、呼吸气流、低频近讲瞬态；完全检不到且动态范围很宽提示「过净」。</td><td>专业棚录、防喷罩、后期降噪、AI 采样呼吸/喷麦；不能识别具体喷麦音。</td></tr>
        <tr><td><b>③ 动态范围/压缩（30%）</b></td><td>人声 RMS 的 p95–p5 动态范围与峰值因数；&lt;14 dB 加 12 分、&lt;20 dB 加 6 分、&gt;45 dB 减 6 分。</td><td>强压缩/限幅会抹平强弱变化；真人现场通常更宽。</td><td>母带压缩、直播平台限幅、录音棚压缩会让真唱变窄。</td></tr>
      </tbody></table>
      <p class="extra-note">档位：≥64 缺少环境/现场痕迹 · 56–63 偏干净 · ≤44 环境痕迹自然 · 其余常见。本机实测多数为中性 46–54，仅少数 AI 样本进入 57–59 弱疑点；<b>检出环境声不能证明真人</b>。</p>
    </section>
  </div>
  <section class="panel tech-block reveal" style="margin-top:16px">
    <h2>${icon('visual', 19)} 表情微动态：眨眼规律性、上半脸参与度、上下半脸协同（视频，仅可见人脸）</h2>
    <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么可能指向 AI/对口型</th><th>什么时候失灵</th></tr></thead><tbody>
      <tr><td><b>① 眨眼自然度（30%）</b></td><td>15 fps 眼裂关键点相对 1.2 s 局部中位基线下沉 &gt;60%、持续 1–4 帧且前后 2 帧内回升到基线 &gt;70% 记一次 V 形眨眼；统计每分钟次数与间隔 CV。</td><td>真人眨眼随机；数字人/对口型视频可能不眨眼、间隔固定或与表情脱钩。≥4 次且间隔 CV&lt;0.20 加 14 分；长片段 0 次仅加 5 分。</td><td>15 fps 抽帧/美颜平滑会漏掉短眨眼；短片段 0–1 次眨眼完全正常；墨镜/刘海遮挡。</td></tr>
      <tr><td><b>② 上半脸参与度（35%）</b></td><td>抬眉幅度、眼裂幅度、口型幅度（p95–p5）及各自 CV；口型活跃（CV≥0.09）但抬眉幅度&lt;0.055 且眼裂&lt;0.12 时加 14 分。</td><td>真实演唱时眉眼、面中部与下颌常共同参与；只有嘴动、上半脸几乎冻结更像只驱动口型的数字人。</td><td>面无表情/投入闭眼/夸张瞪眼等表演风格；手持麦遮挡、侧脸关键点误差。</td></tr>
      <tr><td><b>③ 上下半脸协同（35%）</b></td><td>4 Hz 时间线上抬眉—口型、眼裂—口型的 Spearman 相关与 p 值；两者显著同向 ≥0.18 减 8 分，显著反向加 10 分，都不相关且口型活跃加 6 分。</td><td>表情由同一套神经肌肉驱动时上下半脸多同向激活；显著反向或各动各的提示表情可能是分离动画/对嘴表演。</td><td>镜头切换/头部大幅运动/人脸抖动；表演风格与遮挡。</td></tr>
    </tbody></table>
    <p class="extra-note">表情微动态指数只作旁证、不改综合分；本机有脸样本实测多集中在 46–53（常见/自然），说明现有样本中未出现明显机械眨眼或上半脸冻结，该模块更可能在高拟真数字人/虚拟主播视频上才触发。</p>
  </section>
  <div class="section-head"><div><div class="eyebrow">PROSODY & RESONANCE</div><h2>v1.8 新增：语气与共鸣动力学、语气—表情匹配（仅旁证，不改分）</h2><p>把用户关心的「语气不对劲、短时反差夸张、共鸣位置断层、高低音换声区音色不变、表情和语气对不上」拆成可复核的声学/视觉指标。三项音频分量与两项视频分量都只给保守旁证，达到阈值才进入证据栏，<b>不进入概率融合</b>。</p></div></div>
  <div class="tech-grid-2">
    <section class="panel tech-block reveal">
      <h2>${icon('wave', 19)} 语气与共鸣动力学（音频，0–100 异常倾向）</h2>
      <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么可能指向 AI</th><th>什么时候失灵</th></tr></thead><tbody>
        <tr><td><b>① 语气动态与短时反差（32%）</b></td><td>10 ms 网格取 0.4 s 平滑状态（音高中位、响度中位、谱质心中位），比较间隔 0.35–1.0 s 的两两状态：Δ音高≥8 半音、Δ响度≥12 dB 或 Δ亮度≥1 八度记一次极端摆动，合并 1 s 内重复；统计每分钟事件数与最大 1 s 摆动。</td><td><b>短时反差本身不是 AI 铁证</b>（真人也能突然喊高/转轻）；只有反差事件多且与「换声区音色锁定」同时出现才加 8 分并给组合线索，提示「语气大幅调动但共鸣方式不变」。</td><td>戏剧化直播、喊麦、哭泣/大笑、突然转假声；阈值采用保守的 +3/+6 与组合加分，绝大多数样本为中性 50。</td></tr>
        <tr><td><b>② 短时共鸣位置跳变候选（33%）</b></td><td>仅取连续浊音段；当 150 ms 前后 F0 中位差 ≤1 半音，而 MFCC(2–12) 标准化谱包络距离 ≥1.0 且谱质心变化 ≥0.3 八度时记一次候选；0.8 s 内合并取最大，统计每分钟密度与最大跳变。</td><td>正常换元音/辅音也有谱变化，因此只把高密度（≥20/分钟加 12 分、≥30/分钟加 18 分）或极大跳变（MFCC 距离 ≥1.6 且亮度变化 ≥0.8 八度）当弱疑点；连续浊音中 F0 稳定而音色突然换位，才更像拼接/变声/声码器局部切换。</td><td>不识别元音/辅音，正常换字、塞音爆破、滑音、颤音、混响、Demucs 分离与低码率都能触发；<b>不能说成「人类发不出这个声音」</b>。</td></tr>
        <tr><td><b>③ 高低音换声区音色锁定（35%）</b></td><td>有效音域 P95–P5≥7 半音时，把浊音帧按音高分低 20% / 中 30% / 高 20% 三段；用 MFCC(2–12) 均值差除以合并帧内标准差，算低—高、低—中、中—高音色距离；再取高/低段谱质心中位比（log2 八度）。低—高距离 ≤0.86 加 18、≤0.95 加 10、≤1.05 加 6；高/低亮度 ≤0.10 加 12、≤0.35 加 8；两者同时满足再加 6。</td><td>人类从胸声/混声到头声/假声，常伴随共鸣位置、明亮度或音色变化；若音域跨 7 半音以上而高低音色距离很小、高音区甚至更暗（cent_oct&lt;0）或亮度几乎不变，更像「同一音色模板按音高拉伸」。</td><td>训练有素歌手可在宽音域保持统一音色；女高音/假声不一定更亮；麦克风均衡、修音、混响会改变质心；音域不足 7 半音时本项按中性 50。</td></tr>
      </tbody></table>
      <p class="extra-note">档位：≥62 语气/共鸣异常 · 54–61 弱疑点 · ≤44 自然 · 其余常见。本机 18 个样本实测：AI 假唱 0b740 62.6（音色锁定 86：d=0.810、高音反而比低音暗 0.49 八度）、fdf940… 65.9 异常（锁定 86 + 共鸣跳变 60，7 次/17.8 分钟）；23840 61.0、2146 61.2、9f1c 60.8、ea22 57.0、5d976 57.0、982c 54.8、08438 54.2 为弱疑点（23840 共鸣跳变 28.7 次/分钟并触发组合线索）；真人/真人倾向 115205 51.0、095615 50.0、db66 50.7、f5f5 51.4、b0b1 49.2 均未进入弱疑点。样本少、片段短，只作工程校准。</p>
    </section>
    <section class="panel tech-block reveal reveal-d1">
      <h2>${icon('visual', 19)} 语气—表情匹配（视频，仅可见人脸，0–100 失配倾向）</h2>
      <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么可能指向 AI/表演式假唱</th><th>什么时候失灵</th></tr></thead><tbody>
        <tr><td><b>① 语气强度—眉眼响应（55%）</b></td><td>把 10 ms 网格插值到 15 fps 人脸时间线；语气强度 = 标准化(音高) + 标准化(响度) + 标准化(log2 谱质心)，上半脸 = 标准化(抬眉) + 标准化(眼裂)。只在浊音且高噪底 +4 dB 的配对帧上算 Spearman ρ 与 p。</td><td>真实用力演唱时语气增强通常伴随眉眼更参与。若 ρ≤−0.45（p&lt;0.001）加 18、≤−0.32（p&lt;0.01）加 9、≤−0.24（p&lt;0.05）仅加 3；显著同向（ρ≥0.20/0.35）减 8/12。负相关表示「唱得越用力，眉眼反而越收」，可能提示表情和声音是两套表演。</td><td>闭眼投入、看提词器、面无表情风格、美颜滤镜、墨镜/刘海遮挡、侧脸与 15 fps 抽帧都会稀释相关性；不能当成情绪识别。</td></tr>
        <tr><td><b>② 语气反差—表情幅度匹配（45%）</b></td><td>语音尺度 = 0.4×音域/10 半音 + 0.3×响度范围/18 dB + 0.3×亮度范围/2 八度；表情尺度 = 0.5×抬眉幅度/0.08 + 0.5×眼裂幅度/0.30。仅在极端失配时加分：语音尺度≥1.55 且表情≤0.42 加 14；语音≥1.35 且表情≤0.52 加 8；表情≥1.55 且语音≤0.50 加 12；表情≥1.35 且语音≤0.65 加 6；两者都活跃且匹配减 4。</td><td>语气夸张但上半脸几乎完全不动，或表情非常夸张而语气很平，是「表情表演声音」的另一种表现；幅度都活跃时说明声音与表情共同被调动。</td><td>表情幅度个体差异大；遮挡、滤镜、镜头裁剪会低估眉眼幅度；害羞/酷感风格或夸张表演都可能失配；阈值设得较极端。</td></tr>
      </tbody></table>
      <p class="extra-note">档位：≥62 明显失配 · 56–61 弱疑点 · ≤44 自然 · 其余常见。本机有脸样本实测：125416 58.1（弱疑点：ρ=−0.502，p=8.4e−13）；67b3 55.0（常见但接近弱疑点）；144228 43.8（自然同向，ρ=+0.205）；0b740 49.9、ea22 48.2、f5f5 48.2 等均常见。只作旁证，不改 AV 五分量与综合概率。</p>
    </section>
    <section class="panel tech-block reveal reveal-d1">
      <h2>${icon('visual', 19)} 神态—歌声情绪一致性（视频，仅可见人脸，0–100 失配倾向，v1.10 新增）</h2>
      <p class="extra-note" style="margin-top:0">针对「神态是开心，但歌唱得很低沉悲伤」这类表情与歌声情绪色彩不一致：真人唱歌时情绪通常同时写在脸上与声音里；如果画面持续笑意而歌声始终低沉偏暗，或神态与歌声走向相反，可作为「神态与歌声情绪脱节」的旁证。本项不是情绪识别，也不读取歌词，只作旁证、不改 AV 五分量与综合概率。</p>
      <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么可能指向 AI/表演式假唱</th><th>什么时候失灵</th></tr></thead><tbody>
        <tr><td><b>① 神态—歌声情绪色彩（55%）</b></td><td>面部用 MediaPipe 52 项表情 blendshape 中的 mouthSmile / mouthFrown / browDown 与几何嘴角上移（相对内唇中心，按眼距归一）交叉确认：只有 blendshape 微笑≥0.30 且几何嘴角上移≥0.035 眼距的帧才算「笑意帧」，占比≥22% 为较多笑意、≥35% 为持续笑意。声音构造「声学情绪代理」V：音区分 = clip((浊音中位 MIDI−60)/7, −1..1)，明暗分 = clip(log2(谱质心中位/1300 Hz)/0.8, −1..1)，V=0.55×音区分+0.45×明暗分（−1 低沉偏暗 … +1 明亮高扬）。</td><td>持续笑意（≥35% 帧）且 V≤−0.35（低沉偏暗）加 26 分；持续笑意且 V≤−0.25 加 20；较多笑意且 V≤−0.35 加 18、V≤−0.25 加 12；反向（皱眉/降眉≥20% 帧且 V≥+0.45）加 22、≥12% 且 V≥+0.30 加 12；笑意配明亮声线（V≥+0.25）减 6、紧绷配低沉减 4；其余不加分。V 越负代表音区越低、音色越暗。</td><td>真人也会「营业微笑」唱悲伤情歌、紧张习惯性微笑、反讽/反差演绎或风格化表演；声部天生偏低或音色偏暗不是疑点，必须与持续笑意/紧绷同时出现才计分。歌词与旋律情绪也可以相反，本项不知道歌词。</td></tr>
        <tr><td><b>② 表情—歌声情绪同步（45%）</b></td><td>先把「笑意信号 = 0.65×微笑 blendshape + 0.35×几何嘴角上移」对张口度 mar 做最小二乘回归取残差，剔除「高音张嘴把嘴角拉平」的机械伪相关；再把残差笑意与歌声情绪代理（0.55×音高 z + 0.45×log2 谱质心 z）各做 0.8 s 平滑，仅在有效人脸且浊音帧上算 Spearman ρ 与 p（至少 4 秒、n≥60）。</td><td>显著反向（ρ≤−0.50 且 p&lt;0.001 得 72；ρ≤−0.35 且 p&lt;0.01 得 63；ρ≤−0.22 且 p&lt;0.05 得 56）说明「歌声变亮/升高时笑意反而收，或歌声变暗时笑意反而强」，神态与声音按两套节奏走。显著同向（ρ≥0.35 得 42、≥0.20 得 46）只作弱支持，不能证明真实。</td><td>表情幅度本身很小或歌声起伏不足时动态按中性 50；遮挡、滤镜、镜头仰俯、咬字与面部追踪抖动仍可能残留；15 fps 抽帧与低分辨率会削弱信号。</td></tr>
      </tbody></table>
      <p class="extra-note">档位与「语气—表情匹配」一致：≥62 明显失配 · 56–61 弱疑点 · ≤44 自然同向 · 其余常见。综合分 = 0.55×静态 + 0.45×动态。本机样本实测：AI 假唱 fdf940 56.6（弱疑点：持续笑意 48% 有效帧，静态与明亮歌声同向 44 分，但控制张口度后笑意与歌声走向显著相反 ρ=−0.505，p=1.6e−20，动态 72 分 → 进入顶层证据栏）；AI 08438、0b740、125416、144228、ea22、2146、67b3、23840、4322、9f1c 均 50–52.7 常见（不触发，不硬凑证据）；真人 f5f5 50.0、db66 50.0（db66 笑意帧 21% 低于阈值、V=−0.20 未达低沉阈值）不误报。样本少、片段短，只作工程校准；阈值仍偏保守，明确反例仍由人工听审复核。</p>
    </section>
    <section class="panel tech-block reveal reveal-d1">
      <h2>${icon('visual', 19)} 口腔状态—发声开口一致性（视频，仅可见人脸，0–100 失配倾向，v1.12 新增 · v1.13 增强可见空腔）</h2>
      <p class="extra-note" style="margin-top:0">针对「嘴虽然张大了，但舌头堵住大部分内口腔，压根发不出亮音和过多气声，因为状态比较挤嗓子」：v1.12 先用 MediaPipe 内唇轮廓面积（iaper）、内唇间距/眼距与下颌张开（jawOpen）近似可见开口度；v1.13 进一步在内唇轮廓内做像素级「可见空腔」检查——用同帧脸颊/鼻尖肤色亮度归一化，统计暗色空腔像素与亮色组织（舌体、牙齿、唇缘）占比。嘴唇已明显张开却看不到应有暗腔、同时仍发出洪亮/明亮/偏高声音，即提示「唇开而有效口腔空腔不足」。<b>MediaPipe 478 点不含舌头关键点，像素亮度只能读取前侧可见区域，不是直接看见舌头或构音诊断</b>；手持麦遮挡、牙齿、红唇、美颜滤镜、暗光/过曝、侧脸等都可能造成偏差，必须回放证据切片人工复核。只作旁证、不改 AV 五分量与综合概率。</p>
      <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么可能指向 AI/口型不同源或挤嗓子</th><th>什么时候失灵</th></tr></thead><tbody>
        <tr><td><b>① 洪亮发声时的口腔开口响应</b><br>启用可见空腔时 35%<br>回退几何版 60%</td><td>仅在「有声 + 高于噪底 6 dB + 高于 −36 dB + 人脸可见」的配对帧上：发声需求 = 0.45×响度z + 0.30×log2谱质心z + 0.25×音高z，取前 30% 为高需求帧；“嘴几乎未张开” = 内唇间距/眼距 &lt; 0.035、jawOpen &lt; 0.18 且内唇开口面积低于本人有声帧第 35 百分位。失配需持续 ≥0.50 s 才计分：高需求帧失配占比 ≥45% +28、≥30% +20、≥18% +10、≥10% +4；其中 gap&lt;0.02 且 jawOpen&lt;0.08 的极端闭合 ≥0.40 s 再加 6；若高需求帧开口度明显大于其余帧，按保守规则回调 7–12 分。</td><td>洪亮、明亮、高音需要更大的口腔空间与下颌张开；声音持续很用力而画面口腔开口始终很小，说明口腔没有按发声需要打开（例如舌体拱起遮挡内口腔），或画面口型与音轨不同源。</td><td>手持麦挡住下唇/下巴、手部动作、侧脸、低头、胡须/口罩、美颜滤镜、低分辨率、15 fps 抽帧都会低估开口度；闭口音（m/b/p）、轻声、假声/头声、哼鸣、说唱、镜头切换、伴奏/和声串入人声轨都会造成假失配。</td></tr>
        <tr><td><b>② 开口度随发声需求的变化</b><br>启用可见空腔时 20%<br>回退几何版 40%</td><td>把内唇间距、内唇开口面积与 jawOpen 标准化合成为可见开口度；比较高需求帧与其余有声帧中位开口度 Δz，并计算发声需求与开口度的 Spearman ρ/p（n≥30）。ρ≤−0.10 且 p&lt;0.05 加 16；高需求开口不增反降且 Δz≤0.05 加 6–10；ρ≥0.30 且 p&lt;0.01 减 12、≥0.15 且 p&lt;0.05 减 6。</td><td>真实演唱中响度/亮度/音高上升通常伴随更充分张口；若声音越洪亮、越亮、越高，口型反而越收，提示口腔动作与音轨需求脱节。</td><td>演唱风格克制、头声/假声、咬字很紧的歌手可能整体张口都小；镜头角度和遮挡会改变几何开口；短片段（有效配对 &lt; 2.5 s）不给结论。</td></tr>
        <tr><td><b>③ 张口时可见内口腔空腔（暗腔 vs 舌/牙齿填充）</b><br>45%（仅在启用时参与权重）</td><td>“明显张口” = 高需求帧中内唇间距/眼距 ≥ 0.085 且内唇面积/脸宽² ≥ 0.012；至少 10 个高需求张口帧才评估。用 MediaPipe 内唇 18 点多边形掩膜（腐蚀 1 px 去唇缘），以脸颊/鼻尖 5 个小块中位肤色亮度为分母：暗腔 = 相对亮度 &lt; 0.45；亮组织 = 相对亮度 ≥ 0.55。<b>空腔不足</b> = 同时满足张口帧内暗腔 &lt; 15% 且亮组织填充 ≥ 55%。按占全部高需求帧比例打分：≥45% +30、≥30% +22、≥18% +12、≥8% +4；不足累计 ≥0.8 s 且暗腔中位 &lt; 8% 再 +6、张口间距中位 ≥0.13 再 +4；张口帧里不足占比 ≤8% 减 10、≤18% 减 5。不足累计 ≥0.5 s 且占高需求帧 ≥18%、分量 ≥56 进入弱疑点；占 ≥30% 且综合分 ≥62 判明显失配。若空腔分量 &lt; 56，则不启用第三分量，自动回退 60%/40% 几何权重。</td><td>嘴唇张开只是外形；洪亮/亮音/气声还需要舌位放下、后缩留出内口腔空腔。张口帧几乎被亮色组织填满，说明可见口腔没有随张口打开——可能是舌体拱起/后缩占据口腔、挤嗓子，却仍发出明亮强声与充足气声（声画不匹配），也可能来自口型与音轨不同源。</td><td>MediaPipe 不含舌头关键点；像素亮度只看前侧可见区域，看不见舌根、软腭、咽腔，不能直接证明「舌头堵住」。牙齿/牙套、红唇、食物、手持麦/手指遮挡、美颜磨皮、暗光/过曝、侧脸低头与 15 fps 抽帧都可能让暗腔/组织比例失真；嘴几乎不张、脸小或张口帧不足 10 帧时自动不启用像素空腔。</td></tr>
      </tbody></table>
      <p class="extra-note">档位：≥62 明显不匹配 · 56–61 弱疑点 · ≤44 与发声需求较匹配 · 其余常见。启用可见空腔时综合分 = 0.35×开口响应 + 0.20×耦合 + 0.45×可见空腔；回退几何版 = 0.60×开口响应 + 0.40×耦合（并与几何分取较高者，避免遮挡闭口样本被稀释）。v1.13 本机实测：191a7ef36b30（嘴张大但内唇区被牙齿/舌体填满）高需求张口帧 61 个中 55 帧（占全部高需求帧 84.6%，约 3.67 s）同时暗腔 &lt;15% 且组织 ≥55%，张口帧暗腔中位 8%、组织填充中位 85% → 第三分量 90.0，综合 0.35×38.0 + 0.20×44.0 + 0.45×90.0 = <b>62.6「张口但内口腔可见空腔不足」</b>，进入顶层证据并附 6 段可回放切片。历史样本回归：0b740 高需求张口帧暗腔中位 52.8%、组织填充 33.5%、空腔不足 0% → 40.4「较匹配」；2146 张口帧暗腔中位 30.2%、空腔不足 1.8% → 38.0「较匹配」；fa2c 小脸且张口帧空腔不足 16.5%，空腔分量 54.0 未达 56 门槛 → 继续用旧几何权重得 54.8「常见」，不误报；737b 高需求明显张口帧 0 个（嘴几乎不张）→ 57.2「弱疑点」，与 v1.12 一致。阈值仍属小样本工程校准，高分需回放切片排除遮挡、牙齿与滤镜，低分不能证明真人。</p>
    </section>
  </div>

  <section class="panel tech-block reveal" style="margin-top:16px">
    <h2>${icon('visual', 19)} 预备动作—协同发音（视频，仅可见人脸，0–100 预备不足倾向，v1.16 新增）</h2>
    <p class="extra-note" style="margin-top:0">针对「有些动作神态或发音状态是给后面的音高做准备的」：真人唱高音或快速转元音时，运动系统会通过<b>协同发音/运动预计划</b>提前几十到几百毫秒重设口颌与唇形（例如唱更高的音前下颌/口型先打开，圆唇元音前唇宽先收窄，开口元音前口型先张开）；如果声学目标很明确，画面却只在目标音响起来后才跟上，提示口型可能只是对当前声音/节拍做反应，而不是与音轨来自同一套发声计划。<b>边界：MediaPipe 478 点不含舌头关键点，本模块不能识别翘舌音（zh/ch/sh）与平舌音（z/c/s）或直接追踪舌尖，只能用可见口颌开合与唇宽 + F1/F2/音高作代理；不会唱歌的真人初学、轻声/假声/闭口音、长音慢歌、遮挡、侧脸、美颜滤镜、15 fps 抽帧与整体音画偏移都可能造成假失配，训练有素的 AI 歌声或精细对口型也可能呈现正常预备。</b>只作旁证、不改 AV 五分量与综合概率。</p>
    <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么可能指向 AI / 口型不同源</th><th>什么时候失灵</th></tr></thead><tbody>
      <tr><td><b>① 快速音高跃迁前的口颌预备（55%）</b></td><td>在统一 15 fps 时间网格上找持续上升的音高跃迁：候选前窗 [-0.45,-0.12] s 与后窗 [+0.12,+0.36] s 的浊音 MIDI 中位差 ≥2.0 个半音，且起音后 0.06–0.36 s 仍保持 ≥55% 跃迁幅度，0.55 s 内非极大值抑制去重。可见口颌开合 = 内唇间距/眼距 z + 内唇开口面积/脸宽² z（+ jawOpen blendshape z，若可用）的均值。基线 [-0.62,-0.40] s，目标后 [+0.08,+0.36] s，预备窗 [-0.38,-0.02] s；只有目标后开口增益 ≥0.30 z 的事件才评估时序。提前起势 = 预备窗峰值达到目标增益 ≥20%，且首次越过 25% 目标增益的时刻早于声学音高越过 50% 变化的时刻 ≥0.04 s（15 fps 约 1 帧）。</td><td>唱更高的音前，歌手通常会先打开下颌/口腔、调整喉位与气息；如果音高目标已经很清楚、目标后口型也确实张开了，却要等音高先升起来口型才开始动，说明「先为后面的音准备」的预备缺失，可能是对口型/不同源音轨，或完全没经过声乐训练。</td><td>高音用假声/头声/轻声收着唱、闭口哼鸣、慢歌长音、颤音（本模块用 ≥2 半音且持续 ≥0.18 s 排除一般颤音）；手持麦遮挡、侧脸、低头、美颜滤镜、15 fps 抽帧只有约 1 帧分辨率；整体音画偏移会把所有提前量一起平移。</td></tr>
      <tr><td><b>② 元音/音色转换前的唇形预动（45%）</b></td><td>在浊音段找 F1/F2 稳定锚点变化：候选前窗 [-0.45,-0.22] s 与后窗 [+0.18,+0.42] s 的 F1 中位差 ≥90 Hz（归一 140 Hz）或 F2 中位差 ≥150 Hz（归一 220 Hz），取较强维；F1 事件用口颌开合（按 ΔF1 方向映射），F2 事件用唇宽/眼距 lipw z（按 ΔF2 方向映射，高 F2 展唇=唇宽增大、低 F2 圆唇=唇宽变窄）。基线 [-0.55,-0.30] s，目标后 [+0.18,+0.42] s，预备窗 [-0.28,-0.02] s；同样要求目标后可见变化 ≥0.30 z、预备窗峰值 ≥20% 目标变化，且首次越过 25% 目标变化早于共振峰过渡中点 ≥0.04 s。</td><td>真人快速转元音时会提前做唇形/开口的协同发音准备（例如圆唇元音前的唇宽收窄会跨过前一个音），使转换连贯；如果声学 F1/F2 已经明显换到新元音，画面唇形却只在过渡中点之后才变，提示唇形没有参与运动预计划。该分量只看可见圆/展与开合，不能替代舌位/翘平舌识别。</td><td>共振峰 LPC 估计在强混响、和声、气声、Demucs 分离与低码率下噪声大；微笑/张嘴会同时改变唇宽与口型；口周遮挡、侧脸与滤镜会导致误判；慢歌、长音少转换或 F1/F2 缺少足够变化时自动不启用该分量。</td></tr>
    </tbody></table>
    <p class="extra-note">判定与权重：综合预备不足倾向 = 0.55×音高跃迁准备分 + 0.45×元音转换预动分（仅一类事件可用时权重归一为 1，并乘 0.85 单模态收缩）；每类需 ≥3 次可评估事件才给分，少于 5 次向 50 收缩。单个分项公式：score = 50 + 40×clip((0.55−提前起势率)/0.55, −1..1)，再乘事件数收缩系数 min(1, N/5)。档位：≥64 且至少一个分项 ≥64 →「预备动作不足（弱旁证）」；≥58 →「预备动作偏少（弱疑点）」；≤42 →「预备动作与目标方向匹配」；其余常见。所有事件表都给出目标时刻与对应时间范围，可点击证据切片回放核对目标前是否真的没有预动。本模块不进入概率融合；不会唱歌的真人初学同样可能缺少预备，不能据此单独定性 AI 假唱。</p>
  </section>

  <section class="panel tech-block reveal" style="margin-top:16px">
    <h2>${icon('wave', 19)} 多声源旁证—同时双声重叠 / 无气口极速双音色交替（音频，0–100 多声源倾向，v1.17 新增）</h2>
    <p class="extra-note" style="margin-top:0">针对「双人合唱的歌，AI 可能把两个人的声音同时唱出来；正常人做不到同时发出两个人的声音，也做不到两个人的声音在极短间距来回切换还没有气口」：本模块用纯 numpy/scipy/librosa 从 16 kHz 单声道音频中做两项互相独立的声学核查。<b>① 同时双声重叠</b>：同一时刻单人只能发出一条独立基频；扣除主基频前 12 次整数泛音后，如果仍有持续 ≥0.30 s、且与主基频不构成 2–8 倍整数泛音关系的第二组谐波，就提示可能有第二个人声/合成声线同时叠入。<b>② 无气口极速双音色交替</b>：连续浊音内部非浊音间隙 ≤50 ms（基本无可闻换气/停顿），用 MFCC 做确定性 2-means 聚类，若两套音色簇以 0.12–0.60 s 的短段反复交替 ≥3 次，就提示两套音色在极短间隔内无气口切换。<b>边界：真实双人合唱、重唱、和声伴唱、叠唱/双轨叠录、和声效果器、合唱团与背景人声都会正常触发「同时双声重叠」；同度齐唱、八度叠唱、轻和声会漏检；约德尔（真假声快切）、口技/Beatbox、花腔、快速咬字、哭腔/笑腔颤音也可能触发「极速换声」。MFCC 聚类不是说话人识别/声纹鉴定，不能证明是两个人；本模块只作旁证、不改写综合 AI 概率与既有维度得分，必须回放对应切片并核对画面人数、现场与原始分轨。</b></p>
    <table class="tech-table"><thead><tr><th>分项（权重）</th><th>怎么测</th><th>为什么可能指向 AI / 多声源拼接</th><th>什么时候失灵或误报</th></tr></thead><tbody>
      <tr><td><b>① 同时双声重叠（60%）</b></td><td>16 kHz 单声道，STFT n_fft=2048、hop=160（10 ms）；主基频取 70–1000 Hz <b>最低显著谱峰</b>（不用 YIN/自相关，避免 200+300 Hz 五度/八度和声被锁到共同次谐波 100 Hz）。扣除主基频前 12 次整数泛音（掩码带宽 max(2 bins, 0.025×f_h)）后，对 70–1000 Hz 四分之一半音网格 f_k=f_min·2^(k/48) 计算残差谐波和（最多 8 个谐波，权重 0.85^(h−1)，跳过被主基频掩码的谐波）。候选要求 |音程|≥2 半音、排除与主基频成 2–8 倍整数泛音关系（向上容差 0.65 半音、向下 1.25 半音，防气泡音/次谐波误报）、至少 2 个残差谐波 &gt; 残差中位×2.5、残差谐波占比 share≥0.28、显著度 ≥ 主基频显著度×0.20 且 &gt; 残差中位×3。连续段 ≥0.30 s（允许 80 ms 空隙桥接、帧占比 ≥0.45）计一段。</td><td>人类同一时刻只有一副声带，只能产生一条独立基频；若在扣干净主唱泛音后仍持续存在另一条不同音高（非八度/整数泛音）的谐波链，说明同一时刻叠进了第二条独立声线。AI 双人合唱生成、把两个人的声音同时合成/拼接，或把预录和声垫入，都可能出现这种双基频；正常单人独唱不应有持续双声。</td><td>真实双人合唱、重唱、和声伴唱、叠唱/双轨叠录、和声垫音效果器与背景人声会正常触发；同度齐唱、八度叠唱（第二声线恰为主基频 2 倍/4 倍）会被主动排除而漏检；轻到低于残差阈值的和声、混响、伴奏/Demucs 分离伪影、失真与低码率都可能影响读数。<b>不能区分“AI 生成双声”与“真实两个人同时唱”</b>，必须看画面人数与原始分轨。</td></tr>
      <tr><td><b>② 无气口极速双音色交替（40%）</b></td><td>RMS（1024/160）求活跃帧（&gt;max(−42 dB, 峰值−38 dB) 且谱平坦度 &lt;0.35）；MFCC 13 维（n_fft=512、hop=160、48 mel、fmin 60、fmax=min(7600, sr/2−100)）平滑 7 帧；YIN 基频；连续浊音内部非浊音 ≤4 帧（40 ms）桥接、最少 1.4 s；2.4 s 局部滑窗、0.8 s 步进，逐窗 z-score 后用 SVD 第一主成分 20/80 分位初始化做确定性 2-means（20 次迭代），要求簇距 d≥1.25、簇内离散 ≤0.72；3 帧多数滤波后 RLE，要求单段 0.12–0.60 s、连续 ≥4 个短段（≥3 次切换），且 2.2 s 内最多切换 ≥3 次；重叠候选合并后在合并区间重新聚类细化，要求内部最长非浊音间隙 ≤50 ms。同时给出同音高匹配 MFCC 距离（两簇各有 ≥8 个音高差 ≤1 半音匹配帧时）与两簇中位音高差。</td><td>真人换音色需要切换发声位置/共鸣腔，通常伴随换气、喉位调整或可闻过渡；在几乎无气口（内部非浊音 ≤50 ms）的连续浊音里，两套音色在 0.1–0.6 s 内反复来回切换，更像两套音源被快速拼接/交替触发，或 AI 把双人声线极短间隔无缝切换，而不是单人的自然演唱。</td><td>约德尔/真假声/头声胸声快速交替、口技/Beatbox、花腔、角色音模仿、哭腔/笑腔颤音、强烈颤音与快速咬字都可能造成两个 MFCC 簇而无长气口，从而误报；有换气/清音间隙（&gt;50 ms）的切换本模块不视为“无气口”；同一人前后音色本就多变或音高相差很大时，MFCC 差异不一定是两个人；Demucs 分离、压缩、混响与麦克风染色也会改变 MFCC。</td></tr>
    </tbody></table>
    <p class="extra-note">评分与档位：两项均未检出 → 38/100「未见双声重叠或极速换声」。同时双声重叠：dual_score = 56 + 38×ev，其中 ev = clip(0.50×min(1, 累计秒/1.0) + 0.20×min(1, 最长段/0.8) + 0.15×min(1, (段数−1)/2) + 0.15×min(1, 最大残差谐波占比/0.35), 0..1)；<b>累计双声 &lt;0.85 s 的短碎片只给弱疑点、分数封顶 63</b>，防和声垫音/混响/分离伪影误判强。极速换声：switch_score = 56 + 38×ev_sw（持续、切换次数、2.2 s 峰值、簇距等合成）；<b>仅检出极速换声时综合分向 50 收缩并封顶 63，不单独判强</b>。两项都检出 → 综合 = 0.60×dual_score + 0.40×switch_score。档位：≥64 且存在双声重叠 →「疑似多声源（双声重叠/极速换声·弱旁证）」；≥58 →「多声源迹象（弱疑点）」；≤42 →「未见双声重叠或极速换声」；其余常见。所有事件给出起止时间、时域切片范围与详细读数（主/次基频、音程、残差谐波占比；切换次数、单段中位 ms、簇距 d、内部最长非浊音间隙），可在证据切片区点击回放核对。画面只提供“是否持续检出主要人脸”的弱参考（无法判断现场人数，不能排除画外和声/双人合唱）。本模块不进入概率融合；阈值是小样本工程设定，仅用合成信号与历史样本做过初步校准，还需要真实双人合唱、约德尔、口技与更多 AI 双声样本系统评估。</p>
  </section>

  <section class="panel tech-block reveal" style="margin-top:16px">
    <h2>${icon('layers', 19)} 同曲鉴定 · 双干声整段自动对齐、时间伸缩拼合与同源判定（v1.26 升级）</h2>
    <p class="extra-note" style="margin-top:0">原理：AI 不知疲倦，可以用同一模板/同一参数生成几乎一样的版本；真人每次演唱都会受情绪、疲惫、嗓子状态、环境、设备更换影响，音高、节奏、咬字、气口、颤音不可能逐音重合。v1.26 把比较长度默认放宽到最多前 6 分钟（<span class="mono">MAX_COMPARE_SECONDS=360</span>，<span class="mono">MAX_CHROMA_FRAMES=4000</span>，<span class="mono">MAX_PITCH_FRAMES=40000</span>），并对 Demucs 分离出的 A/B 两段干声做整段自动对齐，而不是只看开头几秒或仅按起点叠加。</p>
    <table class="tech-table"><thead><tr><th>步骤 / 产物</th><th>怎么测</th><th>为什么指向 AI / 同源复现</th><th>什么时候失灵或误判</th></tr></thead><tbody>
      <tr><td><b>① 粗对齐（10 fps）</b></td><td>把 100 fps 音高轨迹降采样成 10 fps 硬半音音级 one-hot（自动做整体移调搜索对齐）并拼接 13 维 MFCC，得到 10 fps 音级+MFCC 联合特征；用 librosa <span class="mono">sequence.dtw(metric="cosine", backtrack=True)</span> 求全段 A→B 时间映射，零静音帧用常数单位向量防 NaN。失败时回退硬半音音级 DTW 或 compare_takes 的结果。</td><td>真人两次演唱如果速度、拖拍、片段结构不同，粗 DTW 能把对应乐句拉回同一时间轴，避免“因为唱快了/拖了所以看起来不同”的假差异；AI 同源模板通常骨架几乎逐音对应。</td><td>版本差异过大、段落删减/变速过多、伴奏掩蔽、人声过弱或分离失败时粗路径可能错位；整体移调过大时移调搜索也有限。</td></tr>
      <tr><td><b>② 细对齐（100 fps）</b></td><td>在粗映射 ±150 ms 带内做 100 fps 带状动态规划（联合音级/MFCC/能量等特征，步长 ≤3 帧，跳步罚 0.12，斜率罚按局部速度偏离 1.0 的平方 0.05，相对粗映射偏移另罚 0.0025/帧）；再用 1 s 块、0.25 s 步、±250 ms 互相关搜索估计残差时移（阈值 0.65，峰值 98% 内取离 0 最近、3 点中值滤波）并做平滑，修正后把 B 干声按连续映射做时间伸缩（DTW 重采样）输出到 A 时间轴。不改音高。</td><td>100 fps 细对齐能追到 10 ms 级的音符/音节边界，让两段真正同秒同位；真实重唱的速度微差会被时间伸缩吸收，剩下的是音高、音色、颤音、咬字与换气差异。</td><td>采样级相位对时间伸缩极其敏感：同源但经过 2% 加速的时间伸缩后波形相关可能很低（合成验证约 0.19），所以不能只看波形相关，要看音高轨迹分支。细对齐失败时回退有效起点对齐并在结果中标注。</td></tr>
      <tr><td><b>③ 拼合试听 / 反相差异</b></td><td>生成 <span class="mono">vocals_aligned_both</span>（对齐后 A+B 等响度叠加，默认主听）、<span class="mono">vocals_aligned_diff</span>（对齐等响度 A − B，越接近静音越像同一模板）、<span class="mono">b_vocals_aligned</span>（B 干声已伸缩到 A 时间轴，可同一秒位切换 A/B 对比），并保留 <span class="mono">vocals_both</span> / <span class="mono">vocal_diff</span> 起点对齐旧版与 <span class="mono">mix_both</span> / <span class="mono">accomp_both</span> / 各段人声伴奏；若反相检查发现 B 与 A 全局相关 &lt;−0.25 则先翻正 B 再拼合。</td><td>真人两次独立演唱即使同调同速，细微音高、颤音、咬字、换气也会让拼合出现“合唱感/分叉”，反相后仍有明显残留；同模板/同源复现则大段同相重合、反相后接近静音（或只剩分离/编码误差）。</td><td>Demucs 分离残留、重编码、不同混音/EQ/压缩/混响、响度归一与移调都会改变波形相关与反相残留；不同调的真人或移调 AI 会让拼合明显不协和/分叉，AI 换调/换模型也可能有差异；反相静音不能当司法级消音鉴定。</td></tr>
      <tr><td><b>④ 同源档位判定</b></td><td>对齐后计算分块波形相关中位/能量加权（<span class="mono">wave_corr</span>）、反相残留 dB、全局相关；音高用 16 kHz YIN 100 fps 轨迹，算绝对音高差中位/P90（不扣移调）、扣整体移调后的残余偏差 P90 与音高轨迹相关 <span class="mono">pitch_corr</span>，以及时间伸缩比。分档：<span class="mono">wave_corr ≥0.95 且绝对音高中位差 ≤25 音分</span> →「同录音级 / 同模板强旁证」；<span class="mono">pitch_corr ≥0.993 且扣移调残余 P90 ≤8 音分且重叠 ≥2 s</span>（波形低也可）→「音高轨迹同源级 / 同模板强旁证」；<span class="mono">wave_corr ≥0.82 且同音高或残余中位 ≤35 音分</span> →「高度相似」；绝对音高差中位 ≥60 或 P90 ≥120 音分且波形低 →「音调明显不一致，更像两次独立演唱」。</td><td>拼合试听若几乎听不出差异、对齐波形高度重合或音高轨迹逐音重合，说明两段不是两次独立演唱，而是同一模板/同源音频的再导出、时间伸缩或重复生成；真人每次都会受情绪/疲惫/嗓子/环境/设备影响，音高、时长与细节必有可测差异。</td><td>同一歌手的同编曲重唱、强修音/自动调音、同伴奏垫音、翻唱同一伴奏可能偏高；低波形相关不能反推为真人（AI 换模型/换调/重生成也会低）；音频最长分析 6 分钟，超长歌曲后段或版本结构差异过大不在内；只作人工听审旁证，不单独定性 AI。</td></tr>
    </tbody></table>
    <p class="extra-note">工作口径：两段录音文件可能录制时间不一致，软件自动对齐后给出整段统计、5 秒窗（2.5 秒步长）局部相似度、逐窗人声切片与 A/B 分轨同步对照；「几乎听不出差异」是「两段不是独立演唱」的强旁证，不写“确定 AI”。该模块只进入同曲鉴定，不改单文件检测、声画分量与综合 AI 概率。</p>
  </section>

  <section class="panel tech-block reveal" style="margin-top:16px">
    <h2>${icon('mic', 19)} 麦克风类型—持握姿态—近讲声学一致性（视频，0–100 不一致倾向，v1.26 新增）</h2>
    <p class="extra-note" style="margin-top:0">针对「底座式大振膜电容麦被手持、麦头没正对或反用、电容麦反着用声音不靠前不贴耳；很多假唱者没有音乐基础拿错麦克风」。<b>本模块不识别麦克风品牌/型号，也不自动判断电容麦还是动圈麦，不训练新模型</b>；只用 MediaPipe 478 点与音频近讲代理做可解释旁证。有视频时在 15 fps 声画网格（前 60 秒）检查：① <b>画面持握/遮挡代理</b>——持续演唱活跃帧（<span class="mono">voiced 且 db ≥ max(底噪+6 dB, −42 dB)</span>）中 <span class="mono">rows.ok=0</span>（人脸未检出/丢失）或内唇 <span class="mono">gap/iaper</span> 为 NaN 的帧占比 <span class="mono">hold_proxy_ratio</span>；像手持麦/手掌挡在下脸与口周时升高。只有 ≥0.18 才适用，耳麦/领夹麦/远放不遮挡时直接不适用。② <b>近讲声学支持</b> 0–100——取 100 Hz 音频特征 <span class="mono">low_ratio</span>（80–1200 Hz 能量比）与 <span class="mono">hf_ratio</span>（3–8 kHz）的中位，算 <span class="mono">R = 10·log10((low+0.01)/(hf+0.005))</span>，映射 <span class="mono">s_ratio = clip((R+2)/14, 0, 1)</span>；再算高于底噪余量 <span class="mono">L = db − noise_floor</span>，<span class="mono">s_floor = clip((L−10)/16, 0, 1)</span>；<span class="mono">support = 100 × s_ratio × (0.65 + 0.35×s_floor)</span>。近讲音色（低/高频比）是主证据，底噪余量只是倍率修正，不会把“没有近讲低频”的高响度音轨抬成近讲。</p>
    <table class="tech-table"><thead><tr><th>分量 / 判定</th><th>怎么测</th><th>为什么指向 AI / 持握—近讲不一致</th><th>什么时候失灵或误报</th></tr></thead><tbody>
      <tr><td><b>① 画面持握/遮挡代理（权重 35%，构成项）</b></td><td>持续演唱活跃帧中 <span class="mono">hold_proxy_ratio</span>；<span class="mono">occ_score = clip((hold−0.18)/(0.42−0.18),0,1)×100</span>；<span class="mono">face_coverage</span> 同时报告。1 s 窗 / 0.5 s 步进，窗内演唱活跃 ≥25% 才统计；窗遮挡占比 ≥0.22 且同窗近讲支持 ≤38 记失配窗，≥0.22 且支持 ≥58 记一致窗；相交且间隔 ≤0.5 s 的窗合并，累计 ≥0.8 s 才满足强门槛、≥0.5 s 满足弱门槛。</td><td>底座式大振膜电容麦正常应固定在底座/防震架上、振膜正面朝向口部，手不会挡在下脸；若整只拿起来手持、握网罩或反用，画面常出现手/麦身挡住下脸或口周关键点缺失。动圈麦手持近贴时也会遮挡下脸，所以这个代理本身只说明“像手持贴嘴”，必须结合近讲声学判断。</td><td>侧脸、低头、口罩、手挡脸、镜头切走都会触发遮挡代理；耳麦/领夹麦/远放不适用；它不能区分底座电容麦、无线手持电容麦与动圈麦。底座麦是否被拿起、麦头是否正对大振膜只有看原视频才可靠。</td></tr>
      <tr><td><b>② 近讲声学支持（整段与逐窗）</b></td><td><span class="mono">near_mismatch = clip(100 − support, 0, 100)</span>；综合失配原始分 <span class="mono">score_raw = 50 + (near_mismatch − 50) × (0.55 + 0.45×occ_strength)</span>（<span class="mono">occ_strength=occ_score/100</span>）；人声来源为分离人声时 <span class="mono">conf=0.86</span>，混音 <span class="mono">conf=0.66</span>；<span class="mono">score = 50 + (score_raw − 50)×conf</span>。强疑点需 score ≥64 且有累计失配段或遮挡 ≥0.42；弱疑点需 score ≥56 且累计失配 ≥0.5 s 或遮挡 ≥0.18；≤42 且有 3 段支持 ≥58 的窗 →「一致（旁证）」；其余常见封顶 55/63.5。</td><td>心形大振膜正经近讲（2–8 cm、振膜正对嘴）会带来低频近讲提升与强直达声，低/高频比更高；把底座电容麦像动圈麦那样拿在手里、麦头歪掉或反用背面，收音距离和指向性都变差：人声不靠前、不贴耳、低频单薄、房间混响/伴奏感偏多，近讲支持就会低，与画面“像手持贴嘴”矛盾。</td><td>不同麦克风指向性/EQ/压缩/混响、伴奏串入、Demucs 分离残留、自动增益与高低切都会改变低/高频比和底噪余量；远距离录音、后期混音或伴奏过响也可能让真人呈现同样失配。它只是代理，不是声学测量或麦克风型号识别。</td></tr>
    </tbody></table>
    <p class="extra-note">输出：整段指数、分量、3 张指标卡、逐窗失配/一致事件（每条带 <span class="mono">time_range</span>，进入证据链、悬浮窗旁注与切片）、以及 6 条<b>人工持握/指向清单</b>——底座式大振膜电容麦应固定底座/防震架、振膜正面朝嘴，不应整只拿起手持或握网罩；大振膜电容麦不应反用；动圈麦可手持近贴但网罩应正对嘴、2–8 cm、不要攥网罩；手持电容麦/无线麦避免反握或网罩贴嘴喷气；耳麦/领夹麦头在嘴角侧方 1–2 cm 且不遮挡口周（此时本模块不适用）；收音听感要人工听审（靠前/低频饱满/喷麦 vs 偏远/房间感/高增益）。<b>只作旁证，不改 AV 五分量、声画置信度、综合 AI 概率与同曲判定，不单独定性。</b></p>
  </section>

  <section class="panel tech-block reveal" style="margin-top:16px">
    <h2>${icon('wave', 19)} 高跳跃音/快字—口型响应速度与微颤（视频，0–100 失配倾向，v1.26 新增）</h2>
    <p class="extra-note" style="margin-top:0">针对「高跳跃音和字的阶段，假唱嘴型变化慢或没有颤动」。用 100 Hz 音高/响度轨迹找两类事件，再在 15 fps 口颌网格（<span class="mono">gap/iaper/jawOpen</span> 合成可见开口度；原始波动低于测量底限的通道不参与 z 归一化，防止把静止噪声放大成动作）上逐事件检查。① <b>高跳跃音</b>：0.28 s 内向上跳 ≥3.5 半音（当前稳定音高与回看窗前音高中位差），至少间隔 0.35 s；每个事件比较起跳前 0.40 s 与起跳后 0.45 s 的开口度，要求峰值变化 ≥ max(0.10σ, 1.6×噪声底限) 且达到半幅变化的时间 ≤0.30 s（约 4–5 帧），否则记「口型响应慢/平」。② <b>快字/快走句</b>：1.2 s 滑窗内相邻 0.10 s 音高切换 ≥1 半音、合并 0.18 s 内重复后的切换次数 ≥4，且窗内有声占比 ≥55%；检查该段口颌帧间运动量中位是否 ≥ max(0.055σ/帧, 1.6×底限)，低于则记「快字阶段口型偏慢/偏平」。③ <b>持续调制微颤</b>：对有声连续段做 0.25 s 趋势残差，合成 <span class="mono">mod = sqrt(clip(res_midi,0)^2 + (res_db/6)^2)</span>（0.75 s 窗 / 0.25 s 步，P80 ≥0.18 为有持续调制段且 ≥0.55 s）；对同段画面口颌去 0.33 s 趋势后的残差标准差 <span class="mono">vis_strength</span>，若 &lt;0.010σ 记「缺少可见微颤」。</p>
    <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么指向 AI / 口型不同步</th><th>什么时候失灵或误报</th></tr></thead><tbody>
      <tr><td><b>① 高跳跃音口型响应（55%）</b></td><td>事件见上；单分量 <span class="mono">score = 50 + 45×clip((fail_rate − 0.15)/0.55, −1, 1)</span>。若整段画面口颌原始波动极低（std &lt;0.08σ 且通道都被底限过滤）则视为“平”，使用绝对 0.10σ 阈值避免噪声自校准。</td><td>高跳跃音需要声带拉紧、软腭抬起、口腔打开与下颌下降，真人会在起跳前 40–350 ms 预先开始张口，音起后 0.3 s 内达到明显开口；假唱/慢速嘴型驱动常在音已上跳后才慢慢动一点，甚至音高走势与口型完全脱节。</td><td>闭口音（m/b/p）、假声/轻声高音、头声、训练有素的克制唱法、长音慢歌、侧脸、遮挡、15 fps 抽帧、美颜磨皮与整体音画偏移都会造成假失配；AI 也可学会刻意张大嘴，通过不等于真人。</td></tr>
      <tr><td><b>② 快字/快走句口型运动（20%）</b></td><td>同上，<span class="mono">fail_rate</span> 为该段口颌运动量中位数低于阈值的快走句比例；单分量公式同上。</td><td>真人快速咬字需要口颌、唇、舌连续重设；若声音在 1 秒多内连续换好几次音（快字/花腔/快速转音），嘴和下巴却像固定图片几乎不动，提示只对口型门控没跟上真实构音。</td><td>快速连读的闭口音、腹语式小口型、侧脸/咬唇、连贯转音只靠喉部而嘴型变化小、遮挡与滤镜、15 fps 抽帧都会漏检；慢歌/字少的音轨无可评快走句时不启用该分量并归一权重。</td></tr>
      <tr><td><b>③ 持续调制段可见微颤（25%）</b></td><td>有音频 4–8 Hz 调制的持续段（≥0.55 s）逐段比较画面口颌去趋势残差 std 与 0.010σ；不足 3 个可评事件时整模块返回不适用；单分量公式同上。</td><td>真人强颤音/高音用力时喉部、下巴、嘴唇常出现同频微抖；音频有强 4–8 Hz 颤音或快速调制但画面口唇/下颌长段完全静止，可能口型只是机械门控。</td><td>喉部主导颤音、闭口哼鸣、轻颤音（调制 &lt;0.18 不纳入）、面部克制、低帧率抽样把微颤平均掉、磨皮与压缩、遮挡都可能误报；晃头/点头动作也可能冒充微颤，只作旁证。</td></tr>
    </tbody></table>
    <p class="extra-note">评分与门槛：三分量可用者按 0.55/0.20/0.25 重新归一加权得 <span class="mono">raw</span>；可评事件少于 3 个返回「不适用」。<span class="mono">conf = clip(0.66 + 0.22×min(1, 可评事件数/12), 0.66, 0.90)</span>，混音输入 ×0.90；<span class="mono">score = 50 + (raw − 50)×conf</span>。<b>强疑点</b>需 score ≥64、失败 ≥3 次、失败率 ≥50% 且高跳分量失败率 ≥40%（若有）；<b>弱疑点</b>需 score ≥56、失败 ≥2 次、失败率 ≥30% 且高跳失败率 ≥25%；其余封顶 55/63.5；score ≤42 且过半通过 →「自然（旁证）」。所有事件带起止时间并进入证据链、悬浮窗旁注与可回放切片。<b>只作旁证，不改 AV 五分量、声画置信度、综合 AI 概率与同曲判定；478 点看不到舌头/声带，闭口音、假声与 15 fps 限制需回放切片人工核对。</b></p>
  </section>

  <section class="panel tech-block reveal" style="margin-top:16px">
    <h2>${icon('wave', 19)} 廉价 AI 声学机械感（音频，0–100 机械倾向，v1.28 新增）</h2>
    <p class="extra-note" style="margin-top:0">针对「廉价的 AI 假唱，人声机械感比较重，是比较好分辨的」：很多廉价 AI 假唱 / 歌声合成 / 实时声码器听感发硬、发金属味、机器人味，本模块把这种直觉拆成三条可解释的声学线索。<b>只针对容易听出机械感的廉价 AI；高级神经声码器可以加入气声、颤音漂移与力度微动态来伪装，未检出不能反推真人。</b>只分析前 60 秒、16 kHz 单声道；只作旁证，不改写 AV 五分量、声画置信度、综合 AI 概率与同曲判定。</p>
    <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么指向廉价 AI / 声码器</th><th>什么时候失灵或误报</th></tr></thead><tbody>
      <tr><td><b>① 声码器式高频谐波纹理（40%）</b></td><td>在 10 ms 浊音帧上把音频经 4 阶 Butterworth 带通到 2–7 kHz，以 512 点窗、按当前基频周期做分数延迟归一化自相关，得到逐帧高频谐波噪声比 <span class="mono">HF-HNR(dB)</span>；同步算 2–7 kHz 谱平坦度。取有效浊音帧中位数：<span class="mono">hnr_cue = clip((HNR−4.5)/(9.5−4.5),0,1)</span>，<span class="mono">flat_cue = clip((0.016−平坦度)/(0.016−0.008),0,1)</span>，<span class="mono">tex_cue = 0.55×hnr_cue + 0.45×flat_cue</span>，<span class="mono">comp1 = clip(50 + 42×tex_cue, 5, 95)</span>；自然反向扣分：HNR ≤4.5 dB 且平坦度 ≥0.018 扣 7，仅一项满足扣 3。帧级事件要求 HNR ≥6 dB 且平坦度 ≤0.016，或 HNR ≥4.5 dB 且平坦度 ≤0.010，且 <span class="mono">tex_cue ≥0.25</span> 才产出。</td><td>真人歌声带气声、口腔摩擦噪声、声门不规则振动与高频微扰，2–7 kHz 谐波周期性有限、谱平坦度较高；声码器/纯谐波合成器把高频谐波拼得过于纯净，HNR 异常高而平坦度趋近 0，听感就“电子味、金属味、机器人味”。历史校准：28 段真人分离人声 HNR 中位 −12–+4 dB、平坦度 0.021–0.18；合成声码器样本 HNR 9.3–10.0 dB、平坦度 0.0003–0.0066。</td><td>强降噪、去齿音、压缩/限制器、EQ 提亮、低码率、MIDI 音源/合成器与 Demucs 分离人声都可能让高频变纯；气声唱法、耳语或高频本来很弱的录音会让指标不稳；部分分量不可用时按剩余权重归一且置信度 ×0.88。不直接判断音乐风格或录音设备。</td></tr>
      <tr><td><b>② 音高 / 颤音机械规整（34%）</b></td><td>0.8 s 窗 / 0.4 s 步，窗内浊音占比 ≥0.92、相邻 10 ms 帧最大音高跳变 ≤1.2 半音；先对 F0 做 7 帧（70 ms）滑动平均压低追踪噪声，再线性去趋势并对残差做 4–8 Hz 正弦拟合，得到频带能量占比 <span class="mono">band_ratio</span>、正弦拟合纯度 <span class="mono">purity</span> 与深度 <span class="mono">depth_st</span>。颤音窗 = <span class="mono">band_ratio ≥0.45 且 depth_st ≥0.10 半音</span>，平直窗 = <span class="mono">band_ratio &lt;0.25</span>。<b>固定振动 LFO 线索</b>：颤音窗 ≥4 个、覆盖率 0.55→0.90 映射 0–1、纯度 0.72→0.82 映射 0–1，两者相乘 <span class="mono">vib_cue</span>；<b>平直零微扰线索</b>：平直窗 ≥3 个、去趋势残差中位 12→4 音分映射 0–1、残差 ≤12 音分的窗占比 0.30→0.80 映射 0–1，相乘 <span class="mono">flat_cue</span>；<span class="mono">pitch_cue = max(vib_cue, flat_cue)</span>，<span class="mono">comp2 = clip(50 + 42×pitch_cue, 5, 95)</span>。自然反向扣分：平直残差中位 ≥20 音分扣 5，或颤音纯度 ≤0.70 扣 3。事件 <span class="mono">synthetic_vibrato</span>（纯度 ≥0.78 合并）与 <span class="mono">flat_pitch_micro</span>（残差 ≤12 音分合并），各最多 8 条。</td><td>真人颤音由喉部与呼吸肌群动态控制，速率、深度、相位与重新起颤都会自然漂移；平直长音也会有声门下压与肌肉控制带来的细微音高起伏。廉价 AI 常把颤音做成几乎固定频率/深度的正弦 LFO，或把长音音高量化得几乎零微扰（几音分以内），听起来机械、像风琴或电子乐器。</td><td>torchcrepe 逐帧 F0 追踪本身有 ±20 音分左右抖动，模块用 70 ms 平滑压噪并保留反向扣分；但强修音、自动修音、颤音效果器、乐器/和声叠轨、说唱与短音会干扰；美声/民族/戏曲中高度规整的颤音也可能接近阈值。高级 AI 可加入人为颤音漂移与微扰来逃逸。</td></tr>
      <tr><td><b>③ 力度 / 包络机械规整（26%）</b></td><td>用 100 ms（1600 采样）RMS 能量、10 ms 帧移；取活跃段（能量 ≥max(0.001, 0.03×P92)）中连续 ≥0.50 s 的段，两端各裁掉 0.12 s。对 dB 包络减去 31 帧（≈0.31 s）居中滑动均值得到高频残差，计算稳健标准差 <span class="mono">ripple_db = 1.4826×MAD</span>；<span class="mono">env_cue = clip((0.35−中位微起伏)/(0.35−0.10),0,1)</span>，<span class="mono">comp3 = clip(50 + 42×env_cue, 5, 95)</span>。自然反向扣分：微起伏 ≥0.80 dB 扣 7，≥0.50 dB 扣 4；微起伏 ≤0.15 dB 的持续段生成 <span class="mono">flat_envelope</span> 事件（最多 16 条总事件）。历史校准：真人 0.91–2.88 dB，合成机器人 0.031–0.093 dB。</td><td>真人在持续发声时，呼吸支撑、声带张力与共鸣腔变化会带来 1–3 Hz 的力度微起伏；廉价声码器/采样拼接常在持续段把能量压得死平，听起来“直”“硬”“像电子琴延音”。</td><td>只测 100 ms 级包络，不是呼吸或声带生理测量；强压缩/限制器、自动增益、修音、混响与 Demucs 分离会抹平或改变微起伏；歌词密集、断句多、短音与说唱会让持续段不足；高级 AI 可以加入力度微动态来伪装。</td></tr>
    </tbody></table>
    <p class="extra-note">评分与档位：三分量按 0.40/0.34/0.26 用可用者归一得到 <span class="mono">raw</span>；基础 <span class="mono">conf = clip(0.68 + 0.14×min(1, 有效浊音秒/20) + 0.08×min(1, 可测长音窗数/20), 0.68, 0.90)</span>，仅单分量可用时 <span class="mono">conf ×0.88</span>；<span class="mono">score = 50 + (raw−50)×conf</span>。<b>强疑点</b>：raw ≥64 且（至少两个分量 ≥62，或单分量 ≥84）、可疑秒数 ≥1.0 s、有效浊音 ≥3.0 s；<b>弱疑点</b>：raw ≥56 且至少一分量 ≥62、可疑秒数 ≥0.6 s、有效浊音 ≥2.5 s；弱疑点封顶 63.5，非疑点封顶 55；自然模式需 score ≤48 且反向自然证据成立。事件含 <span class="mono">vocoder_texture / synthetic_vibrato / flat_pitch_micro / flat_envelope</span>，全部带起止时间、读数、原声/原视频切片，自动进入证据链与悬浮窗旁注；只作旁证，不改任何分数。</p>
    <p class="extra-note"><b>工程校准（不是准确率声明）：</b>合成机器人（固定正弦颤音、过纯高频、死平包络）→ suspicious：score 83.2 / raw 90.7 / 三分量 91.7–92.0，HF-HNR 9.44 dB、平坦度 0.00657、颤音覆盖率 100% 纯度 0.812、微起伏 0.093 dB；平直音高机器人 → suspicious 84.2 / raw 92.0；自然合成对照 → natural 45.2（HF-HNR −2.21 dB、平坦度 0.476、微起伏 1.238 dB、事件 0）；历史 28 段缓存真人分离人声全部 natural（score 44.3–45.2，events=0）；真实视频回归样本 <span class="mono">24087f542c30</span>（18.6 s）→ natural 44.5（HF-HNR −0.3 dB、平坦度 0.067、微起伏 1.01 dB、events=0），综合 AI 概率 55.68%、AV 52.5% 均不变。<b>阈值来自真人分离人声与合成声码器样本的小样本工程校准，尚无确认 AI 阳性直播样本做校准</b>；欢迎社区贡献廉价 AI 假唱/声码器样本与带强降噪、修音的真实反例。该模块只作旁证，任何疑点必须回放切片人工核对，并结合口型、气口、口音—语气拟态、声画一致性综合判断；未检出不能证明真人。</p>
  </section>

  <section class="panel tech-block reveal" style="margin-top:16px">
    <h2>${icon('wave', 19)} 舞台动作—气息稳定性与高音表情（视频，0–100 失配倾向，v1.27 新增）</h2>
    <p class="extra-note" style="margin-top:0">针对「演唱动作浮夸大幅度、频繁多动，但气息一点不受影响、很稳定平稳」「高音区/高位头声时真人通常紧闭双眼、眼周与面颊一起吃力，假唱只是装样子：平脸无表情、只有嘴张，或只皱眉而眼周不协同」「正常人唱歌尽量少动以减少气息失误，高难段却不收敛动作」。<b>没有人体姿态模型：MediaPipe 478 点只提供人脸框中心平移/摆幅、头部倾角与脸宽尺度，当作上半身/镜头动作代理，看不到肩部、躯干或全身舞蹈；也看不到眼球微动、喉位、声带或真实面部肌肉。</b>仅分析声画前 60 秒；只作旁证，不改 AV 五分量、声画置信度、综合 AI 概率与同曲判定。</p>
    <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么可能指向 AI / 表演式用力</th><th>什么时候失灵或误报</th></tr></thead><tbody>
      <tr><td><b>① 大幅动作 × 气息/音高异常稳定（45%）</b></td><td>15 fps 网格，2.4 s 窗 / 0.8 s 步进；窗口要求演唱活跃 ≥1.0 s 且占比 ≥40%、人脸覆盖 ≥60%。<b>动作强度</b>（0–100）：对 0.18 s 平滑后的 <span class="mono">cx, cy</span> 求平移速度 P75（0.020→0.180 帧宽/s 映射 0–1，权重 42%）、相对窗中位 2D 半径 P90（0.010→0.090，28%）、头部 <span class="mono">roll</span> 的 P95−P5（0.030→0.220 rad，18%）、<span class="mono">log(face_w_px/中位)</span> 的 P95−P5（0.015→0.120，12%）。<b>气息稳定度</b>（0–100）：去掉换音过渡（±0.30 s 活跃核心，剔除 0.30 s 内音高跳 ≥1.0 半音前后 0.30 s）后，音高与响度各减去 0.90 s 居中滑动平均，取残差稳健标准差（MAD×1.4826）；音高慢漂移 0.10→0.55 半音映射 1→0（权重 55%），响度慢漂移 0.25→1.40 dB 映射 1→0（45%）。<br>可疑窗 = 动作 ≥56 且稳定度 ≥72；单窗严重度 <span class="mono">sev = clip((M−0.45)/0.40,0,1) × clip((S−0.60)/0.35,0,1)</span>。分量分 <span class="mono">comp1 = 32 + 63 × [0.60×clip((susp_ratio−0.10)/0.45,0,1) + 0.40×max_sev]</span>，无可疑窗封顶 40；相交窗间隔 ≤0.6 s 合并，≥0.8 s 成事件。</td><td>真人边大幅舞动、摇头晃身边唱时，气息支撑会被动作牵动：音高会飘、长音会抖、响度句尾会掉，很难像录音室干声一样纹丝不动。AI 假唱只是一条固定声轨，不喘气也不耗气，动作再大声音仍被“钉住”；浮夸多动却气息平稳，是「只演动作、不对气息负责」的强旁证。</td><td>训练有素的歌手/舞者、偶像、无线耳返与长期舞台经验者可以边跳边稳；强压缩/限制器、修音、自动增益、后期会把真人动态抹平；摄像头晃动、裁切、变焦、推拉镜头会伪装大幅动作，远景/侧脸/遮挡/15 fps 抽帧会漏动作；伴奏串入与分离人声残留会影响漂移读数（混音输入置信度 ×0.78）。</td></tr>
      <tr><td><b>② 高难段动作不收敛（30%）</b></td><td>用 100 Hz 活跃浊音的音高分布自动找高难/高音段：需 P90−P10 ≥4 半音，门槛 <span class="mono">max(P70, 中位+2.0 半音)</span>；段内间隙 ≤0.12 s 合并、单段 ≥0.25 s、累计 ≥1.0 s。高难窗 = 窗内高难帧占比 ≥18%，常规窗 = ≤5%。比较 <span class="mono">motion_hi</span>（高难窗均值）与 <span class="mono">motion_base</span>（常规窗均值，缺失时取其他窗中位），<span class="mono">Δ = motion_hi − motion_base</span>；<span class="mono">comp2 = 50 + 45×clip((Δ−0.05)/0.30,−1,1)</span>；若 motion_hi &lt;45 封顶 45（明显收敛），&lt;55 封顶 55（不足以强疑点）。<span class="mono">motion_hi ≥55 且 Δ ≥0.05</span> 记「不收敛/反增」；单高音段附近运动 ≥55 且高出基线 ≥0.05 生成事件。</td><td>正常歌手在高音/最吃力处会本能收住无关动作——站定、减小晃动、把力气留给气息与喉部；若高难段动作不降反增、维持大幅，说明声音不需要声带与气息真的用力，动作只是独立表演。和高音区表情、口型响应交叉看，可识别「越难越演」的假唱。</td><td>高难段只是相对本曲音高的代理，不识别真声/假声/头声/混声/戏腔/咽音；舞曲、唱跳舞台、摇滚/说唱与本来就全程律动的演唱可能正常不收敛；高音段太短（&lt;1.0 s）或旋律跨度不足（&lt;4 半音）时不启用该分量并重新归一权重；头动看不到全身，镜头运动是最大混杂。</td></tr>
      <tr><td><b>③ 高音区眉眼—面颊—口颌协同（25%）</b></td><td>以「非高难段且持续演唱」为个人常规基线（要求基线 ≥1.0 s、高难段人脸/表情 ≥0.8 s）；逐通道计算相对基线中位的 z（除以 max(稳健 SD, 下限)）：<span class="mono">闭眼 = −(eye − 基线)/sd</span>（正=眼裂变小/闭眼）、挤眼 <span class="mono">eyeSquint</span>、面颊 <span class="mono">cheekSquint</span>、皱眉 <span class="mono">browDown</span>、下颌 <span class="mono">jawOpen</span>，z 截断 ±3、0.12 s 平滑。<b>通道可用门槛</b>：常规段 <span class="mono">P90−P10</span> 眼裂 ≥0.006，表情通道 ≥0.015；且眼裂可用、挤眼/面颊/皱眉至少 2 个可用，否则本分量不适用（不把磨皮/侧脸造成的“没表情”当证据）。<span class="mono">z_eye_effort = mean(闭眼, 挤眼, 面颊)</span>。逐高难段判定：<b>有吃力参与</b> = <span class="mono">z_eye_effort ≥0.50</span> 且 [闭眼 ≥0.50 或（挤眼 ≥0.45 且 面颊 ≥0.35）]；<b>只皱眉</b> = 皱眉 ≥0.55 且 z_eye_effort &lt;0.25；<b>平脸</b> = max(z_eye_effort, 皱眉, 下颌) &lt;0.25；<b>只有嘴/眉动、眼周不参与</b> = z_eye_effort &lt;0.25（下颌已动）；其余为参与偏弱。<br>可疑时长占比 r → <span class="mono">comp3 = 50 + 30×clip((r−0.45)/0.55,−1,1)</span>，区间 20–80；可评估高难 &lt;0.8 s 封顶 55。仅「只皱眉/平脸/只有嘴张」计可疑，「参与偏弱」不计。</td><td>吃力高音与高位头声需要声带拉紧、喉位升高、软腭抬起与面中部发力，真人常本能紧闭双眼、眼周挤出细纹、面颊上提，并伴随皱眉或张口；这些通道由同一套神经肌肉用力驱动，会随时间一起变化。假唱没有真实发声用力，只能靠意识「摆表情」：常见平脸像没力气，或只把眉头一皱而眼周/面颊毫无参与；动作还浮夸多动，更显表演割裂。</td><td>表情个体差异巨大：有人天生少皱眉、高音不闭眼、只张嘴；闭口音、哼鸣、长音慢歌、舞台管理、墨镜/刘海/远景/侧脸/遮挡、美颜磨皮与关键点退化会漏检；478 点看不到眼球微动或真正肌肉，只作弱旁证，不能单凭表情少指控。</td></tr>
    </tbody></table>
    <p class="extra-note">评分与档位：可用分量按 0.45/0.30/0.25 重新归一加权得 <span class="mono">raw</span>；<span class="mono">conf = 1.0（分离人声）/ 0.78（混音）</span>；<span class="mono">score = 50 + (raw−50)×conf</span>。<b>强疑点</b>需 score ≥66 且（可疑窗累计 ≥1.6 s，或 comp1 ≥68 且 comp2 ≥64 / comp3 ≥68，或存在 strong 事件且 score ≥68）；<b>弱疑点</b>需 score ≥56.5 且（可疑窗累计 ≥0.8 s 或 comp2 ≥62 或 comp3 ≥62 或存在 strong 事件）；score ≤43 →「动作收敛、气息支撑一致（旁证）」；其余封顶 54.5 为「未见明显动作—气息脱节」。所有事件带起止时间、动作/稳定度/漂移/表情 z 读数与原文说明，并自动进入顶部证据链、悬浮窗旁注与可回放原视频切片。</p>
    <p class="extra-note"><b>工程校准（不是准确率声明）：</b>合成 18 s 场景（常规段大幅摆动、高难段更大；音高/响度近乎恒定；高音段平脸或只皱眉、下颌代偿）→ strong（三分量齐全、事件同时含大幅动作×超稳、高难段不收敛、平脸与只皱眉）；合成真人对照（自然颤音与响度起伏，高难段收住动作并闭眼/挤眼/面颊上提）→ natural（&lt;50）；单调旋律无高音段 → 只保留分量①且自然起伏不误报；无人脸/无 blendShape → 不适用或自动剔除不可用分量。历史缓存真实视频 <span class="mono">24087f542c30</span>（18.6 s）重跑：normal 48.3（13 窗仅 1 窗弱可疑、高难段动作未达 0.55 强门槛；面颊/皱眉 blendshape 在常规段无变化，二通道门槛触发“眉眼多通道不可评估”，不把磨皮/关键点退化当作假唱证据）。<b>尚无确认 AI 阳性样本用于校准强/弱门槛</b>；欢迎社区贡献带标签的「动作浮夸但气息超稳 / 高音区平脸只皱眉 / 高难段越唱越动」AI 假唱样本与真人舞者、唱跳歌手反例。该模块只作旁证，不改写综合 AI 概率；任何疑点必须回放切片由人耳人眼核对，并结合气口、口型、辅音、高跳跃音与麦克风持握交叉判断。</p>
  </section>

  <section class="panel tech-block reveal" style="margin-top:16px">
    <h2>${icon('wave', 19)} 口音—语气拟态一致性：高级 AI 能模仿口音与语气，但表层腔调有没有底层咬字与发声力度支撑（音频，0–100 脱耦倾向，v1.25 新增）</h2>
    <p class="extra-note" style="margin-top:0">针对「高级的 AI 假唱还可以模仿口音和语气」：<b>不把“有口音、有语气、有情绪起伏”当作真人证据</b>。真实的口音与语气不是单独叠在声音上的音高/音量滤镜，而是由咬字习惯、元音空间、辅音力度、共鸣位置、呼吸与发声音色一起耦合出来的；本模块用纯 numpy/scipy/librosa 在 16 kHz 单声道音频上测两项互相独立的声学耦合。<b>① 韵律—构音耦合（60%）</b>：把平滑音高跨度、响度跨度、谱质心明亮度跨度合成“表层韵律 P”，对照共振峰移动速度/快速过渡比例/起音密度构成的“咬字构音 A”，若 P 很高而 A 很扁（脱耦窗）持续成片，像腔调/语气叠在平滑人声上；<b>② 响度—发声力度耦合（40%）</b>：响度大起伏窗内如果谱质心/亮度或与响度的相关不随动，像后级增益/音量包络在“演语气”。<b>边界：本模块不识别口音、方言、情绪、歌词或语言，也不判断“像不像某地人”；只分析前 60 秒；阈值来自历史真人样本与合成场景的保守工程校准，尚无确认 AI 模仿口音/语气阳性样本；只作旁证，不改写 AV 五分量、声画置信度、综合 AI 概率与同曲判定。训练有素的歌手可以保持统一音色，气声/长音/说唱/耳语、强压缩/EQ/混响、Demucs 分离与低码率都会影响读数；高级 AI 也可能把口音、语气、咬字一起模仿好而不触发脱耦。</b></p>
    <table class="tech-table"><thead><tr><th>分项（权重）</th><th>怎么测</th><th>为什么可能指向 AI / 拟态脱耦</th><th>什么时候失灵或误报</th></tr></thead><tbody>
      <tr><td><b>① 韵律—构音耦合（60%）</b></td><td>16 kHz 单声道，50 ms 步长 / 0.50 s 窗（步进 0.25 s），只统计有效浊音窗（窗内浊音 ≥50%、活跃 ≥60%、有效浊音帧 ≥15），时长 3–60 s，最少 4 个有效窗、2.0 s 浊音。先对 F0 做 150 ms 盒式平滑压制 4–8 Hz 颤音；窗内 P10–P90 算：音高跨度 <span class="mono">f0_span_st</span>、响度跨度 <span class="mono">db_span_db</span>、明亮度（<span class="mono">log2(谱质心 Hz)</span> 中位）跨度 <span class="mono">bright_span_oct</span>；表层韵律 <span class="mono">P = 0.40×c01((f0_span_st−1.2)/4.0) + 0.35×c01((db_span_db−2.5)/8.0) + 0.25×c01((bright_span_oct−0.20)/0.90)</span>。底层构音 <span class="mono">A = 0.50×c01((spd_med−12)/55) + 0.30×c01((fast_ratio−0.10)/0.65) + 0.20×c01((onset_rate−0.6)/4.0)</span>（有有效共振峰对 ≥6 时）；spd = 相邻有效 voiced 帧 <span class="mono">sqrt(ΔF1²+ΔF2²)</span> 截断 0–300 Hz，fast_ratio = spd&gt;25 Hz 比例，onset 为 5 帧平滑起始峰（prominence ≥ max(0.05, 0.35×std)、distance=10）；无共振峰对时回退 <span class="mono">A = 0.30×onset + 0.20×c01(std(hf_ratio)/0.08)</span>。脱耦窗 = <span class="mono">(P ≥ 0.70) 且 (A ≤ 0.35)</span>，且至少 P90 ≥0.55 才给分；累计脱耦秒数 <span class="mono">dec_s</span> 与占有效窗比例 <span class="mono">dec_ratio</span>：≥0.8 s 且占 ≥15% 起算弱疑点、≥2.0 s 且占 ≥25% 才可能强疑点（比例 ≥40% 再加分）。</td><td>真人带口音或投入情绪时，会更用力咬字：共振峰在元音间滑动、塞音/擦音起音密集出现，辅音与元音交替会让构音 A 跟上语调。若一段演唱音高、响度、明亮度都起伏很大（听感“腔调很足、很投入”），但共振峰几乎不怎么移动、快速过渡和辅音起音也很少（A 扁平），更像在平滑人声上后加了语气/腔调，或 AI 只学了腔调外皮没学到构音动作。反向反证：A 中位 ≥0.65 且脱耦占比 ≤5%，或脱耦窗相对其余窗 A 明显提升（ΔA ≥0.10/−8 分或 ≥0.06/−4 分且脱耦占比 ≤10%），说明咬字在跟腔调配合，会回调分数。</td><td>说唱、念白、长音慢歌、气声、耳语、哼鸣与持续元音本就构音动作少；强压缩、EQ、混响、Demucs 分离、降噪、低码率与伴奏串入会改变共振峰/谱质心；少辅音的字句（全是 a/o 元音）会低估 A；训练有素的歌手能保持统一音色和位置，也可能低 A；高级 AI 把咬字、辅音和腔调一起生成时可以表现正常。本模块不认识口音种类，P/A 只是代理，不是发音学测量。</td></tr>
      <tr><td><b>② 响度—发声力度耦合（40%）</b></td><td>在同一批有效窗上找高动态窗（<span class="mono">db_span_db ≥ 5.0</span>，总数 ≥3）。对每个高动态窗看明亮度跨度 <span class="mono">bright_span_oct</span> 及窗间响度跨度与明亮度跨度的相关 <span class="mono">ρ</span>：脱耦窗 = <span class="mono">(bright_span_oct &lt; 0.12) 或 (bright_span_oct &lt; 0.25 且 |ρ| &lt; 0.30)</span>；累计脱耦秒数 <span class="mono">eff_s</span> 与占比 <span class="mono">eff_ratio</span>：≥0.7 s 且占 ≥18% 起算弱疑点、≥2.0 s 且占 ≥30% 才可能强疑点（比例 ≥45% 再加分）。反证：高动态窗中位 |ρ| ≥0.40 且中位明亮度跨度 ≥0.50 oct 减 10 分；≥0.25 且 ≥0.50 减 6 分。</td><td>真人在歌声里加大发声力度（更响、更冲）时，声门下压与喉部收紧通常会让音色更亮、更实、高频泛音/明亮度增加；如果音量包络大起大落（听感“语气很激动/很会演”），但每个高动态窗里的明亮度跨度都几乎不动、响度与音色也不联动，像只是把音量推子/增益包络拉大，而不是喉咙与共鸣腔真的在为语气发力。</td><td>轻声/气声/头声、刻意保持同一音色的高级演唱、平衡混音与强压缩会稳定音色；响度本身受伴奏、自动增益与分离伪影影响；高动态窗不足 3 个时该分量自动剔除，只剩①时权重归一为 1 并乘 0.85 单模态收缩。亮度和响度的关系不是唯一发声指标，单个分量不能定性。</td></tr>
    </tbody></table>
    <p class="extra-note">评分与档位：两个分量各自从 50 起：脱耦时长加 24/16/9/3 分（弱/中/强/极强档），脱耦占比加 12/8/4 分，附加条件加 4/2 分，反证按上表扣分，clamp 5–95；双分量 <span class="mono">raw = 0.60×S1 + 0.40×S2</span>；仅单层可用时用可用分量并 <span class="mono">×0.85</span>；<span class="mono">conf = clip(0.66 + 0.18×min(1, 有效窗数/24) + (0.10 if 共振峰可用比例 ≥0.50), 0.66, 0.92)</span>；<span class="mono">score = 50 + (raw − 50)×conf</span>。<b>强疑点</b>需 raw ≥64 且（脱耦秒数 ≥2.0 或响度脱耦 ≥2.0 s）；<b>弱疑点</b>需 raw ≥56 且（≥0.8 s 或 ≥0.7 s）；未过弱门槛分数封顶 55，未过强门槛封顶 63.5；score ≤42.5 且有反证 →「未发现拟态脱耦（自然模式）」，否则「常见范围」。所有脱耦窗合并为最多 12 条事件（按持续时长降序），每条带起止时间、时域范围与读数说明，并自动进入顶部证据链、悬浮窗旁注与可回放切片。</p>
    <p class="extra-note"><b>工程校准（不是准确率声明）：</b>历史缓存去重 21 段唯一人声（含真人演唱与既有 AI 样本）全部为 natural/normal（score 41.9–46.3，脱耦 0–0.25 s，无 strong/weak）；合成场景：固定 F1/F2、无辅音、F0 ±5.5 半音 / 响度 ±8.5 dB 的表层韵律滤镜（14 s）→ suspicious 73.2；仅响度包络演语气（F0=220 固定、响度 ±6.5 dB，12 s）→ strong 81.3（单层、置信度 0.782）；时变 F1/F2 + 60 个辅音噪声簇 + 音高/响度起伏的自然有咬字对照 → normal 45.6；稳态长音（8 s）与 1.5 s 短音频 → 不适用。阈值与权重仍属小样本工程校准，<b>尚无确认真实 AI 模仿口音/语气阳性样本做验证</b>，欢迎社区贡献带标签的方言口音/戏腔/情绪语气 AI 样本与真人反例；该模块不改写综合 AI 概率，检出高分必须回放切片排除演唱风格、修音混音与滤镜影响。</p>
  </section>

  <section class="panel tech-block reveal" style="margin-top:16px">
    <h2>${icon('wave', 19)} 气口—长句长音生理一致性：超长不换气、气口短促能否撑起随后的连续发声（视频/音频，0–100 疑点倾向，v1.24 新增）</h2>
    <p class="extra-note" style="margin-top:0">针对「AI 假唱无气口、超长一句话或超长单音超出常见人类生理常模；视频里的气口与音频停顿不对应，或气口短促压根撑不起随后的超长音」：在能量/浊音连续段上寻找超长连续乐句与持续单音，并对照段前换气停顿、可见吸气口型与支撑比；有视频时再检查长音中疑似张口吸气但音频不断、音频有吸气声但画面闭口。<b>边界：只分析声画前 60 秒；肺活量个体差异大，训练有素歌手、特殊呼吸技巧、录音剪辑/拼接可能突破常模；口周张开只是可见代理，不是胸腹呼吸或肺活量测量，支撑比不是呼吸生理测量；尚无确认 AI 阳性样本校准强/弱门槛。只作旁证，不改 AV 五分量、声画置信度与综合 AI 概率。</b></p>
    <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么可能指向 AI / 气口失配</th><th>什么时候失灵或误报</th></tr></thead><tbody>
      <tr><td><b>① 超长连续乐句 / 持续单音（45%）</b></td><td>活跃帧 = 浊音占比 &gt;0.5 且响度高于 <span class="mono">max(底噪+6 dB, −42 dB)</span>；桥接 ≤60 ms 闭口，段内间隙 ≤80 ms、活跃占比 ≥80%。<b>连续乐句</b> ≥12 s 起疑、≥20 s 明显、≥30 s 极端；<b>持续单音</b> ≥10 s 起疑、≥16 s 明显、≥24 s 极端：20 Hz 步长、0.31 s 平滑后音高 5–95% 跨度 ≤2.2 半音且最大偏离中位 ≤1.6 半音（保留 4–8 Hz 常见颤音）。原始分 <span class="mono">raw = 54 + 38×clip((最长 − 10)/20, 0, 1)</span>（单音基线 8 s、跨度 16 s），按最长的乐句/单音取较高者；没有 ≥10 s 连续段且无 ≥8 s 单音时本分量与整体不适用。</td><td>正常人持续发声需要换气；AI 假唱不会疲倦，可生成超出常见肺活量与耗气速度的超长乐句或无限延长单音。连续活跃浊音超过 10–12 秒仍未出现可辨停顿，属于偏离常模的保守疑点。</td><td>训练有素的歌手、循环呼吸/特殊技巧、长尾音混响、延音效果器、伴奏/和声串入会把短停顿填平；快速说唱、人声分离/降噪会改变能量与浊音；片段只有前 60 秒，长歌后段不分析。</td></tr>
      <tr><td><b>② 气口—超长段支撑（35%）</b></td><td>在超长段开始前 1.5 s 内寻找停顿/非浊音换气窗口。前气口 &lt;0.10 s → 无换气窗口；0.10–0.30 s → 短停顿；0.30–0.42 s 且段 ≥14 s → 短停顿。<b>有视频时</b>用口周/下颌代理 <span class="mono">openness = z(gap) + 0.55×z(jawOpen)</span> 找可见吸气：幅度 ≥1.2σ、半宽 ≥0.08 s、内唇间距 ≥1.15 倍基线；深长吸气 ≥2.0σ、半宽 ≥0.30 s、≥1.25 倍；短浅 = 半宽 ≤0.22 s 或 &lt;1.8σ 或 &lt;1.25 倍。<b>支撑比</b> = 连续段时长 ÷ max(前气口或可见吸气半宽, 0.12 s)；35:1 起算偏紧、100:1 明显吃紧。片段从 0 s 起唱因无前文不归责；充分深长吸气给反证。</td><td>换气需要时间：很短的停顿或浅吸气很难支撑随后十几秒以上的连续发声。若超长段前几乎无停顿、或画面只看到短促张口就立刻接超长强声，提示声源不需要真实换气，或口型只是在演换气。</td><td>肺活量个体差异大；鼻吸、侧脸、遮挡、低头、15 fps 抽帧、美颜滤镜会让可见吸气漏检；手持麦挡住口周；停顿可能是句间伴奏/压缩造成；支撑比不是呼吸流量测量。</td></tr>
      <tr><td><b>③ 画面气口—音频对应（20%）</b></td><td>① <span class="mono">audio_breath_no_visual</span>：音频前气口 0.08–0.70 s 内检出吸气样噪声，但画面口型 clear_absent（基本闭合），且后接超长段 ≥10 s；② <span class="mono">visual_gasp_audio_continuous</span>：持续长音内出现疑似张口吸气峰（局部峰 ≥2.8σ、内唇间距 ≥1.6 倍基线、峰 gap ≥0.15、半宽 0.08–0.45 s，相邻 ≤0.8 s 合并、每段最多 5 次），同期音频仍持续活跃（active ≥0.90）且能量无 &gt;2.0 dB 凹陷。每类失配带 <span class="mono">time_range</span> 并进入证据切片。</td><td>真实吸气通常同时有音频气口与可见口型；若声音在吸气而嘴不动，或长音中嘴明显张开吸气而声音毫不断开、毫无能量凹陷，提示音频与画面可能不同源（嘴型门控/对口型）。</td><td>鼻子吸气、闭嘴/微张口吸气、镜头切走、遮挡、低分辨率与 15 fps 会让真实吸气看不见；音响扩声、混响/延迟、分离伪影可在能量上补平短凹陷；只检查口周不是胸腹呼吸。</td></tr>
    </tbody></table>
    <p class="extra-note">评分公式：三分量各得 0–100 原始倾向分（50 = 中性），按 0.45/0.35/0.20 加权；不可用分量自动剔除并重新归一（无视频时仅前两项，置信度 ×0.85）。基础置信度 0.72 + 0.16（有可视分量）+ 时长/事件增益，clamp 在 0.72–1.0；<span class="mono">score = 50 + (raw − 50)×conf</span>。档位：≥64 且满足独立强门槛（证据点 ≥3 且连续段 ≥14 s 或单音 ≥12 s）→ 强疑点；≥56 且满足弱门槛（连续段 ≥12 s 或单音 ≥10 s 或画面失配 ≥2 次）→ 弱疑点；≤42 → 未见异常；其余封顶 55/63.5。没有 ≥10 s 连续段、≥8 s 单音且画面失配 &lt;2 次时返回「不适用」，不显示也不计分。所有事件都带起止时间，自动进入顶部证据链、悬浮窗旁注与可回放切片。</p>
    <p class="extra-note"><b>工程校准（不是准确率声明）：</b>从 16 个历史视频任务缓存中按音频去重得到 12 段唯一真人视频，最长连续演唱 2.57–7.11 s、最长同音高单音 1.1–3.3 s，全部低于起疑线并返回「不适用」（无误报、不计分）；历史任务 <span class="mono">24087f542c30</span> 重跑完整流水线，本模块可用但不适用（最长连续 3.97 s），AV 分与综合概率不变。合成场景（25 s 连续同音 + 0.2 s 停顿/浅吸气 → strong ~77.9；14 s 连续段 + 0.2 s 前气口无可见吸气 → weak ~63.0；充分深吸气 → neutral ~56.0）用于验证门槛与防误报逻辑。<b>尚未获得确认 AI 阳性样本用于校准强/弱门槛</b>，欢迎社区贡献带标签的 AI 无气口/超长音样本与真人长气口反例。</p>
  </section>

  <section class="panel tech-block reveal" style="margin-top:16px">
    <h2>${icon('visual', 19)} 辅音口型—声学失配：齿音/唇音/舌音的发声体态，在音频里有没有真的发声（视频，0–100 失配倾向，v1.23 新增）</h2>
    <p class="extra-note" style="margin-top:0">针对「齿音、唇音、舌音的发声体态/口型状态出现了，但音频里未体现」：真人在持续演唱中发辅音，画面口型与同期音频的辅音声学标记必须互相印证；若画面出现明确的闭唇、展唇窄口露齿或中性唇短暂收窄，而同一时刻的声音仍是一段平滑持续的元音，就可能是“口型在演咬字、声音没在发这个音”。本模块把<b>可见口型事件</b>与<b>通用辅音声学标记</b>分开测量，失配时给出事件时间范围与原视频切片。<b>边界：MediaPipe 478 点不含舌头关键点，不能识别翘舌/平舌（zh/ch/sh 与 z/c/s）、看不到舌尖或真正舌位，「舌音」只是中性唇短暂收窄的可见口型代理，不是唇语或语音识别；15 fps 抽帧、手持麦/手指遮挡、侧脸低头、口罩胡须、美颜磨皮、低分辨率、Demucs 人声分离、降噪、去齿音（de-esser）、压缩、混响、展唇元音/微笑、抿唇、刻意对口型与无声默唱都可能造成漏检或误报。只作旁证，不改 AV 五分量、声画置信度与综合 AI 概率。</b></p>
    <table class="tech-table"><thead><tr><th>分量（权重）</th><th>怎么测</th><th>为什么可能指向 AI / 口型不同源</th><th>什么时候失灵或误报</th></tr></thead><tbody>
      <tr><td><b>① 唇音体态—声学（40%）</b></td><td>在 15 fps 人脸网格上用内唇间距/眼距（gap）找持续 1–6 帧（约 0.04–0.44 s）的短时闭唇/唇齿接近事件，阈值 <span class="mono">close_thr = clip(0.35×本人中位 gap, 0.022, 0.045)</span>；事件前后各约 0.28 s 必须有明显张口回弹（峰值 ≥ max(narrow_thr+0.012, 0.80×上下文张口基线)），且 min gap 相对上下文张口基线下降 ≥ max(0.018, 0.22×基线)。同期音频预期出现至少一种通用辅音标记：能量凹陷 ≥3 dB（或事件均值下降 ≥2 dB 且非浊音占比 ≥15%）、起音峰值 z≥2.6 且有能量/质心/高频配合、3–8 kHz 高频擦音占比 ≥22%（或跳升 ≥0.10 且 ≥1.8×基线）、非浊音占比 ≥18% 且谱平坦度/谱质心/高频有跳变。</td><td>发 b/p/m/f 时上下唇必须真正闭合或唇齿接近，气流/振动会短暂中断或产生摩擦；音频同步应出现短暂能量凹陷、爆破起音或 /f/ 摩擦噪声。若画面闭唇动作明确，而音频完全没有这些标记、前后仍在大声持续演唱，可能就是口型在演、声音没停。</td><td>说话/唱歌中的抿唇、闭口哼鸣、换气后闭口、句尾收口、镜头切换；手持麦或手挡住嘴唇；15 fps 可能漏掉 1 帧以内的快速闭唇；Demucs、降噪、压缩与混响会削弱能量凹陷/起音；美颜磨皮让内唇关键点变飘。</td></tr>
      <tr><td><b>② 齿音体态—声学（35%）</b></td><td>在同一批短时窄口事件上，于事件帧 ±1 帧内取唇宽/眼距（lipw）峰值，要求相对本人中位与稳健尺度（MAD，下限 0.05）的 <span class="mono">z ≥ 0.65</span> 且相对 ±0.28 s 上下文唇宽变化 <span class="mono">≥ 0.035</span>；圆唇（bs_pucker 高于 max(0.45, 本人中位数+0.18)）默认排除，除非展唇极强（z≥1.20 且 Δ≥0.060）。像素可用时要求事件帧内唇轮廓里亮色组织占比 ≥30% 或暗腔 ≤35%（且非“暗腔 &gt;55% 又无亮组织”），即看起来在露齿/露舌体；像素缺失时只接受强展唇几何（z≥0.85 且 Δ≥0.055）。音频侧只认齿音应有标记：高频擦音标记、非浊音噪声标记，或带高频跳升 ≥0.04 / 谱质心比 ≥1.10 的爆破（塞擦音）；<b>单纯能量凹陷不算齿音标记</b>。</td><td>发 z/c/s/zh/ch/sh 等齿龈/舌尖前擦音、塞擦音时，嘴角常向两边展平、开口变窄并露出牙齿，同时声道狭窄处产生高频湍流（3–8 kHz 擦音能量抬升或非浊音噪声）。若画面反复出现“展唇窄口 + 露齿”的体态，同期音频却既无高频擦音也无噪声/爆破，更像只在做咬字口型而音频是平滑元音。</td><td>i/e 等展唇元音、微笑、咧嘴说话、牙齿亮相也会展唇；正常齿音在 15 fps 下可能只占不到 1 帧而漏检；Demucs、降噪、去齿音（de-esser）、蓝牙/平台低通与混音会直接抹掉 3–8 kHz 擦音；内唇像素亮度会受牙齿/牙套、红唇、暗光/过曝与美颜影响；看不到舌尖与平翘舌差别。</td></tr>
      <tr><td><b>③ 舌音可见口型代理—声学（25%）</b></td><td>不满足闭唇也不满足展唇、且不圆唇（pucker 不高）的短时窄口事件，记为“舌音可见口型代理”；与唇音相同，预期音频出现能量凹陷、起音峰值、高频擦音或非浊音噪声之一。MediaPipe 478 点没有舌头关键点，本项<b>不能</b>识别 d/t/n/l/r 或平翘舌，只能把“嘴唇中性、短时收窄后又回弹”当作可见咬字动作。</td><td>发 d/t/n/l/r 等舌音时，舌尖/舌叶需要短促接触或靠近上齿龈，往往伴随短暂气流阻断（能量凹陷、爆破起音）或摩擦噪声；如果画面可见中性唇短促收窄，音频却完全没有阻断/起音/擦音、仍是连续元音，可作为口型与辅音声学不同步的旁证。</td><td>闭口音、边音、儿化、快速连读与弱咬字可能不产生明显能量凹陷；圆唇元音被排除但中性唇收窄也可能是普通元音过渡；最关键的是看不到舌头，不能判断是否真的在发舌音；遮挡、侧脸、滤镜、15 fps 与音频后处理都会影响。</td></tr>
      <tr><td><b>候选事件门槛与持续演唱约束</b></td><td>候选口型事件 = 绝对窄口（<span class="mono">gap ≤ narrow_thr = clip(0.55×中位 gap, 0.042, 0.082)</span>）∪ 相对本人局部张口基线的短时明显收窄（±0.42 s 窗口、排除 ±0.075 s 后的中位基线 ≥0.055，事件 ≤0.74×基线且下降 ≥0.022）；1 帧空隙可桥接，事件时长限 0.04–0.44 s。每个事件要求：两侧约 0.32 s 内浊音占比均 ≥45%，两侧中位响度均高于 <span class="mono">max(底噪+8 dB, −42 dB)</span>，事件前后 ±0.28 s 都有张口回弹。只有<b>持续演唱中的短时动作</b>进入统计，句尾闭口、换气、间奏、静音不参与。</td><td>把评估限制在“前后都在持续大声演唱，中间只有零点几秒的辅音口型动作”，可以排除换气、句尾收口、间奏抿唇等正常动作；相对局部基线收窄用来捕获没有闭到绝对阈值、但相对周围张口仍明显收窄的辅音动作。</td><td>慢歌长音、气声/假声/轻声、闭嘴哼鸣、说唱快速咬字或本来就很少做明显口型动作的歌手，可评估事件会少于 4 次而返回“不适用”；15 fps 抽帧只能捕获持续 ≥1 帧（约 67 ms）的动作；镜头切走/人脸丢失会减少事件。</td></tr>
    </tbody></table>
    <p class="extra-note">评分公式：逐类统计可评估事件数 N 与失配数 M（失配 = 该事件同期音频完全没有该类应有的辅音标记），单类原始分 <span class="mono">raw = 50 + 40×clip((M/N − 0.35)/0.55, −1, +1)</span>，事件数置信收缩 <span class="mono">conf = min(1, N/6)</span>，单类指数 <span class="mono">score = 50 + (raw − 50)×conf</span>；每类至少 2 次可评估事件才生成分量，可用类别按 0.40/0.35/0.25 重新归一（仅单一类别可用时权重为 1，并乘 0.85 单模态收缩）；总可评估事件少于 4 次时直接返回“不适用”。<b>失配次数/时长门槛：</b>失配累计 ≥3 次且 ≥0.30 s 才允许升级弱疑点，否则指数封顶 55；≥5 次、失配率 ≥55% 且累计 ≥0.50 s 才允许升级强疑点，否则封顶 63.5。档位：≥64 且达强门槛 →「辅音体态—声学明显失配」；≥56 且达弱门槛 →「弱疑点」；≤42 且失配率 ≤25% →「较匹配」；其余「常见范围」。所有失配与匹配事件都带起止时间；失配事件自动进入顶部证据链与证据切片悬浮窗，可点击回放“切片”。</p>
    <p class="extra-note"><b>工程回归（不是准确率声明）：</b>在 10 段历史有脸真人视频样本的缓存特征上回归，7 段达到可评估门槛（4–14 次事件），失配指数 30.4–41.5，全部为「较匹配/自然」，失配率 0–22%，未触发弱/强疑点；其余 3 段仅检出 2–3 次短时口型动作，返回「不适用」。这些缓存来自带完整音轨的真实演唱片段，只能说明阈值对现有真人样本保守；<b>尚未获得“口型在演咬字、音频为平滑元音”的确认 AI 样本做阳性验证</b>，强/弱疑点门槛仍需更多带明确对照的样本校准。该模块只作旁证，不改写 AV 五分量、声画置信度与综合 AI 概率；任何失配都必须回放对应切片核对遮挡、滤镜、口型表演与音频后处理。</p>
  </section>

  <div class="section-head"><div><div class="eyebrow">CALIBRATION V1.9</div><h2>歌曲融合校准：为什么有些「明显是 AI」的旧分偏低，现在怎么改</h2><p>不是所有 AI 都低，而是旧歌曲融合存在一个可定位的系统性稀释：<b>弱模型权重过高、混音视角压过强人声证据、整曲模型权重过低</b>。v1.9 用「跨源强一致证据下限」修正，不重新训练模型、不提高普通人样本的分数。</p></div></div>
  <div class="tech-grid-2">
    <section class="panel tech-block reveal">
      <h2>${icon('target', 19)} 旧取值的三个问题（实测数据）</h2>
      <table class="tech-table"><thead><tr><th>问题</th><th>旧取值</th><th>实测后果</th></tr></thead><tbody>
        <tr><td><b>① Spectra 在歌声上域偏移明显，却占歌曲 33% 权重</b></td><td>歌曲权重 AASIST4 0.52 / Spectra 0.33 / SOFIA 0.15；Spectra 论文 EER 7.70%，是 AASIST4（4.05%）的近两倍</td><td>4322：人声 AASIST4 95.9%（16/16 窗）但 Spectra 18.9%（2/16），人声融合被压到 76.6%；混音 Spectra 7.7% 把 AASIST4 70.8% 拖到 42.0%。e0ce：人声 AASIST4 94.2%（31/31 窗），混音 Spectra 10.2% 把混音融合压到 45.9%。</td></tr>
        <tr><td><b>② 双视角冲突时 65% 压向混音</b></td><td>冲突折中：原始混音 65% / 分离人声 35%</td><td>4322 人声 76.6 / 混音 42.0 → 55.1%；e0ce 人声 82.4 / 混音 45.9 → 60.7%；f969 人声 61.6 / 混音 29.1 → 39.8%。AI 整曲往往把合成人声嵌在密集伴奏里，混音被伴奏掩蔽并不意味着人声是真。</td></tr>
        <tr><td><b>③ 整曲 AI 模型权重只有 0.10 + ±0.40 logit 上限</b></td><td>weight 0.10 / cap 0.40</td><td>AST-Music 对 4322 99.99%、e0ce 100%、f969 99.5% 判 AI，但分别只把音频分从 55.1→64.7、60.7→69.7、39.8→49.7。另需注意它并非万能：真唱倾向 f5f5 被它判 99.5%，所以不能单独提权。</td></tr>
        <tr><td><b>④ SOFIA 单分支仅 15% 权重且接近随机</b></td><td>SOFIA 公开 SONICS F1 56.5（单分支）</td><td>它对多数样本给 53–56%，接近 50 中性；只把它当「不反对 AI」的弱约束，不能当强证据或强反证。</td></tr>
        <tr><td><b>⑤ 语气/共鸣等 0–100 旁证不进入融合</b></td><td>prosody 0.52 只用于解释排序</td><td>所以 4322「语气共鸣 45.8」不代表「模型认为真」，只代表这一路启发式没有发现异常；它本来就不该直接抬分。真正问题是主融合把强模型证据稀释了。</td></tr>
      </tbody></table>
      <p class="extra-note">旧版对已确认或高度一致的 AI 样本：0b740 87.5、23840 90.47、9f1c 92.68、ea22 92.38、08438 87.5、2146 84.85 并不低；真正被压到 50–67 的是 4322 64.66、e0ce 66.95、f969 49.69，以及略低于 85 的 67b3 80.22。</p>
    </section>
    <section class="panel tech-block reveal reveal-d1">
      <h2>${icon('shield', 19)} v1.9 跨源强一致证据下限（仅歌曲，只保下限不重复加分）</h2>
      <table class="tech-table"><thead><tr><th>档位 / 下限</th><th>必须同时满足的独立条件</th><th>设计理由</th></tr></thead><tbody>
        <tr><td><b>强一致 → 下限 86%</b></td><td>时长 ≥12 s；AASIST4 分离人声 ≥90% 且 ≥90% 窗口过半；SOFIA 分离人声 ≥45%（不反对）；整曲 AST-Music ≥90%</td><td>AASIST4 是 EER 4.05% 的主模型，在整段人声上持续高置信；SOFIA 未反对；整曲模型从另一条输入（混音频谱）独立支持。三者同向时，旧版 65/35 折中与低权重没有理由把结果压回疑似/中间档。</td></tr>
        <tr><td><b>中高一致 → 下限 74%</b></td><td>时长 ≥12 s；AASIST4 分离人声 ≥65% 且 ≥65% 窗口过半；Spectra 分离人声 ≥50% 且 ≥50% 窗口过半；SOFIA ≥45%；AST-Music ≥90%</td><td>三个语音/歌声模型在分离人声上都不反对且多数窗口过半，整曲模型强支持；即使混音视角被伴奏或低码率压低，证据已足以进入「疑似 AI 合成」而非「难以判定」。</td></tr>
        <tr><td><b>不触发</b></td><td>任一条件不满足；非歌曲；时长不足 12 s；整曲模型不可用</td><td>完全保留原融合分。例如 b0b1（AST-Music 0.25%、Spectra 人声 19.8%）与 f5f5（AASIST4 人声 55.8%）均不触发，仍为 28.6% / 25.58% 的真人倾向。</td></tr>
      </tbody></table>
      <p class="extra-note">回归：4322 64.66→86.0、e0ce 66.95→86.0、67b3 80.22→86.0、f969 49.69→74.0；0b740 87.5、23840 90.47、9f1c 92.68、ea22 92.38、08438 87.5、2146 84.85 不变；真唱/真人倾向 f5f5 25.58、b0b1 28.6 不变。此规则是当前小样本上的保守工程校准，不是大规模学习型 stacking；长期仍应用更多带标签的真唱、AI 翻唱、AI 整曲与翻录样本做交叉验证，并按生成器类型分桶校准。</p>
    </section>
  </div>

  <div class="section-head"><div><div class="eyebrow">SIX DIMENSIONS</div><h2>六维声学取证：原理、实测与局限</h2><p>所有指标都在本机用 NumPy/SciPy/librosa/WavLM 实时计算；不同内容类型会自动降权或标记不可测。</p></div></div>
  <section class="panel panel-pad reveal" style="overflow-x:auto">
    <table class="tech-table"><thead><tr><th style="min-width:120px">维度</th><th>测什么 / 怎么算</th><th>为什么可能指向 AI</th><th>什么时候会失灵</th><th style="width:96px">进入判决？</th></tr></thead><tbody>
      <tr><td><b>① 频谱天花板</b></td><td>全带 Welch 功率谱；比较 8 / 11.025 / 12 / 16 / 20 / 22.05 / 24 kHz 两侧 1/3 倍频程能量差、99.5% 功率带宽、截止以上数字零能量比例；v1.3 起结合有损编码与码率判断是否为编码器原生低通。</td><td>16–32 kHz 内部采样率的声码器上采样到 44.1/48 kHz 后，在内部奈奎斯特频率形成 20–60 dB 陡峭断崖。</td><td>宽带电话（16 kHz）、低码率 MP3/AAC（如 48 kb/s AAC 原生低通约 12 kHz）、降噪/低通、源文件本身低采样率。编码器可解释时按中性处理；歌曲混音上不作 AI 证据。</td><td>旁证 / 解释（受编码混杂时中性）</td></tr>
      <tr><td><b>② 谐波与声源纹理</b></td><td>40 ms 自相关估计 HNR 中位数/离散度；1024 点谱平坦度；活跃帧底噪（P10）；浊音帧占比。</td><td>声码器逐帧合成周期谐波与噪声激励，容易得到过高且平稳的 HNR、极低谱平坦度、数字静音底噪。</td><td>录音棚近讲、专业降噪、高保真演唱、端到端 48 kHz 生成器。</td><td>弱旁证</td></tr>
      <tr><td><b>③ 微韵律与基频稳定性</b></td><td>60–900 Hz 自相关 F0；在相邻且变化 &lt;1.5 半音的浊音帧上计算帧间基频/幅度变化率（jitter/shimmer 代理）、P10–P90 语调跨度（半音）、F0 标准差、浊音段数量。</td><td>只有「语调动态明显过窄 + 微扰偏低 + 数字静音底噪」多项同时极端时，才作为弱 AI 线索（54–62）；语调宽广且微扰正常只给偏真实弱线索（36）；其余一律中性 50。</td><td>现代扩散/流匹配 TTS 已有自然语调起伏，与真人大量重叠；歌唱颤音、专业播音、噪声会影响帧间变化率。10 ms 帧间代理不是临床逐周期 jitter，不能直接对比 0.5–2% 的文献值。</td><td>弱旁证，多数为中性</td></tr>
      <tr><td><b>④ 说话人一致性</b></td><td>每 2 s 片段用 WavLM X-Vector 提 512 维 L2 归一化嵌入；算片段—全局中心相似度、P10、相邻相似度中位数与 &lt;0.62 的持续断崖。</td><td>拼接不同说话人、局部替换或克隆身份漂移会产生音色相似度骤降，此时标为中性观察并列出切换时间点；<b>音色一致在真人录音与单音色 AI 克隆中都会出现，因此不计分</b>。</td><td>多说话人对白、合唱、重混响、变声；一致的 AI 克隆也会通过。</td><td>中性观察（不计分）</td></tr>
      <tr><td><b>⑤ 瞬态、接缝与相位</b></td><td>5 ms STFT：&gt;5.5 kHz 孤立能量尖峰 + 谱通量尖峰 = 瞬态；250 ms 窗 P10 RMS 持续台阶 = 底噪断层；<b>只有两者在 ±150 ms 内共定位</b>才计为硬接缝事件；相位增量圆集中度仅作描述。</td><td>硬剪接/局部替换常在同一位置同时留下宽带点击与底噪台阶；≥2 处共定位事件才给弱 AI 线索（56–66）。</td><td>孤立瞬态多为爆破音/齿音/呼吸，孤立底噪起伏多来自停顿或房间声变化，均不计分（我们在真实 LibriSpeech 上实测到 1–3 处这类误报，因此引入共定位约束）；无接缝不代表真实。</td><td>弱旁证（≥2 处共定位）</td></tr>
      <tr><td><b>⑥ 元数据与来源</b></td><td>FFmpeg + mutagen 读取容器/编码/标签/文件名，对 AI 工具关键词做 ASCII 整词匹配（只查标签值和文件名，不查字段名），检查转码词、采集词与左右声道一致性。</td><td>encoder/comment/文件名直接记录 Suno、ElevenLabs、RVC、So-VITS 等工具时是明确来源线索。</td><td>元数据可被清除、改写或重封装；FFmpeg 标签在正常转码里极常见；未解析 C2PA 凭证。v1.3 修复 description→descript、audio→udio 的子串误报，并在证据中给出实际命中位置。</td><td>仅命中 AI 工具名时作来源旁证</td></tr>
    </tbody></table>
  </section>

  <div class="tech-grid-2" style="margin-top:16px">
    <section class="panel tech-block reveal">
      <h2>${icon('music', 19)} 歌声与歌曲：我们做的额外处理</h2>
      <p>现有语音深伪检测基准几乎都是「干净说话人语音」。学术研究（GenuVoice，ACL Findings 2026）显示，在歌唱深伪集 CtrSVDD 上，语音训练的检测器 EER 会恶化到 <b>37%–62%</b>；AI 音乐平台（Suno、Udio、Mureka 等）的歌声在混音、颤音、和声与重压缩下与语音差异巨大。</p>
      <ul>
        <li><b>自动内容路由：</b>AST-AudioSet 对全片多段 10 秒片段做多标签识别，Singing 概率高时自动进入歌曲路径；也可手动强制指定。</li>
        <li><b>Demucs htdemucs 人声分离：</b>44.1 kHz 双声道输入，分离出 vocals 轨后再送检测；频谱三联图与声学取证基于分离人声，避免伴奏的高频与鼓点污染。</li>
        <li><b>SOFIA-RawNet2 歌声专项（权重 15%）：</b>在南科大/央音/复旦 SOFIA 工作的 RawNet2 分支上做合成歌曲人声判别，检查点与 70 MB RawNet2 预训练权重均在本机加载；单分支在域外 SONICS 的 F1 仅 56.5，本机多段直播歌声实测也集中在 50–56%，因此 1.2.0 将权重由 32% 下调为 15%，仅作辅助参考并整体下调置信度。若 SOFIA 权重缺失，系统会把歌声权重自动归一化回 AASIST4 61% / Spectra 39%，并在结果中明确标记「歌声专项未启用」。</li>
        <li><b>结论要降级阅读：</b>歌曲路径会施加域外惩罚；对 AI 歌声的漏判/误判风险明显高于说话，界面与报告都会显式提示。</li>
      </ul>
    </section>
    <section class="panel tech-block reveal reveal-d1">
      <h2>${icon('target', 19)} 公开基准与已知边界</h2>
      <table class="tech-table"><thead><tr><th>测试集</th><th>AASIST4 EER</th><th>说明</th></tr></thead><tbody>
        <tr><td>15 个公开测试集汇总</td><td><b>4.05%</b></td><td>官方汇总；均值 EER 2.15%，部分集在训练分布内</td></tr>
        <tr><td>ASVspoof 2019 LA</td><td><b>0.05%</b></td><td>英文 TTS/VC 经典基准，较易</td></tr>
        <tr><td>In-the-Wild</td><td><b>0.98%</b></td><td>真实网络深伪，更接近实战</td></tr>
        <tr><td>ADD 2022</td><td><b>8.09%</b></td><td>中文多场景对抗伪造，明显变难</td></tr>
        <tr><td>ASVspoof 5</td><td><b>10.34%</b></td><td>众包真实声学条件 + 新攻击类型</td></tr>
        <tr><td>歌唱深伪 CtrSVDD（文献）</td><td><b>37%–62%</b></td><td>语音模型迁移到歌声普遍失效（GenuVoice 对比）</td></tr>
      </tbody></table>
      <p style="margin-top:10px">这些数字说明两件事：第一，AASIST4 在近域说话人语音上很强；第二，换到真实野生环境、对抗攻击或歌声后错误率会升到不能忽视的水平。<b>EER 不等于准确率</b>，也不代表你这一个文件的可信度。</p>
    </section>
  </div>

  <div class="section-head"><div><div class="eyebrow">PITCH · VISUAL · AUDIO-VISUAL</div><h2>三路专项取证：修音检测、画面 AI 检测与声画一致性</h2><p>三路结果独立于语音 AI 概率：修音描述「人声是否被硬音高校正」，画面描述「视频帧是否由生成模型产生」，声画一致性描述「口型/表情是否由这段声音驱动」，各自给出 0–100 分量、证据与局限。</p></div></div>
  <div class="tech-grid-2">
    <section class="panel tech-block reveal">
      <h2>${icon('sliders', 19)} 修音（音高校正）检测：原理与评分</h2>
      <p>硬修音把连续的人声音高吸附到十二平均律的半音网格上。我们用 <b>torchcrepe-full（CREPE 卷积网络，16 kHz、10 ms 帧移、65–1000 Hz）</b>提取逐帧 F0，转成 MIDI 半音后检测三类物理痕迹：</p>
      <ul>
        <li><b>半音量化紧致度（42 分）：</b>浊音段先做 5 帧中值 + 3 帧均值平滑（抑制神经跟踪器 7–10 音分的逐帧抖动），再计算相对最近半音的残差：|残差| ≤ 10 音分帧占比、残差标准差 σ、圆集中度 R。硬修音会把这些帧压到 90% 以上、σ 降到 10 音分左右。</li>
        <li><b>音高平台化（28 分）：</b>70 ms 滚动窗内音高标准差 ≤ 5.5 音分记为「水平平台」，统计平台帧占比、最长平台时长；持续音被拉平后几乎是一条水平线。</li>
        <li><b>阶梯式瞬跳（22 分）：</b>在<b>原始 F0</b> 上测两个平台间 15%→85% 的过渡帧数；≤55 ms 记为瞬跳（硬修音 10–40 ms，自然滑音通常 80–200 ms）。</li>
        <li><b>颤音缺失（8 分）：</b>≥350 ms 持续音中，经线性去趋势后 4–8 Hz、12–95 音分的周期性调制是否仍存在；强 Auto-Tune 常把颤音一并抹平。</li>
      </ul>
      <p><b>本机合成对照校准：</b>合成 16 音符 8.96 s 对照语音（自然版：110 ms 余弦滑音 + 5.6 Hz ±34 音分颤音 + 起音 scoop；硬修音版：半音网格 + 1.2 音分量化抖动、无滑音/颤音），自然版得分 <b>10.5 / 100（未发现）</b>，硬修音版 <b>86.7 / 100（高度疑似，置信度 89.9）</b>（v1.4 固定 torchcrepe 随机 dither 种子后的可复现数值：同一人声轨重复跟踪 F0 完全一致）。</p>
      <p class="muted" style="font-size:12px">阈值表：≥70 高度疑似修音 · 50–69 疑似 · 30–49 弱痕迹 · &lt;30 未发现 · 支撑不足时最高只给 48。纯音乐/无有效浊音帧返回「不适用」。<b>局限：</b>该分数是经合成对照校准的启发式信号取证，尚未在版权标注的修音歌曲数据集上评测；轻修音（只修个别音）、深度颤音/强混响、说唱/念白、高音假声、游戏语音变声器、压缩编码都会影响 F0 轨迹，可能漏检或误报；它只说明「有音高校正痕迹」，不等同于 AI 生成。</p>
    </section>
    <section class="panel tech-block reveal reveal-d1">
      <h2>${icon('layers', 19)} 视频画面 AI 检测：模型选型与实测</h2>
      <p>视频先由 FFmpeg 均匀抽取最多 <b>12 帧</b>，逐帧送两套独立图像生成检测器，在 <b>logit 空间按 0.80 / 0.20 加权融合</b>，再用 logit 均值聚合全片（不是简单平均百分数），同时用 OpenCV Haar 检测最大人脸并外扩 30% 裁剪，交给 Smaug 复算人脸区域概率。</p>
      <table class="tech-table"><thead><tr><th>候选模型</th><th>角色 / 权重</th><th>本机实测与取舍</th></tr></thead><tbody>
        <tr><td><b>Smaug AI Image Detector</b><br><span class="muted">Abacus.AI · 439M · Apache-2.0</span></td><td>主判别 · 0.80</td><td>Gemma-2 视觉编码器 + 线性头，3×528×528 裁剪。本机 AI 图 99.99%，清晰真实照片 0.01–0.08%；AI 视频测试 12/12 帧判 AI（融合 99.87%），真实视频 10/12 帧判真实（融合 0.16%）。</td></tr>
        <tr><td><b>CommunityForensics DeepfakeDet-ViT</b><br><span class="muted">OpenSight / 密歇根大学 · ViT-S/384 · MIT</span></td><td>独立复核 · 0.20</td><td>4803 种生成器、270 万样本训练。本机真实照片误报极低，但与 Smaug 方向偶尔一致而强度不稳，因此只作次要复核、缺失时权重自动归一化。</td></tr>
        <tr><td><b>AI-vs-Deepfake-vs-Real-Siglip2</b><br><span class="muted">已淘汰</span></td><td>不参与</td><td>本机 11 张公开图片中 10 张真实照片被它判成 AI（7）或深伪（3），无法接受，已从评分移除。</td></tr>
        <tr><td><b>Mesmer（2026 基准）</b><br><span class="muted">未采用</span></td><td>—</td><td>官方基准称 Smaug 对 6 个最新闭源生成器 TPR@1%FPR 为 61.3%，Mesmer 为 90.7%；但 Mesmer 需 PE-Core-G14-448 + L14 双骨干约 8.8 GB 权重、许可 CC BY-NC-SA，超出本机 16 GB 显存与交付范围。</td></tr>
      </tbody></table>
      <p style="margin-top:10px"><b>证据分层：</b>① 全画面逐帧融合 P(AI)；② 人脸裁剪区域复核（验证「全画面高 + 人脸也高」，不是换脸鉴定）；③ 美颜/磨皮滤镜干扰评估（v1.14：肤色掩膜的皮肤梯度比与平坦皮肤占比 → 0–100 疑似指数；≥60 且有效人脸帧 ≥3 时，不把「人脸区域复核偏高」当作局部 AI 人脸线索）；④ 帧间一致度（多少帧 ≥50%、模型一致度）；⑤ 容器标签关键词仅作旁证不计分。判决档：≥85% 高度疑似 AI 画面 · 65–85% 疑似 · 35–65% 混杂 · 15–35% 倾向真实 · &lt;15% 高度倾向真实。</p>
      <p class="muted" style="font-size:12px"><b>美颜干扰指标（v1.14）：</b>对 Haar 最大人脸框内做 YCrCb 肤色掩膜并统一缩放到 256 px 宽；<code>grad_ratio = 皮肤 Sobel 梯度中位 / 人脸强边缘 p95</code>，<code>flat_frac = 皮肤中梯度 &lt; max(1.2, 0.03×p95) 的占比</code>，<code>美颜疑似分 = 100×(0.60×clip((0.22−grad_ratio)/0.12) + 0.40×clip((flat_frac−0.08)/0.17))</code>。≥60「美颜/磨皮滤镜疑似」、35–59「可能有轻度美颜/平滑」、&lt;35「未见明显美颜/磨皮特征」；有效人脸帧 &lt;3 时不可用。实测样本：美颜明显的真实主播 50377901 为 96.8（原「人脸区域疑似 AI 98.5%」降级为美颜干扰，全画面 1.37% 不变）；未通过人脸复核的普通美颜样本 f5f5 为 78.2；干净样本 ea22 为 0；遮挡重、仅 1 个有效人脸帧的新样本 191a 判不可用。它只是像素启发式，不是美颜相机识别或换脸鉴定；舞台柔光、过曝、低分辨率、平台压缩、天生细腻皮肤、浓妆与遮挡都会影响取值。</p>
      <p class="muted" style="font-size:12px"><b>局限：</b>画面检测是逐帧图像取证，不判断真实人物身份是否被换脸；口型与声音的同步由独立的「声画跨模态一致性」模块处理（需检出稳定人脸）。低分辨率、强压缩、竖图放大裁剪、3D/CG、重度滤镜和平台二次编码都可能造成误报或漏检。</p>
    </section>
  </div>

  <div class="section-head"><div><div class="eyebrow">REFERENCES</div><h2>论文、模型卡与开源权重</h2><p>以下为方法设计直接依据的公开资料；模型许可与商用限制请以原始仓库为准。</p></div></div>
  <section class="panel panel-pad reveal"><div class="ref-list">
    <div class="ref-item"><b>AASIST4（2026-12）</b>：AASIST4: Generalizing Speech Anti-Spoofing with W2V-BERT 2.0 and Graph Attention. arXiv:2612.23279 · 权重 lab260/AASIST4（CC BY-NC 4.0）· <a href="https://huggingface.co/lab260/AASIST4" target="_blank" rel="noopener">huggingface.co/lab260/AASIST4</a></div>
    <div class="ref-item"><b>Spectra-AASIST3（2026-12）</b>：XLS-R 300M + KAN-AASIST，同论文与同一训练混合集 · 权重 lab260/Spectra-AASIST3（CC BY-NC 4.0）· <a href="https://huggingface.co/lab260/Spectra-AASIST3" target="_blank" rel="noopener">huggingface.co/lab260/Spectra-AASIST3</a></div>
    <div class="ref-item"><b>Speech Anti-Spoofing Arena / Deepfake-Eval-2024</b>：统一第三方评测框架，统计 2026 年 12 月时 62 个公开系统的跨数据集表现 · arXiv:2503.17577 · <a href="https://arxiv.org/abs/2503.17577" target="_blank" rel="noopener">arxiv.org/abs/2503.17577</a></div>
    <div class="ref-item"><b>AST-ASVspoof5（实测对照，已从默认投票淘汰）</b>：MattyB95，Audio Spectrogram Transformer fine-tuned on ASVspoof 5 · <a href="https://huggingface.co/MattyB95/AST-ASVspoof5-Synthetic-Voice-Detection" target="_blank" rel="noopener">huggingface.co/MattyB95/AST-ASVspoof5-Synthetic-Voice-Detection</a>（BSD-3-Clause）——本地 7 样本实测出现域外标签反转，详见上文说明。</div>
    <div class="ref-item"><b>MIT/ast-finetuned-audioset-10-10-0.4593</b>：AudioSet 527 类音频标记，用于内容路由（BSD-3-Clause）· arXiv:2104.01778</div>
    <div class="ref-item"><b>WavLM / WavLM-Base-Plus-SV</b>：Chen et al., WavLM: Large-Scale Self-Supervised Pre-Training for Full Stack Speech Processing（arXiv:2110.13900）；X-Vector 权重 microsoft/wavlm-base-plus-sv（MIT）</div>
    <div class="ref-item"><b>SOFIA（2026-06）</b>：Synthetic song detection with multi-expert feature mixture · arXiv:2606.16612 · <a href="https://github.com/homura23/SOFIA" target="_blank" rel="noopener">github.com/homura23/SOFIA</a>；数据 MUSIC8K（CC BY 4.0）</div>
    <div class="ref-item"><b>GenuVoice（ACL Findings 2026）</b>：A Unified Feature Mixture Framework for Joint Speech and Singing Deepfake Detection；报告歌唱集 CtrSVDD 上语音模型 EER 37%–62% 的域差距。</div>
    <div class="ref-item"><b>Demucs v4 / htdemucs</b>：Rouard et al., Hybrid Transformers for Music Source Separation（ICASSP 2023）；权重取自 facebookresearch/demucs 官方发布（MIT）。</div>
    <div class="ref-item"><b>Smaug AI Image Detector（2026-10）</b>：Abacus.AI，Gemma-2 视觉编码器 + 线性判别头，OpenFake Reddit AUC 0.973 / Core 0.991（Apache-2.0）· <a href="https://huggingface.co/Abacus-AI/Smaug-AI-Image-Detector" target="_blank" rel="noopener">huggingface.co/Abacus-AI/Smaug-AI-Image-Detector</a></div>
    <div class="ref-item"><b>CommunityForensics（CVPR 2025）</b>：DeepfakeDet-ViT，4803 种生成器、270 万张训练样本（MIT）· <a href="https://huggingface.co/openSight/CommunityForensics-DeepfakeDet-ViT" target="_blank" rel="noopener">huggingface.co/openSight/CommunityForensics-DeepfakeDet-ViT</a></div>
    <div class="ref-item"><b>CREPE（ICASSP 2018）</b>：Kim et al., Crepe: A Convolutional Representation for Pitch Estimation；本机通过 torchcrepe 0.0.24 调用 full 模型（16 kHz、10 ms 帧移）· <a href="https://github.com/marl/crepe" target="_blank" rel="noopener">github.com/marl/crepe</a></div>
    <div class="ref-item"><b>MediaPipe Face Landmarker（2026）</b>：Google MediaPipe Tasks Vision，478 个 3D 人脸关键点、VIDEO 模式逐帧跟踪（Apache-2.0），本机使用 1.5.0 独立库与 face_landmarker.task 模型；用于口型开合、唇宽、眼裂、抬眉与头部位移特征。</div>
    <div class="ref-item"><b>LPC 共振峰与元音—构音约束</b>：12 阶线性预测（预加重 0.97、Hamming 窗 25 ms、Levinson–Durbin + 多项式求根）估计 F1/F2；开口元音 F1 较高、闭口元音 F1 较低的声学—语音学关系用于「元音开口度—口型开合」耦合检验。</div>
    <div class="ref-item"><b>Mesmer（2026 基准，未采用）</b>：Smaug 对 6 个最新闭源生成器 TPR@1%FPR 61.3%，Mesmer 90.7%；需 8.8 GB 双骨干且 CC BY-NC-SA，超出本机 16 GB 显存预算。</div>
  </div></section>

  <div class="ethics-banner reveal">
    <h3>${icon('shield', 18)} 使用边界与伦理</h3>
    <ul>
      <li><b>只做辅助取证，不做有罪判决：</b>结果不能单独用于辞退、处罚、诉讼举证或公开指控；高影响决策请结合原始文件、拍摄/录制链、平台凭证与人工听审。</li>
      <li><b>不要用来伪造或规避检测：</b>本工具用于识别合成语音/假唱，不得用于制造虚假证据、骚扰他人或规避平台审核。</li>
      <li><b>保护隐私：</b>音视频可能包含个人信息；本工具只在本机处理，但请妥善保管导出的报告与原始素材，分享前先取得授权。</li>
      <li><b>非商业许可：</b>AASIST4 与 Spectra-AASIST3 权重为 CC BY-NC 4.0，本项目默认仅供个人学习、研究与内部验证；商用请先联系原作者取得授权或替换为商用许可模型。</li>
      <li><b>结果可复现：</b>每份 JSON 报告保留了各模型窗口分数、阈值、声学指标与权重；发现异常请优先保存原始文件与报告编号。</li>
    </ul>
  </div>`;
  window.scrollTo({ top: 0 });
}

/* ==========================================================================
   历史记录
   ========================================================================== */
async function renderHistory(token) {
  cleanupResultCharts();
  $('#app').innerHTML = `
  <div class="history-head reveal"><div><div class="eyebrow">ARCHIVE</div><h1>检测记录</h1><p>${isPublicMode() ? '公开体验版不展示全站历史，保护每位用户的上传隐私；请保存本次报告链接，到期后自动删除。' : '保存在本机 <span class="mono">data/jobs</span> 的取证报告；点击卡片重新打开完整结果，不会重复消耗 GPU。'}</p></div><button class="btn btn-ghost" id="histRefresh" type="button">${icon('refresh', 15)} 刷新</button></div>
  <div id="historyBody"><div class="empty-state"><div class="es-ico">${icon('clock', 26)}</div><h3>读取历史记录…</h3></div></div>`;
  const rf = $('#histRefresh'); if (rf) rf.addEventListener('click', () => renderHistory(++state.routeToken));
  let jobs = [];
  try { const res = await fetch('/api/jobs?limit=60'); const data = await res.json(); jobs = data.jobs || []; } catch (e) {}
  if (token !== undefined && token !== state.routeToken) return;
  const body = $('#historyBody'); if (!body) return;
  if (!jobs.length) {
    body.innerHTML = isPublicMode()
      ? `<div class="empty-state reveal"><div class="es-ico">${icon('history', 26)}</div><h3>公开版不保留个人历史列表</h3><p>检测完成后请收藏或复制结果页链接（${Number(state.publicConfig?.retention_hours) || 24} 小时内有效）；上传的文件和报告到期会自动删除。</p><a class="btn btn-primary" href="#/">${icon('bolt', 16)} 去检测一段声音</a></div>`
      : `<div class="empty-state reveal"><div class="es-ico">${icon('history', 26)}</div><h3>还没有检测记录</h3><p>上传第一段音频或视频，或点击「实时麦克风」现场录一段；完成的报告会自动出现在这里。</p><a class="btn btn-primary" href="#/">${icon('bolt', 16)} 去检测第一段声音</a></div>`;
    return;
  }
  body.innerHTML = `<div class="history-grid">${jobs.map((j, i) => {
    const tone = ['ai', 'ai_soft', 'real', 'real_soft', 'neutral'].includes(j.verdict_tone) ? j.verdict_tone : 'neutral';
    const pct = j.content_type === 'music' || j.p_ai == null ? '—' : `${Math.round(j.p_ai)}%`;
    const dt = (j.created_at || '').replace('T', ' ').slice(0, 16);
    return `<article class="history-card tone-${tone} reveal" style="animation-delay:${Math.min(i * 0.035, 0.3)}s" data-job="${esc(j.id)}"><div class="hist-bar"></div><div class="hist-main"><div class="hist-name" title="${esc(j.filename)}">${esc(j.filename)}</div><div class="hist-sub"><span>${esc(dt)}</span><span>·</span><span>${(Number(j.duration) || 0).toFixed(1)} s</span><span>·</span><span>${esc(j.live ? '麦克风' : j.has_visual ? '视频 · 音轨+画面' : (j.is_video ? '视频抽轨' : '音频'))}</span></div><div class="hist-tags"><span class="chip ${tone.startsWith('ai') ? 'ai' : tone.startsWith('real') ? 'real' : 'neutral'}">${esc(j.verdict_label || '结果')}</span><span class="chip">${esc(j.type_label || '')}</span>${j.confidence != null ? `<span class="chip">置信度 ${Math.round(j.confidence)}</span>` : ''}${j.pitch_score != null ? `<span class="chip ${Number(j.pitch_score) >= 50 ? 'ai' : 'real'}">修音 ${Math.round(j.pitch_score)}</span>` : ''}${j.visual_p_ai != null ? `<span class="chip ${Number(j.visual_p_ai) >= 50 ? 'ai' : 'real'}">画面 AI ${Number(j.visual_p_ai).toFixed(1)}%</span>` : ''}${j.av_score != null ? `<span class="chip ${Number(j.av_score) >= 56 ? 'ai' : Number(j.av_score) <= 44 ? 'real' : 'neutral'}">声画 ${Math.round(Number(j.av_score))}${j.av_adjusted ? ' · 已调整' : ''}</span>` : ''}</div></div><div class="hist-pct"><b>${pct}</b><span>综合 AI 概率</span></div>${isPublicMode() ? '' : `<button class="hist-del" data-del="${esc(j.id)}" type="button" title="删除记录">${icon('trash', 12)}</button>`}</article>`;
  }).join('')}</div>`;
  $$('#historyBody .history-card').forEach((card) => card.addEventListener('click', (e) => { if (e.target.closest('[data-del]')) return; location.hash = `#/result/${card.dataset.job}`; }));
  $$('#historyBody [data-del]').forEach((b) => b.addEventListener('click', async (e) => {
    e.stopPropagation();
    if (!confirm('删除这份本机检测报告？原始素材和分析结果会一起移除。')) return;
    try { await fetch(`/api/jobs/${b.dataset.del}`, { method: 'DELETE' }); toast('已删除', 'ok'); renderHistory(++state.routeToken); } catch (err) { toast('删除失败', 'err'); }
  }));
}

/* ==========================================================================
   实时麦克风
   ========================================================================== */
const MIC_SPEEDO = { W: 480, H: 300, cx: 240, cy: 168, R: 134, start: Math.PI * 5 / 6, sweep: Math.PI * 4 / 3 };
let MIC_ALARM_PCT = 70; // 由后端 mic_ready.alarm_on_pct 同步
const MIC_CHART_HINT_FAST = '声学初筛 0.25 s/次仅作参考（非 AI 概率）；约 5–6 秒后双旗舰模型接管主表盘';
function micColorFor(pct) {
  const v = clamp(Number(pct) || 0, 0, 100);
  if (v >= 80) return '#ff5f6d';
  if (v >= MIC_ALARM_PCT) return '#ff9f5a';
  if (v >= 50) return '#f4c45c';
  if (v >= 30) return '#58d8d0';
  return '#35e0c8';
}
function micVerdictFor(pct, active = true) {
  if (!active) return '等待声音';
  const v = clamp(Number(pct) || 0, 0, 100);
  if (v >= 80) return '高度可疑';
  if (v >= MIC_ALARM_PCT) return '可疑偏高';
  if (v >= 50) return '需要留意';
  if (v >= 30) return '可疑度偏低';
  return '暂未见异常';
}
function openMic() {
  stopDemoAudio();
  if (isRemoteCompute()) {
    toast('当前为远程算力模式：实时麦克风仍需本机算力，请上传文件检测，或在「算力设置」切回本机算力。', 'err');
    return;
  }
  const modal = $('#micModal'); modal.classList.remove('hidden');
  resetMicUI();
  startMicGaugeLoop();
  refreshMicDevices(false);
  fetch('/api/warmup', { method: 'POST' }).catch(() => {});
}
function closeMicSession(keepStatus = false) {
  const m = state.mic;
  if (!m) return;
  m.sending = false; m.active = false;
  if (m.gaugeRaf) { cancelAnimationFrame(m.gaugeRaf); m.gaugeRaf = 0; }
  if (m.timer) { clearInterval(m.timer); m.timer = null; }
  closeMicAppSocket(m);
  if (m.proc) { try { m.proc.disconnect(); } catch (e) {} m.proc.onaudioprocess = null; }
  if (m.src) { try { m.src.disconnect(); } catch (e) {} }
  if (m.ctx) { try { m.ctx.close(); } catch (e) {} }
  if (m.stream) { m.stream.getTracks().forEach((t) => { try { t.stop(); } catch (e) {} }); }
  if (m.ws && m.ws.readyState <= 1) { try { m.ws.close(); } catch (e) {} }
  const card = $('#micModal .mic-card'); if (card) card.classList.remove('is-alert');
  state.mic = null;
}
function resetMicUI() {
  closeMicSession();
  state.mic = {
    ws: null, stream: null, ctx: null, proc: null, src: null, active: false, sending: false, finalizing: false,
    startedAt: 0, timer: null, windows: [], models: {}, lastPct: 0, inRate: 0, chunks: [], total: 0, sampleRate: 48000,
    deviceLabel: '', rawMode: true, localRecording: null, appWs: null, appPid: 0,
    fastTrace: [], fastCount: 0, fastPct: 0, rawPct: 0, fastActive: false, silentStreak: 0, gotFirstFast: false, gotFirstModel: false,
    modelPct: null, modelLatency: null, modelAt: 0, primaryMode: 'warmup', currentMode: '',
    targetPct: 0, needlePct: 0, needleVel: 0, peakPct: 0, hasData: false, lastShownPct: -1, lastShownVerdict: '',
    audioLevel: 0, gaugeRaf: 0, gaugeBgKey: '', gaugeBg: null, lastTs: 0, chartHint: MIC_CHART_HINT_FAST,
  };
  const pctEl = $('#micPct'); if (pctEl) { pctEl.textContent = '--'; pctEl.style.color = ''; pctEl.style.textShadow = ''; }
  const verdictEl = $('#micVerdict'); if (verdictEl) { verdictEl.textContent = '等待开始'; verdictEl.style.color = ''; verdictEl.style.borderColor = ''; }
  const peakEl = $('#micPeak'); if (peakEl) peakEl.textContent = '--';
  const modeEl = $('#micMode'); if (modeEl) { modeEl.className = 'speedo-mode'; modeEl.innerHTML = '<i></i>双旗舰模型分析中'; }
  const modelState = $('#micModelState'); if (modelState) { modelState.textContent = '等待 4 秒窗口'; modelState.className = ''; }
  const card = $('#micModal .mic-card'); if (card) card.classList.remove('is-alert');
  $('#micCanvasEmpty')?.classList.remove('hidden');
  $('#micCanvasEmpty').textContent = '声音接入后，可疑度曲线会从这里向右滚动';
  $('#micChartHint').textContent = MIC_CHART_HINT_FAST;
  $('#micTimer').textContent = '00:00'; $('#micWindows').textContent = '0'; $('#micLatency').textContent = '—';
  $('#micStartBtn').classList.remove('hidden'); $('#micStopBtn').classList.add('hidden'); $('#micAgainBtn').classList.add('hidden');
  $('#micStartBtn').disabled = false; $('#micStopBtn').disabled = false; $('#micStopBtn').textContent = '停止并生成完整报告';
  const st = $('#micStatus'); st.className = 'mic-status'; st.textContent = micPrivacyHint();
  const micActions = $('#micFileActions'); if (micActions) micActions.classList.add('hidden');
  const micLevel = $('#micLevelBar'); if (micLevel) micLevel.style.transform = 'scaleX(0.02)';
  $('#micModels').innerHTML = ['aasist4', 'spectra'].map((k) => `<div class="mm-row" data-mm="${k}"><span class="nm">${MODEL_SHORT[k]}</span><div class="track"><div class="fill"></div></div><span class="val">—</span></div>`).join('');
  drawMicChart();
  drawMicSpeedoFrame(performance.now());
}
function micSetStatus(text, isErr = false) { const el = $('#micStatus'); el.textContent = text; el.className = 'mic-status' + (isErr ? ' err' : ''); }
function micSetButtons(mode) {
  const start = $('#micStartBtn'), stop = $('#micStopBtn'), again = $('#micAgainBtn');
  start.classList.toggle('hidden', mode !== 'idle');
  stop.classList.toggle('hidden', mode !== 'active');
  again.classList.toggle('hidden', mode !== 'done' && mode !== 'error');
}
function micRefreshModeBadge(m) {
  const badge = $('#micMode'); if (!badge || !m) return;
  const mode = m.modelPct != null ? 'model' : 'warmup';
  if (m.currentMode !== mode) {
    badge.innerHTML = mode === 'model' ? '<i></i>双旗舰复核 · 模型主导' : '<i></i>双旗舰模型分析中';
    badge.classList.toggle('is-model', mode === 'model');
    m.currentMode = mode;
  }
}
function setMicGaugeTarget(pct) {
  const m = state.mic; if (!m) return;
  const v = clamp(Number(pct) || 0, 0, 100);
  m.targetPct = v;
  if (m.hasData && v > m.peakPct) {
    m.peakPct = v;
    const peakEl = $('#micPeak'); if (peakEl) peakEl.textContent = String(Math.round(v));
  }
}
function startMicGaugeLoop() {
  const m = state.mic; if (!m || m.gaugeRaf) return;
  m.lastTs = 0;
  const tick = (ts) => {
    const mm = state.mic; if (!mm) return;
    drawMicSpeedoFrame(ts);
    mm.gaugeRaf = requestAnimationFrame(tick);
  };
  m.gaugeRaf = requestAnimationFrame(tick);
}
function micBuildSpeedoBackground(bg) {
  const G = MIC_SPEEDO, cx = G.cx, cy = G.cy, R = G.R;
  const ctx = bg.getContext('2d');
  ctx.setTransform(bg.width / G.W, 0, 0, bg.height / G.H, 0, 0);
  ctx.clearRect(0, 0, G.W, G.H);
  const glow = ctx.createRadialGradient(cx, cy, 12, cx, cy, R + 42);
  glow.addColorStop(0, 'rgba(46,94,136,.20)');
  glow.addColorStop(.62, 'rgba(13,28,45,.07)');
  glow.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = glow; ctx.fillRect(0, 0, G.W, G.H);
  ctx.beginPath(); ctx.arc(cx, cy, R, G.start, G.start + G.sweep);
  ctx.lineWidth = 22; ctx.strokeStyle = 'rgba(110,145,180,.10)'; ctx.stroke();
  ctx.beginPath(); ctx.arc(cx, cy, R - 23, G.start, G.start + G.sweep);
  ctx.lineWidth = 1; ctx.strokeStyle = 'rgba(130,170,205,.14)'; ctx.stroke();
  const segs = [[0, 20, '#2fd7c4'], [20, 40, '#58d8d0'], [40, 60, '#f0c35a'], [60, 80, '#ff9a55'], [80, 100, '#ff5c6b']];
  for (const [a, b, col] of segs) {
    const a0 = G.start + G.sweep * (a / 100) + (a > 0 ? 0.014 : 0);
    const a1 = G.start + G.sweep * (b / 100) - (b < 100 ? 0.014 : 0);
    ctx.beginPath(); ctx.arc(cx, cy, R, a0, a1);
    ctx.lineWidth = 9; ctx.lineCap = 'butt'; ctx.strokeStyle = col; ctx.globalAlpha = .32; ctx.stroke(); ctx.globalAlpha = 1;
  }
  for (let i = 0; i <= 100; i += 2) {
    const a = G.start + G.sweep * i / 100;
    const major = i % 10 === 0;
    const r1 = R - 13, r2 = major ? R - 28 : R - 21;
    ctx.strokeStyle = micColorFor(i); ctx.globalAlpha = major ? .92 : .44; ctx.lineWidth = major ? 2.2 : 1.05;
    ctx.beginPath(); ctx.moveTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1); ctx.lineTo(cx + Math.cos(a) * r2, cy + Math.sin(a) * r2); ctx.stroke();
  }
  ctx.globalAlpha = 1; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ctx.font = '700 13px "Bahnschrift", Consolas, monospace';
  [0, 20, 40, 60, 80, 100].forEach((i) => {
    const a = G.start + G.sweep * i / 100, r = R - 48;
    ctx.fillStyle = micColorFor(i); ctx.globalAlpha = .86;
    ctx.fillText(String(i), cx + Math.cos(a) * r, cy + Math.sin(a) * r);
  });
  ctx.globalAlpha = 1;
  ctx.font = '700 9px "Bahnschrift", Consolas, monospace';
  ctx.fillStyle = 'rgba(130,160,190,.55)';
  ctx.fillText('VOICETRACE · LIVE SUSPICION', cx, 17);
  ctx.beginPath(); ctx.arc(cx, cy, 24, 0, Math.PI * 2); ctx.fillStyle = 'rgba(5,10,17,.92)'; ctx.fill();
  ctx.lineWidth = 1.2; ctx.strokeStyle = 'rgba(130,170,205,.2)'; ctx.stroke();
}
function drawMicSpeedoFrame(ts) {
  const m = state.mic; if (!m) return;
  const canvas = $('#micSpeedo'); if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  if (rect.width < 10 || rect.height < 10) return;
  const dpr = Math.min(2.5, window.devicePixelRatio || 1);
  const pw = Math.round(rect.width * dpr), ph = Math.round(rect.height * dpr);
  if (canvas.width !== pw || canvas.height !== ph) { canvas.width = pw; canvas.height = ph; m.gaugeBgKey = ''; }
  const key = `${pw}x${ph}`;
  if (m.gaugeBgKey !== key) {
    const bg = document.createElement('canvas'); bg.width = pw; bg.height = ph;
    micBuildSpeedoBackground(bg); m.gaugeBg = bg; m.gaugeBgKey = key;
  }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, pw, ph);
  if (m.gaugeBg) ctx.drawImage(m.gaugeBg, 0, 0);
  ctx.setTransform(pw / MIC_SPEEDO.W, 0, 0, ph / MIC_SPEEDO.H, 0, 0);
  const dt = m.lastTs ? Math.min(0.05, Math.max(0.001, (ts - m.lastTs) / 1000)) : 0.016;
  m.lastTs = ts;
  for (let s = 0; s < 2; s++) {
    const acc = (m.targetPct - m.needlePct) * 92 - m.needleVel * 13.5;
    m.needleVel += acc * dt / 2; m.needlePct += m.needleVel * dt / 2;
  }
  m.needlePct = clamp(m.needlePct, -2.5, 102.5);
  const disp = clamp(m.needlePct, 0, 100);
  const active = m.hasData && m.primaryMode === 'model' && m.modelPct != null;
  const color = micColorFor(disp);
  const G = MIC_SPEEDO, cx = G.cx, cy = G.cy, R = G.R;
  const tremble = disp >= 68 ? (Math.sin(ts * 0.022) * 0.34 + Math.sin(ts * 0.047) * 0.15) * ((disp - 68) / 32) : 0;
  const angle = G.start + G.sweep * (disp + tremble) / 100;
  if (m.hasData && disp > 0.25) {
    const grad = ctx.createLinearGradient(cx - R, 0, cx + R, 0);
    grad.addColorStop(0, '#35e0c8'); grad.addColorStop(.35, '#8fd88a'); grad.addColorStop(.62, '#f4c45c'); grad.addColorStop(.82, '#ff9a55'); grad.addColorStop(1, '#ff5c6b');
    ctx.save(); ctx.beginPath(); ctx.arc(cx, cy, R, G.start, angle);
    ctx.strokeStyle = grad; ctx.lineWidth = 10; ctx.lineCap = 'butt';
    ctx.shadowBlur = 14 + disp * 0.08; ctx.shadowColor = color; ctx.globalAlpha = active ? .96 : .5; ctx.stroke(); ctx.restore();
    const tx = cx + Math.cos(angle) * R, ty = cy + Math.sin(angle) * R;
    const rg = ctx.createRadialGradient(tx, ty, 0, tx, ty, 25);
    rg.addColorStop(0, color + 'cc'); rg.addColorStop(.36, color + '55'); rg.addColorStop(1, color + '00');
    ctx.fillStyle = rg; ctx.beginPath(); ctx.arc(tx, ty, 25, 0, Math.PI * 2); ctx.fill();
  }
  const lvl = clamp(m.audioLevel || 0, 0, 1);
  if (active) {
    ctx.save(); ctx.beginPath(); ctx.arc(cx, cy, R + 13, G.start, angle);
    ctx.strokeStyle = color; ctx.globalAlpha = .09 + lvl * .23; ctx.lineWidth = 1.4 + lvl * 2.2; ctx.stroke(); ctx.restore();
  }
  if (active && disp >= 78) {
    const pulse = (Math.sin(ts * 0.008) + 1) / 2;
    ctx.save(); ctx.beginPath(); ctx.arc(cx, cy, R, G.start, G.start + G.sweep);
    ctx.strokeStyle = `rgba(255,95,109,${0.05 + 0.13 * pulse})`; ctx.lineWidth = 19; ctx.stroke(); ctx.restore();
  }
  if (active && disp >= 58) {
    const intensity = clamp((disp - 55) / 35, 0, 1), n = Math.round(6 + intensity * 16);
    ctx.save(); ctx.globalCompositeOperation = 'lighter';
    for (let i = 0; i < n; i++) {
      const phase = ((ts * 0.00045 * (0.6 + intensity * 0.9) + i * 0.618) % 1);
      const a = angle + (i - (n - 1) / 2) * 0.05 + Math.sin(i * 2.7 + phase * 6.28) * 0.03;
      const rad = R + 10 + phase * 22;
      ctx.globalAlpha = (1 - phase) * 0.55 * intensity; ctx.fillStyle = micColorFor(58 + (i % 5) * 10);
      ctx.beginPath(); ctx.arc(cx + Math.cos(a) * rad, cy + Math.sin(a) * rad, 1.1 + phase * 1.8, 0, Math.PI * 2); ctx.fill();
    }
    ctx.restore();
  }
  ctx.save(); ctx.translate(cx, cy); ctx.rotate(angle);
  ctx.shadowColor = color; ctx.shadowBlur = 10 + disp * 0.12;
  const ng = ctx.createLinearGradient(-26, 0, R - 10, 0);
  ng.addColorStop(0, 'rgba(110,140,170,.6)'); ng.addColorStop(.55, '#e8f2ff'); ng.addColorStop(1, color);
  ctx.fillStyle = ng;
  ctx.beginPath(); ctx.moveTo(-28, -3.6); ctx.lineTo(R - 30, -2.0); ctx.lineTo(R - 18, 0); ctx.lineTo(R - 30, 2.0); ctx.lineTo(-28, 3.6); ctx.closePath(); ctx.fill();
  ctx.shadowBlur = 0; ctx.strokeStyle = 'rgba(255,255,255,.38)'; ctx.lineWidth = .8;
  ctx.beginPath(); ctx.moveTo(-20, 0); ctx.lineTo(R - 24, 0); ctx.stroke(); ctx.restore();
  ctx.save();
  const hg = ctx.createRadialGradient(cx - 5, cy - 6, 1, cx, cy, 22);
  hg.addColorStop(0, '#3a536c'); hg.addColorStop(.55, '#16283b'); hg.addColorStop(1, '#06101a');
  ctx.fillStyle = hg; ctx.beginPath(); ctx.arc(cx, cy, 20, 0, Math.PI * 2); ctx.fill();
  ctx.lineWidth = 1.5; ctx.strokeStyle = 'rgba(170,205,235,.45)'; ctx.stroke();
  ctx.beginPath(); ctx.arc(cx, cy, 7.5, 0, Math.PI * 2); ctx.fillStyle = active ? color : '#57708c';
  ctx.shadowColor = color; ctx.shadowBlur = active ? 10 : 0; ctx.fill(); ctx.restore();
  const pctEl = $('#micPct'), verdictEl = $('#micVerdict');
  if (m.hasData && active) {
    const rounded = Math.round(disp);
    const verdict = micVerdictFor(disp, true);
    if (pctEl && m.lastShownPct !== rounded) {
      pctEl.textContent = String(rounded); pctEl.style.color = color; pctEl.style.textShadow = `0 0 24px ${color}55`; m.lastShownPct = rounded;
    }
    if (verdictEl && m.lastShownVerdict !== verdict) {
      verdictEl.textContent = verdict; verdictEl.style.color = color; verdictEl.style.borderColor = color + '66'; m.lastShownVerdict = verdict;
    }
    const badge = $('#micMode'); if (badge) badge.classList.toggle('is-alert', disp >= 80);
    const card = $('#micModal .mic-card'); if (card) card.classList.toggle('is-alert', disp >= 80);
  } else if (m.hasData) {
    // 首窗模型结果到达前（或连续无人声清空后）：只显示电平与「分析中」，不把声学初筛数字当 AI 分数
    if (m.lastShownPct !== -2) {
      m.lastShownPct = -2; m.lastShownVerdict = '';
      if (pctEl) { pctEl.textContent = '--'; pctEl.style.color = '#BFD4E6'; pctEl.style.textShadow = 'none'; }
      if (verdictEl) { verdictEl.textContent = m.fastActive ? '分析中…' : '等待人声'; verdictEl.style.color = '#BFD4E6'; verdictEl.style.borderColor = 'rgba(191,212,230,.4)'; }
    }
    const badge = $('#micMode'); if (badge) badge.classList.remove('is-alert');
    const card = $('#micModal .mic-card'); if (card) card.classList.remove('is-alert');
  } else if (m.lastShownPct !== -1) {
    if (pctEl) { pctEl.textContent = '--'; pctEl.style.color = ''; pctEl.style.textShadow = ''; }
    if (verdictEl) { verdictEl.textContent = '等待开始'; verdictEl.style.color = ''; verdictEl.style.borderColor = ''; }
    const card = $('#micModal .mic-card'); if (card) card.classList.remove('is-alert');
    m.lastShownPct = -1; m.lastShownVerdict = '';
  }
}
function resampleTo16k(inp, inRate) {
  if (Math.abs(inRate - 16000) < 50) return inp.slice();
  const ratio = inRate / 16000; const outLen = Math.floor(inp.length / ratio); const out = new Float32Array(outLen);
  for (let i = 0; i < outLen; i++) { const pos = i * ratio; const i0 = Math.floor(pos); const f = pos - i0; const a = inp[i0] || 0, b = inp[Math.min(i0 + 1, inp.length - 1)] || a; out[i] = a + (b - a) * f; }
  return out;
}
async function startMic() {
  const m = state.mic; if (!m || m.active) return;
  maybeRequestNotifyPermission();
  $('#micStartBtn').disabled = true;
  const sel = $('#micDevice');
  const deviceId = sel ? sel.value : 'default';
  const raw = $('#micRawMode') ? $('#micRawMode').checked : true;
  const isApp = isAppSourceValue(deviceId);
  const appPid = isApp ? appPidFromValue(deviceId) : 0;
  const appLabel = isApp ? appSourceLabel(deviceId) : '';
  micSetStatus(isApp
    ? `正在加载模型并准备监听应用「${appLabel}」的声音（无需虚拟声卡、不占用麦克风）…`
    : '正在加载模型并请求音频输入设备权限（可选实体麦克风 / 虚拟声卡 / 跳线）…');
  try { await fetch('/api/warmup', { method: 'POST' }); } catch (e) {}
  if (isApp) {
    if (!appPid) {
      if (state.mic === m) { $('#micStartBtn').disabled = false; micSetStatus('所选应用无效，请点「刷新设备」后重新选择应用。', true); }
      return;
    }
    if (state.mic !== m) return;
    m.appPid = appPid; m.deviceLabel = appLabel || '应用声音'; m.rawMode = raw;
  } else {
    let stream;
    try {
      stream = await requestAudioInputStream(deviceId, raw);
    } catch (e) {
      if (state.mic !== m) return;
      $('#micStartBtn').disabled = false;
      micSetStatus(audioInputErrorMessage(e, '实时检测'), true);
      return;
    }
    if (state.mic !== m || $('#micModal').classList.contains('hidden')) {
      try { stream.getTracks().forEach((t) => t.stop()); } catch (e) {}
      return;
    }
    m.stream = stream; m.rawMode = raw;
    const track = stream.getAudioTracks()[0];
    m.deviceLabel = (track && track.label) || (sel && sel.selectedOptions[0] ? sel.selectedOptions[0].textContent.replace(/\s*·.*$/, '') : '音频输入设备');
    refreshMicDevices(false).catch(() => {});
  }
  micSetStatus(isApp ? `正在连接实时推理通道并接入应用「${m.deviceLabel}」…` : (isPublicMode() ? '正在连接实时推理通道…' : '正在连接本机实时推理通道…'));
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  let ws;
  try { ws = new WebSocket(`${proto}://${location.host}/ws/mic`); } catch (e) { micSetStatus('无法连接实时推理服务', true); closeMicSession(); return; }
  m.ws = ws;
  ws.onopen = () => {
    try {
      if (m.appPid) beginAppCapture(m.appPid, m.deviceLabel);
      else beginCapture();
    } catch (e) { micSetStatus(`音频采集启动失败：${e.message || e}`, true); closeMicSession(); }
  };
  ws.onmessage = (ev) => handleMicMessage(ev);
  ws.onerror = () => { if (state.mic && !state.mic.finalizing) { micSetStatus('实时通道连接失败，请关闭后重试', true); micSetButtons('error'); } };
  ws.onclose = () => { const mm = state.mic; if (mm && mm.active) { mm.sending = false; } };
}
function closeMicAppSocket(m) {
  const aws = m && m.appWs;
  if (!aws) return;
  m.appWs = null;
  aws.onmessage = null; aws.onerror = null; aws.onclose = null;
  try { aws.close(); } catch (e) { /* ignore */ }
}
// 应用声音来源：不占用麦克风、不打开浏览器音频设备；把后端进程回环抓到的 16 kHz PCM 直接送入 /ws/mic
function beginAppCapture(pid, label) {
  const m = state.mic; if (!m) return;
  m.active = true; m.sending = true; m.startedAt = Date.now(); m.sampleRate = 16000; m.inRate = 16000;
  micSetButtons('active');
  startMicGaugeLoop();
  micSetStatus(`正在连接应用「${label}」的声音…`);
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  let aws;
  try {
    aws = new WebSocket(`${proto}://${location.host}/ws/app-audio?pid=${encodeURIComponent(pid)}`);
  } catch (e) {
    m.sending = false;
    micSetStatus('无法连接应用声音通道：' + (e && e.message ? e.message : String(e)), true);
    return;
  }
  aws.binaryType = 'arraybuffer';
  m.appWs = aws;
  aws.onmessage = (ev) => {
    const mm = state.mic;
    if (!mm || mm.appWs !== aws) return;
    if (typeof ev.data === 'string') {
      let msg = null;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (!msg) return;
      if (msg.type === 'app_audio_ready') {
        if (mm.active) micSetStatus(`已通过应用「${label}」开始采集（无需虚拟声卡、不占用麦克风）· 正在录制切片并由双旗舰模型分析：约 5–6 秒后给出首个 AI 倾向结果，之后每 0.75 秒更新。应用暂停播放时会自动按静音处理。`);
      } else if (msg.type === 'app_audio_error') {
        mm.sending = false;
        micSetStatus(msg.message || '无法监听该应用的声音，请刷新设备后重试。', true);
        closeMicAppSocket(mm);
      }
      return;
    }
    if (!mm.active || !mm.sending) return;
    let chunk;
    try { chunk = new Float32Array(ev.data); } catch (e) { return; }
    if (!chunk.length) return;
    mm.chunks.push(chunk); mm.total += chunk.length;
    let sum = 0; const step = Math.max(1, Math.floor(chunk.length / 512));
    for (let i = 0; i < chunk.length; i += step) { const v = chunk[i]; sum += v * v; }
    const rms = Math.sqrt(sum / Math.ceil(chunk.length / step));
    const level = clamp(Math.pow(rms * 7.5, 0.72), 0.02, 1);
    mm.audioLevel = mm.audioLevel ? mm.audioLevel * 0.72 + level * 0.28 : level;
    const bar = $('#micLevelBar'); if (bar) bar.style.transform = `scaleX(${level.toFixed(3)})`;
    if (!mm.ws || mm.ws.readyState !== 1) return;
    try { mm.ws.send(chunk.buffer); } catch (e) { /* ignore */ }
  };
  aws.onclose = () => {
    const mm = state.mic;
    if (!mm || mm.appWs !== aws) return;
    mm.appWs = null;
    if (mm.active && !mm.finalizing) {
      mm.sending = false;
      micSetStatus('应用声音通道已断开：被监听的应用可能已退出。本次已采集的声音仍可点击「停止并生成完整报告」。', true);
    }
  };
  const tick = () => { const mm = state.mic; if (!mm) return; const s = Math.floor((Date.now() - mm.startedAt) / 1000); $('#micTimer').textContent = `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; };
  m.timer = setInterval(tick, 300); tick();
}
function beginCapture() {
  const m = state.mic; if (!m) return;
  const Ctx = window.AudioContext || window.webkitAudioContext;
  m.ctx = new Ctx({ sampleRate: 48000 });
  m.inRate = m.ctx.sampleRate || 48000;
  m.sampleRate = m.inRate;
  m.src = m.ctx.createMediaStreamSource(m.stream);
  const proc = m.ctx.createScriptProcessor(2048, 1, 1);
  m.proc = proc;
  proc.onaudioprocess = (e) => {
    const mm = state.mic; if (!mm || !mm.active) return;
    const inp = e.inputBuffer.getChannelData(0);
    const copy = new Float32Array(inp.length); copy.set(inp);
    mm.chunks.push(copy); mm.total += copy.length;
    let sum = 0; const step = Math.max(1, Math.floor(copy.length / 512));
    for (let i = 0; i < copy.length; i += step) { const v = copy[i]; sum += v * v; }
    const rms = Math.sqrt(sum / Math.ceil(copy.length / step));
    const level = clamp(Math.pow(rms * 7.5, 0.72), 0.02, 1);
    mm.audioLevel = mm.audioLevel ? mm.audioLevel * 0.72 + level * 0.28 : level;
    const bar = $('#micLevelBar'); if (bar) bar.style.transform = `scaleX(${level.toFixed(3)})`;
    if (!mm.sending || !mm.ws || mm.ws.readyState !== 1) return;
    const data = resampleTo16k(inp, mm.inRate);
    if (data.length) { try { mm.ws.send(data.buffer); } catch (err) {} }
  };
  m.active = true; m.sending = true; m.startedAt = Date.now();
  m.src.connect(proc); proc.connect(m.ctx.destination);
  micSetButtons('active');
  startMicGaugeLoop();
  micSetStatus(`已通过「${m.deviceLabel || '音频输入设备'}」开始采集 · 正在录制切片并由双旗舰模型分析：约 5–6 秒后给出首个 AI 倾向结果，之后每 0.75 秒更新。`);
  const tick = () => { const mm = state.mic; if (!mm) return; const s = Math.floor((Date.now() - mm.startedAt) / 1000); $('#micTimer').textContent = `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; };
  m.timer = setInterval(tick, 300); tick();
}
function micRecordingStamp(d = new Date()) {
  const p2 = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}${p2(d.getMonth() + 1)}${p2(d.getDate())}_${p2(d.getHours())}${p2(d.getMinutes())}${p2(d.getSeconds())}`;
}
function showMicLocalRecordingActions(rec) {
  const box = $('#micFileActions'); if (!box) return;
  box.classList.remove('hidden');
  const info = $('#micFileInfo');
  if (info) info.textContent = `本次本地录音 ${fmtAudioTime(rec.duration)} · ${rec.deviceLabel || '音频输入设备'}`;
}
function stopMic() {
  const m = state.mic; if (!m || !m.active || m.finalizing) return;
  m.sending = false; m.finalizing = true; m.active = false;
  const chunks = m.chunks.slice(); const total = m.total; const sampleRate = m.sampleRate || 48000; const deviceLabel = m.deviceLabel || '音频输入设备';
  closeMicAppSocket(m);
  if (m.proc) { try { m.proc.disconnect(); } catch (e) {} m.proc.onaudioprocess = null; }
  if (m.src) { try { m.src.disconnect(); } catch (e) {} }
  if (m.stream) m.stream.getTracks().forEach((t) => { try { t.stop(); } catch (e) {} });
  if (m.ctx) { try { m.ctx.close(); } catch (e) {} m.ctx = null; }
  if (m.timer) { clearInterval(m.timer); m.timer = null; }
  if (m.ws && m.ws.readyState === 1) { try { m.ws.send(JSON.stringify({ type: 'stop' })); } catch (e) {} }
  if (total > 0) {
    try {
      const blob = encodeWav16(chunks, total, sampleRate);
      const rec = { blob, filename: `声鉴实时录音_${micRecordingStamp()}.wav`, duration: total / sampleRate, sampleRate, deviceLabel, source: 'live', jobId: null };
      m.localRecording = rec; state.lastRecording = rec; m.chunks = []; m.total = 0;
      showMicLocalRecordingActions(rec);
    } catch (e) { /* 即使本地 WAV 生成失败，仍继续生成完整报告 */ }
  }
  const level = $('#micLevelBar'); if (level) level.style.transform = 'scaleX(0.02)';
  $('#micStopBtn').disabled = true; $('#micStopBtn').textContent = '正在生成完整取证报告…';
  micSetStatus('采集结束。已保留本次本地录音（可保存 WAV 或剪辑另存为）；正在对整段录音做滑窗复算、六维声学取证与频谱图绘制，通常需要几秒钟…');
}
function handleMicMessage(ev) {
  const m = state.mic; if (!m) return;
  let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
  if (msg.type === 'mic_ready') {
    m.liveSep = msg.live_separation === true;
    if (Number.isFinite(Number(msg.alarm_on_pct))) MIC_ALARM_PCT = clamp(Number(msg.alarm_on_pct), 50, 95);
    if (!m.active) micSetStatus('通道已就绪，正在启动采集…');
    else if (m.liveSep && !m.firstModelStatusShown) micSetStatus('已启用 GPU 实时人声分离：先分离人声再送双旗舰模型，每窗约 4 秒、每 0.75 秒推进；首窗结果约 5–6 秒后显示，间奏/无人声短暂保持、连续两窗无人声自动清空旧分。');
    return;
  }
  if (msg.type === 'mic_fast') {
    m.hasData = true;
    m.fastCount += 1;
    m.fastActive = !!msg.active;
    m.fastPct = Number(msg.pct) || 0;
    m.rawPct = Number(msg.raw_pct) || 0;
    const t = Number(msg.t) || 0;
    m.fastTrace.push({ t, pct: m.fastPct, active: !!msg.active });
    if (m.fastTrace.length > 160) m.fastTrace.shift();
    if (m.fastActive) m.silentStreak = 0; else m.silentStreak += 1;
    $('#micWindows').textContent = String(m.fastCount);
    $('#micLatency').textContent = `${Number(msg.latency_ms || 0).toFixed(1)} ms`;
    if (!m.gotFirstFast) {
      m.gotFirstFast = true;
      if (m.fastActive) micSetStatus('已采集到声音，正在录制切片并由双旗舰模型分析：约 5–6 秒后给出首个 AI 倾向结果，之后每 0.75 秒更新。');
      else micSetStatus('已采集到音频，但当前声音过小或没有有效人声；请确认所选麦克风 / 虚拟通道 / 应用声音与输入音量。');
    }
    if (m.modelPct == null) {
      m.primaryMode = 'warmup';
      setMicGaugeTarget(0);
      micRefreshModeBadge(m);
      const ms = $('#micModelState');
      if (ms && !m.gotFirstModel && !ms.classList.contains('is-fail')) {
        ms.className = '';
        ms.textContent = t < 4.0 ? `人声分析中 · ${t.toFixed(1)}s / 4.0s` : '正在完成首个模型窗口…';
      }
    } else if (!msg.active && m.silentStreak >= 8) {
      // 静音超过约 2 秒：不让旧的模型高分一直挂在表盘上
      m.modelPct = null; m.modelLatency = null; m.modelAt = 0; m.primaryMode = 'warmup'; m.currentMode = '';
      setMicGaugeTarget(0);
      micRefreshModeBadge(m);
      const ms = $('#micModelState'); if (ms) { ms.className = ''; ms.textContent = '等待有效声音 / 4 秒窗口'; }
    }
    drawMicChart();
    return;
  }
  if (msg.type === 'mic_window') {
    m.hasData = true;
    m.gotFirstModel = true; m.silentStreak = 0;
    const lastPct = Number(msg.p_ai) || 0;
    const active = msg.active !== false;
    const hold = !!msg.hold;
    if (!active && !hold) {
      // 连续两窗无人声：后端已清空旧分并解除报警，前端回到「分析中」，不把旧高分继续挂在码表上
      m.modelPct = null; m.modelLatency = null; m.modelAt = 0; m.primaryMode = 'warmup'; m.currentMode = '';
      m.lastPct = null;
      setMicGaugeTarget(0);
      micRefreshModeBadge(m);
      const ms = $('#micModelState');
      if (ms) { ms.className = ''; ms.textContent = '当前无人声 · 等待下一段有效人声'; }
      drawMicChart();
      return;
    }
    if (hold) {
      // 间奏 / 无人声 / 纯噪声窗口：不打 0 分拉低码表，保持上一次模型结论
      const prev = m.modelPct;
      const ms0 = $('#micModelState');
      if (ms0) {
        ms0.className = prev != null ? 'is-ready' : '';
        ms0.textContent = prev != null
          ? `无人声保持 ${Number(prev).toFixed(1)}% · ${msg.inactive_reason || '间奏 / 停顿'}`
          : '等待有效人声 / 4 秒窗口';
      }
      drawMicChart();
      return;
    }
    m.windows.push(msg);
    m.lastPct = lastPct;
    m.modelPct = m.lastPct;
    m.modelLatency = msg.latency_ms;
    m.modelAt = Number(msg.end) || 0;
    m.primaryMode = 'model';
    setMicGaugeTarget(m.modelPct);
    m.currentMode = '';
    micRefreshModeBadge(m);
    const ms = $('#micModelState');
    if (ms) {
      const tag = `${msg.separated ? ' · 人声分离' : ''}${Number(msg.score_windows) > 1 ? ' · ' + msg.score_windows + ' 窗稳定' : ''}`;
      ms.className = 'is-ready'; ms.textContent = `稳定 ${m.modelPct.toFixed(1)}%${tag} · ${msg.latency_ms} ms`;
    }
    const hint = $('#micChartHint'); if (hint) hint.textContent = '双旗舰模型复核 0.75 s/次（菱形点，近因加权 3 窗稳定）· 青色细线为声学初筛参考（非 AI 概率）';
    if (!m.firstModelStatusShown) {
      m.firstModelStatusShown = true;
      if (m.active) micSetStatus('双旗舰模型复核已接入，主表盘由稳定可疑度主导；说完后点击「停止并生成完整报告」。');
    }
    Object.entries(msg.models || {}).forEach(([k, v]) => {
      const row = $(`#micModels [data-mm="${k}"]`); if (!row) return;
      row.querySelector('.fill').style.width = `${clamp(v, 0, 100)}%`; row.querySelector('.val').textContent = `${Number(v).toFixed(1)}%`;
    });
    drawMicChart();
    return;
  }
  if (msg.type === 'mic_finalizing') { micSetStatus(msg.message || '正在生成完整取证报告…'); return; }
  if (msg.type === 'mic_error' || msg.type === 'error') {
    if (msg.type === 'mic_error' && msg.fatal === false) {
      const ms = $('#micModelState'); if (ms) { ms.className = 'is-fail'; ms.textContent = '复核暂不可用 · 将在下一窗重试'; }
      return;
    }
    const extra = m.localRecording ? ' 本次已采集的本地录音仍可用下方按钮保存或剪辑另存为。' : '';
    micSetStatus((msg.message || '实时检测出错') + extra, true);
    pushNotification({ kind: 'error', title: '实时麦克风检测异常', body: msg.message || '实时检测过程中出现错误，请检查麦克风与本地服务状态后重试。' });
    if (m.finalizing) { $('#micStopBtn').disabled = true; $('#micAgainBtn').classList.remove('hidden'); $('#micStopBtn').classList.add('hidden'); m.finalizing = false; }
    return;
  }
  if (msg.type === 'mic_result') {
    if (m.localRecording) { m.localRecording.jobId = msg.job_id; state.lastRecording = m.localRecording; }
    closeMicSession();
    state.result = msg.result; state.job = null;
    $('#micModal').classList.add('hidden');
    toast('完整取证报告已生成；本次录音可在结果页保存或剪辑另存为', 'ok');
    location.hash = `#/result/${msg.job_id}`;
    if (parseHash().name === 'result' && parseHash().id === msg.job_id) route();
    pushNotification({ kind: 'done', title: '实时麦克风取证完成', body: '完整多维取证报告已生成，点击查看结果与证据链；本段录音可保存或剪辑另存为。', url: `#/result/${msg.job_id}` });
    return;
  }
}
function drawMicChart() {
  const canvas = $('#micCanvas'); if (!canvas) return;
  const dpr = Math.min(2.5, window.devicePixelRatio || 1);
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (w < 10 || h < 10) return;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
  const ctx = canvas.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, w, h);
  const m = state.mic;
  const trace = m?.fastTrace || [];
  const wins = m?.windows || [];
  const empty = $('#micCanvasEmpty'); if (empty) empty.classList.toggle('hidden', trace.length > 0);
  const padL = 34, padR = 12, padT = 11, padB = 18, plotW = w - padL - padR, plotH = h - padT - padB, base = padT + plotH;
  const Y = (pct) => base - plotH * clamp(Number(pct) || 0, 0, 100) / 100;
  ctx.lineWidth = 1;
  [0, 50, 100].forEach((v) => { const y = Y(v); ctx.strokeStyle = 'rgba(110,145,180,.12)'; ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke(); });
  ctx.font = '10px "Bahnschrift", Consolas, monospace'; ctx.fillStyle = 'rgba(130,155,180,.72)'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
  ctx.fillText('100', 8, Y(100) + 1); ctx.fillText('50', 12, Y(50) + 1); ctx.fillText('0', 20, Y(0) - 1);
  [[40, 'rgba(244,196,92,.26)'], [60, 'rgba(255,159,90,.28)'], [80, 'rgba(255,95,109,.30)']].forEach(([v, col]) => {
    const y = Y(v); ctx.strokeStyle = col; ctx.setLineDash([4, 4]); ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke(); ctx.setLineDash([]);
  });
  if (!trace.length) return;
  const latest = Number(trace[trace.length - 1].t) || 0;
  const span = latest <= 10 ? 10 : (latest <= 30 ? latest : 30);
  const t0 = Math.max(0, latest - span);
  const X = (t) => padL + clamp((Number(t) - t0) / span, 0, 1) * plotW;
  const vis = trace.filter((p) => Number(p.t) >= t0 - 0.01);
  const modelActive = m?.primaryMode === 'model';
  if (vis.length) {
    const area = ctx.createLinearGradient(0, padT, 0, base);
    if (modelActive) {
      area.addColorStop(0, 'rgba(150,170,195,.10)'); area.addColorStop(1, 'rgba(150,170,195,0)');
    } else {
      area.addColorStop(0, 'rgba(61,219,201,.22)'); area.addColorStop(1, 'rgba(61,219,201,0)');
    }
    ctx.beginPath(); ctx.moveTo(X(vis[0].t), base);
    vis.forEach((p) => ctx.lineTo(X(p.t), Y(p.pct)));
    ctx.lineTo(X(vis[vis.length - 1].t), base); ctx.closePath(); ctx.fillStyle = area; ctx.fill();
    ctx.lineJoin = 'round'; ctx.lineCap = 'round';
    for (let i = 1; i < vis.length; i++) {
      const a = vis[i - 1], b = vis[i]; const c = modelActive ? '#8aa4bd' : micColorFor((a.pct + b.pct) / 2);
      ctx.beginPath(); ctx.moveTo(X(a.t), Y(a.pct)); ctx.lineTo(X(b.t), Y(b.pct));
      ctx.strokeStyle = c; ctx.globalAlpha = modelActive ? .62 : (b.active ? .95 : .42); ctx.lineWidth = modelActive ? 1.35 : (b.active ? 2.2 : 1.3);
      ctx.shadowColor = c; ctx.shadowBlur = (!modelActive && b.active) ? 6 : 0; ctx.stroke();
    }
    ctx.shadowBlur = 0; ctx.globalAlpha = 1;
    const last = vis[vis.length - 1];
    if (last.active && !modelActive) {
      const lx = X(last.t), ly = Y(last.pct), lc = micColorFor(last.pct);
      const lg = ctx.createRadialGradient(lx, ly, 0, lx, ly, 11);
      lg.addColorStop(0, lc + 'ee'); lg.addColorStop(.4, lc + '66'); lg.addColorStop(1, lc + '00');
      ctx.fillStyle = lg; ctx.beginPath(); ctx.arc(lx, ly, 11, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = '#f4fbff'; ctx.beginPath(); ctx.arc(lx, ly, 2.6, 0, Math.PI * 2); ctx.fill();
    }
  }
  // 旗舰模型复核点：菱形标记（模型主导时放大突出）
  wins.forEach((win, wi) => {
    const t = Number(win.end ?? win.t) || 0;
    if (t < t0 - 0.01) return;
    const x = X(t), y = Y(win.p_ai); const c = micColorFor(win.p_ai);
    const lastWin = wi === wins.length - 1;
    const sz = lastWin ? 4.6 : 3.6;
    ctx.save(); ctx.translate(x, y); ctx.rotate(Math.PI / 4);
    ctx.fillStyle = 'rgba(7,13,21,.96)'; ctx.strokeStyle = c; ctx.lineWidth = lastWin ? 2.0 : 1.6;
    ctx.shadowColor = c; ctx.shadowBlur = lastWin ? 11 : 6;
    ctx.fillRect(-sz, -sz, sz * 2, sz * 2); ctx.strokeRect(-sz, -sz, sz * 2, sz * 2); ctx.restore();
  });
  ctx.fillStyle = 'rgba(130,155,180,.72)'; ctx.font = '10px "Bahnschrift", Consolas, monospace'; ctx.textAlign = 'left'; ctx.textBaseline = 'alphabetic';
  ctx.fillText(`${t0.toFixed(0)}s`, padL, h - 5);
  ctx.textAlign = 'right'; ctx.fillText('现在', w - padR, h - 5);
}
function bindMicModal() {
  $('#micClose').addEventListener('click', () => { closeMicSession(); $('#micModal').classList.add('hidden'); });
  $('#micModal').addEventListener('mousedown', (e) => { if (e.target === $('#micModal')) { closeMicSession(); $('#micModal').classList.add('hidden'); } });
  $('#micStartBtn').addEventListener('click', startMic);
  $('#micStopBtn').addEventListener('click', stopMic);
  $('#micAgainBtn').addEventListener('click', () => { resetMicUI(); startMic(); });
  window.addEventListener('resize', () => { if (!$('#micModal').classList.contains('hidden')) { drawMicChart(); } });
  const refreshBtn = $('#micRefreshDevices');
  if (refreshBtn) refreshBtn.addEventListener('click', () => refreshMicDevices(true));
  const micSel = $('#micDevice');
  if (micSel) micSel.addEventListener('change', (e) => { try { localStorage.setItem(MIC_DEVICE_STORE, e.target.value); } catch (err) {} });
  const saveBtn = $('#micFileSaveBtn');
  if (saveBtn) saveBtn.addEventListener('click', () => {
    const rec = state.mic && state.mic.localRecording;
    if (!rec) { toast('还没有可保存的实时录音', 'err'); return; }
    downloadBlobFile(rec.filename, rec.blob);
    toast('已保存录音 WAV 文件', 'ok');
  });
  const editBtn = $('#micFileEditBtn');
  if (editBtn) editBtn.addEventListener('click', () => {
    const rec = state.mic && state.mic.localRecording;
    if (!rec) { toast('还没有可编辑的实时录音', 'err'); return; }
    openAudioEditor({ blob: rec.blob, filename: rec.filename, sourceLabel: `实时检测录音 · ${rec.deviceLabel || '音频输入设备'}` });
  });
  const modal = $('#micModal');
  if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
    navigator.mediaDevices.addEventListener('devicechange', () => { if (modal && !modal.classList.contains('hidden')) refreshMicDevices(false); });
  }
}

/* ==========================================================================
   录音后鉴定（v1.34）：选择任意麦克风 / 虚拟声卡 / 跳线通道
   开始录制 → 结束录制 → 生成 WAV → 自动载入首页检测台 → 用户选类型 → 开始取证
   ========================================================================== */
let recState = null;
const REC_MAX_SECONDS = 15 * 60;
const REC_DEVICE_STORE = 'vt_rec_device_v1';
const MIC_DEVICE_STORE = 'vt_mic_device_v1';

function recIsVirtualDeviceLabel(label = '') {
  return /(stereo\s*mix|立体声混音|what\s*u\s*hear|loopback|virtual|cable|voicemeeter|voice\s*meeter|obs|blackhole|soundflower|跳线|虚拟|内录|混音)/i.test(label);
}
/* 输入源二选一：麦克风/虚拟跳线设备  <->  应用声音（Windows 进程回环直接监听，无需虚拟声卡） */
const APP_SOURCE_PREFIX = 'app:';
function isAppSourceValue(v) { return typeof v === 'string' && v.indexOf(APP_SOURCE_PREFIX) === 0; }
function appPidFromValue(v) { const m = /^app:(\d+)/.exec(String(v || '')); return m ? parseInt(m[1], 10) : 0; }
function appSourceLabel(v) {
  const s = String(v || ''); const i = s.indexOf('|');
  if (i < 0) return '所选应用';
  try { return decodeURIComponent(s.slice(i + 1)) || '所选应用'; } catch (e) { return s.slice(i + 1) || '所选应用'; }
}
function appOptionValue(a) {
  const label = String((a && (a.label || a.name)) || '').slice(0, 120);
  return `${APP_SOURCE_PREFIX}${a.pid}|${encodeURIComponent(label)}`;
}
function appOptionText(a) {
  const base = a.label || a.name || `应用 ${a.pid}`;
  const nm = (a.name && a.name !== base) ? ` · ${a.name}` : '';
  if (a.active) return `${base}${nm} · 正在发声`;
  if (a.has_session) return `${base}${nm} · 空闲（播放后接入）`;
  return `${base}${nm}`;
}
async function fetchAudioAppsList() {
  try {
    const resp = await fetch('/api/audio/apps', { cache: 'no-store' });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const data = await resp.json();
    return { supported: !!data.supported, reason: data.reason || '', apps: Array.isArray(data.apps) ? data.apps : [] };
  } catch (e) {
    return { supported: false, reason: '本地服务未连接', apps: [] };
  }
}
async function refreshAudioDeviceSelect(sel, hint, storeKey, showToast = false, actionName = '检测') {
  if (!sel) return;
  const appPromise = fetchAudioAppsList();
  if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) {
    sel.innerHTML = '<option value="default">系统默认输入设备</option>';
    if (hint) hint.textContent = '当前浏览器不支持枚举音频输入设备，请使用 Edge / Chrome 并通过 localhost 或 HTTPS 打开。';
    await appPromise;
    return;
  }
  let devices = [];
  try { devices = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'audioinput'); } catch (e) {}
  const appInfo = await appPromise;
  const seen = new Set();
  const inputs = [];
  devices.forEach((d) => {
    const key = d.deviceId || d.label || `in-${inputs.length}`;
    if (seen.has(key)) return;
    seen.add(key);
    inputs.push(d);
  });
  const stored = (() => { try { return localStorage.getItem(storeKey) || ''; } catch (e) { return ''; } })();
  const prev = sel.value || stored || 'default';
  const opts = ['<option value="default">系统默认输入设备（跟随 Windows 默认麦克风）</option>'];
  let unnamed = 0, virtualNames = [];
  const devOpts = [];
  inputs.forEach((d, i) => {
    if (d.deviceId === 'default' || d.deviceId === 'communications') return;
    const rawLabel = (d.label || '').trim();
    if (!rawLabel) unnamed++;
    const label = rawLabel || `输入设备 ${i + 1}（授权后可显示名称）`;
    const isVirt = recIsVirtualDeviceLabel(rawLabel);
    if (isVirt) virtualNames.push(label);
    devOpts.push(`<option value="${esc(d.deviceId)}">${esc(label)}${isVirt ? '  · 虚拟通道/跳线' : ''}${!rawLabel ? ' · 未授权' : ''}</option>`);
  });
  if (devOpts.length) opts.push(`<optgroup label="麦克风 / 虚拟跳线">${devOpts.join('')}</optgroup>`);
  if (appInfo.supported && appInfo.apps.length) {
    const appOpts = appInfo.apps.map((a) => `<option value="${esc(appOptionValue(a))}">${esc(appOptionText(a))}</option>`).join('');
    opts.push(`<optgroup label="应用声音（直接监听该应用，无需虚拟跳线）">${appOpts}</optgroup>`);
  }
  sel.innerHTML = opts.join('');
  if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
  else if (isAppSourceValue(prev)) {
    // 同一应用标题变化（例如浏览器换页）时按 PID 继续选中；应用已关闭则回到系统默认
    const pid = appPidFromValue(prev);
    const hit = [...sel.options].find((o) => isAppSourceValue(o.value) && appPidFromValue(o.value) === pid);
    sel.value = hit ? hit.value : 'default';
  } else sel.value = 'default';
  const appNote = appInfo.supported
    ? (appInfo.apps.length
      ? ' 也可在「应用声音」分组里直接选择某个应用（无需虚拟声卡、不占用麦克风）。'
      : ' 未发现带窗口或正在发声的应用；打开要监听的应用后点「刷新设备」即可在「应用声音」分组选择。')
    : '';
  if (hint) {
    if (!inputs.length) hint.textContent = '没有检测到可用输入设备。请先在系统「声音设置 → 更多声音设置 → 录制」中启用麦克风/立体声混音，或安装虚拟声卡（VB-CABLE / VoiceMeeter / OBS Virtual Audio 等）后点「刷新设备」。' + appNote;
    else if (unnamed > 0) hint.textContent = '设备名称暂未显示：首次使用时请点开始并在浏览器弹窗中允许麦克风权限；授权后设备名称会自动显示，可关闭后重新打开本窗口选择。' + appNote;
    else if (virtualNames.length) hint.textContent = `已发现虚拟通道/跳线：${virtualNames.slice(0, 3).join('、')}${virtualNames.length > 3 ? ' 等' : ''}。${actionName}电脑内部播放、直播或 AI 翻唱软件声音时，请选择对应虚拟输入设备，并保持「保真原声模式」开启。` + appNote;
    else hint.textContent = `已读取 ${inputs.length} 个输入设备。如需${actionName}电脑内部播放、直播或虚拟声卡跳线，请先在 Windows「声音设置 → 更多声音设置 → 录制」启用「立体声混音」或虚拟声卡，再点「刷新设备」。` + appNote;
  }
  if (showToast) toast(appInfo.supported && appInfo.apps.length ? `已刷新音频输入设备与应用声音（${appInfo.apps.length} 个应用）` : '已刷新音频输入设备', 'ok');
}
function refreshRecDevices(showToast = false) {
  return refreshAudioDeviceSelect($('#recDevice'), $('#recDeviceHint'), REC_DEVICE_STORE, showToast, '录制');
}
function refreshMicDevices(showToast = false) {
  return refreshAudioDeviceSelect($('#micDevice'), $('#micDeviceHint'), MIC_DEVICE_STORE, showToast, '实时检测');
}
async function requestAudioInputStream(deviceId, rawMode) {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    const err = new Error('当前浏览器不支持音频采集，请使用 Edge / Chrome 并通过 localhost 或 HTTPS 打开。');
    err.name = 'NotSupportedError'; throw err;
  }
  const baseAudio = { channelCount: 1, echoCancellation: !rawMode, noiseSuppression: !rawMode, autoGainControl: !rawMode };
  const tryGet = async (withExact) => {
    const audio = Object.assign({}, baseAudio);
    if (deviceId && deviceId !== 'default') audio.deviceId = withExact ? { exact: deviceId } : { ideal: deviceId };
    return navigator.mediaDevices.getUserMedia({ audio, video: false });
  };
  try {
    return await tryGet(true);
  } catch (e1) {
    if (deviceId && deviceId !== 'default' && (e1.name === 'OverconstrainedError' || e1.name === 'NotFoundError')) {
      return await tryGet(false);
    }
    if (e1.name === 'TypeError' || e1.name === 'OverconstrainedError') {
      const fallbackAudio = Object.assign({}, baseAudio);
      if (deviceId && deviceId !== 'default') fallbackAudio.deviceId = { ideal: deviceId };
      return navigator.mediaDevices.getUserMedia({ audio: fallbackAudio, video: false });
    }
    throw e1;
  }
}
function audioInputErrorMessage(e, actionName = '实时检测') {
  if (!e) return '无法打开音频输入设备';
  if (e.name === 'NotSupportedError') return e.message;
  if (e.name === 'NotAllowedError') return `${actionName}权限被拒绝。请点击浏览器地址栏左侧的权限图标，允许麦克风后重试。`;
  if (e.name === 'NotFoundError') return `找不到所选音频输入设备，可能已被拔出或禁用。请点「刷新设备」重选。`;
  if (e.name === 'NotReadableError' || e.name === 'AbortError') return `无法读取该音频设备：可能被其他程序独占或设备未启用。请关闭占用程序，或换一个输入设备/虚拟通道后重试。`;
  return `无法打开音频输入设备：${e.message || e}`;
}
function recSetStatus(text, isErr = false) {
  const el = $('#recStatus'); if (!el) return;
  el.textContent = text; el.className = 'mic-status' + (isErr ? ' err' : '');
}
function openRecorder() {
  stopDemoAudio();
  if ($('#micModal') && !$('#micModal').classList.contains('hidden')) {
    closeMicSession(); $('#micModal').classList.add('hidden');
  }
  const modal = $('#recModal'); if (!modal) return;
  modal.classList.remove('hidden');
  resetRecorderUI();
  refreshRecDevices(false);
}
function closeRecorderAppSocket(r) {
  const aws = r && r.appWs;
  if (!aws) return;
  r.appWs = null; r.appConnecting = false;
  aws.onmessage = null; aws.onerror = null; aws.onclose = null;
  try { aws.close(); } catch (e) { /* ignore */ }
}
function closeRecorderSession() {
  const r = recState; if (!r) return;
  r.active = false;
  closeRecorderAppSocket(r);
  if (r.timer) { clearInterval(r.timer); r.timer = null; }
  if (r.maxTimer) { clearTimeout(r.maxTimer); r.maxTimer = null; }
  if (r.proc) { try { r.proc.disconnect(); } catch (e) {} r.proc.onaudioprocess = null; }
  if (r.src) { try { r.src.disconnect(); } catch (e) {} }
  if (r.mute) { try { r.mute.disconnect(); } catch (e) {} }
  if (r.ctx) { try { r.ctx.close(); } catch (e) {} }
  if (r.stream) { try { r.stream.getTracks().forEach((t) => t.stop()); } catch (e) {} }
  recState = null;
}
function resetRecorderUI() {
  closeRecorderSession();
  recState = { stream: null, ctx: null, src: null, proc: null, mute: null, chunks: [], total: 0, sampleRate: 48000, startedAt: 0, timer: null, maxTimer: null, active: false, finalizing: false, deviceLabel: '', appWs: null, appConnecting: false };
  const timer = $('#recTimer'); if (timer) timer.textContent = '00:00';
  const bar = $('#recLevelBar'); if (bar) bar.style.transform = 'scaleX(0.02)';
  const label = $('#recStateLabel'); if (label) label.textContent = '准备就绪';
  const start = $('#recStartBtn'), stop = $('#recStopBtn');
  if (start) { start.classList.remove('hidden'); start.disabled = false; }
  if (stop) { stop.classList.add('hidden'); stop.disabled = false; stop.textContent = '结束录制并载入检测台'; }
  const modal = $('#recModal'); if (modal) modal.classList.remove('is-recording');
  recSetStatus('点击「开始录制音频」后请播放/演唱内容。录制结束后会自动生成 WAV 文件并载入首页检测台，不会自动开始分析。');
}
function recUpdateTimer() {
  const r = recState; if (!r || !r.active) return;
  const s = Math.floor((Date.now() - r.startedAt) / 1000);
  const el = $('#recTimer'); if (el) el.textContent = `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
  if (s >= REC_MAX_SECONDS) { stopRecorder(true); }
}
function activateRecorderUI(r, statusText) {
  const startBtn = $('#recStartBtn'), stop = $('#recStopBtn');
  r.active = true; r.appConnecting = false; r.startedAt = Date.now();
  if (startBtn) { startBtn.classList.add('hidden'); startBtn.disabled = false; }
  if (stop) { stop.classList.remove('hidden'); stop.disabled = false; stop.textContent = '结束录制并载入检测台'; }
  const label = $('#recStateLabel'); if (label) label.textContent = '● 正在录音';
  const modal = $('#recModal'); if (modal) modal.classList.add('is-recording');
  recSetStatus(statusText);
  recUpdateTimer();
  if (r.timer) clearInterval(r.timer);
  r.timer = setInterval(recUpdateTimer, 250);
  if (r.maxTimer) clearTimeout(r.maxTimer);
  r.maxTimer = setTimeout(() => { if (recState && recState.active) stopRecorder(true); }, (REC_MAX_SECONDS + 2) * 1000);
}
function startRecorderFromApp(r, value) {
  const startBtn = $('#recStartBtn');
  const pid = appPidFromValue(value);
  const label = appSourceLabel(value) || '应用声音';
  if (!pid) {
    if (startBtn) startBtn.disabled = false;
    recSetStatus('所选应用无效，请点「刷新设备」后重新选择应用。', true);
    return;
  }
  r.appConnecting = true; r.deviceLabel = label; r.sampleRate = 16000; r.chunks = []; r.total = 0;
  if (startBtn) startBtn.disabled = true;
  recSetStatus(`正在连接应用「${label}」的声音（无需虚拟声卡、不占用麦克风）…`);
  refreshRecDevices(false).catch(() => {});
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  let aws;
  try {
    aws = new WebSocket(`${proto}://${location.host}/ws/app-audio?pid=${encodeURIComponent(pid)}`);
  } catch (e) {
    r.appConnecting = false;
    if (startBtn) startBtn.disabled = false;
    recSetStatus('无法连接应用声音通道：' + (e && e.message ? e.message : String(e)), true);
    return;
  }
  aws.binaryType = 'arraybuffer';
  r.appWs = aws;
  aws.onmessage = (ev) => {
    const rr = recState;
    if (!rr || rr !== r || rr.appWs !== aws) return;
    if (typeof ev.data === 'string') {
      let msg = null;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (!msg) return;
      if (msg.type === 'app_audio_ready') {
        if (rr.active) return;
        activateRecorderUI(rr, `正在直接录制应用「${label}」发到扬声器的声音。结束后点击「结束录制并载入检测台」，文件会自动载入首页，由你选择内容类型后再开始鉴定。`);
      } else if (msg.type === 'app_audio_error') {
        const wasActive = rr.active;
        closeRecorderAppSocket(rr);
        if (wasActive) {
          stopRecorder(false);
        } else {
          const sb = $('#recStartBtn'); if (sb) sb.disabled = false;
          recSetStatus(msg.message || '无法监听该应用的声音，请刷新设备后重试。', true);
        }
      }
      return;
    }
    if (!rr.active) return;
    let chunk;
    try { chunk = new Float32Array(ev.data); } catch (e) { return; }
    if (!chunk.length) return;
    rr.chunks.push(chunk); rr.total += chunk.length;
    let sum = 0; const step = Math.max(1, Math.floor(chunk.length / 512));
    for (let i = 0; i < chunk.length; i += step) { const v = chunk[i]; sum += v * v; }
    const rms = Math.sqrt(sum / Math.ceil(chunk.length / step));
    const level = clamp(Math.pow(rms * 7.5, 0.72), 0.02, 1);
    const bar = $('#recLevelBar'); if (bar) bar.style.transform = `scaleX(${level.toFixed(3)})`;
  };
  aws.onclose = () => {
    const rr = recState;
    if (!rr || rr !== r || rr.appWs !== aws) return;
    rr.appWs = null;
    if (rr.active) {
      stopRecorder(false);
    } else if (rr.appConnecting) {
      rr.appConnecting = false;
      const sb = $('#recStartBtn'); if (sb) sb.disabled = false;
      recSetStatus('应用声音通道连接失败，请刷新设备后重试。', true);
    }
  };
}
async function startRecorder() {
  const r = recState; if (!r || r.active || r.finalizing) return;
  const startBtn = $('#recStartBtn'), sel = $('#recDevice');
  const deviceId = sel ? sel.value : 'default';
  const raw = $('#recRawMode') ? $('#recRawMode').checked : true;
  // 二选一：应用声音直接走后端进程回环，不请求麦克风权限、不打开浏览器采集设备
  if (isAppSourceValue(deviceId)) { startRecorderFromApp(r, deviceId); return; }
  startBtn.disabled = true;
  recSetStatus('正在请求音频输入设备权限并打开通道…');
  let stream;
  try {
    stream = await requestAudioInputStream(deviceId, raw);
  } catch (e) {
    if (recState !== r) return;
    startBtn.disabled = false;
    recSetStatus(audioInputErrorMessage(e, '录音'), true); return;
  }
  if (recState !== r || $('#recModal').classList.contains('hidden')) {
    try { stream.getTracks().forEach((t) => t.stop()); } catch (e) {}
    return;
  }
  try {
    const trackLabel = (stream.getAudioTracks()[0] && stream.getAudioTracks()[0].label) || '';
    r.deviceLabel = trackLabel || (sel && sel.selectedOptions[0] ? sel.selectedOptions[0].textContent.replace(/\s*·.*$/, '') : '音频输入设备');
    if (sel && sel.value === 'default' && trackLabel) {
      // 仅刷新下拉提示，不改变本次 audio track
    }
    refreshRecDevices(false).catch(() => {});
  } catch (e) {}
  let ctx;
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    try { ctx = new Ctx({ sampleRate: 48000 }); } catch (e) { ctx = new Ctx(); }
    if (ctx.state === 'suspended') { try { await ctx.resume(); } catch (e) {} }
    r.stream = stream; r.ctx = ctx; r.sampleRate = ctx.sampleRate || 48000;
    r.src = ctx.createMediaStreamSource(stream);
    r.proc = ctx.createScriptProcessor(4096, 1, 1);
    r.mute = ctx.createGain(); r.mute.gain.value = 0;
    r.chunks = []; r.total = 0;
    r.proc.onaudioprocess = (ev) => {
      const rr = recState; if (!rr || !rr.active) return;
      const inp = ev.inputBuffer.getChannelData(0);
      const copy = new Float32Array(inp.length); copy.set(inp);
      rr.chunks.push(copy); rr.total += copy.length;
      // 计算 RMS 电平（抽样提速）
      let sum = 0; const step = Math.max(1, Math.floor(copy.length / 512));
      for (let i = 0; i < copy.length; i += step) { const v = copy[i]; sum += v * v; }
      const rms = Math.sqrt(sum / Math.ceil(copy.length / step));
      const level = clamp(Math.pow(rms * 7.5, 0.72), 0.02, 1);
      const bar = $('#recLevelBar'); if (bar) bar.style.transform = `scaleX(${level.toFixed(3)})`;
    };
    r.src.connect(r.proc); r.proc.connect(r.mute); r.mute.connect(ctx.destination);
  } catch (e) {
    try { stream.getTracks().forEach((t) => t.stop()); } catch (er) {}
    if (ctx) { try { ctx.close(); } catch (er) {} }
    closeRecorderSession(); startBtn.disabled = false;
    recSetStatus(`音频采集初始化失败：${e.message || e}。请换一个输入设备或用 Edge / Chrome 重试。`, true); return;
  }
  activateRecorderUI(r, `正在通过「${r.deviceLabel}」录制。结束后点击「结束录制并载入检测台」，文件会自动载入首页，由你选择内容类型后再开始鉴定。`);
}
function encodeWav16(chunks, total, sampleRate) {
  const buf = new ArrayBuffer(44 + total * 2);
  const dv = new DataView(buf);
  const writeStr = (off, s) => { for (let i = 0; i < s.length; i++) dv.setUint8(off + i, s.charCodeAt(i)); };
  writeStr(0, 'RIFF'); dv.setUint32(4, 36 + total * 2, true); writeStr(8, 'WAVE');
  writeStr(12, 'fmt '); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true);
  dv.setUint32(24, sampleRate, true); dv.setUint32(28, sampleRate * 2, true); dv.setUint16(32, 2, true); dv.setUint16(34, 16, true);
  writeStr(36, 'data'); dv.setUint32(40, total * 2, true);
  let off = 44;
  for (const chunk of chunks) {
    for (let i = 0; i < chunk.length; i++) {
      let s = chunk[i]; s = s < -1 ? -1 : s > 1 ? 1 : s;
      dv.setInt16(off, s < 0 ? s * 0x8000 : s * 0x7fff, true); off += 2;
    }
  }
  return new Blob([buf], { type: 'audio/wav' });
}
function stopRecorder(auto = false) {
  const r = recState; if (!r || !r.active || r.finalizing) return;
  r.active = false; r.finalizing = true;
  closeRecorderAppSocket(r);
  if (r.timer) { clearInterval(r.timer); r.timer = null; }
  if (r.maxTimer) { clearTimeout(r.maxTimer); r.maxTimer = null; }
  if (r.proc) { try { r.proc.disconnect(); } catch (e) {} r.proc.onaudioprocess = null; }
  if (r.src) { try { r.src.disconnect(); } catch (e) {} }
  if (r.mute) { try { r.mute.disconnect(); } catch (e) {} }
  if (r.stream) { try { r.stream.getTracks().forEach((t) => t.stop()); } catch (e) {} }
  if (r.ctx) { try { r.ctx.close(); } catch (e) {} r.ctx = null; }
  $('#recModal').classList.remove('is-recording');
  const stop = $('#recStopBtn'); if (stop) { stop.disabled = true; stop.textContent = '正在生成 WAV 文件…'; }
  const label = $('#recStateLabel'); if (label) label.textContent = '正在整理录音…';
  const bar = $('#recLevelBar'); if (bar) bar.style.transform = 'scaleX(0.02)';
  recSetStatus('录音结束，正在生成无损 WAV 并载入检测台…');
  const duration = r.total / (r.sampleRate || 48000);
  const chunks = r.chunks.slice(); const total = r.total; const sampleRate = r.sampleRate || 48000;
  const deviceLabel = r.deviceLabel || '音频输入设备';
  recState = null;
  if (duration < 1.0) {
    resetRecorderUI();
    recSetStatus('录音时间太短（不足 1 秒），请重新录制至少 1–2 秒的内容。', true);
    return;
  }
  let blob;
  try { blob = encodeWav16(chunks, total, sampleRate); }
  catch (e) { resetRecorderUI(); recSetStatus(`WAV 文件生成失败：${e.message || e}`, true); return; }
  const now = new Date();
  const p2 = (n) => String(n).padStart(2, '0');
  const stamp = `${now.getFullYear()}${p2(now.getMonth() + 1)}${p2(now.getDate())}_${p2(now.getHours())}${p2(now.getMinutes())}${p2(now.getSeconds())}`;
  const file = new File([blob], `声鉴录音_${stamp}.wav`, { type: 'audio/wav' });
  const durText = duration >= 60 ? `${Math.floor(duration / 60)} 分 ${Math.round(duration % 60)} 秒` : `${duration.toFixed(1)} 秒`;
  file._vtIsRecording = true;
  file._vtRecordInfo = ` · ${durText} · ${deviceLabel}${auto ? ' · 已到 15 分钟上限自动结束' : ''}`;
  if (file._vtPreviewUrl) { try { URL.revokeObjectURL(file._vtPreviewUrl); } catch (e) {} }
  const previewUrl = URL.createObjectURL(blob);
  file._vtPreviewUrl = previewUrl;
  $('#recModal').classList.add('hidden');
  state.lastRecordedFile = file;
  state.mode = 'auto';
  selectFile(file);
  if (parseHash().name !== 'home') { location.hash = '#/'; }
  toast('录音已自动载入检测台，请选择内容类型后点击「开始取证分析」', 'ok');
  setTimeout(() => {
    const studio = document.querySelector('.studio-card');
    if (studio) studio.scrollIntoView({ behavior: 'smooth', block: 'start' });
    const opts = document.querySelector('.studio-options');
    if (opts) { opts.classList.remove('rec-loaded-pulse'); void opts.offsetWidth; opts.classList.add('rec-loaded-pulse'); setTimeout(() => opts.classList.remove('rec-loaded-pulse'), 3600); }
  }, 180);
}
function bindRecorderModal() {
  const modal = $('#recModal'); if (!modal) return;
  $('#recClose').addEventListener('click', () => { closeRecorderSession(); modal.classList.add('hidden'); resetRecorderUI(); });
  modal.addEventListener('mousedown', (e) => { if (e.target === modal) { closeRecorderSession(); modal.classList.add('hidden'); resetRecorderUI(); } });
  $('#recRefreshDevices').addEventListener('click', () => refreshRecDevices(true));
  $('#recStartBtn').addEventListener('click', startRecorder);
  $('#recStopBtn').addEventListener('click', () => stopRecorder(false));
  $('#recDevice').addEventListener('change', (e) => { try { localStorage.setItem(REC_DEVICE_STORE, e.target.value); } catch (err) {} });
  if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
    navigator.mediaDevices.addEventListener('devicechange', () => { if (modal && !modal.classList.contains('hidden')) refreshRecDevices(false); });
  }
}

/* ==========================================================================
   录音文件工具 + 音频剪辑编辑器（v1.36）
   支持：保存完整 WAV、波形选区裁剪、试听选区、裁剪另存为 WAV、裁剪片段载入检测台
   ========================================================================== */
let audioEditor = null;
const AE_MIN_SEL = 0.1;

function fmtAudioTime(sec) {
  const s = Math.max(0, Number(sec) || 0);
  const m = Math.floor(s / 60);
  const r = s - m * 60;
  return `${String(m).padStart(2, '0')}:${r.toFixed(1).padStart(4, '0')}`;
}
function encodeWavFloat32(channels, sampleRate) {
  const nCh = channels.length || 1;
  const total = channels[0] ? channels[0].length : 0;
  const blockAlign = nCh * 2;
  const dataSize = total * blockAlign;
  const buf = new ArrayBuffer(44 + dataSize);
  const dv = new DataView(buf);
  const writeStr = (off, s) => { for (let i = 0; i < s.length; i++) dv.setUint8(off + i, s.charCodeAt(i)); };
  writeStr(0, 'RIFF'); dv.setUint32(4, 36 + dataSize, true); writeStr(8, 'WAVE');
  writeStr(12, 'fmt '); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, nCh, true);
  dv.setUint32(24, sampleRate, true); dv.setUint32(28, sampleRate * blockAlign, true);
  dv.setUint16(32, blockAlign, true); dv.setUint16(34, 16, true);
  writeStr(36, 'data'); dv.setUint32(40, dataSize, true);
  let off = 44;
  for (let i = 0; i < total; i++) {
    for (let c = 0; c < nCh; c++) {
      let s = channels[c][i]; s = s < -1 ? -1 : s > 1 ? 1 : s;
      dv.setInt16(off, s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7fff), true);
      off += 2;
    }
  }
  return new Blob([buf], { type: 'audio/wav' });
}
function audioBufferToTrimmedWav(buffer, start, end) {
  const sr = buffer.sampleRate;
  const i0 = Math.max(0, Math.min(buffer.length - 1, Math.floor(start * sr)));
  const i1 = Math.max(i0 + 1, Math.min(buffer.length, Math.ceil(end * sr)));
  const len = i1 - i0;
  const channels = [];
  for (let c = 0; c < buffer.numberOfChannels; c++) {
    const src = buffer.getChannelData(c);
    const dst = new Float32Array(len);
    dst.set(src.subarray(i0, i1));
    channels.push(dst);
  }
  return encodeWavFloat32(channels, sr);
}
function computeWaveformPeaks(buffer, buckets = 1600) {
  const ch = buffer.numberOfChannels || 1;
  const len = buffer.length || 0;
  const peaks = new Float32Array(buckets);
  if (!len) return peaks;
  const chans = [];
  for (let c = 0; c < Math.min(ch, 2); c++) chans.push(buffer.getChannelData(c));
  const step = len / buckets;
  for (let b = 0; b < buckets; b++) {
    const s = Math.floor(b * step);
    const e = Math.min(len, Math.max(s + 1, Math.floor((b + 1) * step)));
    const stride = Math.max(1, Math.floor((e - s) / 96));
    let mx = 0;
    for (let i = s; i < e; i += stride) {
      for (let c = 0; c < chans.length; c++) {
        const v = Math.abs(chans[c][i]);
        if (v > mx) mx = v;
      }
    }
    peaks[b] = mx;
  }
  let max = 0;
  for (let b = 0; b < buckets; b++) if (peaks[b] > max) max = peaks[b];
  if (max > 1e-8) for (let b = 0; b < buckets; b++) peaks[b] = peaks[b] / max;
  return peaks;
}
function cleanWavName(name, fallback = '声鉴录音.wav') {
  let s = String(name || '').trim().replace(/[\\/:*?"<>|\x00-\x1f]/g, '_');
  if (!s) s = fallback;
  if (!/\.wav$/i.test(s)) s += '.wav';
  return s;
}
function makeTrimWavName(orig, start, end) {
  const base = String(orig || '录音').replace(/\.[^.]+$/, '').replace(/[\\/:*?"<>|]/g, '_').slice(0, 72) || '录音';
  const a = `${(Math.round(start * 10) / 10).toFixed(1)}s`;
  const b = `${(Math.round(end * 10) / 10).toFixed(1)}s`;
  return `${base}_裁剪_${a}-${b}.wav`;
}
function aeSetStatus(text, isErr = false) {
  const el = $('#aeStatus'); if (!el) return;
  el.textContent = text; el.className = 'mic-status' + (isErr ? ' err' : '');
}
async function openAudioEditor(opts) {
  if (!opts || !opts.blob) { toast('没有可编辑的录音文件', 'err'); return; }
  stopDemoAudio();
  if (audioEditor) closeAudioEditor();
  const modal = $('#audioEditModal'); if (!modal) return;
  const ae = {
    blob: opts.blob, filename: opts.filename || '录音.wav', sourceLabel: opts.sourceLabel || '',
    buffer: null, url: '', peaks: null, duration: 0, start: 0, end: 0,
    playingSelection: false, nameTouched: false, drag: null, raf: 0,
  };
  audioEditor = ae;
  modal.classList.remove('hidden');
  $('#aeMeta').textContent = `正在解码「${ae.filename}」并生成波形…`;
  $('#aeSelect').style.display = 'none';
  $('#aePlayhead').classList.add('hidden');
  $('#aeAudio').removeAttribute('src');
  $('#aeFileName').value = ae.filename.replace(/\.[^.]+$/, '') + '_裁剪.wav';
  $('#aeStatus').className = 'mic-status';
  aeSetStatus('正在读取录音并生成波形，请稍候…');
  try {
    const ab = await ae.blob.arrayBuffer();
    // v1.36：WAV 按文件头原始采样率解码，避免 decodeAudioData 默认上下文把它静默重采样到 44.1 kHz
    let targetSr = 0;
    try {
      if (ab.byteLength >= 44) {
        const dv = new DataView(ab);
        const tag = (off, n) => String.fromCharCode(...new Uint8Array(ab, off, n));
        if (tag(0, 4) === 'RIFF' && tag(8, 4) === 'WAVE') {
          const sr = dv.getUint32(24, true);
          if (sr >= 8000 && sr <= 192000) targetSr = sr;
        }
      }
    } catch (e) {}
    const Ctx = window.AudioContext || window.webkitAudioContext;
    let ctx;
    try { ctx = targetSr ? new Ctx({ sampleRate: targetSr }) : new Ctx(); } catch (e) { ctx = new Ctx(); }
    let buf;
    try { buf = await ctx.decodeAudioData(ab); } finally { try { ctx.close(); } catch (e) {} }
    if (audioEditor !== ae) return;
    if (!buf || !buf.length || !isFinite(buf.duration) || buf.duration <= 0) throw new Error('音频为空或时长无效');
    ae.buffer = buf; ae.duration = buf.duration; ae.start = 0; ae.end = buf.duration;
    ae.peaks = computeWaveformPeaks(buf);
    ae.url = URL.createObjectURL(ae.blob);
    const audio = $('#aeAudio'); audio.src = ae.url; try { audio.load(); } catch (e) {}
    const chTxt = buf.numberOfChannels === 1 ? '单声道' : `${buf.numberOfChannels} 声道`;
    $('#aeMeta').innerHTML = `<span><b>${esc(ae.filename)}</b>${ae.sourceLabel ? ` · ${esc(ae.sourceLabel)}` : ''}</span><span>时长 ${fmtAudioTime(ae.duration)} · ${buf.sampleRate} Hz · ${chTxt} · ${fmtBytes(ae.blob.size)}</span>`;
    $('#aeSelect').style.display = '';
    $('#aeFileName').value = makeTrimWavName(ae.filename, ae.start, ae.end);
    syncAudioEditorUI();
    aeSetStatus('拖动波形左右边界、滑块或输入秒数选择片段；点击「试听选区」确认起止点。裁剪仅影响另存文件，不修改原录音与已有检测报告。');
    requestAnimationFrame(() => { if (audioEditor === ae) drawAudioEditor(); });
  } catch (e) {
    ae.buffer = null;
    $('#aeMeta').textContent = '录音读取失败';
    aeSetStatus(`无法解码这段录音：${e.message || e}。请确认文件是浏览器可播放的 WAV / MP3 / M4A 等音频。`, true);
  }
}
function closeAudioEditor() {
  const ae = audioEditor;
  const audio = $('#aeAudio');
  if (audio) {
    try { audio.pause(); } catch (e) {}
    try { audio.removeAttribute('src'); audio.load(); } catch (e) {}
  }
  if (ae) {
    if (ae.raf) { cancelAnimationFrame(ae.raf); ae.raf = 0; }
    if (ae.url) { try { URL.revokeObjectURL(ae.url); } catch (e) {} }
  }
  audioEditor = null;
  const modal = $('#audioEditModal'); if (modal) modal.classList.add('hidden');
}
function syncAudioEditorUI() {
  const ae = audioEditor; if (!ae || !ae.duration) return;
  const dur = ae.duration;
  ae.start = clamp(ae.start, 0, Math.max(0, dur - AE_MIN_SEL));
  ae.end = clamp(ae.end, ae.start + AE_MIN_SEL, dur);
  const sr = $('#aeStartRange'), er = $('#aeEndRange');
  if (sr) sr.value = String(Math.round(ae.start / dur * 1000));
  if (er) er.value = String(Math.round(ae.end / dur * 1000));
  const sn = $('#aeStartNum'), en = $('#aeEndNum');
  if (sn) sn.value = String(Math.round(ae.start * 10) / 10);
  if (en) en.value = String(Math.round(ae.end * 10) / 10);
  $('#aeStartLabel').textContent = fmtAudioTime(ae.start);
  $('#aeEndLabel').textContent = fmtAudioTime(ae.end);
  $('#aeSelLabel').textContent = fmtAudioTime(ae.end - ae.start);
  const sel = $('#aeSelect');
  if (sel) {
    sel.style.left = `${(ae.start / dur) * 100}%`;
    sel.style.width = `${Math.max(0, (ae.end - ae.start) / dur * 100)}%`;
  }
  const nameEl = $('#aeFileName');
  if (nameEl && !ae.nameTouched) nameEl.value = makeTrimWavName(ae.filename, ae.start, ae.end);
  drawAudioEditor();
  updateAudioEditorPlayhead();
}
function drawAudioEditor() {
  const ae = audioEditor; const canvas = $('#aeWave'), wrap = $('#aeWaveWrap');
  if (!ae || !ae.peaks || !canvas || !wrap) return;
  const dpr = window.devicePixelRatio || 1;
  const w = wrap.clientWidth, h = wrap.clientHeight;
  if (w < 10 || h < 10) return;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
  }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = 'rgba(6,11,18,.15)'; ctx.fillRect(0, 0, w, h);
  // 横向参考线
  ctx.strokeStyle = 'rgba(110,145,180,.14)'; ctx.lineWidth = 1;
  [0.25, 0.5, 0.75].forEach((f) => { ctx.beginPath(); ctx.moveTo(0, h * f); ctx.lineTo(w, h * f); ctx.stroke(); });
  const peaks = ae.peaks, buckets = peaks.length, base = h / 2;
  const x0 = (ae.start / ae.duration) * w, x1 = (ae.end / ae.duration) * w;
  for (let x = 0; x < w; x++) {
    const idx = Math.min(buckets - 1, Math.floor(x / w * buckets));
    const amp = Math.pow(Math.max(0, Math.min(1, peaks[idx])), 0.72) * h * 0.44;
    const inSel = x >= x0 && x <= x1;
    ctx.fillStyle = inSel ? 'rgba(61,219,201,.95)' : 'rgba(110,145,180,.52)';
    ctx.fillRect(x, base - amp, 1, Math.max(1, amp * 2));
  }
  ctx.strokeStyle = 'rgba(110,145,180,.22)'; ctx.beginPath(); ctx.moveTo(0, base); ctx.lineTo(w, base); ctx.stroke();
}
function updateAudioEditorPlayhead() {
  const ae = audioEditor; const ph = $('#aePlayhead'); const audio = $('#aeAudio');
  if (!ae || !ph || !audio || !ae.duration) return;
  const t = clamp(audio.currentTime || 0, 0, ae.duration);
  ph.style.left = `${(t / ae.duration) * 100}%`;
  ph.classList.remove('hidden');
}
function aePreviewLabel() {
  const btn = $('#aePreviewBtn'), audio = $('#aeAudio');
  if (!btn) return;
  const playing = !!(audioEditor && audioEditor.playingSelection && audio && !audio.paused);
  btn.textContent = playing ? '暂停试听' : '试听选区';
}
function aePlaybackTick() {
  const ae = audioEditor; const audio = $('#aeAudio');
  if (!ae || !audio) return;
  ae.raf = 0;
  updateAudioEditorPlayhead();
  if (ae.playingSelection && !audio.paused && audio.currentTime >= ae.end) {
    try { audio.pause(); } catch (e) {}
    try { audio.currentTime = ae.end; } catch (e) {}
    ae.playingSelection = false;
    aePreviewLabel();
    updateAudioEditorPlayhead();
    return;
  }
  if (!audio.paused) ae.raf = requestAnimationFrame(aePlaybackTick);
}
function aeTogglePreview() {
  const ae = audioEditor; const audio = $('#aeAudio');
  if (!ae || !ae.buffer || !audio) return;
  if (!audio.paused && ae.playingSelection) {
    try { audio.pause(); } catch (e) {}
    ae.playingSelection = false; aePreviewLabel(); return;
  }
  if (ae.end - ae.start < 0.05) { toast('选区太短，请拉宽选区', 'err'); return; }
  ae.playingSelection = true;
  try { audio.currentTime = ae.start; } catch (e) {}
  const p = audio.play();
  if (p && p.catch) p.catch(() => { ae.playingSelection = false; aePreviewLabel(); toast('浏览器阻止了播放，请再点一次「试听选区」', 'err'); });
  aePreviewLabel();
}
function aeCurrentOutputName() {
  const ae = audioEditor; if (!ae) return '声鉴录音_裁剪.wav';
  const fallback = makeTrimWavName(ae.filename, ae.start, ae.end);
  return cleanWavName($('#aeFileName') ? $('#aeFileName').value : fallback, fallback);
}
function aeSaveFullRecording() {
  const ae = audioEditor; if (!ae || !ae.blob) return;
  downloadBlobFile(ae.filename, ae.blob);
  aeSetStatus('完整录音已开始保存为 WAV 文件。');
  toast('已保存完整录音 WAV', 'ok');
}
function aeSaveTrimmed(loadToBench = false) {
  const ae = audioEditor;
  if (!ae || !ae.buffer) { toast('录音尚未就绪', 'err'); return; }
  if (ae.end - ae.start < AE_MIN_SEL) { toast('选区太短，至少保留 0.1 秒', 'err'); return; }
  let blob;
  try { blob = audioBufferToTrimmedWav(ae.buffer, ae.start, ae.end); }
  catch (e) { aeSetStatus(`裁剪 WAV 生成失败：${e.message || e}`, true); return; }
  const name = aeCurrentOutputName();
  if (loadToBench) {
    const file = new File([blob], name, { type: 'audio/wav' });
    const dur = ae.end - ae.start;
    file._vtIsRecording = true;
    file._vtRecordInfo = ` · 由「${ae.filename}」裁剪 · ${fmtAudioTime(dur)}`;
    file._vtPreviewUrl = URL.createObjectURL(blob);
    closeAudioEditor();
    state.mode = 'auto';
    selectFile(file);
    if (parseHash().name !== 'home') location.hash = '#/';
    toast(`已把裁剪片段（${fmtAudioTime(dur)}）载入检测台，请选择内容类型后点击「开始取证分析」`, 'ok');
    setTimeout(() => {
      const studio = document.querySelector('.studio-card');
      if (studio) studio.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 180);
    return;
  }
  downloadBlobFile(name, blob);
  aeSetStatus(`裁剪片段已另存为 WAV：${name}（${fmtAudioTime(ae.end - ae.start)}）。原始录音未改动。`);
  toast('裁剪片段已另存为 WAV', 'ok');
}
let aeDragHandle = null;
function aeTimeFromPointer(ev) {
  const ae = audioEditor; const wrap = $('#aeWaveWrap');
  if (!ae || !wrap || !ae.duration) return 0;
  const rect = wrap.getBoundingClientRect();
  return clamp((ev.clientX - rect.left) / Math.max(1, rect.width), 0, 1) * ae.duration;
}
function aeApplyDrag(ev) {
  const ae = audioEditor; if (!ae || !ae.duration || !aeDragHandle) return;
  const t = aeTimeFromPointer(ev);
  if (aeDragHandle === 'start') ae.start = clamp(t, 0, Math.max(0, ae.end - AE_MIN_SEL));
  else ae.end = clamp(t, ae.start + AE_MIN_SEL, ae.duration);
  syncAudioEditorUI();
}
async function fetchLiveRecordingSource(jobId) {
  if (state.lastRecording && state.lastRecording.jobId === jobId && state.lastRecording.blob) {
    return { blob: state.lastRecording.blob, filename: state.lastRecording.filename || `声鉴实时录音_${jobId}.wav`, sourceLabel: state.lastRecording.deviceLabel || '实时检测录音' };
  }
  const res = await fetch(`/api/jobs/${jobId}/recording.wav`);
  if (!res.ok) {
    let detail = '';
    try { const d = await res.json(); detail = d.detail || ''; } catch (e) {}
    throw new Error(detail || `读取实时录音文件失败（HTTP ${res.status}）`);
  }
  const blob = await res.blob();
  return { blob, filename: `声鉴实时录音_${jobId}.wav`, sourceLabel: '实时检测录音' };
}
async function saveLiveRecordingFile(jobId) {
  try {
    const rec = await fetchLiveRecordingSource(jobId);
    downloadBlobFile(rec.filename, rec.blob);
    toast('已保存实时录音 WAV 文件', 'ok');
  } catch (e) { toast(e.message || '保存实时录音失败', 'err'); }
}
async function openLiveRecordingEditor(jobId) {
  try {
    const rec = await fetchLiveRecordingSource(jobId);
    await openAudioEditor({ blob: rec.blob, filename: rec.filename, sourceLabel: rec.sourceLabel });
  } catch (e) { toast(e.message || '打开录音剪辑失败', 'err'); }
}
function bindAudioEditorModal() {
  const modal = $('#audioEditModal'); if (!modal) return;
  $('#aeClose').addEventListener('click', closeAudioEditor);
  modal.addEventListener('mousedown', (e) => { if (e.target === modal) closeAudioEditor(); });
  const startRange = $('#aeStartRange'), endRange = $('#aeEndRange');
  if (startRange) startRange.addEventListener('input', (e) => {
    const ae = audioEditor; if (!ae || !ae.duration) return;
    ae.start = clamp(Number(e.target.value) / 1000 * ae.duration, 0, Math.max(0, ae.end - AE_MIN_SEL));
    syncAudioEditorUI();
  });
  if (endRange) endRange.addEventListener('input', (e) => {
    const ae = audioEditor; if (!ae || !ae.duration) return;
    ae.end = clamp(Number(e.target.value) / 1000 * ae.duration, ae.start + AE_MIN_SEL, ae.duration);
    syncAudioEditorUI();
  });
  const startNum = $('#aeStartNum'), endNum = $('#aeEndNum');
  if (startNum) startNum.addEventListener('change', (e) => {
    const ae = audioEditor; if (!ae || !ae.duration) return;
    const v = Number(e.target.value);
    ae.start = clamp(isFinite(v) ? v : ae.start, 0, Math.max(0, ae.end - AE_MIN_SEL));
    syncAudioEditorUI();
  });
  if (endNum) endNum.addEventListener('change', (e) => {
    const ae = audioEditor; if (!ae || !ae.duration) return;
    const v = Number(e.target.value);
    ae.end = clamp(isFinite(v) ? v : ae.end, ae.start + AE_MIN_SEL, ae.duration);
    syncAudioEditorUI();
  });
  const nameInput = $('#aeFileName');
  if (nameInput) nameInput.addEventListener('input', () => { if (audioEditor) audioEditor.nameTouched = true; });
  const wrap = $('#aeWaveWrap');
  if (wrap) {
    wrap.addEventListener('pointerdown', (e) => {
      const ae = audioEditor; if (!ae || !ae.buffer) return;
      const rect = wrap.getBoundingClientRect(); const x = e.clientX - rect.left;
      const xs = (ae.start / ae.duration) * rect.width;
      const xe = (ae.end / ae.duration) * rect.width;
      aeDragHandle = Math.abs(x - xs) <= Math.abs(x - xe) ? 'start' : 'end';
      try { wrap.setPointerCapture(e.pointerId); } catch (err) {}
      e.preventDefault();
      aeApplyDrag(e);
    });
    wrap.addEventListener('pointermove', (e) => { if (aeDragHandle) aeApplyDrag(e); });
    const endDrag = (e) => { if (!aeDragHandle) return; aeDragHandle = null; try { wrap.releasePointerCapture(e.pointerId); } catch (err) {} };
    wrap.addEventListener('pointerup', endDrag);
    wrap.addEventListener('pointercancel', endDrag);
  }
  const audio = $('#aeAudio');
  if (audio) {
    audio.addEventListener('play', () => { const ae = audioEditor; if (ae && !ae.raf) ae.raf = requestAnimationFrame(aePlaybackTick); aePreviewLabel(); });
    audio.addEventListener('pause', () => { const ae = audioEditor; if (ae && ae.raf) { cancelAnimationFrame(ae.raf); ae.raf = 0; } aePreviewLabel(); updateAudioEditorPlayhead(); });
    audio.addEventListener('ended', () => { if (audioEditor) audioEditor.playingSelection = false; aePreviewLabel(); updateAudioEditorPlayhead(); });
    audio.addEventListener('timeupdate', updateAudioEditorPlayhead);
  }
  $('#aePreviewBtn').addEventListener('click', aeTogglePreview);
  $('#aeSaveFullBtn').addEventListener('click', aeSaveFullRecording);
  $('#aeSaveClipBtn').addEventListener('click', () => aeSaveTrimmed(false));
  $('#aeLoadClipBtn').addEventListener('click', () => aeSaveTrimmed(true));
  window.addEventListener('resize', () => { if (audioEditor && !$('#audioEditModal').classList.contains('hidden')) drawAudioEditor(); });
}

/* ==========================================================================
   同曲鉴定（v1.15）
   ========================================================================== */
const SAME_COND_META = [
  { key: 'same_device', label: '录音设备（话筒 / 声卡 / 手机）', falseLabel: '相同', trueLabel: '不同（换了设备）', changedValue: false },
  { key: 'same_environment', label: '录音环境（房间 / 噪声 / 混响）', falseLabel: '相同或接近', trueLabel: '不同（换了环境）', changedValue: false },
  { key: 'same_processing', label: '伴奏 / 混音 / 修音 / 压缩', falseLabel: '基本一致', trueLabel: '不同（修音/混音变了）', changedValue: false },
  { key: 'body_state_changed', label: '身体与嗓子状态', falseLabel: '基本正常 / 一致', trueLabel: '有变化（疲劳、感冒、咽喉不适等）', changedValue: true },
  { key: 'emotion_changed', label: '情绪与演绎意图', falseLabel: '基本一致', trueLabel: '有明显变化', changedValue: true },
  { key: 'long_gap', label: '两次录制相隔时间', falseLabel: '较短（同一时期）', trueLabel: '较久（不同时期）', changedValue: true },
];
const SAME_COMP_METRICS = {
  pitch: [['median_abs_cents', '中位偏差', '音分'], ['p90_abs_cents', 'P90 偏差', '音分'], ['corr', '轨迹相关', ''], ['transpose_cents', '整体移调', '音分']],
  timing: [['onset_median_abs_ms', '起音中位残差', 'ms'], ['onset_match_rate', '起音匹配率', ''], ['onset_envelope_corr', '包络相关', ''], ['activity_agreement', '发声一致率', '']],
  timbre: [['mfcc_cmvn_distance', 'MFCC 距离', ''], ['centroid_median_abs_diff_oct', '质心差', '八度']],
  dynamics: [['rms_median_abs_diff_db', '响度中位差', 'dB'], ['rms_p90_abs_diff_db', '响度 P90 差', 'dB'], ['rms_corr', '包络相关', '']],
  waveform: [['max_corr', '最大相关', ''], ['lag_seconds', '时移', 's'], ['compared_seconds', '比较时长', 's']],
};

function sameSlotHtml(which) {
  const f = which === 'a' ? state.same.fileA : state.same.fileB;
  const isA = which === 'a';
  const head = `<div class="same-slot-head"><span class="same-slot-tag ${isA ? '' : 'b'}">${icon('music', 13)} ${isA ? 'A 段 · 早期 / 原版参考' : 'B 段 · 近期 / 待比对'}</span><span class="same-slot-hint">${isA ? '另一段不同时期的同一首歌' : '同一首歌的另一时期录音 / 录屏'}</span></div>`;
  if (!f) {
    return `${head}<div class="same-slot-empty"><div class="ico">${icon('upload', 20)}</div><b>点击或拖入${isA ? '第一段' : '第二段'}录音 / 录屏</b><span>音频或带音轨视频均可 · 至少 3 秒，建议同一段落 20 秒以上更稳</span></div>`;
  }
  const isVideo = /\.(mp4|mkv|mov|webm|avi|m4v|ts|flv|3gp|wmv|mpe?g)$/i.test(f.name) || /^video\//.test(f.type || '');
  return `${head}<div class="same-file"><div class="fico">${icon(isVideo ? 'layers' : 'file', 21)}</div><div class="fmeta"><b title="${esc(f.name)}">${esc(f.name)}</b><span>${fmtBytes(f.size)} · ${isVideo ? '视频（将分离音轨）' : '音频'} · 本地处理</span></div></div>
    <div class="same-file-actions"><button class="btn btn-ghost btn-sm" type="button" data-same-change="${which}">更换文件</button><button class="btn btn-ghost btn-sm" type="button" data-same-remove="${which}">移除</button></div>`;
}
function sameCondHtml() {
  return SAME_COND_META.map((item) => {
    const v = state.same.conditions[item.key];
    const cur = v === undefined ? '' : String(!!v);
    // 后端字段语义：same_device / same_environment / same_processing 的 true 表示「相同」，
    // body_state_changed / emotion_changed / long_gap 的 true 表示「有变化」。
    // 因此「不同 / 有变化」选项要发送 changedValue（前三个是 false，后三个是 true）。
    const unchangedVal = String(!item.changedValue);
    const changedVal = String(!!item.changedValue);
    return `<div class="same-cond-item"><label for="sameCond_${item.key}">${esc(item.label)}</label><select id="sameCond_${item.key}" data-same-cond="${item.key}"><option value="" ${cur === '' ? 'selected' : ''}>不确定 / 暂不填</option><option value="${unchangedVal}" ${cur === unchangedVal ? 'selected' : ''}>${esc(item.falseLabel)}</option><option value="${changedVal}" ${cur === changedVal ? 'selected' : ''}>${esc(item.trueLabel)}</option></select></div>`;
  }).join('');
}
function refreshSameSlot(which) {
  const slot = $(`#sameSlot${which.toUpperCase()}`);
  if (!slot) return;
  const f = which === 'a' ? state.same.fileA : state.same.fileB;
  slot.innerHTML = sameSlotHtml(which);
  slot.classList.toggle('has-file', !!f);
}
function updateSameStartState() {
  const btn = $('#sameStartBtn'), note = $('#sameStartNote');
  if (!btn) return;
  const ready = !!(state.same.fileA && state.same.fileB);
  btn.disabled = !ready;
  if (note) note.textContent = ready
    ? '两段已就绪。点击开始后会先分离人声，再对齐旋律并逐帧比较；通常需要几十秒到数分钟。'
    : '请先分别选择 A、B 两段录音/录屏。条件差异为选填，但填写后解释更准确。';
}
function setSameFile(which, file) {
  if (file) {
    if (file.size === 0) { toast('文件为空', 'err'); return; }
    if (file.size > maxUploadMb() * 1024 * 1024) { toast(`单个文件超过 ${maxUploadMb()} MB 上限，请先裁剪片段`, 'err'); return; }
  }
  if (which === 'a') state.same.fileA = file; else state.same.fileB = file;
  refreshSameSlot(which);
  updateSameStartState();
}
function renderSameSong() {
  cleanupResultCharts();
  state.same.result = null;
  state.same.resultId = null;
  $('#app').innerHTML = `
  <section class="same-hero reveal">
    <div class="eyebrow">SAME-SONG FORENSICS · 同曲鉴定</div>
    <h1>同一首歌，两次演唱，<span class="grad">真的可能一模一样吗？</span></h1>
    <p>世界上没有两次完全一样的真人演唱：每一次换气、颤音、装饰音、咬字、抢拍拖拍与情绪力度都会留下不同的痕迹。AI 不知疲倦、不走音、不感冒，可以用同一模板反复生成几乎一样的版本。上传两段<b>不同时期</b>录制的同一首歌（音频或带音轨视频），声鉴会先分离人声、对齐旋律，再逐帧比较<b>音高轨迹、节奏起音、音色共鸣、语气动态与波形细节</b>，给出「复现一致度」与可追溯的局部时间窗口——不是 AI 概率，而是判断是否「同模板/同源复现」的强旁证。</p>
  </section>

  <section class="same-layout">
    <div class="panel panel-pad reveal reveal-d1">
      <div class="same-slots" id="sameSlots">
        <div class="same-slot ${state.same.fileA ? 'has-file' : ''}" id="sameSlotA" data-slot="a" tabindex="0" role="button" aria-label="选择 A 段音频或视频">${sameSlotHtml('a')}</div>
        <div class="same-slot ${state.same.fileB ? 'has-file' : ''}" id="sameSlotB" data-slot="b" tabindex="0" role="button" aria-label="选择 B 段音频或视频">${sameSlotHtml('b')}</div>
      </div>
      <input type="file" id="sameInputA" class="hidden" accept="audio/*,video/*,.wav,.mp3,.flac,.m4a,.aac,.ogg,.opus,.wma,.aiff,.amr,.ape,.mp4,.mkv,.mov,.webm,.avi,.m4v,.ts,.flv,.3gp,.wmv,.mpeg,.mpg">
      <input type="file" id="sameInputB" class="hidden" accept="audio/*,video/*,.wav,.mp3,.flac,.m4a,.aac,.ogg,.opus,.wma,.aiff,.amr,.ape,.mp4,.mkv,.mov,.webm,.avi,.m4v,.ts,.flv,.3gp,.wmv,.mpeg,.mpg">

      <div class="same-cond">
        <div class="same-cond-title">${icon('sliders', 16)} 两次录音的条件差异（选填）</div>
        <p class="same-cond-sub">情绪、疲惫、嗓子状态、环境、设备更换……都会让同一个人的两次演唱出现明显差异。填写后，系统会在不篡改音频原始分数的前提下，把这些因素纳入解释：跨情境仍高度一致更值得复核；因状态/设备变化造成的差异也不会被误读为「真人实锤」。</p>
        <div class="same-cond-grid">${sameCondHtml()}</div>
      </div>

      <div class="same-start-row">
        <button class="btn btn-primary btn-lg" id="sameStartBtn" type="button" ${state.same.fileA && state.same.fileB ? '' : 'disabled'}>${icon('bolt', 18)} 开始同曲鉴定</button>
        <span class="same-start-note" id="sameStartNote"></span>
      </div>
    </div>

    <div class="reveal reveal-d2">
      <div class="panel panel-pad same-side-card">
        <h3>${icon('headphone', 17)} 操作步骤</h3>
        <ul>
          <li><b>A 段</b>：放较早 / 作为参考的那一次演唱。</li>
          <li><b>B 段</b>：放较近 / 待比对的那一次演唱。</li>
          <li>尽量是<b>同一首歌、同一段落</b>，两段长度相近（3 秒起，建议 20 秒以上，默认最多取前 6 分钟）。</li>
          <li>选填两次的设备、环境、身体/情绪状态与相隔时间，然后开始。</li>
        </ul>
      </div>
      <div class="panel panel-pad same-side-card">
        <h3>${icon('shield', 17)} 为什么能成为旁证</h3>
        <p>真人每一次演唱都会在换气、颤音速率与深度、装饰音、起音时机、力度包络和咬字上产生差异；AI 用同一模板/同一音色反复生成时，这些细节可能像同一个模子刻出来。</p>
      </div>
      <div class="panel panel-pad same-side-card">
        <h3>${icon('alert', 17)} 边界（很重要）</h3>
        <p>同曲鉴定<b>不是 AI 概率，也不能单独定性</b>：同一人同编曲、同伴奏、强修音或同一话筒链路也会拉高一致度；反过来，情绪、疲惫、感冒/咽喉不适、环境与设备变化会让真人差异更大，而 AI 换模型/参数/情绪提示也可能生成出不同版本。<b>低一致度不能反推真人</b>，请务必结合单文件检测、原文件与人工听审。</p>
      </div>
    </div>
  </section>`;
  updateSameStartState();
  bindSameSongPage();
}
function bindSameSongPage() {
  $$('#sameSlots .same-slot').forEach((slot) => {
    const which = slot.dataset.slot;
    const input = $(`#sameInput${which.toUpperCase()}`);
    slot.addEventListener('click', (e) => {
      const rem = e.target.closest('[data-same-remove]');
      if (rem) { e.preventDefault(); e.stopPropagation(); setSameFile(which, null); return; }
      e.preventDefault();
      input.click();
    });
    slot.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } });
    input.addEventListener('change', () => { if (input.files && input.files[0]) setSameFile(which, input.files[0]); input.value = ''; });
    ['dragenter', 'dragover'].forEach((ev) => slot.addEventListener(ev, (e) => { e.preventDefault(); e.stopPropagation(); slot.classList.add('dragover'); }));
    ['dragleave', 'drop'].forEach((ev) => slot.addEventListener(ev, (e) => { e.preventDefault(); e.stopPropagation(); slot.classList.remove('dragover'); }));
    slot.addEventListener('drop', (e) => { const f = e.dataTransfer?.files?.[0]; if (f) setSameFile(which, f); });
  });
  $$('[data-same-cond]').forEach((sel) => sel.addEventListener('change', () => {
    const k = sel.dataset.sameCond, v = sel.value;
    if (v === '') delete state.same.conditions[k]; else state.same.conditions[k] = (v === 'true');
  }));
  $('#sameStartBtn').addEventListener('click', startSameSong);
}
async function startSameSong() {
  const a = state.same.fileA, b = state.same.fileB;
  if (!a || !b) { toast('请先分别选择 A、B 两段录音/录屏', 'err'); return; }
  if (a.size > maxUploadMb() * 1024 * 1024 || b.size > maxUploadMb() * 1024 * 1024) { toast(`单个文件超过 ${maxUploadMb()} MB 上限`, 'err'); return; }
  maybeRequestNotifyPermission();
  stopSamePoll();
  const job = {
    id: '', status: 'uploading', filename_a: a.name, filename_b: b.name,
    file_size_a: a.size, file_size_b: b.size, events: [], lastPct: 0, result: null, error: null,
  };
  state.same.job = job;
  renderSameProcessing();
  window.scrollTo({ top: 0 });
  const fd = new FormData();
  fd.append('file_a', a); fd.append('file_b', b);
  const cond = state.same.conditions || {};
  if (Object.keys(cond).length) fd.append('conditions', JSON.stringify(cond));
  try {
    const res = await fetch('/api/same-song', { method: 'POST', body: fd });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `上传失败（HTTP ${res.status}）`);
    job.id = data.id || data.same_id; job.status = 'queued';
    job.filename_a = data.filename_a || job.filename_a; job.filename_b = data.filename_b || job.filename_b;
    history.replaceState(null, '', `#/same-job/${job.id}`);
    renderSameProcessing();
    startSamePoll(job.id);
  } catch (e) {
    const errMsg = e.message || String(e);
    job.status = 'error'; job.error = errMsg;
    renderSameProcessing();
    pushNotification({ kind: 'error', title: '同曲鉴定提交失败', body: `${a.name || 'A'} vs ${b.name || 'B'}：${errMsg}` });
  }
}
let samePollTimer = null;
function stopSamePoll() {
  if (samePollTimer) { clearTimeout(samePollTimer); samePollTimer = null; }
  if (state.same && state.same.pollTimer) { clearTimeout(state.same.pollTimer); state.same.pollTimer = null; }
}
function startSamePoll(id) {
  stopSamePoll();
  const tick = async () => {
    const job = state.same.job;
    if (!job || job.id !== id || job.status === 'error' || job.status === 'done') return;
    try {
      const res = await fetch(`/api/same-song/${id}`, { cache: 'no-store' });
      const data = await res.json().catch(() => ({}));
      if (!state.same.job || state.same.job.id !== id) return;
      if (!res.ok) throw new Error(data.detail || `读取任务状态失败（HTTP ${res.status}）`);
      state.same.job.status = data.status;
      state.same.job.events = data.events || state.same.job.events || [];
      if (data.error) state.same.job.error = data.error;
      if (data.status === 'done' && data.result) {
        const fa = state.same.job?.filename_a || 'A', fb = state.same.job?.filename_b || 'B';
        stopSamePoll(); state.same.job = null; location.replace(`#/same-result/${id}`);
        pushNotification({ kind: 'done', title: '同曲鉴定完成', body: `${fa} vs ${fb} 已完成全部比对，点击查看逐窗一致度与差异报告。`, url: `#/same-result/${id}` });
        return;
      }
      if (data.status === 'error') {
        const errMsg = data.error || '同曲鉴定失败';
        const fa = state.same.job?.filename_a || 'A', fb = state.same.job?.filename_b || 'B';
        stopSamePoll(); state.same.job.status = 'error'; state.same.job.error = errMsg; renderSameProcessing();
        pushNotification({ kind: 'error', title: '同曲鉴定失败', body: `${fa} vs ${fb}：${errMsg}` });
        return;
      }
      updateSameProcUI();
    } catch (e) { /* 网络短暂抖动：继续重试 */ }
    samePollTimer = setTimeout(tick, 1000);
    if (state.same.job && state.same.job.id === id) state.same.pollTimer = samePollTimer;
  };
  samePollTimer = setTimeout(tick, 700);
  if (state.same.job && state.same.job.id === id) state.same.pollTimer = samePollTimer;
}
function renderSameProcessing() {
  cleanupResultCharts();
  const job = state.same.job;
  if (!job) { location.hash = '#/same'; return; }
  if (job.status === 'error') {
    $('#app').innerHTML = `<div class="same-proc panel panel-pad reveal"><div class="eyebrow">SAME-SONG</div><h2>同曲鉴定未能完成</h2><div class="same-err">${esc(job.error || '比对失败，请重试或更换片段')}</div><div class="same-actions"><a class="btn btn-primary" href="#/same">${icon('refresh', 16)} 返回重新选择</a></div></div>`;
    return;
  }
  const last = (job.events || [])[job.events.length - 1] || {};
  const pct = clamp(Number(last.pct ?? job.lastPct ?? 0), 0, 100);
  $('#app').innerHTML = `
  <div class="same-proc panel panel-pad reveal">
    <div class="eyebrow">SAME-SONG · 同曲鉴定进行中</div>
    <div class="same-proc-head"><h2>正在比对两段演唱的细节…</h2><span class="chip cyan" id="sameProcPct">${Math.round(pct)}%</span></div>
    <div class="same-proc-files">
      <div class="same-proc-file"><b>A · ${esc(job.filename_a || '第一段')}</b><span>${fmtBytes(job.file_size_a || 0)}</span></div>
      <div class="same-proc-file"><b>B · ${esc(job.filename_b || '第二段')}</b><span>${fmtBytes(job.file_size_b || 0)}</span></div>
    </div>
    <div class="same-bar"><i id="sameProcBar" style="width:${pct}%"></i></div>
    <div class="same-proc-stage" id="sameProcStage">${esc(last.label || '正在上传并排队，等待 GPU 空闲…')}</div>
    <div class="same-proc-log" id="sameProcLog">${(job.events || []).map((ev) => `<div>· ${esc(ev.label || ev.message || '')}</div>`).join('') || '<div>等待任务开始…</div>'}</div>
    <p class="same-start-note" style="margin-top:12px">${icon('info', 14)} 每条音轨默认最多取前 6 分钟进行比较；人声分离（Demucs）比较耗时，通常需要几十秒到数分钟，请保持页面打开。</p>
  </div>`;
}
function updateSameProcUI() {
  const job = state.same.job;
  if (!job) return;
  const last = (job.events || [])[job.events.length - 1] || {};
  const pct = clamp(Number(last.pct ?? job.lastPct ?? 0), 0, 100);
  job.lastPct = pct;
  const bar = $('#sameProcBar'), pctEl = $('#sameProcPct'), stage = $('#sameProcStage'), log = $('#sameProcLog');
  if (bar) bar.style.width = `${pct}%`;
  if (pctEl) pctEl.textContent = `${Math.round(pct)}%`;
  if (stage) stage.textContent = last.label || last.message || '处理中…';
  if (log) {
    log.innerHTML = (job.events || []).map((ev) => `<div>${ev.type === 'error' ? '✕ ' : '· '}${esc(ev.label || ev.message || '')}</div>`).join('') || '<div>等待任务开始…</div>';
    log.scrollTop = log.scrollHeight;
  }
}
function sameErrorHtml(msg) {
  return `<div class="same-proc panel panel-pad reveal"><div class="eyebrow">SAME-SONG</div><h2>同曲鉴定结果不可用</h2><div class="same-err">${esc(msg)}</div><div class="same-actions"><a class="btn btn-primary" href="#/same">${icon('refresh', 16)} 重新开始同曲鉴定</a></div></div>`;
}
async function openSameJob(id, token) {
  showLoading('正在连接同曲鉴定任务…');
  try {
    const res = await fetch(`/api/same-song/${id}`, { cache: 'no-store' });
    const data = await res.json().catch(() => ({}));
    if (token !== state.routeToken) return;
    if (!res.ok) throw new Error(data.detail || '同曲鉴定任务不存在或已过期');
    if (data.status === 'done' && data.result) { state.same.job = null; location.replace(`#/same-result/${id}`); return; }
    if (data.status === 'error') {
      state.same.job = { id, status: 'error', error: data.error || '同曲鉴定失败', filename_a: data.filename_a, filename_b: data.filename_b, file_size_a: data.file_size_a, file_size_b: data.file_size_b, events: data.events || [] };
      renderSameProcessing();
      return;
    }
    state.same.job = {
      id, status: data.status || 'queued', filename_a: data.filename_a, filename_b: data.filename_b,
      file_size_a: data.file_size_a, file_size_b: data.file_size_b, events: data.events || [], lastPct: 0, result: null, error: null,
    };
    renderSameProcessing();
    startSamePoll(id);
  } catch (e) {
    if (token === state.routeToken) $('#app').innerHTML = sameErrorHtml(e.message || String(e));
  }
}
async function openSameResult(id, token) {
  showLoading('正在载入同曲鉴定结果…');
  try {
    const res = await fetch(`/api/same-song/${id}`, { cache: 'no-store' });
    const data = await res.json().catch(() => ({}));
    if (token !== state.routeToken) return;
    if (!res.ok) throw new Error(data.detail || '同曲鉴定结果不存在或已过期');
    if (data.status === 'done' && data.result) {
      state.same.result = data.result; state.same.resultId = id; state.same.job = null;
      renderSameResult(data.result);
      window.scrollTo({ top: 0 });
      return;
    }
    if (data.status === 'queued' || data.status === 'running') {
      state.same.job = {
        id, status: data.status, filename_a: data.filename_a, filename_b: data.filename_b,
        file_size_a: data.file_size_a, file_size_b: data.file_size_b, events: data.events || [], lastPct: 0, result: null, error: null,
      };
      location.replace(`#/same-job/${id}`);
      return;
    }
    if (data.status === 'error') throw new Error(data.error || '同曲鉴定失败');
    throw new Error('结果尚未生成');
  } catch (e) {
    if (token === state.routeToken) $('#app').innerHTML = sameErrorHtml(e.message || String(e));
  }
}
function samePlayerMediaTag(which, f) {
  const id = state.same.resultId || state.same.result?.id || '';
  const url = `/api/same-song/${encodeURIComponent(id)}/media/${which}`;
  const W = which.toUpperCase();
  // 同曲页面允许 A/B 成对同步对照；其它媒体播放时会自动暂停这一组
  if (f && f.browser_video) {
    return `<video id="sameMedia${W}" data-vt-sync-group="same-ab" controls playsinline preload="metadata" src="${url}"></video>`;
  }
  return `<audio id="sameMedia${W}" data-vt-sync-group="same-ab" controls preload="metadata" src="${url}"></audio>`;
}
const SAME_MIX_MAIN_KEYS = ['vocals_aligned_both', 'vocals_aligned_diff', 'a_vocals', 'b_vocals_aligned', 'mix_both', 'vocals_both', 'accomp_both', 'vocal_diff'];
function sameStemPanelHtml(r) {
  const meta = r.stem_audio;
  if (!meta || typeof meta !== 'object' || meta.available === false || !meta.tracks) {
    const reason = (meta && (meta.reason || (meta.vocal_identity && meta.vocal_identity.reason)))
      || '本次结果没有拼合试听与分轨数据（可能是旧版本生成的结果，或拼合音频编码失败）。重新运行一次同曲鉴定即可生成人声/伴奏分轨、拼合试听与逐窗人声切片。';
    return `<div class="same-stem-unavailable">${icon('info', 15)}<div><b>本次没有可用的拼合试听 / 人声伴奏分轨</b><p>${esc(reason)}</p></div></div>`;
  }
  const tracks = meta.tracks || {};
  const mainAvailable = SAME_MIX_MAIN_KEYS.filter((k) => tracks[k] && tracks[k].available);
  const firstMain = mainAvailable[0] || '';
  const chips = SAME_MIX_MAIN_KEYS.map((k) => {
    const tr = tracks[k] || {};
    const dis = !tr.available;
    const title = dis ? (tr.reason || '该音轨不可用') : (tr.hint || tr.label || '');
    return `<button type="button" class="same-mix-chip${dis ? ' is-disabled' : ''}" data-mix-key="${k}"${dis ? ' disabled' : ''} title="${esc(title)}">${esc(tr.short || tr.label || k)}</button>`;
  }).join('');
  const mainHint = firstMain ? (tracks[firstMain].hint || '') : '没有可用的拼合音轨（请检查 FFmpeg 与磁盘空间）。';
  const ident = meta.vocal_identity || {};
  let identHtml = '';
  if (ident.available) {
    const corrNum = ident.wave_corr ?? ident.max_corr;
    const corrPct = Number(corrNum) * 100;
    const tone = ['ai', 'warn', 'neutral', 'real'].includes(ident.tone) ? ident.tone : 'neutral';
    const pcorr = ident.pitch_corr;
    const presid = ident.pitch_resid_p90_cents;
    const pmed = ident.pitch_abs_median_cents;
    const scale = ident.time_scale_ratio;
    const extraChip = [];
    if (pcorr != null && isFinite(Number(pcorr))) extraChip.push(`音高轨迹相关 ${(Number(pcorr) * 100).toFixed(1)}%`);
    if (presid != null && isFinite(Number(presid))) extraChip.push(`扣移调残余 P90 ${Number(presid).toFixed(1)} 音分`);
    if (pmed != null && isFinite(Number(pmed))) extraChip.push(`绝对音高差中位 ${Number(pmed).toFixed(1)} 音分`);
    if (scale != null && isFinite(Number(scale))) extraChip.push(`时间伸缩比 ${Number(scale).toFixed(3)}`);
    identHtml = `<div class="same-ident tone-${tone}">
      <div class="same-ident-head">
        <b>${icon('wave', 15)} 整段对齐人声一致性：${esc(ident.label || '')}</b>
        <span>对齐波形相关 ${Number.isFinite(corrPct) ? corrPct.toFixed(1) : '—'}% · 反相残留 ${ident.residual_db ?? '—'} dB</span>
      </div>
      <p>${esc(ident.summary || '')}</p>
      ${extraChip.length ? `<div class="same-chip-rows" style="margin:6px 0">${extraChip.map((x) => `<span class="chip">${esc(x)}</span>`).join('')}<span class="chip ${ident.aligned ? 'cyan' : 'neutral'}">${ident.aligned ? '整段自动时间对齐 + 残差修正' : '仅有效起点对齐（自动对齐未成功）'}</span></div>` : ''}
      <p class="same-ident-note">搜索范围：有效去静音人声段 ${ident.compared_seconds ?? '—'} s（最多前 6 分钟）；先 10 fps 音级+MFCC DTW 粗对齐，再 100 fps 音高/音级 ±150 ms 细对齐与 ±250 ms 残差修正。分档参考：对齐波形相关 ≥95% 且同音高 → 同录音级强旁证；≥82% → 高度相似；音高轨迹相关 ≥99.3% 且扣移调残余 P90 ≤8 音分 → 音高轨迹同源级；音高绝对偏差 ≥60 音分 → 音调明显不一致。该指标仅作人工听审旁证，不是 AI 概率，也不能单独定性。</p>
    </div>`;
  } else {
    identHtml = `<div class="same-ident tone-neutral"><div class="same-ident-head"><b>${icon('wave', 15)} 人声一致性不可用</b></div><p>${esc(ident.reason || '至少一段未能分离人声，无法计算波形相关与反相残留。')}</p></div>`;
  }
  const sideTabs = (side) => {
    const kinds = [
      ['vocals', '人声', tracks[`${side}_vocals`]],
      ['original', '原曲', { available: true, hint: '未分离的原始混音试听（保留原时间轴）' }],
      ['accomp', '伴奏', tracks[`${side}_accomp`]],
    ];
    return kinds.map(([kind, label, tr]) => {
      const dis = !tr || !tr.available;
      const title = dis ? ((tr && tr.reason) || '该分轨不可用') : (tr.hint || '');
      return `<button type="button" class="same-track-tab${dis ? ' is-disabled' : ''}" data-side="${side}" data-kind="${kind}"${dis ? ' disabled' : ''} title="${esc(title)}">${esc(label)}</button>`;
    }).join('');
  };
  const anyVocal = !!(tracks.a_vocals && tracks.a_vocals.available && tracks.b_vocals && tracks.b_vocals.available);
  return `
    <div class="same-stem-wrap">
      <div class="same-stem-block">
        <div class="same-stem-head"><b>${icon('layers', 14)} 双干声整段自动对齐拼合试听</b><span>先把 A/B 分离干声按全曲旋律与节奏自动对齐（时间伸缩），默认听「干声拼合」；可切「干声反相」听差异残留，或切「A 干声 / B 干声对齐」在同一时间刻度直接 A/B 切换对比</span></div>
        <div class="same-mix-chips" id="sameMixChips">${chips}</div>
        <audio id="sameMixAudio" controls preload="metadata"></audio>
        <p class="same-mix-hint" id="sameMixHint">${esc(mainHint)}</p>
      </div>
      ${identHtml}
      <div class="same-stem-block">
        <div class="same-stem-head"><b>${icon('headphone', 14)} 分轨对照播放器（A / B 同步）</b><span>分别选择 A、B 的人声/伴奏/原曲；成对同步播放，切换到其它播放器时自动暂停旧声音</span></div>
        <div class="same-stem-grid">
          <div class="same-stem-col">
            <div class="same-stem-col-head"><b>A 段分轨</b><span id="sameTrackKindA">—</span></div>
            <div class="same-track-tabs" data-track-side="a">${sideTabs('a')}</div>
            <audio id="sameTrackA" data-vt-sync-group="same-track-ab" controls preload="metadata"></audio>
          </div>
          <div class="same-stem-col">
            <div class="same-stem-col-head"><b>B 段分轨</b><span id="sameTrackKindB">—</span></div>
            <div class="same-track-tabs" data-track-side="b">${sideTabs('b')}</div>
            <audio id="sameTrackB" data-vt-sync-group="same-track-ab" controls preload="metadata"></audio>
          </div>
        </div>
        <div class="same-sync-row">
          <button class="btn btn-primary btn-sm" id="sameTrackPlayBoth" type="button">${icon('play', 14)} 同步播放 A/B 当前分轨</button>
          <button class="btn btn-ghost btn-sm" id="sameTrackPauseBoth" type="button">${icon('pause', 14)} 暂停两段</button>
          <button class="btn btn-ghost btn-sm" id="sameTrackBackBoth" type="button">回到开头</button>
          <span class="same-sync-tip" id="sameTrackHint">${anyVocal ? '默认选择「人声」；点击下方切片的「人声切片」会从这里的对应时间同步播放并在切片末尾自动停止。' : '当前缺少至少一段分离人声，分轨播放器仅提供原曲试听。'}</span>
        </div>
      </div>
      <p class="same-stem-limits">${esc((meta.limits || []).slice(0, 3).join(' '))}</p>
    </div>`;
}
function sameMetricChips(comp) {
  const pick = SAME_COMP_METRICS[comp.key] || [];
  const metrics = comp.metrics || {};
  return pick.map(([k, label, unit]) => {
    const v = metrics[k];
    if (v === null || v === undefined || typeof v === 'object') return '';
    const av = (typeof v === 'number' && Math.abs(v) < 0.0005) ? 0 : v;
    const val = typeof av === 'number'
      ? (Math.abs(av) >= 100 ? av.toFixed(0) : Math.abs(av) >= 10 ? av.toFixed(1) : av.toFixed(3).replace(/0+$/, '').replace(/\.$/, ''))
      : String(av);
    return `<span>${esc(label)} ${esc(val)}${unit ? ' ' + esc(unit) : ''}</span>`;
  }).filter(Boolean).join('');
}
function renderSameResult(r) {
  cleanupResultCharts();
  const id = r.id || state.same.resultId || '';
  const verdict = r.verdict || {};
  const tone = ['ai', 'mixed', 'warn', 'real', 'neutral'].includes(verdict.tone) ? verdict.tone : 'neutral';
  const score = clamp(Number(r.reproduction_score) || 0, 0, 100);
  const files = r.files || {};
  const fa = files.a || {}, fb = files.b || {};
  const ctx = r.context || {};
  const changed = ctx.changed_labels || [], sameLabels = ctx.same_labels || [], clues = ctx.observed_difference_clues || [];
  const comps = r.components || [];
  const windows = r.windows || [];
  const hotCount = windows.filter((w) => w.is_suspicious || Number(w.local_similarity) >= 85).length;
  const stems = r.stems || {};
  const fallbackStems = Object.entries(stems).filter(([, v]) => v && v.used === 'mix_fallback');
  const stemModeText = Object.entries(stems).map(([k, v]) => `${k.toUpperCase()}：${{ demucs_vocals: 'Demucs 人声分离', mix_fallback: '混音回退', skipped_duplicate_file: '文件相同跳过' }[v?.used] || v?.used || '—'}`).join(' · ');
  const compHtml = comps.map((c) => {
    const s = c.score;
    const has = s !== null && s !== undefined && Number.isFinite(Number(s));
    const sv = has ? clamp(Number(s), 0, 100) : 0;
    return `<div class="same-comp">
      <div class="same-comp-head"><div><b>${esc(c.label || c.key)}</b><small>权重 ${Math.round((Number(c.weight) || 0) * 100)}%</small></div>${has ? `<div class="same-comp-score">${sv.toFixed(1)}</div>` : `<div class="same-comp-score na">不可用</div>`}</div>
      <div class="same-comp-bar"><i style="width:${sv}%"></i></div>
      <div class="same-comp-metrics">${sameMetricChips(c)}</div>
      ${c.formula ? `<p class="formula">公式：${esc(c.formula)}</p>` : ''}
      ${c.note ? `<p class="note">${esc(c.note)}</p>` : ''}
    </div>`;
  }).join('');
  const stemTracks = (r.stem_audio && r.stem_audio.available && r.stem_audio.tracks) ? r.stem_audio.tracks : {};
  const canVocalSlice = !!(stemTracks.a_vocals && stemTracks.a_vocals.available && stemTracks.b_vocals && stemTracks.b_vocals.available);
  const winHtml = windows.length ? windows.map((w, idx) => {
    const hot = w.is_suspicious || Number(w.local_similarity) >= 85;
    const ls = Number(w.local_similarity);
    const aS = Number(w.a_start) || 0, aE = Number(w.a_end) || (aS + 5);
    const bS = Number(w.b_start) || 0, bE = Number(w.b_end) || (bS + 5);
    return `<div class="same-win ${hot ? 'hot' : ''}" data-win-a="${aS}" data-win-a-end="${aE}" data-win-b="${bS}" data-win-b-end="${bE}">
      <button class="same-win-main" type="button" data-win-a="${aS}" data-win-b="${bS}" title="点击让上方两段原曲/视频跳到这个时间并同步播放">
        <span class="same-win-score">${Number.isFinite(ls) ? ls.toFixed(0) : '—'}</span>
        <span class="same-win-body"><b>A ${fmtTimeShort(aS)}–${fmtTimeShort(aE)} ↔ B ${fmtTimeShort(bS)}–${fmtTimeShort(bE)}</b><span>音高偏差 ${w.pitch_dev_cents ?? '—'} 音分 · 音色距离 ${w.mfcc_distance ?? '—'} · 响度差 ${w.rms_diff_db ?? '—'} dB</span></span>
      </button>
      ${canVocalSlice ? `<button class="same-win-vocal" type="button" data-win-idx="${idx}" data-win-a="${aS}" data-win-a-end="${aE}" data-win-b="${bS}" data-win-b-end="${bE}" title="用分离人声试听这一窗：A/B 人声同时播放，到切片末尾自动暂停">${icon('play', 12)} 人声切片</button>` : ''}
    </div>`;
  }).join('') : `<p class="muted">本次没有生成局部窗口（有效演唱不足或无法对齐）。</p>`;
  const explainHtml = (r.explanations || []).map((e) => `<div class="same-explain kind-${esc(e.kind || 'content')}"><b>${esc(e.title || '')}</b><p>${esc(e.detail || '')}</p></div>`).join('');
  const limitsHtml = (r.limitations || []).map((x) => `<li>${esc(x)}</li>`).join('');
  const sameInfo = r.same_song || {};
  const contextPanel = `<div class="same-context ${ctx.any_changed ? 'note-warn' : ''}">
    <div class="same-chip-rows">
      ${ctx.cross_context_suspicious ? `<span class="chip ai">${icon('alert', 13)} 跨情境仍高度相似 · 建议重点复核</span>` : ''}
      ${ctx.any_changed ? `<span class="chip neutral">条件有变化（${ctx.changed_count} 项）</span>` : (ctx.provided ? `<span class="chip cyan">条件基本一致</span>` : `<span class="chip">未填写条件差异</span>`)}
    </div>
    ${changed.length ? `<div class="same-chip-rows"><span class="muted">你填写的「有变化」：</span>${changed.map((x) => `<span class="chip neutral">${esc(x)}</span>`).join('')}</div>` : ''}
    ${sameLabels.length ? `<div class="same-chip-rows"><span class="muted">你填写的「基本一致」：</span>${sameLabels.map((x) => `<span class="chip cyan">${esc(x)}</span>`).join('')}</div>` : ''}
    <p>${esc(ctx.note || '未填写两次录音的条件差异。')}</p>
    <ul>${clues.map((c) => `<li>${esc(c)}</li>`).join('')}</ul>
  </div>`;

  $('#app').innerHTML = `
  <div class="reveal">
    <div class="eyebrow">SAME-SONG RESULT · 同曲鉴定结果</div>
    <div class="same-section-title" style="margin-top:8px">
      <h2 style="margin:0;font-size:clamp(22px,3vw,30px)">同一首歌的两次录音，有多像同一模板复现？</h2>
      <span>${esc(r.created_at || '')}</span>
    </div>
    <div class="same-result-top">
      <div class="same-verdict tone-${tone}">
        <div class="vlabel">${icon(tone === 'ai' ? 'alert' : tone === 'real' ? 'check' : 'info', 15)} ${esc(verdict.label || '同曲鉴定结果')}</div>
        <p>${esc(verdict.detail || '')}</p>
        <div class="same-chip-rows">
          <span class="chip blue">同曲内容匹配 ${Number(sameInfo.content_similarity ?? 0).toFixed(1)}%</span>
          <span class="chip ${sameInfo.matched ? 'cyan' : 'neutral'}">${sameInfo.matched ? '确认同一首歌 / 同段落' : '未确认同一首歌'}</span>
          <span class="chip">移调 ${sameInfo.key_shift_semitones ?? '—'} 半音</span>
          <span class="chip">A ${sameInfo.active_seconds_a ?? '—'}s · B ${sameInfo.active_seconds_b ?? '—'}s</span>
        </div>
        ${fallbackStems.length ? `<div class="same-warn same-stem-warn">${icon('alert', 15)} 至少一段人声分离失败，已退回原始混音比较：${esc(fallbackStems.map(([k, v]) => `${k.toUpperCase()} 段${v.error ? '（' + v.error + '）' : ''}`).join('；'))}。相同伴奏/混音可能抬高一致度，本次只能作弱旁证。</div>` : ''}
      </div>
      <div class="same-score-box">
        <div class="same-score-label">复现一致度 · 0–100（不是 AI 概率）</div>
        <div class="same-score-num">${score.toFixed(1)}<small>/ 100</small></div>
        <div class="same-score-track"><i style="width:${score}%"></i><em style="left:65%"></em><em style="left:85%"></em></div>
        <div class="same-score-meta">
          <span class="chip">置信度 ${r.confidence !== undefined ? Number(r.confidence).toFixed(0) + '%' : '—'}</span>
        </div>
        <div class="same-score-foot">判读门槛：≥85 且四轴达标 → 疑似同模板；65–84 较相似；&lt;65 差异明显。</div>
        <div class="same-score-foot">同曲鉴定只比较两次录音的细节有多接近；同一人同编曲/强修音/同伴奏也可能偏高，低一致度也不能反推真人。请结合单文件检测与人工听审。</div>
      </div>
    </div>

    <div class="same-section">
      <div class="same-section-title"><h3>${icon('headphone', 17)} 两段原曲 / 视频对照试听</h3><span>同曲页面允许 A/B 成对同步对照；点击下方切片主体可让两段原曲同时跳到对应时间</span></div>
      <div class="same-players">
        <div class="same-player">
          <div class="same-player-head"><b>A · ${esc(fa.filename || '第一段')}</b><span>${fa.duration ? fmtTime(fa.duration) : ''}</span></div>
          ${samePlayerMediaTag('a', fa)}
          <div class="pmeta">${esc(fa.is_video ? '视频' : '音频')} · ${fmtBytes(fa.size_bytes || 0)} · SHA-256 ${esc((fa.sha256 || '').slice(0, 16))}…${fa.browser_video ? ' · 原视频直接播放' : ' · 试听为前 6 分钟音频'}</div>
        </div>
        <div class="same-player">
          <div class="same-player-head"><b>B · ${esc(fb.filename || '第二段')}</b><span>${fb.duration ? fmtTime(fb.duration) : ''}</span></div>
          ${samePlayerMediaTag('b', fb)}
          <div class="pmeta">${esc(fb.is_video ? '视频' : '音频')} · ${fmtBytes(fb.size_bytes || 0)} · SHA-256 ${esc((fb.sha256 || '').slice(0, 16))}…${fb.browser_video ? ' · 原视频直接播放' : ' · 试听为前 6 分钟音频'}</div>
        </div>
      </div>
      <div class="same-sync-row">
        <button class="btn btn-primary btn-sm" id="samePlayBoth" type="button">${icon('play', 14)} 同步播放</button>
        <button class="btn btn-ghost btn-sm" id="samePauseBoth" type="button">${icon('pause', 14)} 暂停两段</button>
        <button class="btn btn-ghost btn-sm" id="sameBackBoth" type="button">回到开头</button>
        <span class="same-sync-tip">建议戴耳机对比同一句的换气、颤音、咬字、力度与尾音。${stemModeText ? '人声来源：' + esc(stemModeText) : ''}</span>
      </div>
    </div>

    <div class="same-section" id="sameStemSection">
      <div class="same-section-title"><h3>${icon('layers', 17)} 拼合试听 · 人声/伴奏分轨</h3><span>把两首歌拼在一起听，分离人声与伴奏，量化人声是否几乎一模一样</span></div>
      ${sameStemPanelHtml(r)}
    </div>

    <div class="same-section">
      <div class="same-section-title"><h3>${icon('layers', 17)} 情境条件与差异解释</h3><span>情绪、疲惫、嗓子、环境、设备的更换都会影响发挥</span></div>
      ${contextPanel}
    </div>

    <div class="same-section">
      <div class="same-section-title"><h3>${icon('target', 17)} 五维复现一致度</h3><span>均为 0–100，越高表示两段越像同一模板/同源复现</span></div>
      <div class="same-comp-grid">${compHtml || '<p class="muted">无分项数据。</p>'}</div>
    </div>

    <div class="same-section">
      <div class="same-section-title"><h3>${icon('clock', 17)} 人声一致性差异切片（5 秒窗 / 2.5 秒步长）</h3><span>${windows.length} 个窗口，其中 ${hotCount} 个 ≥85 分；点窗口主体播原曲对照，点「人声切片」听该窗分离人声</span></div>
      <div class="same-wins">${winHtml}</div>
    </div>

    <div class="same-section">
      <div class="same-section-title"><h3>${icon('book', 17)} 证据与解读</h3><span>逐项说明「为什么高分 / 为什么低分」</span></div>
      <div class="same-explain-list">${explainHtml || '<p class="muted">无解释条目。</p>'}</div>
    </div>

    <div class="same-section">
      <div class="same-section-title"><h3>${icon('alert', 17)} 方法与局限</h3><span>请在使用结论前完整阅读</span></div>
      <div class="panel panel-pad">
        <ul class="same-limits">${limitsHtml}</ul>
        <p class="same-start-note" style="margin-top:12px">${esc(r.disclaimer || '')}</p>
        <div class="same-actions">
          <button class="btn btn-ghost btn-sm" id="sameCopyBtn" type="button">${icon('copy', 14)} 复制结论</button>
          <button class="btn btn-ghost btn-sm" id="sameExportBtn" type="button">${icon('download', 14)} 导出 JSON</button>
          <a class="btn btn-ghost btn-sm" href="#/same">${icon('refresh', 14)} 重新比对</a>
        </div>
      </div>
    </div>
  </div>`;
  bindSameResult(r);
}
function buildSameCopyText(r) {
  const v = r.verdict || {}, ctx = r.context || {};
  const lines = [];
  lines.push('声鉴 VoiceTrace · 同曲鉴定结果');
  lines.push(`判定：${v.label || ''}`);
  lines.push(`复现一致度：${Number(r.reproduction_score || 0).toFixed(1)} / 100（不是 AI 概率，是两次录音细节相似度）`);
  lines.push(`置信度：${r.confidence !== undefined ? Number(r.confidence).toFixed(0) + '%' : '—'}`);
  lines.push(`同曲内容匹配：${Number((r.same_song || {}).content_similarity || 0).toFixed(1)}% · 移调 ${(r.same_song || {}).key_shift_semitones ?? '—'} 半音`);
  const ident = r.stem_audio && r.stem_audio.vocal_identity;
  if (ident && ident.available) {
    lines.push(`人声一致性旁证：${ident.label || ''}（对齐波形相关 ${(Number(ident.wave_corr ?? ident.max_corr) * 100).toFixed(1)}%，反相残留 ${ident.residual_db} dB${ident.pitch_corr != null ? `，音高轨迹相关 ${(Number(ident.pitch_corr) * 100).toFixed(1)}%` : ''}${ident.pitch_resid_p90_cents != null ? `，扣移调残余 P90 ${Number(ident.pitch_resid_p90_cents).toFixed(1)} 音分` : ''}${ident.pitch_abs_median_cents != null ? `，绝对音高差中位 ${Number(ident.pitch_abs_median_cents).toFixed(1)} 音分` : ''}；${ident.aligned ? '整段自动对齐' : '仅有效起点对齐'}）`);
    if (ident.summary) lines.push(ident.summary);
  }
  lines.push(`结论说明：${v.detail || ''}`);
  lines.push('分项：' + (r.components || []).map((c) => `${c.label} ${c.score ?? '不可用'}`).join(' · '));
  if (ctx.any_changed) lines.push(`条件变化：${(ctx.changed_labels || []).join('、')}`);
  if (ctx.note) lines.push(`情境说明：${ctx.note}`);
  lines.push(`免责声明：${r.disclaimer || ''}`);
  lines.push('同曲鉴定是统计性取证旁证，请勿单独用于公开指控；请结合原文件、单文件检测与人工听审。');
  return lines.join('\n');
}
async function sameCopyText(r) {
  const txt = buildSameCopyText(r);
  try { await navigator.clipboard.writeText(txt); toast('结论已复制到剪贴板', 'ok'); return; } catch (e) { /* fallback */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = txt; ta.style.position = 'fixed'; ta.style.left = '-9999px';
    document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
    toast('结论已复制到剪贴板', 'ok');
  } catch (e) { toast('复制失败，请手动选择文本复制', 'err'); }
}
function sameExportJson(r) {
  const blob = new Blob([JSON.stringify(r, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = `VoiceTrace-同曲鉴定-${(r.id || 'result').slice(0, 8)}.json`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
  toast('已导出 JSON 结果文件', 'ok');
}
function bindSameResult(r) {
  const sid = r.id || state.same.resultId || '';
  const mediaA = $('#sameMediaA'), mediaB = $('#sameMediaB');
  const pauseOriginal = () => {
    try { mediaA && mediaA.pause(); } catch (e) {}
    try { mediaB && mediaB.pause(); } catch (e) {}
  };
  const playFrom = (ta, tb) => {
    if (!mediaA || !mediaB) return;
    pauseOriginal();
    try { if (Number.isFinite(ta)) mediaA.currentTime = Math.max(0, ta); } catch (e) {}
    try { if (Number.isFinite(tb)) mediaB.currentTime = Math.max(0, tb); } catch (e) {}
    // 先同步暂停同曲分轨/拼合播放器，再成对起播（原曲 A/B 属于同一个同步组）
    vtExclusivePlayback(mediaA);
    const p1 = mediaA.play(), p2 = mediaB.play();
    if (p1 && p1.catch) p1.catch(() => toast('浏览器阻止了自动播放，请点播放器上的播放键', 'err'));
    if (p2 && p2.catch) p2.catch(() => {});
  };
  const playBtn = $('#samePlayBoth');
  if (playBtn) playBtn.addEventListener('click', () => { playFrom(mediaA ? mediaA.currentTime : 0, mediaB ? mediaB.currentTime : 0); });
  const pauseBtn = $('#samePauseBoth');
  if (pauseBtn) pauseBtn.addEventListener('click', pauseOriginal);
  const backBtn = $('#sameBackBoth');
  if (backBtn) backBtn.addEventListener('click', () => { pauseOriginal(); try { if (mediaA) mediaA.currentTime = 0; if (mediaB) mediaB.currentTime = 0; } catch (e) {} });

  /* ---------------- 拼合试听 / 人声伴奏分轨 / 逐窗人声切片 ---------------- */
  const stemMeta = (r.stem_audio && r.stem_audio.available && r.stem_audio.tracks) ? r.stem_audio : null;
  const tracks = stemMeta ? stemMeta.tracks : {};
  const mixAudio = $('#sameMixAudio');
  const trackA = $('#sameTrackA'), trackB = $('#sameTrackB');
  const trackState = { a: '', b: '', playing: '' };
  const kindLabel = { vocals: '人声', original: '原曲', accomp: '伴奏' };
  let sliceStop = { active: false, endA: 0, endB: 0, card: null, idx: -1 };
  let sliceStarting = false;
  let sliceGuardUntil = 0;
  let sliceTimer = 0;
  const clearSliceTimer = () => { if (sliceTimer) { clearTimeout(sliceTimer); sliceTimer = 0; } };
  const clearSliceStop = () => {
    clearSliceTimer();
    if (sliceStop.card) sliceStop.card.classList.remove('is-active');
    sliceStop = { active: false, endA: 0, endB: 0, card: null, idx: -1 };
  };
  const stopTrackPair = (finished) => {
    const card = sliceStop.card;
    const wasActive = sliceStop.active;
    clearSliceTimer();
    sliceStop.active = false;
    try { trackA && trackA.pause(); } catch (e) {}
    try { trackB && trackB.pause(); } catch (e) {}
    if (card) card.classList.remove('is-active');
    if (finished && wasActive) {
      const hint = $('#sameTrackHint');
      if (hint) hint.textContent = '本段人声切片播放完毕；可继续点击其它「人声切片」，或切换人声/伴奏/原曲继续对照。';
    }
    sliceStop = { active: false, endA: 0, endB: 0, card: null, idx: -1 };
  };
  const mediaReady = (m) => new Promise((resolve) => {
    if (!m || m.readyState >= 1) { resolve(); return; }
    let done = false;
    const fin = () => { if (done) return; done = true; m.removeEventListener('loadedmetadata', fin); resolve(); };
    m.addEventListener('loadedmetadata', fin);
    setTimeout(fin, 1500);
  });

  // 1) 双歌拼合试听（单播放器切换原曲 / 人声 / 伴奏 / 人声反相差异）
  let activeMixKey = '';
  const setMixMode = (key) => {
    if (!mixAudio) return;
    const tr = tracks[key];
    if (!tr || !tr.available || !tr.url) return;
    const wasPlaying = !mixAudio.paused;
    const oldT = Number.isFinite(mixAudio.currentTime) ? mixAudio.currentTime : 0;
    activeMixKey = key;
    $$('#sameMixChips .same-mix-chip').forEach((b) => {
      const on = b.dataset.mixKey === key;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    const hint = $('#sameMixHint');
    if (hint) hint.textContent = tr.hint || tr.label || '';
    if (mixAudio.dataset.mixKey === key && mixAudio.getAttribute('src')) return;
    mixAudio.dataset.mixKey = key;
    mixAudio.src = tr.url;
    try { mixAudio.load(); } catch (e) {}
    if (oldT > 0.05) {
      mixAudio.addEventListener('loadedmetadata', () => {
        try { mixAudio.currentTime = Math.min(oldT, Number.isFinite(mixAudio.duration) ? mixAudio.duration : oldT); } catch (e) {}
      }, { once: true });
    }
    if (wasPlaying) {
      const p = mixAudio.play();
      if (p && p.catch) p.catch(() => {});
    }
  };
  if (stemMeta && mixAudio) {
    const firstMix = SAME_MIX_MAIN_KEYS.find((k) => tracks[k] && tracks[k].available) || '';
    if (firstMix) setMixMode(firstMix);
    $$('#sameMixChips .same-mix-chip').forEach((btn) => btn.addEventListener('click', () => {
      if (btn.disabled) return;
      clearSliceStop();
      setMixMode(btn.dataset.mixKey);
    }));
  }

  // 2) A/B 分轨对照播放器
  const trackUrlFor = (side, kind) => {
    if (kind === 'original') return `/api/same-song/${encodeURIComponent(sid)}/audio/${side}`;
    if (kind === 'vocals') return (tracks[`${side}_vocals`] && tracks[`${side}_vocals`].url) || '';
    if (kind === 'accomp') return (tracks[`${side}_accomp`] && tracks[`${side}_accomp`].url) || '';
    return '';
  };
  const refreshKindLabels = () => {
    const la = $('#sameTrackKindA'), lb = $('#sameTrackKindB');
    if (la) la.textContent = trackState.a ? `当前：${kindLabel[trackState.a]}` : '—';
    if (lb) lb.textContent = trackState.b ? `当前：${kindLabel[trackState.b]}` : '—';
  };
  const setTrackKind = (side, kind, opts = {}) => {
    const media = side === 'a' ? trackA : trackB;
    if (!media) return false;
    const url = trackUrlFor(side, kind);
    if (!url) return false;
    if (trackState[side] === kind && media.getAttribute('src')) return true;
    const wasPlaying = !media.paused;
    const oldT = Number.isFinite(media.currentTime) ? media.currentTime : 0;
    trackState[side] = kind;
    $$(`.same-track-tab[data-side="${side}"]`).forEach((b) => {
      const on = b.dataset.kind === kind;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    refreshKindLabels();
    media.src = url;
    try { media.load(); } catch (e) {}
    if (oldT > 0.05) {
      media.addEventListener('loadedmetadata', () => {
        try { media.currentTime = Math.min(oldT, Number.isFinite(media.duration) ? media.duration : oldT); } catch (e) {}
      }, { once: true });
    }
    if (wasPlaying || opts.play) {
      const p = media.play();
      if (p && p.catch) p.catch(() => {});
    }
    return true;
  };
  if (stemMeta && trackA && trackB) {
    const defaultKind = (side) => (trackUrlFor(side, 'vocals') ? 'vocals' : 'original');
    setTrackKind('a', defaultKind('a'));
    setTrackKind('b', defaultKind('b'));
    $$('.same-track-tab').forEach((btn) => btn.addEventListener('click', () => {
      if (btn.disabled) return;
      clearSliceStop();
      setTrackKind(btn.dataset.side, btn.dataset.kind);
      const hint = $('#sameTrackHint');
      if (hint) hint.textContent = `已切换分轨：A 当前「${kindLabel[trackState.a] || '—'}」 / B 当前「${kindLabel[trackState.b] || '—'}」；点击「同步播放 A/B 当前分轨」成对试听。`;
    }));
    const pauseTracksBtn = $('#sameTrackPauseBoth');
    if (pauseTracksBtn) pauseTracksBtn.addEventListener('click', () => {
      clearSliceStop();
      try { trackA.pause(); } catch (e) {}
      try { trackB.pause(); } catch (e) {}
    });
    const backTracksBtn = $('#sameTrackBackBoth');
    if (backTracksBtn) backTracksBtn.addEventListener('click', () => {
      clearSliceStop();
      try { trackA.pause(); trackA.currentTime = 0; } catch (e) {}
      try { trackB.pause(); trackB.currentTime = 0; } catch (e) {}
    });
    const playTracksBtn = $('#sameTrackPlayBoth');
    if (playTracksBtn) playTracksBtn.addEventListener('click', () => {
      clearSliceStop();
      vtExclusivePlayback(trackA);
      const p1 = trackA.play(), p2 = trackB.play();
      if (p1 && p1.catch) p1.catch(() => toast('浏览器阻止了自动播放，请点播放器上的播放键', 'err'));
      if (p2 && p2.catch) p2.catch(() => {});
      const hint = $('#sameTrackHint');
      if (hint) hint.textContent = '正在成对同步播放 A/B 当前所选分轨；切换分轨或点击「人声切片」会从对应位置继续。';
    });

    // 切片回放到头自动暂停（timeupdate 精准触发 + 定时器兜底）
    const checkSliceEnd = (media, which) => {
      if (!sliceStop.active || sliceStarting) return;
      const end = which === 'a' ? sliceStop.endA : sliceStop.endB;
      if (Number.isFinite(end) && media.currentTime >= end - 0.03) stopTrackPair(true);
    };
    trackA.addEventListener('timeupdate', () => checkSliceEnd(trackA, 'a'));
    trackB.addEventListener('timeupdate', () => checkSliceEnd(trackB, 'b'));
    const onTrackPause = () => {
      if (performance.now() < sliceGuardUntil) return;
      if (sliceStop.active && !sliceStarting) {
        clearSliceStop();
        try { trackA.pause(); } catch (e) {}
        try { trackB.pause(); } catch (e) {}
      }
    };
    trackA.addEventListener('pause', onTrackPause);
    trackB.addEventListener('pause', onTrackPause);

    const playVocalSlice = async (card) => {
      const aS = Number(card.dataset.winA) || 0;
      const aE = Number(card.dataset.winAEnd) || (aS + 5);
      const bS = Number(card.dataset.winB) || 0;
      const bE = Number(card.dataset.winBEnd) || (bS + 5);
      sliceStarting = true;
      sliceGuardUntil = performance.now() + 600;
      const okA = setTrackKind('a', 'vocals');
      const okB = setTrackKind('b', 'vocals');
      if (!okA || !okB) { sliceStarting = false; toast('当前结果没有同时可用的 A/B 双人声分轨，无法播放人声切片', 'err'); return; }
      clearSliceStop();
      try {
        await Promise.all([mediaReady(trackA), mediaReady(trackB)]);
        try { trackA.currentTime = Math.max(0, aS); } catch (e) {}
        try { trackB.currentTime = Math.max(0, bS); } catch (e) {}
        sliceStop = { active: true, endA: aE, endB: bE, card, idx: Number(card.dataset.winIdx) || -1 };
        card.classList.add('is-active');
        vtExclusivePlayback(trackA);
        const p1 = trackA.play(), p2 = trackB.play();
        if (p1 && p1.catch) p1.catch(() => { sliceStarting = false; clearSliceStop(); toast('浏览器阻止了自动播放，请再点一次「人声切片」', 'err'); });
        if (p2 && p2.catch) p2.catch(() => {});
        const dur = Math.max(0.25, Math.min(Math.max(0.2, aE - aS), Math.max(0.2, bE - bS)));
        sliceTimer = setTimeout(() => { if (sliceStop.active) stopTrackPair(true); }, dur * 1000 + 500);
        const hint = $('#sameTrackHint');
        if (hint) hint.textContent = `正在播放人声切片 A ${fmtTimeShort(aS)}–${fmtTimeShort(aE)} ↔ B ${fmtTimeShort(bS)}–${fmtTimeShort(bE)}（到切片末尾自动暂停）`;
      } finally {
        sliceStarting = false;
      }
      const sec = $('#sameStemSection');
      if (sec) sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
    };
    $$('.same-win-vocal').forEach((btn) => btn.addEventListener('click', () => {
      const card = btn.closest('.same-win');
      if (card) playVocalSlice(card);
    }));
  }

  // 点击窗口主体：原曲 / 视频同步跳到该窗口
  $$('.same-win-main').forEach((btn) => btn.addEventListener('click', () => {
    window.scrollTo({ top: 0, behavior: 'smooth' });
    playFrom(parseFloat(btn.dataset.winA) || 0, parseFloat(btn.dataset.winB) || 0);
  }));
  const copyBtn = $('#sameCopyBtn');
  if (copyBtn) copyBtn.addEventListener('click', () => sameCopyText(r));
  const exportBtn = $('#sameExportBtn');
  if (exportBtn) exportBtn.addEventListener('click', () => sameExportJson(r));
}

/* ==========================================================================
   检测更新与自动更新（v1.34）
   ========================================================================== */
function hideUpdateOverlay() {
  const ov = $('#updateOverlay'); if (ov) ov.classList.add('hidden');
}
function setUpdateOverlayMsg(msg, pct) {
  const m = $('#updOverlayMsg'), log = $('#updOverlayLog');
  if (m && msg) m.textContent = msg;
  if (log && typeof pct === 'number' && pct > 0) log.textContent = `进度 ${Math.round(pct)}% · 更新完成后会自动重启并刷新页面。`;
}
function showUpdateOverlay(msg, pct = 0, isErr = false) {
  const ov = $('#updateOverlay'); if (!ov) return;
  state.update.overlayError = !!isErr;
  ov.classList.remove('hidden'); ov.classList.toggle('err', !!isErr);
  const spinner = $('#updOverlaySpinner'); if (spinner) spinner.style.display = isErr ? 'none' : '';
  const title = $('#updOverlayTitle'); if (title) title.textContent = isErr ? '更新未完成' : '正在更新声鉴 VoiceTrace';
  const m = $('#updOverlayMsg'); if (m) m.textContent = msg || '正在准备更新…';
  const log = $('#updOverlayLog'); if (log) log.textContent = isErr
    ? (msg || '请稍后重试，或前往发行页手动下载新版本。')
    : (pct > 0 ? `进度 ${Math.round(pct)}% · 更新完成后会自动重启并刷新页面。` : '请保持页面打开，更新完成后会自动重启并刷新页面。');
  const close = $('#updOverlayClose'); if (close) close.classList.toggle('hidden', !isErr);
}
function showUpdateOverlayError(msg) {
  state.update.applying = false; state.update.waiting = false;
  showUpdateOverlay(msg || '更新失败，请稍后重试', 0, true);
}
function updateChipCurrentVersion() {
  const st = state.update.status;
  return (st && st.current_version) || (state.health && state.health.version) || '';
}
function renderUpdateUI() {
  const chip = $('#updateChip'), banner = $('#updateBanner');
  if (isPublicMode()) {
    if (chip) chip.classList.add('hidden');
    if (banner) banner.classList.add('hidden');
    return;
  }
  const st = state.update.status;
  if (!st) {
    if (chip) { chip.classList.remove('hidden'); chip.textContent = state.health?.version ? `v${state.health.version}` : '检查更新'; }
    return;
  }
  const cur = st.current_version || (state.health && state.health.version) || '';
  const latest = st.latest_version || '';
  const avail = !!st.available;
  const prog = st.progress || {};
  const install = st.install || {};
  if (chip) {
    chip.classList.remove('hidden');
    const hasNew = avail && !!latest;
    chip.classList.toggle('update-badge-btn', hasNew && !state.update.applying);
    if (prog.active && prog.stage !== 'idle') chip.textContent = `更新中 ${Math.round(Number(prog.percent) || 0)}%`;
    else if (hasNew) chip.textContent = `发现 v${latest}`;
    else chip.textContent = cur ? `v${cur}` : '检查更新';
    chip.title = `当前版本 v${cur || '?'}${hasNew ? ` · 最新版本 v${latest}` : ''} · 点击检查更新`;
  }
  if (banner) {
    const showBanner = avail && latest && state.update.dismissedVersion !== latest && !state.update.applying && !(prog.active && prog.stage !== 'idle');
    if (showBanner) {
      const canApply = !!install.can_apply;
      banner.innerHTML = `<span class="ub-dot"></span>
        <div class="ub-text"><b>发现新版本 v${esc(latest)}</b> · 当前 v${esc(cur)}${canApply ? '。自动更新会保留模型与检测记录，完成后自动重启。' : '。' + esc(install.hint || '请手动更新。')}</div>
        <div class="ub-actions">
          <button class="btn btn-ghost" id="ubDismiss" type="button">稍后</button>
          <button class="btn btn-primary" id="ubApply" type="button">${canApply ? '立即更新并重启' : '查看更新方法'}</button>
        </div>`;
      banner.classList.remove('hidden');
      const dismiss = $('#ubDismiss'); if (dismiss) dismiss.addEventListener('click', () => { state.update.dismissedVersion = latest; banner.classList.add('hidden'); });
      const apply = $('#ubApply'); if (apply) apply.addEventListener('click', () => startUpdateApply());
    } else {
      banner.classList.add('hidden');
    }
  }
  const curEl = $('#updCur');
  if (curEl) {
    curEl.textContent = cur ? `v${cur}` : '—';
    const latestEl = $('#updLatest');
    if (latestEl) latestEl.textContent = latest ? `v${latest}` : (st.check_error ? '检查失败' : (state.update.checking ? '检查中…' : '尚未检查'));
    const notesEl = $('#updNotes');
    if (notesEl) {
      if (st.check_error) notesEl.textContent = `检查更新失败：${st.check_error}\n\n可稍后重试；如当前网络无法访问 GitHub / Gitee，请检查代理或前往发行页手动下载。`;
      else if (avail) notesEl.textContent = (st.result && st.result.notes) ? st.result.notes : `新版本 v${latest} 已发布，包含功能优化与问题修复。`;
      else if (st.checked_at) notesEl.textContent = `当前已是最新版本 v${cur}。\n\n更新机制：自动检查 Gitee / GitHub 最新发行版 → 下载源码更新包 → 校验 SHA-256（有则强制）与版本号 → 白名单覆盖程序文件（保留 models / data / runtime / .venv）→ 自动重启。`;
      else notesEl.textContent = '正在读取版本信息…';
    }
    const linkEl = $('#updReleaseLink');
    if (linkEl) {
      const url = (st.result && st.result.release_url) || 'https://gitee.com/span98/voice-trace/releases';
      linkEl.href = url; linkEl.style.display = (st.checked_at || st.result) ? '' : 'none';
    }
    const applyBtn = $('#updApplyBtn');
    if (applyBtn) {
      if (state.update.applying) { applyBtn.disabled = true; applyBtn.textContent = '正在更新…'; }
      else if (avail && install.can_apply) { applyBtn.disabled = false; applyBtn.textContent = '立即更新并自动重启'; }
      else if (avail) { applyBtn.disabled = false; applyBtn.textContent = '打开发行页手动更新'; }
      else { applyBtn.disabled = true; applyBtn.textContent = '已是最新版本'; }
    }
    const autoEl = $('#updAuto');
    if (autoEl) {
      autoEl.checked = !!(st.settings && st.settings.auto_update);
      autoEl.disabled = !(st.settings && st.settings.can_toggle_auto);
    }
    const modeHint = $('#updModeHint');
    if (modeHint) modeHint.textContent = `${install.label || '本地版'}${install.can_apply ? ' · 支持自动更新' : ' · 不自动覆盖'}`;
    const checkBtn = $('#updCheckBtn');
    if (checkBtn) { checkBtn.disabled = !!state.update.checking; checkBtn.textContent = state.update.checking ? '正在检查…' : '重新检查更新'; }
  }
}
function applyUpdateStatus(st) {
  state.update.status = st;
  if (st && st.checked_at) state.update.checkedOnce = true;
  renderUpdateUI();
  const prog = (st && st.progress) || {};
  const activeStages = ['preparing', 'downloading', 'extracting', 'installing', 'restarting'];
  if (prog.stage && activeStages.includes(prog.stage) && (prog.active || prog.stage === 'restarting')) {
    const target = prog.target_version || st.latest_version || '';
    if (!state.update.waiting) {
      state.update.applying = true; state.update.targetVersion = target;
      showUpdateOverlay(prog.message || '正在更新…', prog.percent || 0, false);
      waitForUpdateRestart(target);
    } else {
      setUpdateOverlayMsg(prog.message || '正在更新…', prog.percent || 0);
    }
  } else if (prog.stage === 'error' && prog.error && !state.update.applying && state.update.seenError !== prog.updated_at) {
    state.update.seenError = prog.updated_at;
    showUpdateOverlayError(prog.error);
  }
}
async function fetchUpdateStatus() {
  if (isPublicMode()) return null;
  try {
    const r = await fetch('/api/update/status', { cache: 'no-store' });
    if (!r.ok) return null;
    const st = await r.json();
    applyUpdateStatus(st);
    return st;
  } catch (e) { return null; }
}
async function checkUpdate(manual = false) {
  if (isPublicMode() || state.update.checking) return null;
  state.update.checking = true;
  renderUpdateUI();
  try {
    const r = await fetch('/api/update/check', { method: 'POST' });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
    state.update.checkedOnce = true;
    if (manual) {
      if (data.disabled) toast(data.error || '更新检查已禁用', 'err');
      else if (!data.ok) toast(`检查更新失败：${data.error || '网络不可用'}`, 'err');
      else if (data.available) toast(`发现新版本 v${data.latest_version}${data.can_apply ? '，可一键更新并自动重启' : ''}`, 'ok');
      else toast(`当前已是最新版本 v${data.current_version || updateChipCurrentVersion()}`, 'ok');
    }
    await fetchUpdateStatus();
    return data;
  } catch (e) {
    if (manual) toast(`检查更新失败：${e.message || e}`, 'err');
    return null;
  } finally {
    state.update.checking = false;
    renderUpdateUI();
  }
}
function waitForUpdateRestart(targetVersion) {
  if (state.update.waiting) return;
  state.update.waiting = true;
  const target = String(targetVersion || '');
  const poll = async () => {
    for (let i = 0; i < 140; i++) {
      await new Promise((res) => setTimeout(res, 1500));
      try {
        const r = await fetch('/api/health', { cache: 'no-store' });
        if (r.ok) {
          const h = await r.json();
          if (target && String(h.version) === target) {
            showUpdateOverlay('新版本已启动，正在刷新页面…', 100, false);
            setTimeout(() => { location.reload(); }, 900);
            return;
          }
        }
      } catch (e) {}
      if (i % 4 === 3) {
        try {
          const r2 = await fetch('/api/update/status', { cache: 'no-store' });
          if (r2.ok) {
            const st = await r2.json();
            const prog = st.progress || {};
            if (prog.stage === 'error') {
              showUpdateOverlayError(prog.error || '更新失败，请稍后重试');
              return;
            }
            if (prog.message) setUpdateOverlayMsg(prog.message, prog.percent || 0);
          }
        } catch (e) {}
      }
    }
    showUpdateOverlayError('等待自动重启超时。若软件已重启，请手动刷新页面；否则请关闭并重新打开声鉴 VoiceTrace。');
  };
  poll();
}
async function startUpdateApply() {
  const st = state.update.status;
  if (!st) { toast('请先检查更新', ''); return; }
  if (!st.available) { toast('当前已是最新版本', 'ok'); return; }
  const install = st.install || {};
  if (!install.can_apply) {
    const url = (st.result && st.result.release_url) || 'https://gitee.com/span98/voice-trace/releases';
    window.open(url, '_blank', 'noopener');
    return;
  }
  if (state.update.applying || state.update.waiting) return;
  const target = st.latest_version || '';
  state.update.applying = true; state.update.targetVersion = target;
  closeUpdateModal();
  showUpdateOverlay(`正在准备更新到 v${target}…`, 2, false);
  renderUpdateUI();
  try {
    const r = await fetch('/api/update/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ version: target }),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
    state.update.applying = false;
    if (data.restarting) {
      showUpdateOverlay(data.message || '更新已安装，正在自动重启…', 100, false);
      fetchUpdateStatus().catch(() => {});
      waitForUpdateRestart(data.installed_version || target);
    } else {
      showUpdateOverlayError(data.message || '更新已安装，请关闭并重新打开声鉴 VoiceTrace 后刷新页面。');
    }
  } catch (e) {
    showUpdateOverlayError(e.message || '更新失败，请稍后重试');
    fetchUpdateStatus().catch(() => {});
  }
}
function openUpdateModal() {
  const modal = $('#updateModal'); if (!modal) return;
  modal.classList.remove('hidden');
  renderUpdateUI();
  fetchUpdateStatus().then(() => {
    if (!state.update.checkedOnce && !state.update.checking) checkUpdate(false);
  }).catch(() => {});
}
function closeUpdateModal() {
  const modal = $('#updateModal'); if (modal) modal.classList.add('hidden');
}
function initUpdater() {
  if (isPublicMode()) { renderUpdateUI(); return; }
  const chip = $('#updateChip');
  if (chip) chip.addEventListener('click', openUpdateModal);
  const close = $('#updateClose'); if (close) close.addEventListener('click', closeUpdateModal);
  const modal = $('#updateModal');
  if (modal) modal.addEventListener('mousedown', (e) => { if (e.target === modal) closeUpdateModal(); });
  const checkBtn = $('#updCheckBtn'); if (checkBtn) checkBtn.addEventListener('click', () => checkUpdate(true));
  const applyBtn = $('#updApplyBtn'); if (applyBtn) applyBtn.addEventListener('click', startUpdateApply);
  const autoEl = $('#updAuto');
  if (autoEl) autoEl.addEventListener('change', async (e) => {
    const want = !!e.target.checked;
    e.target.disabled = true;
    try {
      const r = await fetch('/api/update/settings', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ auto_update: want }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
      toast(want ? '已开启自动检查并安装更新（空闲时执行）' : '已关闭自动安装更新，仍会提示新版本', 'ok');
      await fetchUpdateStatus();
    } catch (err) {
      e.target.checked = !want;
      toast(`保存自动更新设置失败：${err.message || err}`, 'err');
    } finally {
      e.target.disabled = false;
    }
  });
  const ovClose = $('#updOverlayClose'); if (ovClose) ovClose.addEventListener('click', hideUpdateOverlay);
  fetchUpdateStatus().then(() => {
    if (!state.update.checkedOnce && !state.update.checking) checkUpdate(false);
  }).catch(() => {});
  if (state.update.timer) clearInterval(state.update.timer);
  state.update.timer = setInterval(() => { if (!document.hidden) fetchUpdateStatus().catch(() => {}); }, 5000);
}

/* ==========================================================================
   初始化
   ========================================================================== */
function initGlobalChrome() {
  const header = document.querySelector('.topbar');
  const topBtn = $('#backToTop');
  let ticking = false;
  const sync = () => {
    ticking = false;
    const y = window.scrollY || document.documentElement.scrollTop || 0;
    if (header) header.classList.toggle('is-scrolled', y > 12);
    if (topBtn) topBtn.classList.toggle('show', y > 560);
  };
  window.addEventListener('scroll', () => {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(sync);
  }, { passive: true });
  if (topBtn) topBtn.addEventListener('click', () => {
    const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    window.scrollTo({ top: 0, behavior: reduce ? 'auto' : 'smooth' });
    const mainNav = $('#mainNav a.active'); if (mainNav) { try { mainNav.focus({ preventScroll: true }); } catch (e) {} }
  });
  sync();
}

// 打开独立置顶的实时检测悬浮窗（原生桌面窗口；缺失 WebView2 时回退浏览器标签页）
async function openFloatWindow(btn) {
  const oldHtml = btn ? btn.innerHTML : '';
  let popup = null;
  try { popup = window.open('about:blank', '_blank', 'width=560,height=800'); } catch (e) { popup = null; }
  if (btn) btn.disabled = true;
  let data = null;
  try {
    const r = await fetch('/api/float/launch', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    if (r.ok) data = await r.json();
  } catch (e) { data = null; }
  if (btn) btn.disabled = false;
  if (data && data.ok && data.mode === 'native') {
    if (popup) { try { popup.close(); } catch (e) { /* ignore */ } }
    if (btn) {
      btn.textContent = '✓ 已打开悬浮窗';
      setTimeout(() => { btn.innerHTML = oldHtml; }, 2200);
    }
    return;
  }
  const url = (data && data.fallback_url) || '/float?standalone=1&form=case';
  if (popup) { try { popup.location.href = url; return; } catch (e) { /* ignore */ } }
  const w = window.open(url, '_blank', 'width=560,height=800');
  if (!w) location.href = url;
}

function startApp() {
  vtAttachPlaybackCoordinator();
  initGlobalChrome();
  initNotifications();
  bindMicModal();
  bindRecorderModal();
  bindAudioEditorModal();
  initUpdater();
  $('#topMicBtn').addEventListener('click', openMic);
  if ($('#topFloatBtn')) $('#topFloatBtn').addEventListener('click', () => openFloatWindow($('#topFloatBtn')));
  $('#topRecBtn').addEventListener('click', openRecorder);
  window.addEventListener('hashchange', route);
  refreshHealth();
  state.healthTimer = setInterval(refreshHealth, 5000);
  if (!location.hash) location.replace('#/');
  route();
  consumeFloatClipParam();
}

async function consumeFloatClipParam() {
  const params = new URLSearchParams(location.search);
  const clip = params.get('clip');
  if (!clip) return;
  params.delete('clip');
  const qs = params.toString();
  try { history.replaceState(null, '', location.pathname + (qs ? '?' + qs : '') + location.hash); } catch (e) { /* ignore */ }
  setTimeout(async () => {
    try {
      const resp = await fetch('/api/float/clips/' + encodeURIComponent(clip), { cache: 'no-store' });
      if (!resp.ok) throw new Error('录音文件不存在或已删除');
      const blob = await resp.blob();
      const file = new File([blob], clip, { type: 'audio/wav' });
      selectFile(file);
      startFileAnalysis(file, 'auto');
    } catch (e) {
      toast('载入悬浮窗录音失败：' + (e && e.message ? e.message : String(e)), 'err');
    }
  }, 80);
}

function applyPublicConfig(cfg) {
  state.publicConfig = cfg;
  const notice = $('#publicNotice');
  if (notice) {
    if (cfg.public) {
      const bits = [];
      if (cfg.retention_hours > 0) bits.push(`文件与记录 ${cfg.retention_hours} 小时后自动删除`);
      if (cfg.rate_per_hour > 0) bits.push(`每个 IP 每小时最多 ${cfg.rate_per_hour} 次`);
      if (cfg.max_duration_sec) bits.push(`单文件最长 ${Math.round(cfg.max_duration_sec / 60)} 分钟 / ${cfg.max_upload_mb} MB`);
      notice.innerHTML = `<b>公开体验版</b> · 打开网页即可检测，无需安装${bits.length ? ' · ' + esc(bits.join(' · ')) : ''}`;
      notice.classList.remove('hidden');
      const micStatus = $('#micStatus');
      if (micStatus) micStatus.textContent = micPrivacyHint();
    } else {
      notice.classList.add('hidden');
    }
  }
}

function showAccessGate() {
  const gate = $('#accessGate');
  if (!gate) { startApp(); return; }
  gate.classList.remove('hidden');
  const input = $('#gateInput'), err = $('#gateError'), btn = $('#gateSubmit');
  setTimeout(() => input && input.focus(), 60);
  const submit = async () => {
    const code = (input.value || '').trim();
    err.classList.add('hidden');
    if (!code) { err.textContent = '请输入访问口令'; err.classList.remove('hidden'); return; }
    btn.disabled = true;
    try {
      const res = await fetch('/api/auth', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code }) });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || '访问口令不正确');
      gate.classList.add('hidden');
      startApp();
    } catch (e) {
      err.textContent = e.message || '访问口令不正确';
      err.classList.remove('hidden');
      btn.disabled = false;
      input.select();
    }
  };
  btn.addEventListener('click', submit);
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') submit(); });
}

async function boot() {
  let cfg = { public: false, access_required: false, authed: true, max_upload_mb: 600 };
  try {
    const r = await fetch('/api/public-config', { cache: 'no-store' });
    if (r.ok) cfg = await r.json();
  } catch (e) { /* 服务未启动时按本地模式继续，由健康检查提示 */ }
  applyPublicConfig(cfg);
  if (cfg.access_required && !cfg.authed) showAccessGate(); else startApp();
}
document.addEventListener('DOMContentLoaded', boot);