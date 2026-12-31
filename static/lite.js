/* 声鉴 VoiceTrace · 极速轻量版前端：实时码表 + 上传音频/视频报告 */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  let ALARM_PCT = 70;      // 报警线，由后端 mic_ready 的 alarm_on_pct 同步
  let ALARM_OFF_PCT = 60;  // 回落到该值以下解除报警
  const CRIT_PCT = 80;

  // ------------------------------------------------------------------ //
  // 全局状态
  // ------------------------------------------------------------------ //
  const state = {
    running: false,
    ws: null,
    stream: null,
    audioCtx: null,
    source: null,
    node: null,
    proc: null,
    gain: null,
    deviceId: '',
    apps: [],
    appsSupported: false,
    appWs: null,
    sourceMode: 'device',
    sourceLabel: '',
    startTs: 0,
    timerId: 0,
    stopping: false,
    sessionId: '',
    loadedVersion: '',
    stopTimeout: 0,
    currentKind: null,
    lastKindAt: 0,
    liveCounts: { real: 0, fake: 0 },
    player: null,
    playingId: '',
    trend: [],
    stage: 'idle',
    fastPct: 0,
    modelCount: 0,
    liveSep: null,
    modelTimer: 0,
    report: null,
    pollTimer: 0,
    selectedFile: null,
    selectedFileKind: 'audio',
    uploadId: 0,
    devicePref: 'auto',
    deviceBusy: false,
    deviceOptions: [],
    update: {
      status: null,
      checking: false,
      checkedOnce: false,
      applying: false,
      waiting: false,
      overlayError: false,
      targetVersion: '',
      timer: 0,
      seenError: null,
      reloading: false,
    },
  };
  const MAX_TREND = 260;

  function fmtClock(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    return String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
  }

  function setKindBadge(info, fallbackText) {
    const badge = $('liveKindBadge');
    const text = $('liveKindText');
    if (!badge || !text) return;
    const active = !!(info && info.active);
    const kind = info && info.kind;
    if (active && (kind === 'singing' || kind === 'speech')) {
      const label = info.label || (kind === 'singing' ? '唱歌' : '说话');
      badge.className = 'kind-badge ' + kind;
      text.textContent = '当前类型：' + label;
      const conf = Number(info.confidence);
      badge.title = `自动识别当前声音更像${label}` + (Number.isFinite(conf) && conf > 0 ? `（置信度约 ${conf.toFixed(0)}%）` : '') + '；仅作展示提示，不改变 AI 倾向评分。';
    } else {
      badge.className = 'kind-badge waiting';
      text.textContent = fallbackText || '当前类型：待识别';
      badge.title = '自动识别当前声音更像唱歌还是说话';
    }
  }

  function setLiveStatus(text, cls) {
    const el = $('liveStatus');
    if (!el) return;
    el.textContent = text;
    el.className = 'live-status' + (cls ? ' ' + cls : '');
  }

  // ------------------------------------------------------------------ //
  // 输入源：麦克风 / 虚拟跳线  <->  应用声音（二选一，互不冲突）
  // ------------------------------------------------------------------ //
  function isAppSource(v) { return typeof v === 'string' && v.indexOf('app:') === 0; }
  function appPidFromValue(v) { const m = /^app:(\d+)/.exec(String(v || '')); return m ? parseInt(m[1], 10) : 0; }
  function appLabelFromValue(v) {
    const s = String(v || '');
    const i = s.indexOf('|');
    if (i < 0) return '所选应用';
    try { return decodeURIComponent(s.slice(i + 1)) || '所选应用'; } catch (e) { return s.slice(i + 1) || '所选应用'; }
  }
  function appOptionValue(a) {
    const label = String((a && (a.label || a.name)) || '').slice(0, 120);
    return `app:${a.pid}|${encodeURIComponent(label)}`;
  }
  function appOptionText(a) {
    const base = a.label || a.name || `应用 ${a.pid}`;
    const nm = (a.name && a.name !== base) ? ` · ${a.name}` : '';
    if (a.active) return `${base}${nm} · 正在发声`;
    if (a.has_session) return `${base}${nm} · 空闲（播放后接入）`;
    return `${base}${nm}`;
  }
  async function fetchAudioApps() {
    try {
      const resp = await fetch('/api/audio/apps', { cache: 'no-store' });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const data = await resp.json();
      return { supported: !!data.supported, reason: data.reason || '', apps: Array.isArray(data.apps) ? data.apps : [] };
    } catch (e) {
      return { supported: false, reason: '本地检测服务未连接', apps: [] };
    }
  }

  function updateClipCounts() {
    const real = state.liveCounts.real || 0;
    const fake = state.liveCounts.fake || 0;
    if ($('realCount')) $('realCount').textContent = `${real} 条`;
    if ($('fakeCount')) $('fakeCount').textContent = `${fake} 条`;
    if ($('liveClipCount')) $('liveClipCount').textContent = `表单切片 ${real + fake} 条`;
  }

  function stopClipPlayback() {
    const audio = state.player;
    state.player = null;
    state.playingId = '';
    if (audio) {
      try { audio.onended = null; audio.onerror = null; audio.pause(); } catch (e) { /* ignore */ }
    }
    document.querySelectorAll('.clip-play.playing').forEach((b) => {
      b.classList.remove('playing');
      b.textContent = '▶ 收听';
    });
    document.querySelectorAll('.clip-row.playing').forEach((tr) => tr.classList.remove('playing'));
    const bar = $('clipPlayerBar');
    if (bar) bar.classList.add('hidden');
  }

  function playClip(btn) {
    if (!btn) return;
    const url = btn.getAttribute('data-url');
    const pid = btn.getAttribute('data-play-id') || url;
    if (!url) return;
    if (state.playingId === pid && state.player) {
      stopClipPlayback();
      return;
    }
    stopClipPlayback();
    const audio = new Audio(url);
    state.player = audio;
    state.playingId = pid;
    btn.classList.add('playing');
    btn.textContent = '■ 停止';
    const row = btn.closest('tr');
    if (row) row.classList.add('playing');
    const info = $('clipPlayerInfo');
    if (info) {
      info.textContent = `正在播放：${btn.getAttribute('data-group-label') || '切片'} · ${btn.getAttribute('data-time') || ''} · ${btn.getAttribute('data-kind-label') || ''}（AI 倾向 ${btn.getAttribute('data-score') || '—'}）`;
    }
    const bar = $('clipPlayerBar');
    if (bar) bar.classList.remove('hidden');
    const cleanup = () => {
      if (state.player !== audio) return;
      stopClipPlayback();
    };
    audio.onended = cleanup;
    audio.onerror = () => {
      cleanup();
      setLiveStatus('该切片播放失败：文件可能已被清理或浏览器不支持此音频格式。', 'warn');
    };
    audio.play().catch(() => {
      cleanup();
      setLiveStatus('浏览器阻止了音频播放，请再点一次「收听」。', 'warn');
    });
  }

  function addClipRecord(rec) {
    if (!rec || !rec.url) return;
    const group = rec.group === 'fake' ? 'fake' : 'real';
    const tbody = $(group === 'fake' ? 'fakeBody' : 'realBody');
    if (!tbody) return;
    const empty = tbody.querySelector('.clip-empty');
    if (empty) empty.remove();
    const p = clamp(Number(rec.p_ai) || 0, 0, 100);
    const kind = rec.kind === 'singing' ? 'singing' : 'speech';
    const kindLabel = rec.kind_label || (kind === 'singing' ? '唱歌' : '说话');
    const vcls = ({ high: 'hot', elevated: 'warm', mid: 'mid', low: 'low' })[rec.verdict_key] || (p >= 50 ? 'hot' : 'low');
    const models = rec.models || {};
    const modelTip = [
      models.aasist4 != null ? `AASIST4 ${Number(models.aasist4).toFixed(1)}%` : '',
      models.spectra != null ? `Spectra ${Number(models.spectra).toFixed(1)}%` : '',
      rec.verdict_label ? `完整版档位：${rec.verdict_label}` : '',
    ].filter(Boolean).join(' · ');
    const tr = document.createElement('tr');
    tr.className = 'clip-row';
    tr.dataset.group = group;
    tr.dataset.playId = `${rec.session_id || ''}_${rec.id}`;
    const timeText = `${fmtClock(rec.start)}–${fmtClock(rec.end)}`;
    const conf = Number(rec.kind_confidence);
    const kindTip = `自动识别：${kindLabel}` + (Number.isFinite(conf) && conf > 0 ? `（置信度约 ${conf.toFixed(0)}%）` : '') + '；仅作展示提示';
    const safeName = `${group === 'fake' ? '假唱' : '真唱'}_${timeText.replace('–', '-').replace(/:/g, '')}_${rec.session_id || ''}_${rec.id}.wav`;
    tr.innerHTML = `
      <td class="clip-time" title="${esc(rec.verdict_label || '')}"><b>${esc(timeText)}</b><small>${esc(rec.recorded_at || '')}${rec.partial ? ' · 补窗' : ''}</small></td>
      <td><span class="kind-tag ${kind}" title="${esc(kindTip)}">${esc(kindLabel)}</span></td>
      <td class="clip-score" title="${esc(modelTip)}"><b class="${vcls}">${p.toFixed(1)}%</b><div class="mini-bar"><i style="width:${p.toFixed(1)}%"></i></div></td>
      <td><div class="clip-act"><button type="button" class="clip-play" data-url="${esc(rec.url)}" data-play-id="${esc(tr.dataset.playId)}" data-group-label="${group === 'fake' ? '假唱表单' : '真唱表单'}" data-time="${esc(timeText)}" data-kind-label="${esc(kindLabel)}" data-score="${p.toFixed(1)}%">▶ 收听</button><a class="clip-dl" href="${esc(rec.url)}" download="${esc(safeName)}" title="下载这段 WAV 切片">下载</a></div></td>`;
    tbody.insertBefore(tr, tbody.firstChild);
    // 每张表单最多保留最近 400 条 DOM 行，避免长时间检测导致页面变卡；切片文件仍在本地可查
    while (tbody.children.length > 400) tbody.removeChild(tbody.lastChild);
    state.liveCounts[group] += 1;
    updateClipCounts();
  }

  function clearClipForms() {
    stopClipPlayback();
    state.liveCounts = { real: 0, fake: 0 };
    if ($('realBody')) $('realBody').innerHTML = '<tr class="clip-empty"><td colspan="4">暂无记录。开始检测后，判定倾向真唱的切片会出现在这里。</td></tr>';
    if ($('fakeBody')) $('fakeBody').innerHTML = '<tr class="clip-empty"><td colspan="4">暂无记录。开始检测后，判定倾向假唱的切片会出现在这里。</td></tr>';
    updateClipCounts();
  }

  function levelInfo(p) {
    const v = clamp(Number(p) || 0, 0, 100);
    if (v >= CRIT_PCT) return { label: '高度可疑', color: '#ff5f6d', cls: 'hot' };
    if (v >= ALARM_PCT) return { label: '可疑偏高', color: '#ff8f5e', cls: 'warm' };
    if (v >= 50) return { label: '需要留意', color: '#f6b756', cls: 'warm' };
    if (v >= 30) return { label: '可疑度偏低', color: '#46d4ca', cls: '' };
    return { label: '暂未见异常', color: '#2ee6a8', cls: '' };
  }

  // ------------------------------------------------------------------ //
  // 码表绘制（SVG 半圆：0 在左，100 在右）
  // ------------------------------------------------------------------ //
  const G = { cx: 180, cy: 190, r: 148 };
  const SEGMENTS = [
    { from: 0, to: 20, color: '#2ee6a8' },
    { from: 20, to: 40, color: '#46d4ca' },
    { from: 40, to: 60, color: '#f6b756' },
    { from: 60, to: 80, color: '#ff8f5e' },
    { from: 80, to: 100, color: '#ff5f6d' },
  ];

  function angleFor(v) { return 180 + clamp(v, 0, 100) * 1.8; }
  function polar(deg, radius) {
    const a = (deg * Math.PI) / 180;
    return [G.cx + radius * Math.cos(a), G.cy + radius * Math.sin(a)];
  }
  function arcPath(r, a0, a1) {
    const [x0, y0] = polar(a0, r);
    const [x1, y1] = polar(a1, r);
    const large = a1 - a0 > 180 ? 1 : 0;
    return `M ${x0.toFixed(2)} ${y0.toFixed(2)} A ${r} ${r} 0 ${large} 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`;
  }

  function buildGauge() {
    const arcs = $('gaugeArcs');
    const ticks = $('gaugeTicks');
    if (!arcs || !ticks) return;
    const NS = 'http://www.w3.org/2000/svg';
    // 底弧
    const track = document.createElementNS(NS, 'path');
    track.setAttribute('d', arcPath(G.r, 180, 360));
    track.setAttribute('fill', 'none');
    track.setAttribute('stroke', 'rgba(100,137,172,.16)');
    track.setAttribute('stroke-width', '16');
    track.setAttribute('stroke-linecap', 'round');
    arcs.appendChild(track);
    SEGMENTS.forEach((seg, i) => {
      const p = document.createElementNS(NS, 'path');
      p.setAttribute('id', `seg-${i}`);
      p.setAttribute('d', arcPath(G.r, angleFor(seg.from) + 1.4, angleFor(seg.to) - 1.4));
      p.setAttribute('fill', 'none');
      p.setAttribute('stroke', seg.color);
      p.setAttribute('stroke-width', '14');
      p.setAttribute('stroke-linecap', 'round');
      p.setAttribute('opacity', '0.36');
      arcs.appendChild(p);
    });
    // 刻度与数字
    for (let v = 0; v <= 100; v += 5) {
      const major = v % 20 === 0;
      const a = angleFor(v);
      const [x0, y0] = polar(a, major ? 121 : 127);
      const [x1, y1] = polar(a, 138);
      const line = document.createElementNS(NS, 'line');
      line.setAttribute('x1', x0); line.setAttribute('y1', y0);
      line.setAttribute('x2', x1); line.setAttribute('y2', y1);
      line.setAttribute('stroke', major ? 'rgba(179,196,214,.55)' : 'rgba(120,141,164,.32)');
      line.setAttribute('stroke-width', major ? '1.6' : '1');
      ticks.appendChild(line);
      if (major) {
        const [tx, ty] = polar(a, 106);
        const text = document.createElementNS(NS, 'text');
        text.setAttribute('x', tx); text.setAttribute('y', ty + 3.5);
        text.setAttribute('text-anchor', 'middle');
        text.setAttribute('font-size', '10.5');
        text.setAttribute('font-family', 'Bahnschrift, Segoe UI, sans-serif');
        text.setAttribute('fill', '#788da4');
        text.textContent = String(v);
        ticks.appendChild(text);
      }
    }
    // LED 条
    const led = $('ledMeter');
    if (led && !led.children.length) {
      for (let i = 0; i < 30; i++) led.appendChild(document.createElement('i'));
    }
  }

  function setGauge(pct, opts) {
    const o = opts || {};
    const v = clamp(Number(pct) || 0, 0, 100);
    const idle = !!o.idle;
    const neutral = '#8fa6bd';
    const info = idle ? { label: '分析中…', color: neutral, cls: '' } : levelInfo(v);
    const rot = `rotate(${(v * 1.8).toFixed(2)} 180 190)`;
    ['needleLine', 'needleShadow'].forEach((id) => {
      const el = $(id);
      if (el) el.setAttribute('transform', rot);
    });
    const tail = $('needleTail');
    if (tail) tail.setAttribute('cx', String(G.cx - 16 * Math.cos((angleFor(v) * Math.PI) / 180)));
    const needle = $('needleLine');
    if (needle) needle.setAttribute('stroke', info.color);
    if (tail) tail.setAttribute('fill', info.color);
    const big = $('bigScore');
    if (big) { big.textContent = idle ? '--' : String(Math.round(v)); big.style.color = info.color; }
    const label = $('scoreLabel');
    if (label) { label.textContent = o.label || info.label; label.style.color = info.color; }
    const stage = $('gaugeStage');
    if (stage && o.stageText) stage.textContent = o.stageText;
    const wrap = $('gaugeWrap');
    if (wrap) {
      wrap.classList.toggle('hot', !idle && info.cls === 'hot');
      wrap.classList.toggle('warm', !idle && info.cls === 'warm');
    }
    SEGMENTS.forEach((seg, i) => {
      const el = $(`seg-${i}`);
      if (el) el.setAttribute('opacity', v >= seg.from + 0.5 ? '1' : '0.36');
    });
    const leds = $('ledMeter') ? $('ledMeter').children : [];
    const lit = Math.round((v / 100) * leds.length);
    for (let i = 0; i < leds.length; i++) {
      leds[i].className = i < lit ? ('on ' + (i < 12 ? 'low' : i < 24 ? 'mid' : 'hot')) : '';
    }
    if (o.spark !== false && state.running) emitSparks(v, info.color);
  }

  function resetLiveUI() {
    state.trend = [];
    state.stage = 'fast';
    state.fastPct = 0;
    state.modelCount = 0;
    state.liveSep = null;
    state.currentKind = null;
    state.lastKindAt = 0;
    setKindBadge(null, '当前类型：待识别');
    setGauge(0, { idle: true, label: '正在连接声音输入…', stageText: '双旗舰模型分析中 · 约 5–6 秒出首个结果', spark: false });
    ['cHf', 'cPurity', 'cPeriod', 'cProsody'].forEach((id) => { if ($(id)) $(id).textContent = '0'; });
    ['bHf', 'bPurity', 'bPeriod', 'bProsody'].forEach((id) => { if ($(id)) { $(id).style.width = '0%'; $(id).className = ''; } });
    ['mAi', 'mSp'].forEach((id) => { if ($(id)) $(id).textContent = '—'; });
    ['mAiBar', 'mSpBar'].forEach((id) => { if ($(id)) $(id).style.width = '0%'; });
    if ($('modelBadge')) $('modelBadge').textContent = '等待 4 秒窗口';
    if ($('modelVerdict')) { $('modelVerdict').textContent = '满 4 秒后自动开始复核；复核结果只作参考，不会阻塞码表。'; $('modelVerdict').className = 'model-verdict'; }
    if ($('windowList')) $('windowList').innerHTML = '<div class="empty-mini">暂无复核窗口</div>';
    if ($('liveLatency')) $('liveLatency').textContent = '耗时 — ms';
    if ($('liveRms')) $('liveRms').textContent = '电平 — dB';
    if ($('liveModelCount')) $('liveModelCount').textContent = '模型复核 0 窗';
    const sb = $('speedBadge');
    if (sb) { sb.classList.remove('review'); sb.innerHTML = '<i></i>速度优先'; }
    drawTrend();
  }

  // ------------------------------------------------------------------ //
  // 趋势图（实时滚动的快速可疑度曲线）
  // ------------------------------------------------------------------ //
  function setupCanvas(canvas) {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = canvas.clientWidth || canvas.parentElement.clientWidth || 600;
    const h = canvas.clientHeight || 92;
    const pw = Math.round(w * dpr), ph = Math.round(h * dpr);
    if (canvas.width !== pw || canvas.height !== ph) {
      canvas.width = pw;
      canvas.height = ph;
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }

  function drawTrend() {
    const canvas = $('trendCanvas');
    if (!canvas) return;
    const { ctx, w, h } = setupCanvas(canvas);
    const padL = 28, padR = 10, padT = 8, padB = 12;
    const iw = w - padL - padR, ih = h - padT - padB;
    ctx.clearRect(0, 0, w, h);
    ctx.font = '10px Consolas, monospace';
    ctx.textBaseline = 'middle';
    [40, 60, 80].forEach((v) => {
      const y = padT + ih - (v / 100) * ih;
      ctx.strokeStyle = v === 80 ? 'rgba(255,95,109,.16)' : 'rgba(100,137,172,.14)';
      ctx.setLineDash([3, 4]);
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = 'rgba(120,141,164,.7)';
      ctx.fillText(String(v), 4, y);
    });
    ctx.strokeStyle = 'rgba(100,137,172,.16)';
    ctx.beginPath(); ctx.moveTo(padL, padT); ctx.lineTo(padL, padT + ih); ctx.lineTo(w - padR, padT + ih); ctx.stroke();
    if (!state.trend.length) {
      ctx.fillStyle = 'rgba(120,141,164,.72)';
      ctx.textAlign = 'center';
      ctx.font = '12px "Microsoft YaHei UI", sans-serif';
      ctx.fillText('可疑度趋势（开始实时检测后显示）', w / 2, h / 2);
      ctx.textAlign = 'left';
      return;
    }
    const elapsed = state.running ? (performance.now() - state.startTs) / 1000 : state.trend[state.trend.length - 1].t;
    const span = Math.max(20, elapsed + 1);
    const tMin = Math.max(0, elapsed - span);
    const xOf = (t) => padL + ((t - tMin) / Math.max(0.1, span)) * iw;
    const yOf = (p) => padT + ih - (clamp(p, 0, 100) / 100) * ih;
    const pts = state.trend.filter((p) => p.t >= tMin - 1);
    if (pts.length > 1) {
      // 面积渐变
      const grad = ctx.createLinearGradient(0, padT, 0, padT + ih);
      grad.addColorStop(0, 'rgba(61,219,201,.28)');
      grad.addColorStop(1, 'rgba(61,219,201,.01)');
      ctx.beginPath();
      ctx.moveTo(xOf(pts[0].t), padT + ih);
      pts.forEach((p) => ctx.lineTo(xOf(p.t), yOf(p.pct)));
      ctx.lineTo(xOf(pts[pts.length - 1].t), padT + ih);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();
      // 折线
      ctx.beginPath();
      pts.forEach((p, i) => { const x = xOf(p.t), y = yOf(p.pct); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
      ctx.strokeStyle = '#3ddbc9';
      ctx.lineWidth = 2;
      ctx.lineJoin = 'round';
      ctx.stroke();
    }
    pts.forEach((p) => {
      if (p.kind !== 'model') return;
      const x = xOf(p.t), y = yOf(p.pct);
      ctx.beginPath();
      ctx.arc(x, y, 3.2, 0, Math.PI * 2);
      ctx.fillStyle = p.pct >= ALARM_PCT ? '#ff5f6d' : '#a78bfa';
      ctx.fill();
    });
    const last = pts[pts.length - 1];
    if (last) {
      const x = xOf(last.t), y = yOf(last.pct);
      ctx.beginPath(); ctx.arc(x, y, 3.5, 0, Math.PI * 2);
      ctx.fillStyle = '#3ddbc9'; ctx.fill();
      ctx.beginPath(); ctx.arc(x, y, 8, 0, Math.PI * 2);
      ctx.strokeStyle = 'rgba(61,219,201,.32)'; ctx.lineWidth = 1.5; ctx.stroke();
    }
  }

  // ------------------------------------------------------------------ //
  // 火花粒子特效（可疑度越高越明显，指针指向右侧时从针尖喷出）
  // ------------------------------------------------------------------ //
  const sparks = { list: [], raf: 0, last: 0 };
  function resizeSparkCanvas() {
    const canvas = $('sparkCanvas');
    const wrap = $('gaugeWrap');
    if (!canvas || !wrap) return null;
    const w = wrap.clientWidth, h = wrap.clientHeight;
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    return { canvas, ctx: canvas.getContext('2d'), w, h };
  }
  function emitSparks(pct, color) {
    if (pct < 52) return;
    const sc = resizeSparkCanvas();
    if (!sc) return;
    const svgW = sc.w;
    const svgH = (sc.w * 250) / 360;
    const scale = svgW / 360;
    const cx = G.cx * scale;
    const cy = (250 - (250 - G.cy)) * scale; // G.cy=190
    const a = (angleFor(pct) * Math.PI) / 180;
    const tipX = cx + 128 * scale * Math.cos(a);
    const tipY = cy + 128 * scale * Math.sin(a);
    const count = pct >= CRIT_PCT ? 6 : pct >= ALARM_PCT ? 4 : 2;
    for (let i = 0; i < count; i++) {
      const ang = a + (Math.random() - 0.5) * 1.7;
      const sp = (0.35 + Math.random() * 1.3) * scale;
      sparks.list.push({
        x: tipX + (Math.random() - 0.5) * 6 * scale,
        y: tipY + (Math.random() - 0.5) * 6 * scale,
        vx: Math.cos(ang) * sp,
        vy: Math.sin(ang) * sp - 0.5 * scale,
        life: 1,
        decay: 0.025 + Math.random() * 0.03,
        size: (1.2 + Math.random() * 2.2) * scale,
        color,
      });
    }
    if (sparks.list.length > 260) sparks.list.splice(0, sparks.list.length - 260);
    if (!sparks.raf) {
      sparks.last = performance.now();
      sparks.raf = requestAnimationFrame(stepSparks);
    }
  }
  function stepSparks(now) {
    const sc = resizeSparkCanvas();
    if (!sc) { sparks.raf = 0; return; }
    const { ctx, w, h } = sc;
    const dt = Math.min(34, now - sparks.last) / 16.67;
    sparks.last = now;
    ctx.clearRect(0, 0, w, h);
    const alive = [];
    sparks.list.forEach((p) => {
      p.x += p.vx * dt; p.y += p.vy * dt; p.vy += 0.035 * dt; p.vx *= 0.985; p.life -= p.decay * dt;
      if (p.life > 0) {
        alive.push(p);
        ctx.globalAlpha = Math.max(0, p.life);
        ctx.fillStyle = p.color;
        ctx.beginPath(); ctx.arc(p.x, p.y, p.size * (0.6 + 0.4 * p.life), 0, Math.PI * 2); ctx.fill();
      }
    });
    ctx.globalAlpha = 1;
    sparks.list = alive;
    if (alive.length && state.running) sparks.raf = requestAnimationFrame(stepSparks);
    else { sparks.raf = 0; ctx.clearRect(0, 0, w, h); }
  }
  function clearSparks() {
    sparks.list = [];
    if (sparks.raf) cancelAnimationFrame(sparks.raf);
    sparks.raf = 0;
    const sc = resizeSparkCanvas();
    if (sc) sc.ctx.clearRect(0, 0, sc.w, sc.h);
  }

  // ------------------------------------------------------------------ //
  // 实时采集：设备列表、WebSocket、AudioWorklet
  // ------------------------------------------------------------------ //
  const WORKLET_CODE = `
    class LiteMicProcessor extends AudioWorkletProcessor {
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
    registerProcessor('lite-mic-processor', LiteMicProcessor);
  `;

  async function loadInputs() {
    const sel = $('micSelect');
    if (!sel) return;
    const prev = state.deviceId || sel.value || '';
    let devices = [];
    try {
      if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) throw new Error('unsupported');
      const all = await navigator.mediaDevices.enumerateDevices();
      devices = all.filter((d) => d.kind === 'audioinput');
    } catch (e) { devices = []; }
    const appInfo = await fetchAudioApps();
    state.apps = appInfo.apps;
    state.appsSupported = !!appInfo.supported;
    state.appsReason = appInfo.reason || '';
    let html = '<option value="">系统默认输入（麦克风 / 已设为默认的虚拟跳线）</option>';
    const devHtml = devices.map((d, i) => {
      const label = d.label || `声音输入设备 ${i + 1}（授权后可显示名称）`;
      return `<option value="${esc(d.deviceId)}">${esc(label)}</option>`;
    }).join('');
    if (devHtml) html += `<optgroup label="麦克风 / 虚拟跳线">${devHtml}</optgroup>`;
    else html += '<option value="" disabled>未发现声音输入设备</option>';
    const appHtml = state.apps.map((a) => `<option value="${esc(appOptionValue(a))}">${esc(appOptionText(a))}</option>`).join('');
    if (appHtml) html += `<optgroup label="应用声音（直接监听该应用，无需虚拟跳线）">${appHtml}</optgroup>`;
    sel.innerHTML = html;
    const has = (v) => [...sel.options].some((o) => o.value === v);
    if (prev && has(prev)) { sel.value = prev; state.deviceId = prev; }
    else if (prev && isAppSource(prev)) {
      // 同一应用标题变化（例如浏览器换页）时按 PID 继续选中；应用已关闭则回到系统默认
      const pid = appPidFromValue(prev);
      const hit = [...sel.options].find((o) => isAppSource(o.value) && appPidFromValue(o.value) === pid);
      if (hit) { sel.value = hit.value; state.deviceId = hit.value; }
      else { sel.value = ''; state.deviceId = ''; }
    } else {
      state.deviceId = sel.value;
    }
  }

  function sendBinary(f32) {
    const ws = state.ws;
    if (!ws || ws.readyState !== 1) return;
    try { ws.send(f32.buffer); } catch (e) { /* 忽略偶发发送失败 */ }
  }

  function handleFast(msg) {
    state.fastPct = Number(msg.pct) || 0;
    state.trend.push({ t: Number(msg.t) || 0, pct: state.fastPct, kind: 'fast' });
    if (state.trend.length > MAX_TREND) state.trend.splice(0, state.trend.length - MAX_TREND);
    const comps = msg.components || {};
    const setComp = (key, valId, barId) => {
      const v = clamp(Number(comps[key]) || 0, 0, 100);
      if ($(valId)) $(valId).textContent = v.toFixed(0);
      if ($(barId)) { $(barId).style.width = v.toFixed(0) + '%'; $(barId).className = v >= 80 ? 'hot' : v >= 55 ? 'warm' : ''; }
    };
    setComp('hf_damping', 'cHf', 'bHf');
    setComp('spectral_purity', 'cPurity', 'bPurity');
    setComp('periodicity', 'cPeriod', 'bPeriod');
    setComp('prosody_regularity', 'cProsody', 'bProsody');
    if ($('liveLatency')) $('liveLatency').textContent = `耗时 ${msg.latency_ms != null ? Number(msg.latency_ms).toFixed(1) : '—'} ms`;
    if ($('liveRms')) $('liveRms').textContent = `电平 ${msg.rms_db != null ? Number(msg.rms_db).toFixed(1) : '—'} dB`;
    // 当前类型标签：静音时显示等待人声；有声音时等下一次 1.5 秒自动识别刷新
    if (!msg.active && state.running) {
      state.currentKind = null;
      setKindBadge(null, '当前类型：等待人声');
    } else if (msg.active && state.running && !state.currentKind) {
      setKindBadge(null, '当前类型：识别中…');
    }
    // 主表盘：只有双旗舰模型复核结果才驱动码表和数字。
    // 首窗前的 0.75 秒声学初筛对真实说话经常给 70–98，但它不是模型 AI 概率，只用于后台电平/分量参考。
    if (state.stage !== 'model') {
      const active = !!msg.active;
      setGauge(0, {
        idle: true,
        label: active ? '正在分析人声…' : '环境过静 / 未检测到有效声音',
        stageText: '双旗舰模型分析中 · 约 5–6 秒出首个结果',
        spark: false,
      });
    }
    drawTrend();
  }

  function handleKind(msg) {
    const info = { active: !!msg.active, kind: msg.kind, label: msg.label, confidence: msg.confidence, score: msg.score };
    if (info.active && (info.kind === 'singing' || info.kind === 'speech')) {
      state.currentKind = info;
      state.lastKindAt = Date.now();
      if (state.stopping) return;
      setKindBadge(info);
    } else {
      state.currentKind = null;
      if (state.running && !state.stopping) setKindBadge(null, '当前类型：等待人声');
    }
  }

  function handleWindow(msg) {
    state.stage = 'model';
    const p = Number(msg.p_ai) || 0;
    const info = levelInfo(p);
    const kindInfo = msg.kind || {};
    const active = msg.active !== false;
    const inactive = !active;
    const hasHold = !!msg.hold;
    const setCounts = () => {
      if ($('modelBadge')) $('modelBadge').textContent = state.modelCount > 0 ? `已复核 ${state.modelCount} 窗` : '等待有效人声';
      if ($('liveModelCount')) $('liveModelCount').textContent = `模型复核 ${state.modelCount} 窗`;
    };
    if (inactive) {
      state.currentKind = null;
      const reason = msg.inactive_reason || '间奏 / 无人声';
      if (!state.stopping && state.running) setKindBadge(null, `当前类型：${reason}`);
      setCounts();
      const mv = $('modelVerdict');
      if (mv) {
        mv.textContent = hasHold
          ? `当前无人声（${reason}）· 保持上次结论 ${p.toFixed(1)}%（${info.label}）`
          : `当前无人声（${reason}）· 尚无可保持的复核结论`;
        mv.className = 'model-verdict ok';
      }
      if (!hasHold) {
        // 连续两窗无人声：后端已清空旧分并解除报警，前端回到「分析中」，不把旧高分继续挂在码表上
        state.stage = 'fast';
        setGauge(0, { idle: true, label: '等待有效人声', stageText: '当前无人声 · 等待下一段有效人声', spark: false });
      }
      const sb = $('speedBadge');
      if (sb) { sb.classList.add('review'); sb.innerHTML = `<i></i>${hasHold ? '间奏保持' : '等待人声'}`; }
      const list = $('windowList');
      if (list) {
        const empty = list.querySelector('.empty-mini');
        if (empty) empty.remove();
        const item = document.createElement('div');
        item.className = 'window-item';
        const s = Number(msg.start || 0).toFixed(1), e = Number(msg.end || 0).toFixed(1);
        item.innerHTML = `<span>${s}–${e} s · ${hasHold ? '无人声保持' : '无人声跳过'} · ${esc(reason)}</span><b>${hasHold ? '保持 ' + p.toFixed(1) + '%' : '—'}</b>`;
        list.insertBefore(item, list.firstChild);
        while (list.children.length > 8) list.removeChild(list.lastChild);
      }
      return;
    }
    state.modelCount += 1;
    setCounts();
    if (kindInfo.active && (kindInfo.kind === 'singing' || kindInfo.kind === 'speech')) {
      state.currentKind = kindInfo;
      state.lastKindAt = Date.now();
      if (!state.stopping) setKindBadge(kindInfo);
    } else if (!state.stopping && state.running) {
      state.currentKind = null;
      setKindBadge(null, '当前类型：等待人声');
    }
    const mv = $('modelVerdict');
    if (mv) {
      const kindTxt = kindInfo.active && kindInfo.label ? ` · 自动识别：${kindInfo.label}` : '';
      const tag = `${msg.separated ? ' · 人声分离' : ' · 混音复核'}${Number(msg.score_windows) > 1 ? ' · ' + msg.score_windows + ' 窗稳定' : ''}`;
      mv.textContent = `稳定 AI 倾向 ${p.toFixed(1)}%（${info.label}）${tag}${kindTxt}`;
      mv.className = 'model-verdict ok' + (p >= ALARM_PCT ? ' hot' : '');
    }
    const models = msg.models || {};
    if (models.aasist4 != null) {
      const a = Number(models.aasist4);
      if ($('mAi')) $('mAi').textContent = a.toFixed(1) + '%';
      if ($('mAiBar')) $('mAiBar').style.width = clamp(a, 0, 100) + '%';
    }
    if (models.spectra != null) {
      const s = Number(models.spectra);
      if ($('mSp')) $('mSp').textContent = s.toFixed(1) + '%';
      if ($('mSpBar')) $('mSpBar').style.width = clamp(s, 0, 100) + '%';
    }
    setGauge(p, { label: info.label, stageText: msg.separated ? '双旗舰复核 · 人声分离' : '双旗舰复核 · AI 倾向' });
    const sb = $('speedBadge');
    if (sb) { sb.classList.add('review'); sb.innerHTML = '<i></i>双旗舰复核中'; }
    const list = $('windowList');
    if (list) {
      const empty = list.querySelector('.empty-mini');
      if (empty) empty.remove();
      const item = document.createElement('div');
      item.className = 'window-item' + (p >= ALARM_PCT ? ' hi' : '');
      const s = Number(msg.start || 0).toFixed(1), e = Number(msg.end || 0).toFixed(1);
      const kindTag = (kindInfo.active && (kindInfo.kind === 'singing' || kindInfo.kind === 'speech'))
        ? `<em class="window-kind ${esc(kindInfo.kind)}">${esc(kindInfo.label || (kindInfo.kind === 'singing' ? '唱歌' : '说话'))}</em>` : '';
      const sepTxt = msg.separated ? ' · 人声分离' : '';
      item.innerHTML = `<span>${s}–${e} s${kindTag}${sepTxt}${msg.latency_ms != null ? ' · ' + Math.round(msg.latency_ms) + ' ms' : ''}</span><b>${p.toFixed(1)}%</b>`;
      list.insertBefore(item, list.firstChild);
      while (list.children.length > 8) list.removeChild(list.lastChild);
    }
    if (msg.record) addClipRecord(msg.record);
    state.trend.push({ t: Number(msg.end) || 0, pct: p, kind: 'model' });
    if (state.trend.length > MAX_TREND) state.trend.splice(0, state.trend.length - MAX_TREND);
    drawTrend();
  }

  function startTimer() {
    state.startTs = performance.now();
    if (state.timerId) clearInterval(state.timerId);
    state.timerId = setInterval(() => {
      const sec = (performance.now() - state.startTs) / 1000;
      const m = Math.floor(sec / 60), s = sec % 60;
      const el = $('liveTimer');
      if (el) el.textContent = `${String(m).padStart(2, '0')}:${s.toFixed(1).padStart(4, '0')}`;
    }, 100);
    const el = $('liveTimer');
    if (el) { el.textContent = '00:00.0'; el.classList.add('live'); }
  }
  function stopTimer() {
    if (state.timerId) clearInterval(state.timerId);
    state.timerId = 0;
    const el = $('liveTimer');
    if (el) el.classList.remove('live');
  }

  function updateRunningUI(running, stopping) {
    const start = $('btnStart'), stop = $('btnStop');
    const busy = !!running || !!stopping;
    if (start) {
      start.disabled = busy;
      start.classList.toggle('running', !!running);
      start.innerHTML = running ? '<span class="rec-dot"></span>实时检测中…' : (stopping ? '<span class="rec-dot"></span>正在保存切片…' : '<span class="rec-dot"></span>开始检测');
    }
    if (stop) {
      stop.disabled = !running || !!stopping;
      stop.classList.toggle('stop-ready', !!running && !stopping);
      stop.textContent = stopping ? '正在关闭…' : '关闭检测';
    }
    if ($('micSelect')) $('micSelect').disabled = busy;
    if ($('refreshMic')) $('refreshMic').disabled = busy;
  }

  function closeAppAudio() {
    const aws = state.appWs;
    state.appWs = null;
    if (!aws) return;
    aws.onmessage = null; aws.onerror = null; aws.onclose = null;
    try { aws.close(); } catch (e) { /* ignore */ }
  }

  function failAppAudio(message) {
    const active = state.running || state.stopping;
    teardownLive(true);
    if (active) setLiveStatus(message || '应用声音通道出错，请刷新应用列表后重试。', 'error');
  }

  // 监听指定应用发到扬声器的声音（后端 Windows 进程回环采集，PCM 块原样转发给 /ws/mic）
  function connectAppAudio(pid, label) {
    if (!state.running || state.stopping) return;
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    let aws;
    try {
      aws = new WebSocket(`${proto}//${location.host}/ws/app-audio?pid=${encodeURIComponent(pid)}`);
    } catch (e) {
      failAppAudio('无法连接应用声音通道：' + (e && e.message ? e.message : String(e)));
      return;
    }
    aws.binaryType = 'arraybuffer';
    state.appWs = aws;
    aws.onmessage = (ev) => {
      if (state.appWs !== aws) return;
      if (typeof ev.data === 'string') {
        let msg = null;
        try { msg = JSON.parse(ev.data); } catch (e) { return; }
        if (!msg) return;
        if (msg.type === 'app_audio_ready') {
          setLiveStatus(`已接入应用「${label}」的声音，正在实时计算并录制切片：无需虚拟声卡；应用暂停播放时码表会自动回到静音等待。`);
        } else if (msg.type === 'app_audio_error') {
          failAppAudio(msg.message || '无法监听该应用的声音，请刷新应用列表后重试。');
        }
        return;
      }
      if (!state.running || state.stopping) return;
      let f32;
      try { f32 = new Float32Array(ev.data); } catch (e) { return; }
      if (f32.length) sendBinary(f32);
    };
    aws.onclose = () => {
      if (state.appWs !== aws) return;
      state.appWs = null;
      if (state.running && !state.stopping) {
        teardownLive(true);
        setLiveStatus('应用声音通道已断开：被监听的应用可能已退出。已完成的切片仍保留在表单中。', 'error');
      }
    };
  }

  async function startLive() {
    if (state.running || state.stopping) return;
    const selectedSource = $('micSelect') ? $('micSelect').value : '';
    const appSource = isAppSource(selectedSource);
    if (!appSource && (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia)) {
      setLiveStatus('当前浏览器无法访问麦克风。请使用 Edge / Chrome 打开本机地址 http://127.0.0.1:8766（不要用局域网 IP）。', 'error');
      return;
    }
    state.deviceId = selectedSource;
    state.sourceMode = appSource ? 'app' : 'device';
    state.sourceLabel = appSource ? appLabelFromValue(selectedSource) : '';
    state.running = true;
    state.stopping = false;
    state.sessionId = '';
    if (state.stopTimeout) { clearTimeout(state.stopTimeout); state.stopTimeout = 0; }
    resetLiveUI();
    clearSparks();
    updateRunningUI(true, false);
    setLiveStatus(appSource ? `正在连接应用「${state.sourceLabel}」的声音…` : '正在请求麦克风权限…');
    try {
      // 1) WebSocket
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const ws = new WebSocket(`${proto}//${location.host}/ws/mic`);
      ws.binaryType = 'arraybuffer';
      state.ws = ws;
      ws.onmessage = (ev) => {
        if (!state.ws || state.ws !== ws) return;
        let msg;
        try { msg = JSON.parse(ev.data); } catch (e) { return; }
        if (msg.type === 'mic_ready') {
          state.sessionId = msg.session_id || '';
          state.liveSep = msg.live_separation === true;
          if (Number.isFinite(Number(msg.alarm_on_pct))) ALARM_PCT = clamp(Number(msg.alarm_on_pct), 50, 95);
          if (Number.isFinite(Number(msg.alarm_off_pct))) ALARM_OFF_PCT = clamp(Number(msg.alarm_off_pct), 40, ALARM_PCT - 1);
          if (state.sourceMode !== 'app') setLiveStatus(state.liveSep
            ? '已连接，GPU 实时人声分离已启用；正在实时计算声音可疑度并录制切片，约 1.5 秒后自动显示当前是唱歌还是说话。'
            : '已连接，正在实时计算声音可疑度并录制切片；约 1.5 秒后自动显示当前是唱歌还是说话。');
        } else if (msg.type === 'mic_fast') handleFast(msg);
        else if (msg.type === 'mic_kind') handleKind(msg);
        else if (msg.type === 'mic_window') handleWindow(msg);
        else if (msg.type === 'mic_error') {
          setLiveStatus(msg.message || '实时检测出现异常（码表继续运行）', 'warn');
        } else if (msg.type === 'mic_stopped') {
          onMicStopped(msg);
        }
      };
      ws.onerror = () => {
        if (state.ws === ws && state.running && !state.stopping) setLiveStatus('实时检测连接异常，正在停止…', 'error');
      };
      ws.onclose = () => {
        if (state.ws !== ws) return;
        const wasStopping = state.stopping;
        teardownLive(true);
        if (wasStopping) {
          setLiveStatus('检测连接已断开，最后一段切片可能未保存；已完成切片仍保留在表单中。', 'error');
        } else {
          setLiveStatus('实时检测连接已断开，采集已停止。请确认本地服务仍在运行后重试。', 'error');
        }
      };

      // 1.5) 应用声音来源：不占用麦克风，直接转发后端抓到的 PCM 到 /ws/mic
      if (appSource) {
        const pid = appPidFromValue(state.deviceId);
        if (!pid) {
          teardownLive(true);
          setLiveStatus('所选应用无效，请点击刷新按钮后重新选择应用。', 'error');
          return;
        }
        startTimer();
        if (ws.readyState === 1) connectAppAudio(pid, state.sourceLabel);
        else ws.addEventListener('open', () => { if (state.running && !state.stopping) connectAppAudio(pid, state.sourceLabel); }, { once: true });
        return;
      }

      // 2) 麦克风 / 虚拟跳线（关闭浏览器端的降噪、回声消除与自动增益，避免污染声学线索）
      const baseAudio = { echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 };
      let stream;
      try {
        const constraints = { audio: state.deviceId ? Object.assign({ deviceId: { exact: state.deviceId } }, baseAudio) : baseAudio, video: false };
        stream = await navigator.mediaDevices.getUserMedia(constraints);
      } catch (err) {
        if (state.deviceId && err && (err.name === 'OverconstrainedError' || err.name === 'NotFoundError')) {
          if ($('micSelect')) $('micSelect').value = '';
          state.deviceId = '';
          stream = await navigator.mediaDevices.getUserMedia({ audio: baseAudio, video: false });
        } else {
          throw err;
        }
      }
      if (!state.running) { stream.getTracks().forEach((t) => t.stop()); return; }
      state.stream = stream;
      loadInputs();
      const track = stream.getAudioTracks()[0];
      const settings = track && track.getSettings ? track.getSettings() : {};
      if (settings.deviceId && $('micSelect')) $('micSelect').value = settings.deviceId;

      // 3) AudioContext（优先 16 kHz，避免重采样）
      let ctx;
      try { ctx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 16000, latencyHint: 'interactive' }); }
      catch (e) { ctx = new (window.AudioContext || window.webkitAudioContext)(); }
      state.audioCtx = ctx;
      if (ctx.state === 'suspended') { try { await ctx.resume(); } catch (e) { /* ignore */ } }
      state.source = ctx.createMediaStreamSource(stream);
      const inRate = ctx.sampleRate || 16000;
      const onSamples = (arr) => {
        if (!state.running || state.stopping) return;
        const out = inRate === 16000 ? arr : resampleLinear(arr, inRate, 16000);
        sendBinary(out);
      };

      let usedWorklet = false;
      if (ctx.audioWorklet && window.AudioWorkletNode) {
        try {
          const blob = new Blob([WORKLET_CODE], { type: 'application/javascript' });
          const url = URL.createObjectURL(blob);
          await ctx.audioWorklet.addModule(url);
          URL.revokeObjectURL(url);
          const node = new AudioWorkletNode(ctx, 'lite-mic-processor', { numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1, channelCountMode: 'explicit' });
          node.port.onmessage = (ev) => onSamples(ev.data);
          state.gain = ctx.createGain();
          state.gain.gain.value = 0;
          state.source.connect(node);
          node.connect(state.gain);
          state.gain.connect(ctx.destination);
          state.node = node;
          usedWorklet = true;
        } catch (e) { usedWorklet = false; }
      }
      if (!usedWorklet) {
        const proc = ctx.createScriptProcessor(2048, 1, 1);
        proc.onaudioprocess = (ev) => onSamples(new Float32Array(ev.inputBuffer.getChannelData(0)));
        state.gain = ctx.createGain();
        state.gain.gain.value = 0;
        state.source.connect(proc);
        proc.connect(state.gain);
        state.gain.connect(ctx.destination);
        state.proc = proc;
      }
      startTimer();
      setLiveStatus('声音已接入，正在录制切片并由双旗舰模型分析：约 5–6 秒后给出首个 AI 倾向结果，之后每 0.75 秒更新，并自动判断唱歌 / 说话。');
      if (state.modelTimer) clearInterval(state.modelTimer);
      // 语音提示模型状态（仅首次复核时更新一次）
      state.modelTimer = setInterval(() => {
        if (state.running && !state.stopping && state.stage === 'model' && $('liveStatus') && $('liveStatus').textContent.indexOf('声音已接入') >= 0) {
          setLiveStatus('双旗舰模型正在后台复核（每 0.75 秒一窗）；有效人声会自动存入真唱 / 假唱表单，点击「收听」即可回放。');
        }
      }, 5000);
      loadInputs();
    } catch (err) {
      const name = err && err.name;
      let msg = '无法开始实时检测：' + (err && err.message ? err.message : String(err));
      if (name === 'NotAllowedError' || name === 'SecurityError') msg = '麦克风权限被拒绝或页面不是安全来源。请点击地址栏允许麦克风，并用本机地址 http://127.0.0.1:8766 打开。';
      else if (name === 'NotFoundError' || name === 'DevicesNotFoundError') msg = '没有找到可用的声音输入设备。请检查麦克风或虚拟声卡是否已启用。';
      else if (name === 'NotReadableError' || name === 'TrackStartError') msg = '声音设备被其他程序占用，无法读取。请关闭占用麦克风的软件，或换一个输入设备。';
      teardownLive(true);
      setLiveStatus(msg, 'error');
    }
  }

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

  function stopCaptureAudio() {
    if (state.modelTimer) { clearInterval(state.modelTimer); state.modelTimer = 0; }
    stopTimer();
    closeAppAudio();
    try { if (state.node && state.node.port) state.node.port.onmessage = null; } catch (e) { /* ignore */ }
    try { if (state.node) state.node.disconnect(); } catch (e) { /* ignore */ }
    try { if (state.proc) { state.proc.onaudioprocess = null; state.proc.disconnect(); } } catch (e) { /* ignore */ }
    try { if (state.source) state.source.disconnect(); } catch (e) { /* ignore */ }
    try { if (state.gain) state.gain.disconnect(); } catch (e) { /* ignore */ }
    try { if (state.stream) state.stream.getTracks().forEach((t) => t.stop()); } catch (e) { /* ignore */ }
    try { if (state.audioCtx) state.audioCtx.close(); } catch (e) { /* ignore */ }
    state.node = state.proc = state.source = state.gain = state.stream = state.audioCtx = null;
  }

  function teardownLive(silent, skipStop) {
    const wasRunning = state.running;
    state.running = false;
    state.stopping = false;
    if (state.stopTimeout) { clearTimeout(state.stopTimeout); state.stopTimeout = 0; }
    stopCaptureAudio();
    const ws = state.ws;
    state.ws = null;
    if (ws) {
      try { if (!skipStop && ws.readyState === 1) ws.send(JSON.stringify({ type: 'stop' })); } catch (e) { /* ignore */ }
      try { ws.close(); } catch (e) { /* ignore */ }
    }
    updateRunningUI(false, false);
    if (!silent) clearSparks();
    if (wasRunning) {
      const st = $('gaugeStage');
      if (st) st.textContent = '实时检测已关闭';
      const sl = $('scoreLabel');
      if (sl) sl.textContent = '已关闭检测';
      const sb = $('speedBadge');
      if (sb) { sb.classList.remove('review'); sb.innerHTML = '<i></i>速度优先'; }
      const wrap = $('gaugeWrap');
      if (wrap) { wrap.classList.remove('hot', 'warm'); }
      setKindBadge(null, '当前类型：待识别');
    }
    loadInputs();
  }

  function stopLive(silent) {
    if (!state.running || state.stopping) return;
    state.stopping = true;
    stopCaptureAudio();
    updateRunningUI(true, true);
    setLiveStatus('正在关闭检测并保存最后一段切片…');
    const ws = state.ws;
    if (ws && ws.readyState === 1) {
      try { ws.send(JSON.stringify({ type: 'stop' })); } catch (e) { /* ignore */ }
    } else {
      teardownLive(true);
      setLiveStatus('已关闭检测。表单中已有的切片仍可点击收听。', '');
      return;
    }
    if (state.stopTimeout) clearTimeout(state.stopTimeout);
    state.stopTimeout = setTimeout(() => {
      if (!state.stopping) return;
      teardownLive(true);
      setLiveStatus('关闭检测等待超时，已断开连接；已完成的切片仍保留在表单中。', 'warn');
    }, 25000);
  }

  function onMicStopped(msg) {
    const wasStopping = state.stopping;
    teardownLive(true, true);
    const sm = msg.summary || {};
    const total = Number(sm.total || 0);
    const real = Number(sm.real || 0);
    const fake = Number(sm.fake || 0);
    const dur = Number(sm.duration_s || 0);
    if (msg.reason === 'limit') {
      setLiveStatus(`单次检测已达 15 分钟上限，已自动关闭并保存切片：本次真唱 ${real} 段 / 假唱 ${fake} 段。点击表单里的「收听」即可回放。`, total === 0 ? 'warn' : '');
    } else {
      const tail = total === 0 ? '（有效人声不足，未生成切片）' : '。点击表单里的「收听」即可回放切片。';
      setLiveStatus(`已关闭检测（本次录制 ${dur.toFixed(1)} 秒）：真唱表单 ${real} 段 / 假唱表单 ${fake} 段${tail}`, total === 0 ? 'warn' : '');
    }
    if (!wasStopping) clearSparks();
  }

  // ------------------------------------------------------------------ //
  // 上传音频 / 视频文件（视频只提取声音）+ 轮询 + 报告
  // ------------------------------------------------------------------ //
  const AUDIO_EXT = ['mp3', 'wav', 'flac', 'm4a', 'm4b', 'aac', 'ogg', 'opus', 'wma', 'amr', 'aiff', 'aif'];
  const VIDEO_EXT = ['mp4', 'mov', 'mkv', 'webm', 'avi', 'flv', 'wmv', 'm4v', 'ts', '3gp', 'mpg', 'mpeg'];
  const MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024;

  function fmtSize(bytes) {
    if (!bytes && bytes !== 0) return '';
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB';
    if (bytes < 1073741824) return (bytes / 1048576).toFixed(2) + ' MB';
    return (bytes / 1073741824).toFixed(2) + ' GB';
  }
  function fmtPct(v) { return v == null || Number.isNaN(Number(v)) ? '—' : Number(v).toFixed(1) + '%'; }

  function setUploadError(msg) {
    const el = $('uploadError');
    if (!el) return;
    if (!msg) { el.classList.add('hidden'); el.textContent = ''; return; }
    el.textContent = msg;
    el.classList.remove('hidden');
  }

  function pickFile(file) {
    if (!file) return;
    setUploadError('');
    const ext = (file.name.split('.').pop() || '').toLowerCase();
    const mime = String(file.type || '').toLowerCase();
    const isAudio = AUDIO_EXT.includes(ext) || (mime.startsWith('audio/') && !VIDEO_EXT.includes(ext));
    const isVideo = VIDEO_EXT.includes(ext) || mime.startsWith('video/');
    if (!isAudio && !isVideo) {
      setUploadError('仅支持常见音频或视频文件（mp3 / wav / flac / m4a / mp4 / mov / mkv 等）。');
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      setUploadError('文件超过 2 GB 上限，请压缩或截取后再上传。');
      return;
    }
    state.selectedFile = file;
    state.selectedFileKind = isVideo ? 'video' : 'audio';
    if ($('filePickedName')) $('filePickedName').textContent = file.name;
    if ($('filePickedIco')) $('filePickedIco').textContent = isVideo ? '▶' : '♪';
    if ($('filePickedSize')) $('filePickedSize').textContent = isVideo ? `${fmtSize(file.size)} · 视频只提取声音检测 · 等待开始鉴定` : `${fmtSize(file.size)} · 等待开始鉴定`;
    if ($('dropzone')) $('dropzone').classList.add('hidden');
    if ($('filePicked')) $('filePicked').classList.remove('hidden');
    if ($('uploadProgress')) $('uploadProgress').classList.add('hidden');
    if ($('reportMount')) { $('reportMount').classList.add('hidden'); $('reportMount').innerHTML = ''; }
    state.report = null;
  }

  function resetFileUI() {
    state.selectedFile = null;
    if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = 0; }
    if ($('fileInput')) $('fileInput').value = '';
    if ($('filePicked')) $('filePicked').classList.add('hidden');
    if ($('dropzone')) $('dropzone').classList.remove('hidden', 'drag');
    if ($('uploadProgress')) $('uploadProgress').classList.add('hidden');
    if ($('reportMount')) { $('reportMount').classList.add('hidden'); $('reportMount').innerHTML = ''; }
    setUploadError('');
    state.report = null;
  }

  function setProgress(pct, stageText, msg) {
    if ($('progressFill')) $('progressFill').style.width = clamp(pct, 0, 100).toFixed(1) + '%';
    if ($('progressPct')) $('progressPct').textContent = Math.round(clamp(pct, 0, 100)) + '%';
    if (stageText && $('progressStage')) $('progressStage').textContent = stageText;
    if (msg && $('progressMsg')) $('progressMsg').textContent = msg;
  }

  function stageLabel(stage) {
    return ({ queued: '排队中', running: '分析中', decoding: '解码 / 提取声音', models: '双旗舰模型推理', review: '歌曲复核（人声分离）', done: '报告已生成', error: '分析失败' })[stage] || '分析中';
  }

  function uploadAndAnalyze() {
    const file = state.selectedFile;
    if (!file) return;
    setUploadError('');
    if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = 0; }
    if ($('reportMount')) { $('reportMount').classList.add('hidden'); $('reportMount').innerHTML = ''; }
    if ($('uploadProgress')) $('uploadProgress').classList.remove('hidden');
    const btn = $('btnAnalyze');
    if (btn) btn.disabled = true;
    setProgress(1, '正在上传文件…', '正在把文件上传到本机检测引擎（不会上传到云端）…');
    const myUpload = ++state.uploadId;
    const fd = new FormData();
    fd.append('file', file, file.name);
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/lite/analyze', true);
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable) setProgress(1 + (ev.loaded / ev.total) * 12, '正在上传文件…', `已上传 ${fmtSize(ev.loaded)} / ${fmtSize(ev.total)}`);
    };
    xhr.onerror = () => {
      if (state.uploadId !== myUpload) return;
      if (btn) btn.disabled = false;
      if ($('uploadProgress')) $('uploadProgress').classList.add('hidden');
      setUploadError('上传失败：无法连接本机检测服务，请确认声鉴仍在运行。');
    };
    xhr.onload = () => {
      if (state.uploadId !== myUpload) return;
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch (e) { data = null; }
      if (xhr.status !== 202 || !data || !data.job_id) {
        if (btn) btn.disabled = false;
        if ($('uploadProgress')) $('uploadProgress').classList.add('hidden');
        setUploadError((data && data.detail) ? String(data.detail) : `上传失败（HTTP ${xhr.status}）`);
        return;
      }
      pollJob(data.job_id, myUpload);
    };
    xhr.send(fd);
  }

  function pollJob(jobId, myUpload) {
    let fails = 0;
    const tick = async () => {
      if (state.uploadId !== myUpload) return;
      try {
        const resp = await fetch(`/api/lite/jobs/${encodeURIComponent(jobId)}`, { cache: 'no-store' });
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        const job = await resp.json();
        fails = 0;
        if (job.status === 'done' && job.result) {
          if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = 0; }
          setProgress(100, '报告已生成', '检测完成，报告已生成。');
          if (state.uploadId !== myUpload) return;
          const btn = $('btnAnalyze');
          if (btn) btn.disabled = false;
          setTimeout(() => {
            if (state.uploadId !== myUpload) return;
            if ($('uploadProgress')) $('uploadProgress').classList.add('hidden');
            renderReport(job.result);
          }, 220);
          return;
        }
        if (job.status === 'error') {
          if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = 0; }
          if (state.uploadId !== myUpload) return;
          const btn = $('btnAnalyze');
          if (btn) btn.disabled = false;
          if ($('uploadProgress')) $('uploadProgress').classList.add('hidden');
          setUploadError('分析失败：' + (job.error || job.message || '未知错误'));
          return;
        }
        const pct = 12 + (Number(job.progress) || 0) * 0.88;
        setProgress(pct, stageLabel(job.stage || job.status), job.message || '正在分析…');
      } catch (e) {
        fails += 1;
        if (fails >= 6) {
          if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = 0; }
          if (state.uploadId !== myUpload) return;
          const btn = $('btnAnalyze');
          if (btn) btn.disabled = false;
          if ($('uploadProgress')) $('uploadProgress').classList.add('hidden');
          setUploadError('无法获取分析进度：本机检测服务可能已断开，请确认声鉴仍在运行后重试。');
        }
      }
    };
    tick();
    state.pollTimer = setInterval(tick, 500);
  }

  function compBar(label, value, weight) {
    const v = clamp(Number(value) || 0, 0, 100);
    return `<div class="comp-row"><div class="comp-head"><span>${esc(label)} <small style="color:var(--faint)">权重约 ${weight}%</small></span><b>${v.toFixed(0)}</b></div><div class="bar"><i class="${v >= 80 ? 'hot' : v >= 55 ? 'warm' : ''}" style="width:${v.toFixed(1)}%"></i></div></div>`;
  }

  function renderReport(r) {
    const mount = $('reportMount');
    if (!mount) return;
    state.report = r;
    const v = r.verdict || {};
    const models = r.models || {};
    const review = r.review || {};
    const reviewUsed = !!review.ran;
    const hasSofia = !!models.sofia || (r.windows || []).some((w) => w.sofia_pct != null);
    const fs = r.fast_summary || {};
    const comps = fs.components || {};
    const flags = r.flags || [];
    const windows = r.windows || [];
    const engine = r.engine || {};
    const safeName = String(r.filename || 'audio').replace(/[\\/:*?"<>|]/g, '_');
    const modelKeys = ['aasist4', 'spectra', 'sofia'].filter((k) => models[k]);
    const modelHtml = modelKeys.map((k) => {
      const m = models[k] || {};
      const label = m.label || ({ aasist4: 'AASIST4', spectra: 'Spectra-AASIST3', sofia: 'SOFIA-RawNet2（歌声专项）' })[k];
      if (!m.available) return `<span class="rep-model">${esc(label)} <b>不可用</b></span>`;
      return `<span class="rep-model">${esc(label)} <b>${fmtPct(m.p_ai_pct)}</b></span>`;
    }).join('');
    const compHtml = [
      ['hf_damping', '高频阻尼（4–8 kHz 能量收缩）', 44],
      ['spectral_purity', '频谱纯化（100–6000 Hz 过纯）', 26],
      ['periodicity', '周期过稳（基频自相关峰过高）', 20],
      ['prosody_regularity', '微韵律过稳（F0 抖动过小）', 10],
    ].map(([k, label, w]) => compBar(label, comps[k], w)).join('');
    const pctCell = (x) => x == null ? '—' : Number(x).toFixed(1) + '%';
    const rows = windows.map((w) => `
      <tr class="${Number(w.p_ai_pct) >= ALARM_PCT ? 'hot' : ''}">
        <td>${Number(w.start).toFixed(2)}–${Number(w.end).toFixed(2)} s</td>
        <td><b>${Number(w.p_ai_pct).toFixed(1)}%</b></td>
        <td>${pctCell(w.aasist4_pct)}</td>
        <td>${pctCell(w.spectra_pct)}</td>
        ${hasSofia ? `<td>${pctCell(w.sofia_pct)}</td>` : ''}
        <td>${Number(w.fast_index || 0).toFixed(0)}</td>
      </tr>`).join('');
    const flagsHtml = flags.length ? `<ul class="rep-flags">${flags.map((f) => `<li>${esc(f)}</li>`).join('')}</ul>` : '';

    // 歌曲复核（按需启用）区块：展示触发原因与「原始混音 / 分离人声轨」两视角对照
    let reviewHtml = '';
    if (review && (review.triggered || review.attempted || review.ran)) {
      const views = review.views || {};
      let viewRows = '';
      [['mix', '原始混音'], ['vocals', '分离人声轨']].forEach(([k, fallback]) => {
        const vd = views[k];
        if (!vd) return;
        const vm = vd.models || {};
        let adopted = '';
        if (reviewUsed && review.mode === 'single-view-consensus' && k === 'vocals') adopted = ' <span class="badge">本次采用</span>';
        else if (reviewUsed && review.mode === 'envelope' && k === 'vocals') adopted = ' <span class="badge">参与包络合并</span>';
        viewRows += `<tr>
          <td>${esc(vd.label || fallback)}${adopted}</td>
          <td><b>${pctCell(vd.fused_p_ai_pct)}</b></td>
          <td>${pctCell((vm.aasist4 || {}).p_fake_pct)}</td>
          <td>${pctCell((vm.spectra || {}).p_fake_pct)}</td>
          <td>${pctCell((vm.sofia || {}).p_fake_pct)}</td>
        </tr>`;
      });
      let status;
      if (reviewUsed) status = `已启用 · 本次采用：${esc(review.chosen_label || '')}（${esc(review.mode_label || '')}）`;
      else if (review.attempted) status = `未完成：${esc(review.error || '未知原因')}（当前按原始混音给出结果）`;
      else if (review.triggered) status = '已触发，等待执行';
      else status = '未启用（按原始混音给出结果）';
      const accomp = review.accompaniment || {};
      let accompTxt = '';
      if (reviewUsed && accomp.available) {
        const ratio = accomp.accompaniment_ratio_pct != null ? `（约 ${Number(accomp.accompaniment_ratio_pct).toFixed(1)}%）` : '';
        accompTxt = `<p class="rep-note">伴奏能量估计：<b>${esc(accomp.label || '')}</b>${ratio}${accomp.note ? '。' + esc(accomp.note) : ''}</p>`;
      }
      reviewHtml = `
        <div class="rep-section rep-review">
          <h3>歌曲复核 <small>按需启用：Demucs 人声分离 + SOFIA 歌声专项 + 双视角仲裁</small></h3>
          <div class="rep-box">
            <p class="rep-note"><b>触发：</b>${esc(review.reason_label || '未触发')}<br><b>状态：</b>${status}${(reviewUsed && review.note) ? '<br><b>双视角结论：</b>' + esc(review.note) : ''}</p>
            ${accompTxt}
          </div>
          ${viewRows ? `<div class="rep-windows-wrap" style="margin-top:10px"><table class="rep-table">
            <thead><tr><th>视角</th><th>视角融合</th><th>AASIST4</th><th>Spectra</th><th>SOFIA</th></tr></thead>
            <tbody>${viewRows}</tbody>
          </table></div>` : ''}
        </div>`;
    }

    const weights = engine.fused_weights || { aasist4: 0.72, spectra: 0.28 };
    const weightLabels = { aasist4: 'AASIST4', spectra: 'Spectra-AASIST3', sofia: 'SOFIA' };
    const weightsTxt = Object.keys(weights).filter((k) => Number(weights[k]) > 0).map((k) => `${weightLabels[k] || k}（权重 ${Math.round(Number(weights[k]) * 100)}%）`).join(' + ');
    const methodHtml = reviewUsed
      ? `歌曲复核权重：${esc(weightsTxt)}；未分离混音与分离人声轨分别打分后，按完整版双视角规则仲裁（门槛 ${Number(review.gate_threshold_pct || 55).toFixed(0)}%、单视角一致 / 主模型+歌声专项 / 冲突保守折中）。`
      : '双旗舰模型：AASIST4（权重 0.72）+ Spectra-AASIST3（权重 0.28），逐窗校准概率取对数几率加权，整段为各窗融合对数几率的均值再过 sigmoid（与完整版语音融合口径一致）；';
    const heroSmall = reviewUsed ? `${esc(review.chosen_label || '歌曲复核')} · 融合 AI 倾向概率` : '双旗舰融合 AI 倾向概率（原始混音）';

    mount.innerHTML = `
      <section class="card report-card" id="reportCard">
        <div class="rep-top">
          <div>
            <h2>音视频检测报告</h2>
            <div class="rep-file">${esc(r.filename)} ｜ ${Number(r.duration_s || 0).toFixed(2)} 秒 ｜ 生成于 ${esc(r.created_at || '')} ｜ v${esc(engine.version || '')} · ${esc(engine.device_label || ((engine.device === 'cuda' || engine.device === 'mps') ? ('显卡 · ' + (engine.gpu || '')) : (engine.gpu || 'CPU')))}${state.selectedFileKind === 'video' ? ' ｜ 视频仅检测声音' : ''}</div>
          </div>
          <div class="rep-actions">
            <a class="btn btn-soft btn-sm" href="/api/lite/jobs/${encodeURIComponent(r.job_id)}/report.html" download="声鉴极速版报告-${esc(safeName)}.html">下载 HTML 报告</a>
            <button class="btn btn-primary btn-sm" id="btnPrintReport">打印 / 存为 PDF</button>
            <button class="btn btn-ghost btn-sm" id="btnNewReport">再测一个</button>
          </div>
        </div>
        <div class="rep-hero ${esc(v.key || '')}">
          <div class="rep-prob">
            <div class="num" style="color:${levelInfo(r.ai_probability_pct).color}">${Number(r.ai_probability_pct || 0).toFixed(1)}<span style="font-size:.45em;color:var(--muted)">%</span></div>
            <small>${heroSmall}</small>
          </div>
          <div class="rep-verdict ${esc(v.key || '')}">
            <span class="badge">${esc(v.label || '')}</span>
            <p>${esc(v.summary || '')}</p>
            <div class="rep-models">${modelHtml}</div>
          </div>
        </div>
        ${flagsHtml}
        ${reviewHtml}
        <div class="rep-section">
          <h3>快速声学初筛 <small>弱线索 · 仅作辅助，不等同于模型 AI 概率</small></h3>
          <div class="rep-grid2">
            <div class="rep-box">
              ${compHtml}
              <p class="rep-note">平均可疑度 <b>${Number(fs.mean_index || 0).toFixed(1)}</b> / 100 · 有效窗口 ${Number(fs.active_windows || 0)} 个。四分量只统计 0.75 秒短窗，用于速度优先的弱初筛。</p>
            </div>
            <div class="rep-box">
              <div style="font-size:12px;color:var(--text-2);margin-bottom:4px">全段可疑度曲线 <small style="color:var(--faint)">（青色：快速初筛 · 圆点：双旗舰窗口）</small></div>
              <canvas id="repTimeline" class="rep-timeline" height="110"></canvas>
            </div>
          </div>
        </div>
        <div class="rep-section">
          <h3>逐窗结果 <small>${windows.length} 个 4.04 秒窗口 · ${reviewUsed ? '按采用视角的融合权重' : 'AASIST4 + Spectra-AASIST3 融合'}</small></h3>
          <div class="rep-windows-wrap">
            <table class="rep-table">
              <thead><tr><th>时间范围</th><th>融合 AI 倾向</th><th>AASIST4</th><th>Spectra</th>${hasSofia ? '<th>SOFIA</th>' : ''}<th>快速初筛</th></tr></thead>
              <tbody>${rows}</tbody>
            </table>
          </div>
        </div>
        <div class="rep-disclaimer">
          ${esc(r.disclaimer || '')}<br>
          方法：${methodHtml}音频最长分析前 10 分钟、最多 ${Number(engine.max_windows || 16)} 个窗口，超长时均匀抽样；上传的视频只提取声音检测，不分析画面；实时码表不做人声分离；轻量版不含修音、画面或同曲鉴定，不能替代完整版取证。
        </div>
        <div class="rep-foot">
          <span>耗时 ${Number(r.elapsed_s || 0).toFixed(1)} 秒 · 本机完成</span>
          <span>报告编号 ${esc(r.job_id || '')}</span>
        </div>
      </section>`;
    mount.classList.remove('hidden');
    const printBtn = $('btnPrintReport');
    if (printBtn) printBtn.onclick = () => window.print();
    const newBtn = $('btnNewReport');
    if (newBtn) newBtn.onclick = () => { resetFileUI(); const u = $('dropzone'); if (u) u.scrollIntoView({ behavior: 'smooth', block: 'center' }); };
    requestAnimationFrame(() => drawReportTimeline(r));
    setTimeout(() => { if (mount.firstElementChild) mount.firstElementChild.scrollIntoView({ behavior: 'smooth', block: 'start' }); }, 50);
  }

  function drawReportTimeline(r) {
    const canvas = $('repTimeline');
    if (!canvas) return;
    const { ctx, w, h } = setupCanvas(canvas);
    const padL = 30, padR = 12, padT = 10, padB = 20;
    const iw = w - padL - padR, ih = h - padT - padB;
    const dur = Math.max(1, Number(r.duration_s) || 1);
    ctx.clearRect(0, 0, w, h);
    ctx.font = '10px Consolas, monospace';
    ctx.textBaseline = 'middle';
    [0, 50, 100].forEach((v) => {
      const y = padT + ih - (v / 100) * ih;
      ctx.strokeStyle = 'rgba(100,137,172,.15)';
      ctx.setLineDash([3, 4]); ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = 'rgba(120,141,164,.75)'; ctx.fillText(v + '%', 3, y);
    });
    const curve = r.timeline || [];
    if (curve.length) {
      const grad = ctx.createLinearGradient(0, padT, 0, padT + ih);
      grad.addColorStop(0, 'rgba(61,219,201,.26)'); grad.addColorStop(1, 'rgba(61,219,201,.01)');
      ctx.beginPath();
      curve.forEach((p, i) => {
        const x = padL + (clamp(Number(p.t) || 0, 0, dur) / dur) * iw;
        const y = padT + ih - (clamp(Number(p.pct) || 0, 0, 100) / 100) * ih;
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.strokeStyle = '#3ddbc9'; ctx.lineWidth = 1.8; ctx.lineJoin = 'round'; ctx.stroke();
      ctx.lineTo(padL + (clamp(Number(curve[curve.length - 1].t) || 0, 0, dur) / dur) * iw, padT + ih);
      ctx.lineTo(padL + (clamp(Number(curve[0].t) || 0, 0, dur) / dur) * iw, padT + ih);
      ctx.closePath(); ctx.fillStyle = grad; ctx.fill();
    }
    (r.windows || []).forEach((win) => {
      const t = ((Number(win.start) || 0) + (Number(win.end) || 0)) / 2;
      const x = padL + (clamp(t, 0, dur) / dur) * iw;
      const y = padT + ih - (clamp(Number(win.p_ai_pct) || 0, 0, 100) / 100) * ih;
      const hot = Number(win.p_ai_pct) >= ALARM_PCT;
      ctx.beginPath(); ctx.arc(x, y, hot ? 4.2 : 3.2, 0, Math.PI * 2);
      ctx.fillStyle = hot ? '#ff5f6d' : '#a78bfa'; ctx.fill();
      ctx.strokeStyle = 'rgba(7,11,17,.8)'; ctx.lineWidth = 1.2; ctx.stroke();
    });
    // 底部时间刻度
    ctx.fillStyle = 'rgba(120,141,164,.75)'; ctx.textAlign = 'center';
    const ticks = dur > 60 ? 4 : dur > 20 ? 4 : 2;
    for (let i = 0; i <= ticks; i++) {
      const t = (dur * i) / ticks;
      const x = padL + (t / dur) * iw;
      ctx.fillText(t.toFixed(t < 10 ? 1 : 0) + 's', clamp(x, padL + 10, w - padR - 12), h - 8);
    }
    ctx.textAlign = 'left';
  }

  // ------------------------------------------------------------------ //
  // 标签切换 & 事件绑定
  // ------------------------------------------------------------------ //
  function switchTab(tab) {
    const isLive = tab === 'live';
    if (!isLive && state.running) stopLive(true);
    $('tabLive').classList.toggle('active', isLive);
    $('tabLive').setAttribute('aria-selected', String(isLive));
    $('tabFile').classList.toggle('active', !isLive);
    $('tabFile').setAttribute('aria-selected', String(!isLive));
    $('panelLive').classList.toggle('hidden', !isLive);
    $('panelFile').classList.toggle('hidden', isLive);
    if (isLive) drawTrend();
    else if (state.report) requestAnimationFrame(() => drawReportTimeline(state.report));
  }

  // 打开独立置顶的实时检测悬浮窗（原生桌面窗口；缺失 WebView2 时回退浏览器）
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

  // ------------------------------------------------------------------ //
  // v1.45 检测更新 / 自动更新 / 一键更新
  // ------------------------------------------------------------------ //
  function hideUpdateOverlay() {
    const ov = $('updateOverlay');
    if (ov) ov.classList.add('hidden');
  }
  function showUpdateOverlay(msg, pct, isErr) {
    const ov = $('updateOverlay');
    if (!ov) return;
    state.update.overlayError = !!isErr;
    ov.classList.remove('hidden');
    ov.classList.toggle('err', !!isErr);
    const spinner = $('updOverlaySpinner');
    if (spinner) spinner.style.display = isErr ? 'none' : '';
    const title = $('updOverlayTitle');
    if (title) title.textContent = isErr ? '更新未完成' : '正在更新声鉴 VoiceTrace 极速版';
    const m = $('updOverlayMsg');
    if (m) m.textContent = msg || '正在准备更新…';
    const log = $('updOverlayLog');
    if (log) log.textContent = isErr
      ? (msg || '请稍后重试，或前往发行页手动下载新版本。')
      : (typeof pct === 'number' && pct > 0
        ? `进度 ${Math.round(pct)}% · 更新完成后会自动重启并刷新页面。`
        : '请保持页面打开，更新完成后会自动重启并刷新页面。');
    const close = $('updOverlayClose');
    if (close) close.classList.toggle('hidden', !isErr);
  }
  function setUpdateOverlayMsg(msg, pct) {
    const m = $('updOverlayMsg');
    if (m && msg) m.textContent = msg;
    const log = $('updOverlayLog');
    if (log && typeof pct === 'number' && pct > 0) log.textContent = `进度 ${Math.round(pct)}% · 更新完成后会自动重启并刷新页面。`;
  }
  function showUpdateOverlayError(msg) {
    state.update.applying = false;
    state.update.waiting = false;
    showUpdateOverlay(msg || '更新失败，请稍后重试', 0, true);
  }
  function updateChipCurrentVersion() {
    const st = state.update.status;
    return (st && st.current_version) || '';
  }
  function renderUpdateUI() {
    const chip = $('updateChip');
    const st = state.update.status;
    if (!st) {
      if (chip) chip.classList.add('hidden');
      return;
    }
    const cur = st.current_version || '';
    const latest = st.latest_version || '';
    const avail = !!st.available;
    const prog = st.progress || {};
    const install = st.install || {};
    if (chip) {
      chip.classList.remove('hidden');
      const hasNew = avail && !!latest;
      chip.classList.toggle('has-new', hasNew && !state.update.applying);
      if (prog.active && prog.stage !== 'idle') chip.textContent = `更新中 ${Math.round(Number(prog.percent) || 0)}%`;
      else if (hasNew) chip.textContent = `发现 v${latest}`;
      else chip.textContent = cur ? `v${cur}` : '检查更新';
      chip.title = `当前版本 v${cur || '?'}${hasNew ? ` · 最新版本 v${latest}` : ''} · 点击检查更新 / 一键更新`;
    }
    const curEl = $('updCur');
    if (curEl) curEl.textContent = cur ? `v${cur}` : '—';
    const latestEl = $('updLatest');
    if (latestEl) latestEl.textContent = latest ? `v${latest}` : (st.check_error ? '检查失败' : (state.update.checking ? '检查中…' : '尚未检查'));
    const notesEl = $('updNotes');
    if (notesEl) {
      if (st.check_error) notesEl.textContent = `检查更新失败：${st.check_error}\n\n可稍后重试；如当前网络无法访问 GitHub / Gitee，请检查代理或前往发行页手动下载。`;
      else if (avail) notesEl.textContent = ((st.result && st.result.notes) ? st.result.notes : `新版本 v${latest} 已发布，包含功能优化与问题修复。`) + (!install.can_apply && install.hint ? `\n\n${install.hint}` : '');
      else if (st.checked_at) notesEl.textContent = `当前已是最新版本 v${cur}。\n\n更新机制：自动检查 Gitee / GitHub 最新发行版 → 下载源码更新包 → 校验 SHA-256 与版本号 → 按白名单覆盖程序文件（保留 models / data / runtime / .venv）→ 自动重启。`;
      else notesEl.textContent = '正在读取版本信息…';
    }
    const linkEl = $('updReleaseLink');
    if (linkEl) {
      const url = (st.result && st.result.release_url) || 'https://gitee.com/span98/voice-trace/releases';
      linkEl.href = url;
      linkEl.style.display = (st.checked_at || st.result) ? '' : 'none';
    }
    const applyBtn = $('updApplyBtn');
    if (applyBtn) {
      if (state.update.applying) { applyBtn.disabled = true; applyBtn.textContent = '正在更新…'; }
      else if (avail && install.can_apply) { applyBtn.disabled = false; applyBtn.textContent = '立即更新并自动重启'; }
      else if (avail) { applyBtn.disabled = false; applyBtn.textContent = '打开发行页手动更新'; }
      else { applyBtn.disabled = true; applyBtn.textContent = '已是最新版本'; }
    }
    const autoEl = $('updAuto');
    if (autoEl) {
      autoEl.checked = !!(st.settings && st.settings.auto_update);
      autoEl.disabled = !(st.settings && st.settings.can_toggle_auto);
    }
    const modeHint = $('updModeHint');
    if (modeHint) modeHint.textContent = `${install.label || '本地版'}${install.can_apply ? ' · 支持在线更新 / 自动更新' : ' · 不自动覆盖'}`;
    const checkBtn = $('updCheckBtn');
    if (checkBtn) {
      checkBtn.disabled = !!state.update.checking;
      checkBtn.textContent = state.update.checking ? '正在检查…' : '重新检查更新';
    }
  }
  function applyUpdateStatus(st) {
    state.update.status = st;
    if (st && st.checked_at) state.update.checkedOnce = true;
    renderUpdateUI();
    // 后台自动更新完成后：若页面还是旧版本，直接提示并自动刷新，避免继续用旧界面
    if (state.loadedVersion && st && st.current_version && String(st.current_version) !== String(state.loadedVersion)) {
      if (!state.update.reloading) {
        state.update.reloading = true;
        showUpdateOverlay(`新版本 v${st.current_version} 已启动，正在刷新页面…`, 100, false);
        setTimeout(() => { location.reload(); }, 800);
      }
      return;
    }
    const prog = (st && st.progress) || {};
    const activeStages = ['preparing', 'downloading', 'extracting', 'installing', 'restarting'];
    if (prog.stage && activeStages.includes(prog.stage) && (prog.active || prog.stage === 'restarting')) {
      const target = prog.target_version || st.latest_version || '';
      if (!state.update.waiting) {
        state.update.applying = true;
        state.update.targetVersion = target;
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
    try {
      const r = await fetch('/api/update/status', { cache: 'no-store' });
      if (!r.ok) return null;
      const st = await r.json();
      applyUpdateStatus(st);
      return st;
    } catch (e) { return null; }
  }
  async function checkUpdate(manual) {
    if (state.update.checking) return null;
    state.update.checking = true;
    renderUpdateUI();
    try {
      const r = await fetch('/api/update/check', { method: 'POST' });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
      state.update.checkedOnce = true;
      if (manual) {
        if (!data.ok) showToast(`检查更新失败：${data.error || '网络不可用'}`, 5500, 'err');
        else if (data.available) showToast(`发现新版本 v${data.latest_version}${data.can_apply ? '，可一键更新并自动重启' : ''}`, 4200);
        else showToast(`当前已是最新版本 v${data.current_version || updateChipCurrentVersion()}`, 3200);
      }
      await fetchUpdateStatus();
      return data;
    } catch (e) {
      if (manual) showToast(`检查更新失败：${e.message || e}`, 5500, 'err');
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
      for (let i = 0; i < 150; i++) {
        await new Promise((res) => setTimeout(res, 1500));
        try {
          const r = await fetch('/api/health', { cache: 'no-store' });
          if (r.ok) {
            const h = await r.json();
            if (target && String(h.version) === target) {
              if (state.update.reloading) return;
              state.update.reloading = true;
              showUpdateOverlay('新版本已启动，正在刷新页面…', 100, false);
              setTimeout(() => { location.reload(); }, 900);
              return;
            }
          }
        } catch (e) { /* 服务重启中 */ }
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
          } catch (e) { /* ignore */ }
        }
      }
      showUpdateOverlayError('等待自动重启超时。若软件已重启，请手动刷新页面；否则请关闭并重新打开声鉴 VoiceTrace。');
    };
    poll();
  }
  async function startUpdateApply() {
    const st = state.update.status;
    if (!st) { showToast('请先检查更新', 3000); return; }
    if (!st.available) { showToast('当前已是最新版本', 3000); return; }
    const install = st.install || {};
    if (!install.can_apply) {
      const url = (st.result && st.result.release_url) || 'https://gitee.com/span98/voice-trace/releases';
      window.open(url, '_blank', 'noopener');
      return;
    }
    if (state.update.applying || state.update.waiting) return;
    const target = st.latest_version || '';
    state.update.applying = true;
    state.update.targetVersion = target;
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
    const modal = $('updateModal');
    if (!modal) return;
    modal.classList.remove('hidden');
    renderUpdateUI();
    fetchUpdateStatus().then(() => {
      if (!state.update.checkedOnce && !state.update.checking) checkUpdate(false);
    }).catch(() => {});
  }
  function closeUpdateModal() {
    const modal = $('updateModal');
    if (modal) modal.classList.add('hidden');
  }
  function initUpdater() {
    const chip = $('updateChip');
    if (chip) chip.addEventListener('click', openUpdateModal);
    const close = $('updateClose');
    if (close) close.addEventListener('click', closeUpdateModal);
    const modal = $('updateModal');
    if (modal) modal.addEventListener('mousedown', (e) => { if (e.target === modal) closeUpdateModal(); });
    const checkBtn = $('updCheckBtn');
    if (checkBtn) checkBtn.addEventListener('click', () => checkUpdate(true));
    const applyBtn = $('updApplyBtn');
    if (applyBtn) applyBtn.addEventListener('click', startUpdateApply);
    const autoEl = $('updAuto');
    if (autoEl) autoEl.addEventListener('change', async (e) => {
      const want = !!e.target.checked;
      e.target.disabled = true;
      try {
        const r = await fetch('/api/update/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ auto_update: want }),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
        showToast(want ? '已开启自动检查并安装更新（空闲时执行）' : '已关闭自动安装更新，仍会提示新版本', 3600);
        await fetchUpdateStatus();
      } catch (err) {
        e.target.checked = !want;
        showToast(`保存自动更新设置失败：${err.message || err}`, 5500, 'err');
      } finally {
        e.target.disabled = false;
      }
    });
    const ovClose = $('updOverlayClose');
    if (ovClose) ovClose.addEventListener('click', hideUpdateOverlay);
    fetchUpdateStatus().then(() => {
      if (!state.update.checkedOnce && !state.update.checking) checkUpdate(false);
    }).catch(() => {});
    if (state.update.timer) clearInterval(state.update.timer);
    state.update.timer = setInterval(() => { if (!document.hidden) fetchUpdateStatus().catch(() => {}); }, 5000);
  }

  function bind() {
    buildGauge();
    updateRunningUI(false);
    drawTrend();
    $('tabLive').addEventListener('click', () => switchTab('live'));
    $('tabFile').addEventListener('click', () => switchTab('file'));
    $('btnStart').addEventListener('click', startLive);
    $('btnStop').addEventListener('click', () => stopLive(false));
    if ($('btnClearClips')) $('btnClearClips').addEventListener('click', clearClipForms);
    if ($('btnFloatWindow')) $('btnFloatWindow').addEventListener('click', () => openFloatWindow($('btnFloatWindow')));
    if ($('btnStopClip')) $('btnStopClip').addEventListener('click', stopClipPlayback);
    ['realBody', 'fakeBody'].forEach((id) => {
      const tb = $(id);
      if (tb) tb.addEventListener('click', (ev) => {
        const btn = ev.target && ev.target.closest ? ev.target.closest('.clip-play') : null;
        if (btn) playClip(btn);
      });
    });
    if ($('refreshMic')) $('refreshMic').addEventListener('click', loadInputs);
    if ($('micSelect')) $('micSelect').addEventListener('change', (e) => { state.deviceId = e.target.value; });
    if ($('deviceSelect')) $('deviceSelect').addEventListener('change', onDeviceChange);
    if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
      navigator.mediaDevices.addEventListener('devicechange', () => { if (!state.running) loadInputs(); });
    }

    const dz = $('dropzone'), fi = $('fileInput');
    if (dz && fi) {
      dz.addEventListener('click', () => fi.click());
      dz.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fi.click(); } });
      fi.addEventListener('change', () => { if (fi.files && fi.files[0]) pickFile(fi.files[0]); });
      ['dragenter', 'dragover'].forEach((evt) => dz.addEventListener(evt, (e) => { e.preventDefault(); e.stopPropagation(); dz.classList.add('drag'); }));
      ['dragleave', 'drop'].forEach((evt) => dz.addEventListener(evt, (e) => { e.preventDefault(); e.stopPropagation(); dz.classList.remove('drag'); }));
      dz.addEventListener('drop', (e) => { const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]; if (f) pickFile(f); });
    }
    if ($('btnClearFile')) $('btnClearFile').addEventListener('click', resetFileUI);
    if ($('btnAnalyze')) $('btnAnalyze').addEventListener('click', uploadAndAnalyze);

    const clipParam = new URLSearchParams(location.search).get('clip');
    if (clipParam) autoAnalyzeFloatClip(clipParam);

    window.addEventListener('resize', () => { drawTrend(); if (state.report) drawReportTimeline(state.report); });
    window.addEventListener('beforeunload', () => { if (state.running) stopLive(true); });
    window.addEventListener('afterprint', () => { if (state.report) drawReportTimeline(state.report); });
  }

  function autoAnalyzeFloatClip(name) {
  setTimeout(async () => {
    try {
      const resp = await fetch('/api/float/clips/' + encodeURIComponent(name), { cache: 'no-store' });
      if (!resp.ok) throw new Error('录音文件不存在或已删除');
      const blob = await resp.blob();
      const file = new File([blob], name, { type: 'audio/wav' });
      pickFile(file);
      const fi = $('filePicked');
      if (fi) { const sub = fi.querySelector('.file-picked-sub'); if (sub) sub.textContent = '来自悬浮窗录音档案 · 正在提交鉴定'; }
      uploadAndAnalyze();
    } catch (e) {
      setUploadError('载入悬浮窗录音失败：' + (e && e.message ? e.message : String(e)));
      const dz = $('dropzone'); if (dz) dz.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, 80);
}

  let toastTimer = 0;
  function showToast(msg, ms, kind) {
    const el = $('liteToast');
    if (!el) return;
    if (toastTimer) { clearTimeout(toastTimer); toastTimer = 0; }
    el.textContent = msg;
    el.className = 'lite-toast' + (kind ? ' ' + kind : '');
    el.classList.remove('hidden');
    if (ms !== 0) {
      toastTimer = setTimeout(() => { el.classList.add('hidden'); toastTimer = 0; }, Math.max(1200, Number(ms) || 2800));
    }
  }

  function setDeviceBusy(busy) {
    const sel = $('deviceSelect');
    if (sel) sel.disabled = !!busy;
    const wrap = sel && sel.closest ? sel.closest('.device-pick') : null;
    if (wrap) wrap.classList.toggle('busy', !!busy);
  }

  function renderDeviceSelect(s) {
    const sel = $('deviceSelect');
    if (!sel) return;
    const opts = Array.isArray(s.device_options) ? s.device_options : [];
    if (opts.length) {
      sel.innerHTML = opts.map((o) => `<option value="${esc(o.key)}"${o.available === false ? ' disabled' : ''}>${esc(o.label || o.key)}</option>`).join('');
      state.deviceOptions = opts;
    }
    const pref = String(s.device_pref || state.devicePref || 'hybrid');
    sel.value = pref;
    if (sel.value !== pref) sel.value = 'hybrid';
    state.devicePref = sel.value;
    sel.disabled = !!state.deviceBusy;
  }

  function renderEnvStatus(s) {
    const ready = s.models_ready || {};
    const missing = Object.keys(ready).filter((k) => !ready[k]);
    if ($('footVersion') && s.version) $('footVersion').textContent = 'v' + s.version;
    const pill = $('envPill'), txt = $('envText');
    if (missing.length) {
      if (pill) pill.className = 'status-pill warn';
      if (txt) txt.textContent = `缺少模型文件：${missing.join('、')} · v${s.version}`;
      return;
    }
    if (pill) pill.className = 'status-pill ok';
    const deviceLabel = s.compute_label || s.device_label || (s.device === 'cuda' || s.device === 'mps' ? ('显卡 · ' + (s.gpu_hardware || s.gpu || 'GPU')) : 'CPU');
    if (txt) txt.textContent = `${deviceLabel} · v${s.version}`;
  }

  async function onDeviceChange() {
    if (state.deviceBusy) return;
    const sel = $('deviceSelect');
    if (!sel) return;
    const prev = state.devicePref || 'hybrid';
    const next = sel.value;
    if (next === prev) return;
    state.deviceBusy = true;
    setDeviceBusy(true);
    const nextName = next === 'cpu' ? 'CPU' : (next === 'gpu' ? '显卡' : '混合（显卡 + CPU）');
    showToast(`正在切换到 ${nextName} 并重新加载双旗舰模型，请稍候…（实时检测与文件上传会稍作等待）`, 0);
    try {
      const resp = await fetch('/api/lite/device', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ device: next }),
      });
      let data = null;
      try { data = await resp.json(); } catch (e) { data = null; }
      if (!resp.ok) throw new Error((data && data.detail) ? String(data.detail) : ('HTTP ' + resp.status));
      renderDeviceSelect(data);
      await loadStatus();
      if (data.warning) showToast(data.warning, 6500, 'warn');
      else showToast(`已切换到${data.compute_label || ((data.device === 'cuda' || data.device === 'mps') ? ('显卡 · ' + (data.gpu_hardware || data.gpu || 'GPU')) : 'CPU')}计算`, 3000);
    } catch (err) {
      if (sel) sel.value = prev;
      state.devicePref = prev;
      showToast('计算设备切换失败：' + (err && err.message ? err.message : String(err)), 6000, 'err');
    } finally {
      state.deviceBusy = false;
      setDeviceBusy(false);
    }
  }

  async function loadStatus() {
    try {
      const resp = await fetch('/api/lite/status', { cache: 'no-store' });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const s = await resp.json();
      if (s && s.version) state.loadedVersion = String(s.version);
      renderDeviceSelect(s);
      renderEnvStatus(s);
    } catch (e) {
      const pill = $('envPill'), txt = $('envText');
      if (pill) pill.className = 'status-pill warn';
      if (txt) txt.textContent = '本地检测服务未连接';
      setDeviceBusy(false);
      setLiveStatus('无法连接本机检测服务，请确认声鉴仍在运行后刷新页面。', 'error');
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();

  function init() {
    bind();
    loadInputs();
    loadStatus();
    initUpdater();
  }
})();