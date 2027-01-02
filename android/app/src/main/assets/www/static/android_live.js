(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const ANDROID = !!(window.NativeBridge && window.NativeBridge.prepareCapture);
  const SR = 16000;
  const ROLL_MAX_SEC = 180;
  const ROLL_MAX = ROLL_MAX_SEC * SR;
  const ALARM_ON = 70;
  const ALARM_OFF = 60;
  const ALARM_CRIT = 80;
  const SRC_KEY = 'vt_android_source';
  const AUTO_OVERLAY_KEY = 'vt_auto_overlay';

  // 默认开启：点「开始实时检测」成功后自动拉起悬浮窗（与 APP 内开关联动）
  function autoOverlayOn() {
    try { return localStorage.getItem(AUTO_OVERLAY_KEY) !== '0'; } catch (e) { return true; }
  }
  function setAutoOverlay(on) {
    try { localStorage.setItem(AUTO_OVERLAY_KEY, on ? '1' : '0'); } catch (e) { /* ignore */ }
  }
  // 底部弹层显隐兜底：即使旧缓存 CSS 缺少 top/right/bottom/left，也用内联样式保证弹层铺满可见
  function showMask(el) {
    if (!el) return;
    el.style.position = 'fixed';
    el.style.top = '0'; el.style.right = '0'; el.style.bottom = '0'; el.style.left = '0';
    el.style.width = '100%'; el.style.height = '100%';
    el.style.display = 'flex';
    el.classList.remove('hidden');
  }
  function hideMask(el) {
    if (!el) return;
    el.classList.add('hidden');
    el.style.display = '';
  }

  let caps = {};
  if (ANDROID) {
    try { caps = JSON.parse(window.NativeBridge.getCapabilities() || '{}') || {}; } catch (e) { caps = {}; }
  }

  const S = {
    running: false,
    starting: false,
    paused: !!caps.paused,
    ws: null,
    source: 'mic',
    stage: 'idle',            // idle | starting | fast | model | result | stopped | error
    pct: 0,
    dispPct: 0,
    hasScore: false,
    active: false,
    level: 0,
    rms: null,
    silentStreak: 0,
    kind: null,
    models: {},
    windowCount: 0,
    realCnt: 0,
    fakeCnt: 0,
    latency: null,
    alarmLatched: false,
    stoppedNote: '',
    errorShort: '',
    overlayOpen: false,
    roll: [],
    rollLen: 0,
    recording: false,
    recChunks: [],
    recLen: 0,
    recStartedAt: 0,
    clipBusy: false,
    clips: [],
    clipsLoaded: false,
    clipAudio: null,
    clipPlayingName: '',
    archiveOpen: false,
    interval: null,           // {state,id,clip,total,elapsed,jobId,p_ai,verdict,analysis,message}
    intervalSheetOpen: false,
    version: caps.version || '1.55.0-android',
    updateAvailable: false,
  };

  // ------------------------------------------------------------------ //
  // 基础工具
  // ------------------------------------------------------------------ //
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function pad2(n) { return String(n).padStart(2, '0'); }
  function fmtClock(sec) {
    sec = Math.max(0, Math.floor(sec));
    return pad2(Math.floor(sec / 60)) + ':' + pad2(sec % 60);
  }
  function fmtDur(sec) {
    const s = Math.max(0, Number(sec) || 0);
    return s >= 10 ? s.toFixed(1) + ' 秒' : s.toFixed(2) + ' 秒';
  }
  function fmtSize(bytes) {
    const b = Number(bytes) || 0;
    if (b >= 1048576) return (b / 1048576).toFixed(2) + ' MB';
    return Math.max(1, Math.round(b / 1024)) + ' KB';
  }
  function setText(el, text) {
    if (el && el._t !== text) { el._t = text; el.textContent = text; }
  }
  let toastTimer = 0;
  function toast(text, type) {
    const el = $('toast');
    if (!el) return;
    el.textContent = text || '';
    el.className = 'n-toast on' + (type ? ' ' + type : '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = 'n-toast' + (type ? ' ' + type : ''); }, 3400);
  }
  function sourceLabel(src) { return src === 'playback' ? '系统播放声音' : '手机麦克风'; }
  function isDetecting() {
    return !!(S.interval && (S.interval.state === 'recording' || S.interval.state === 'analyzing'));
  }
  function resetNativeAlarm() {
    if (!ANDROID) return;
    try { if (window.NativeBridge.stopAlarm) window.NativeBridge.stopAlarm(); } catch (e) { /* ignore */ }
  }
  function openPage(page) {
    if (window.NativeBridge && window.NativeBridge.openPage) {
      window.NativeBridge.openPage(page);
      return;
    }
    location.href = page === 'live' ? '/live.html' : '/' + page + '.html';
  }

  // ------------------------------------------------------------------ //
  // 来源选择
  // ------------------------------------------------------------------ //
  try {
    const saved = localStorage.getItem(SRC_KEY);
    if (saved === 'mic' || saved === 'playback') S.source = saved;
  } catch (e) { /* ignore */ }
  if (caps.playbackSupported === false && S.source === 'playback') S.source = 'mic';

  function updateSourceUI() {
    document.querySelectorAll('#sourceSeg .seg-btn').forEach((b) => {
      const on = b.getAttribute('data-source') === S.source;
      b.classList.toggle('active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
      if (b.getAttribute('data-source') === 'playback' && caps.playbackSupported === false) {
        b.disabled = true;
        b.title = '系统播放内录需要 Android 10 及以上';
      }
    });
    setText($('sourceNote'), S.source === 'playback'
      ? '每次点开始只内录未来 15 秒系统播放声音（Android 10+，每次需确认内录授权）。'
      : '每次点开始只检测未来 15 秒：按下后采集 15 秒，结束自动出结果并存档。');
  }

  function setSource(src) {
    src = src === 'playback' ? 'playback' : 'mic';
    if (src === S.source) return;
    if (src === 'playback' && caps.playbackSupported === false) {
      toast('系统播放内录需要 Android 10 及以上版本', 'warn');
      return;
    }
    if (S.starting) { toast('正在启动，请稍候再切换来源', 'warn'); return; }
    const wasRunning = S.running;
    S.source = src;
    try { localStorage.setItem(SRC_KEY, src); } catch (e) { /* ignore */ }
    updateSourceUI();
    if (wasRunning) {
      stopSession('switch');
      S.stage = 'idle';
      S.stoppedNote = '';
      resetSessionForStart();
      updateAll();
      toast('已切换为：' + sourceLabel(src) + '，正在重新开始检测', '');
      setTimeout(() => { if (!S.running && !S.starting) startLive(); }, 720);
    } else {
      toast('已选择：' + sourceLabel(src), '');
    }
  }

  // ------------------------------------------------------------------ //
  // 会话状态与 WebSocket
  // ------------------------------------------------------------------ //
  function resetSessionForStart() {
    S.pct = 0; S.dispPct = 0; S.hasScore = false; S.active = false; S.level = 0; S.rms = null;
    S.silentStreak = 0; S.kind = null; S.models = {}; S.windowCount = 0; S.realCnt = 0; S.fakeCnt = 0;
    S.latency = null; S.alarmLatched = false; S.errorShort = ''; S.stoppedNote = '';
    S.paused = false;
    S.roll = []; S.rollLen = 0;
    resetIntervalOnStop();
  }

  function startLive() {
    if (S.running || S.starting) return;
    if (!ANDROID) { toast('实时检测请在安卓 APP 内使用', 'warn'); return; }
    if (S.source === 'playback' && caps.playbackSupported === false) {
      toast('系统播放内录需要 Android 10 及以上版本', 'warn');
      return;
    }
    if (S.recording) finishRecording(true, '已自动结束录制并存入档案');
    closeArchive();
    resetSessionForStart();
    S.starting = true; S.running = false; S.stage = 'starting';
    updateAll();
    let ws;
    try {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      ws = new WebSocket(proto + '//' + location.host + '/ws/mic');
      ws.binaryType = 'arraybuffer';
      S.ws = ws;
      ws.onmessage = (ev) => {
        if (S.ws !== ws) return;
        if (ev.data instanceof ArrayBuffer) {
          if (!S.starting && !S.running) return;
          pushRoll(new Float32Array(ev.data));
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
        if (S.running || S.starting) failLive('检测连接已断开，请点击「开始检测（15 秒）」重试');
      };
      ws.onopen = () => {
        if (S.ws !== ws || !S.starting) return;
        try { window.NativeBridge.prepareCapture(S.source); }
        catch (e) { failLive('无法调用原生采集：' + (e && e.message ? e.message : e)); }
      };
    } catch (e) {
      failLive('无法连接本机实时检测服务');
      return;
    }
  }

  function closeSocket() {
    const ws = S.ws;
    S.ws = null;
    if (ws) {
      ws._vtClosing = true;
      try { ws.close(); } catch (e) { /* ignore */ }
    }
  }

  function stopNativeCapture() {
    if (!ANDROID) return;
    try { window.NativeBridge.stopCapture(); } catch (e) { /* ignore */ }
  }

  function stopSession(reason) {
    if (S.recording) finishRecording(true, '已自动结束录制并存入档案');
    closeSocket();
    stopNativeCapture();
    S.starting = false; S.running = false; S.paused = false;
    S.hasScore = false; S.active = false; S.level = 0; S.kind = null; S.alarmLatched = false;
    S.silentStreak = 0;
    resetIntervalOnStop();
  }

  function stopLive(reason) {
    const was = S.running || S.starting;
    if (!was) return;
    stopSession(reason);
    if (reason === 'switch') return;
    S.pct = 0; S.dispPct = 0;
    S.stage = 'stopped';
    S.stoppedNote = S.windowCount > 0
      ? '本次复核 ' + S.windowCount + ' 窗 · 偏低 ' + S.realCnt + ' / 偏高 ' + S.fakeCnt
      : '本次未产生复核窗口，已关闭检测';
    updateAll();
  }

  function failLive(text) {
    S.errorShort = text || '实时检测出现异常';
    closeSocket();
    stopNativeCapture();
    S.starting = false; S.running = false; S.paused = false; S.stage = 'error';
    S.hasScore = false; S.pct = 0; S.dispPct = 0; S.active = false; S.level = 0; S.kind = null; S.alarmLatched = false;
    resetIntervalOnStop();
    updateAll();
    toast(S.errorShort, 'err');
  }

  function handleServiceStopped() {
    if (!S.running && !S.starting) return;
    S.starting = false; S.running = false; S.paused = false; S.hasScore = false; S.pct = 0; S.dispPct = 0;
    S.kind = null; S.active = false; S.level = 0; S.alarmLatched = false;
    S.stage = 'stopped';
    S.stoppedNote = S.windowCount > 0
      ? '本次复核 ' + S.windowCount + ' 窗 · 偏低 ' + S.realCnt + ' / 偏高 ' + S.fakeCnt
      : '实时采集已停止';
    closeSocket();
    resetIntervalOnStop(true);
    updateAll();
    toast('实时采集已停止', 'warn');
  }

  function onSocketMessage(msg) {
    if (!msg || !msg.type) return;
    switch (msg.type) {
      case 'mic_ready':
        if (S.running && (S.stage === 'starting' || S.stage === 'stopped' || S.stage === 'error')) S.stage = 'fast';
        if (S.running && S.stage === 'idle') S.stage = 'fast';
        break;
      case 'mic_fast': onFast(msg); break;
      case 'mic_kind': onKind(msg); break;
      case 'mic_window': onWindow(msg); break;
      case 'mic_paused': onPaused(msg); break;
      case 'interval_state': onIntervalState(msg); break;
      case 'interval_tick': onIntervalTick(msg); break;
      case 'mic_error':
      case 'error':
        if (msg.fatal) failLive(msg.message || '实时检测出现异常');
        else toast(msg.message || '复核模块暂有告警，实时检测继续', 'warn');
        break;
      case 'mic_stopped':
        handleServiceStopped();
        break;
      default: break;
    }
  }

  function onPaused(msg) {
    if (!S.running && !S.starting) return;
    const paused = !!msg.paused;
    S.paused = paused;
    if (paused) {
      S.stage = 'fast'; S.hasScore = false; S.pct = 0; S.dispPct = 0; S.active = false;
      S.alarmLatched = false; S.silentStreak = 0; S.kind = null;
      updateAll();
      toast('已暂停识别 · 点悬浮窗或本页「继续」恢复', 'warn');
    } else {
      S.stage = 'fast'; S.hasScore = false; S.pct = 0; S.dispPct = 0; S.silentStreak = 0;
      updateAll();
      toast('继续识别中 · 重新采集首个复核窗口', '');
    }
  }

  function onFast(msg) {
    if (!S.running && !S.starting) return;
    if (S.paused) return;
    if (S.stage === 'starting' && S.running) S.stage = 'fast';
    S.active = !!msg.active;
    if (msg.rms_db != null && isFinite(Number(msg.rms_db))) {
      S.rms = Number(msg.rms_db);
      S.level = clamp((S.rms + 58) / 46, 0, 1);
    } else {
      S.level = msg.active ? clamp(S.pct / 100, 0.18, 1) : 0.04;
    }
    if (msg.active) S.silentStreak = 0; else S.silentStreak += 1;
    if (!msg.active && S.kind) S.kind = null;

    if (S.stage !== 'model') {
      S.pct = 0; S.hasScore = false;
      if (S.running) S.stage = 'fast';
    } else if (!msg.active && S.silentStreak >= 8) {
      S.stage = 'fast'; S.pct = 0; S.hasScore = false; S.kind = null; S.alarmLatched = false;
    }
    updateAll();
  }

  function onKind(msg) {
    if (!S.running) return;
    if (msg.active && (msg.kind === 'singing' || msg.kind === 'speech')) {
      S.kind = { kind: msg.kind, label: msg.label, confidence: msg.confidence, score: msg.score };
    } else {
      S.kind = null;
    }
    updateKindUI();
  }

  function onWindow(msg) {
    if (!S.running || S.paused) return;
    const p = clamp(Number(msg.p_ai) || 0, 0, 100);
    S.stage = 'model'; S.hasScore = true; S.pct = p; S.silentStreak = 0;
    if (msg.latency_ms != null) S.latency = Number(msg.latency_ms);
    if (msg.models && typeof msg.models === 'object') {
      if (msg.models.aasist4 != null) S.models.aasist4 = Number(msg.models.aasist4);
      if (msg.models.spectra != null) S.models.spectra = Number(msg.models.spectra);
    }
    if (msg.kind && msg.kind.active && (msg.kind.kind === 'singing' || msg.kind.kind === 'speech')) {
      S.kind = { kind: msg.kind.kind, label: msg.kind.label, confidence: msg.kind.confidence, score: msg.kind.score };
    }
    S.windowCount += 1;
    if (p >= 50) S.fakeCnt += 1; else S.realCnt += 1;
    updateAll();
  }

  // ------------------------------------------------------------------ //
  // 顶部与主卡片渲染
  // ------------------------------------------------------------------ //
  const heroCard = $('heroCard');
  const heroCache = {};
  function tierFor(pct, live) {
    if (!live) return 'idle';
    if (pct >= ALARM_CRIT) return 'critical';
    if (pct >= ALARM_ON) return 'alarm';
    if (S.alarmLatched) return 'alarm';
    if (pct >= 50) return 'warn';
    return 'normal';
  }

  function heroTextState() {
    if (S.stage === 'error') return { eyebrow: '检测异常 · ERROR', verdict: S.errorShort || '检测出现异常', live: false };
    if (S.stage === 'stopped') return { eyebrow: '已停止 · STOPPED', verdict: S.stoppedNote || '已结束本次检测', live: false };
    if (S.stage === 'result' && S.hasScore) {
      const rp = S.dispPct;
      let rv;
      if (rp >= ALARM_CRIT) rv = '高度可疑 · 建议人工复核';
      else if (rp >= ALARM_ON) rv = '可疑偏高 · 本次 15 秒检测触发报警';
      else if (rp >= 50) rv = '略有可疑 · 可再测一次确认';
      else rv = '倾向真人真唱';
      return { eyebrow: '本次检测结果 · 15 秒', verdict: rv, live: true };
    }
    if (S.starting || S.stage === 'starting') {
      return { eyebrow: '正在启动 · CONNECTING', verdict: '正在连接本机采集，请稍候…', live: false };
    }
    if (!S.running) return { eyebrow: '等待开始 · STANDBY', verdict: '点击下方按钮，只检测未来 15 秒', live: false };
    if (S.paused) {
      return {
        eyebrow: '已暂停识别 · PAUSED',
        verdict: '点「继续实时检测」或悬浮窗「继续」恢复识别',
        live: false,
      };
    }
    if (S.interval && (S.interval.state === 'recording' || S.interval.state === 'analyzing')) {
      if (S.interval.state === 'analyzing') {
        return { eyebrow: '15 秒检测 · 分析中', verdict: '正在分析这 15 秒录音，马上出结果…', live: false };
      }
      const total = Number(S.interval.total) || 15;
      const elapsed = clamp(Number(S.interval.elapsed) || 0, 0, total);
      const remain = Math.max(0, total - elapsed);
      const secText = Math.ceil(remain).toFixed(0);
      if (!S.hasScore) {
        return { eyebrow: '检测中 · 还剩 ' + secText + ' 秒', verdict: '只分析按下后的 15 秒 · 等待首个复核窗口', live: false };
      }
      const dp = S.dispPct;
      let dv;
      if (dp >= ALARM_CRIT) dv = '高度可疑 · 建议人工复核';
      else if (dp >= ALARM_ON || S.alarmLatched) dv = '可疑偏高 · 15 秒窗口内实时值';
      else if (dp >= 50) dv = '略有可疑 · 继续观察';
      else dv = '倾向真人真唱';
      return { eyebrow: '检测中 · 还剩 ' + secText + ' 秒', verdict: dv, live: true };
    }
    if (!S.hasScore || S.stage !== 'model') {
      return {
        eyebrow: '15 秒检测中 · LISTENING',
        verdict: S.active ? '已捕获人声，端侧双模型复核中…' : '环境过静 · 等待声音',
        live: false,
      };
    }
    const p = S.dispPct;
    let verdict;
    if (p >= ALARM_CRIT) verdict = '高度可疑 · 建议人工复核';
    else if (p >= ALARM_ON || S.alarmLatched) verdict = '可疑偏高 · 注意连续窗口';
    else if (p >= 50) verdict = '略有可疑 · 继续观察';
    else verdict = '倾向真人真唱';
    return { eyebrow: '实时检测中 · LIVE', verdict, live: true };
  }

  function renderHero() {
    const tierInfo = heroTextState();
    const live = tierInfo.live;
    if (live) {
      if (S.pct >= ALARM_ON) S.alarmLatched = true;
      else if (S.pct < ALARM_OFF) S.alarmLatched = false;
    }
    const tier = live ? tierFor(S.dispPct, true) : ((S.running || S.starting) ? 'listening' : 'idle');
    if (heroCache.tier !== tier) {
      heroCache.tier = tier;
      heroCard.setAttribute('data-tier', tier);
    }
    // 报警时整个 APP 界面进入红色故障风，不只是主卡片。
    const pageAlarm = live && (tier === 'alarm' || tier === 'critical');
    if (heroCache.pageAlarm !== pageAlarm) {
      heroCache.pageAlarm = pageAlarm;
      document.body.classList.toggle('alarm', pageAlarm);
    }
    setText($('heroEyebrow'), tierInfo.eyebrow);
    setText($('heroVerdict'), tierInfo.verdict);

    const scoreText = live ? String(Math.round(clamp(S.dispPct, 0, 100))) : '--';
    setText($('scoreNum'), scoreText);
    setText($('scorePct'), live ? '%' : '');
    setText($('latencyTxt'), S.latency != null
      ? '端侧复核约 ' + (S.latency / 1000).toFixed(2) + ' 秒'
      : '端侧双模型融合');
    setText($('windowTxt'), S.windowCount + ' 窗');
    const fillPct = live ? clamp(S.dispPct, 0, 100) : 0;
    const fillW = fillPct.toFixed(1) + '%';
    if (heroCache.fillW !== fillW) {
      heroCache.fillW = fillW;
      $('meterFill').style.width = fillW;
    }
    const chip = $('kindChip');
    const kindLabel = S.kind ? (S.kind.kind === 'singing' ? '唱歌' : '说话') : '';
    if (kindLabel) {
      chip.hidden = false;
      setText(chip, kindLabel);
    } else {
      chip.hidden = true;
    }
    updateKindUI();
  }

  function updateKindUI() {
    if (S.kind) {
      const label = S.kind.kind === 'singing' ? '唱歌' : '说话';
      setText($('kindValue'), label);
      const conf = S.kind.confidence != null ? Math.round(Number(S.kind.confidence) * (Number(S.kind.confidence) <= 1 ? 100 : 1)) : null;
      setText($('kindSub'), conf != null ? '声型判定 · 置信度 ' + conf + '%' : '声型判定已识别');
    } else {
      setText($('kindValue'), S.running ? '识别中' : '待识别');
      setText($('kindSub'), S.running ? '唱歌 / 说话 自动判别' : '开始检测后自动判别');
    }
    setText($('realCnt'), String(S.realCnt));
    setText($('fakeCnt'), String(S.fakeCnt));
    setText($('countSub'), S.windowCount > 0 ? '已复核 ' + S.windowCount + ' 个窗口' : '等待首个复核窗口');
  }

  // ------------------------------------------------------------------ //
  // 按钮与整体刷新
  // ------------------------------------------------------------------ //
  function updateButtons() {
    const btn = $('btnLive');
    if (btn) {
      btn.classList.toggle('starting', S.starting);
      btn.classList.toggle('running', S.running && !S.paused);
      btn.classList.toggle('paused', S.running && S.paused);
      btn.disabled = S.starting;
      setText($('btnLiveTxt'), S.starting ? '正在启动…'
        : (S.running ? (S.paused ? '继续识别' : '停止检测')
          : (S.stage === 'result' ? '重新检测（15 秒）' : '开始检测（15 秒）')));
    }
    const overlayBtn = $('btnOverlay');
    if (overlayBtn) overlayBtn.classList.toggle('active', S.running);
    const intervalBtn = $('btnInterval');
    if (intervalBtn) {
      const busy = !!(S.interval && (S.interval.state === 'recording' || S.interval.state === 'analyzing'));
      // 不再用 disabled：未开始检测/暂停时也能点，点了会给出明确提示（旧版禁用后点了完全没反应）
      intervalBtn.disabled = false;
      intervalBtn.classList.toggle('locked', !S.running || S.starting || S.paused);
      intervalBtn.classList.toggle('busy', busy);
      intervalBtn.classList.toggle('paused', S.running && S.paused);
    }
    updateRecUI();
  }

  function updateAll() {
    updateButtons();
    renderHero();
  }

  // ------------------------------------------------------------------ //
  // 音波背景动画 + 数值平滑
  // ------------------------------------------------------------------ //
  let lastFrame = performance.now();
  function drawWaves(now) {
    const t = now / 1000;
    const tier = heroCache.tier || 'idle';
    const live = S.running && S.hasScore && S.stage === 'model';
    const level = S.running ? S.level : 0.08;
    const paths = [$('wave1'), $('wave2'), $('wave3')];
    const glitch = tier === 'critical' || tier === 'alarm';
    for (let li = 0; li < paths.length; li++) {
      const path = paths[li];
      if (!path) continue;
      const baseY = 62 + li * 22;
      const amp = (live ? 6 + level * 26 : 4 + Math.sin(t * 0.7 + li) * 2) * (1 + li * 0.18);
      const speed = 0.85 + li * 0.33;
      let d = '';
      const N = 36;
      for (let i = 0; i <= N; i++) {
        const x = (i / N) * 360;
        const env = 0.38 + 0.62 * Math.sin((i / N) * Math.PI);
        let y = baseY + Math.sin((i / N) * 4.2 + t * speed + li * 1.4) * amp * env;
        if (glitch) y += Math.sin((i / N) * 19 + t * 11 + li) * amp * 0.28 * env;
        d += (i === 0 ? 'M' : 'L') + x.toFixed(1) + ' ' + y.toFixed(1) + ' ';
      }
      path.setAttribute('d', d);
    }
  }

  function tick(now) {
    const dt = Math.min(0.05, Math.max(0.004, (now - lastFrame) / 1000));
    lastFrame = now;
    const target = S.hasScore && !S.paused && (S.running || S.stage === 'result') ? S.pct : 0;
    const ease = Math.min(1, dt * 5.5);
    S.dispPct += (target - S.dispPct) * ease;
    if (Math.abs(target - S.dispPct) < 0.05) S.dispPct = target;
    renderHero();
    drawWaves(now);
    requestAnimationFrame(tick);
  }

  // ------------------------------------------------------------------ //
  // 最近 3 分钟滚动缓存 / 录制 / WAV 编码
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
    if (S.recording) {
      const remain = ROLL_MAX - S.recLen;
      if (remain > 0) {
        const piece = arr.length > remain ? arr.subarray(0, remain).slice() : arr.slice();
        S.recChunks.push(piece);
        S.recLen += piece.length;
      }
      if (S.recLen >= ROLL_MAX) finishRecording(true, '已达到 3 分钟上限，自动结束录制并存入档案');
    }
    updateRecUI();
  }

  function encodeWavChunks(chunks, total) {
    if (!chunks || !chunks.length || !total) return null;
    const n = Math.min(total, ROLL_MAX);
    const buf = new ArrayBuffer(44 + n * 2);
    const v = new DataView(buf);
    const wstr = (off, s) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)); };
    wstr(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); wstr(8, 'WAVE');
    wstr(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, SR, true); v.setUint32(28, SR * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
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

  function clipStampName(prefix) {
    const d = new Date();
    return prefix + '_' + d.getFullYear() + pad2(d.getMonth() + 1) + pad2(d.getDate()) + '_'
      + pad2(d.getHours()) + pad2(d.getMinutes()) + pad2(d.getSeconds()) + '.wav';
  }

  async function uploadClip(wav, prefix, okMsg) {
    const fd = new FormData();
    fd.append('file', wav, clipStampName(prefix));
    try {
      const r = await fetch('/api/float/clips', { method: 'POST', body: fd });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.detail || ('HTTP ' + r.status));
      toast(okMsg, '');
      await loadClips(true);
      updateRecUI();
      return true;
    } catch (e) {
      toast('保存失败：' + (e.message || e), 'err');
      return false;
    }
  }

  function startRecording() {
    if (S.recording) return;
    if (!S.running || S.starting) { toast('请先开始检测，再开始录制', 'warn'); return; }
    S.recording = true; S.recChunks = []; S.recLen = 0; S.recStartedAt = performance.now();
    updateRecUI();
    toast('开始录制 · 再点一次「停止」结束并存入档案', '');
  }

  function finishRecording(auto, note) {
    if (!S.recording) return;
    const chunks = S.recChunks, len = S.recLen;
    S.recording = false; S.recChunks = []; S.recLen = 0;
    updateRecUI();
    const sec = len / SR;
    if (sec < 0.35) {
      if (!auto) toast('录制时间太短，未保存', 'warn');
      return;
    }
    const wav = encodeWavChunks(chunks, len);
    if (!wav) { toast('录制编码失败，未保存', 'err'); return; }
    uploadClip(wav, '声鉴录制', note || ('已结束录制并存入档案（' + sec.toFixed(1) + ' 秒）'));
  }

  async function saveRollClip() {
    if (S.clipBusy) return;
    const sec = S.rollLen / SR;
    if (sec < 0.35) { toast('还没有捕获到声音，先开始检测', 'warn'); return; }
    const wav = encodeWavChunks(S.roll, S.rollLen);
    if (!wav) { toast('当前缓存为空', 'warn'); return; }
    S.clipBusy = true;
    updateRecUI(); updateArchiveBuffer();
    try {
      await uploadClip(wav, '声鉴录音', '已保存最近 ' + sec.toFixed(1) + ' 秒音频');
    } finally {
      S.clipBusy = false;
      updateRecUI(); updateArchiveBuffer();
    }
  }

  function updateRecUI() {
    const recBtn = $('btnRec');
    const saveBtn = $('btnSaveRoll');
    const archiveSave = $('archiveSave');
    const sec = S.rollLen / SR;
    if (recBtn) {
      recBtn.classList.toggle('recording', S.recording);
      recBtn.disabled = !S.recording && (!S.running || S.starting || S.paused);
      setText($('recText'), S.recording ? '停止 ' + fmtClock((performance.now() - S.recStartedAt) / 1000) : '录制');
    }
    if (saveBtn) saveBtn.disabled = S.clipBusy || sec < 0.35;
    if (archiveSave) {
      archiveSave.disabled = S.clipBusy || sec < 0.35;
      archiveSave.classList.toggle('saving', S.clipBusy);
    }
    updateArchiveBuffer();
  }

  function updateArchiveBuffer() {
    const sec = S.rollLen / SR;
    setText($('archiveBuffer'), '已缓存 ' + sec.toFixed(1) + ' 秒 / ' + ROLL_MAX_SEC + ' 秒'
      + (S.running ? ' · 检测中持续滚动' : (sec >= 0.35 ? ' · 可保存' : ' · 等待开始检测')));
  }

  // ------------------------------------------------------------------ //
  // 录音档案
  // ------------------------------------------------------------------ //
  function updateArchiveBadge() {
    const badge = $('archiveBadge');
    if (!badge) return;
    badge.textContent = String(S.clips.length);
    badge.classList.toggle('hidden', S.clips.length === 0);
  }

  async function loadClips(silent) {
    try {
      const r = await fetch('/api/float/clips', { cache: 'no-store' });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
      S.clips = Array.isArray(d.clips) ? d.clips : [];
      S.clipsLoaded = true;
      updateArchiveBadge();
      renderClipList();
    } catch (e) {
      if (!silent) toast('读取录音档案失败：' + (e.message || e), 'err');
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
      a.onerror = () => { if (S.clipAudio === a) { S.clipAudio = null; S.clipPlayingName = ''; renderClipList(); } toast('试听失败：无法读取该录音', 'err'); };
      a.play().catch(() => { if (S.clipAudio === a) { S.clipAudio = null; S.clipPlayingName = ''; renderClipList(); } toast('未能播放该录音', 'warn'); });
    } catch (e) {
      S.clipAudio = null; S.clipPlayingName = ''; renderClipList();
      toast('试听失败', 'err');
    }
  }

  function renderClipList() {
    const box = $('archiveList');
    if (!box) return;
    box.innerHTML = '';
    if (!S.clips.length) {
      const em = document.createElement('div');
      em.className = 'empty-note';
      em.textContent = '还没有保存的音频。开始检测后点「录制」或「存前 3 分」，保存的录音会出现在这里。';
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
      sub.textContent = fmtDur(c.duration_s) + ' · ' + fmtSize(c.size) + ' · ' + (c.created_at || '');
      meta.appendChild(nm);
      if (c.kind === 'interval' && c.interval_pct != null && isFinite(Number(c.interval_pct))) {
        const chip = document.createElement('div');
        const pct = Number(c.interval_pct);
        chip.className = 'clip-interval-chip' + (pct >= ALARM_ON ? ' alarm' : '');
        chip.textContent = '15秒检测 ' + pct.toFixed(1) + '%' + (c.verdict ? ' · ' + String(c.verdict).split(' · ')[0] : '');
        meta.appendChild(chip);
      }
      meta.appendChild(sub);
      const btns = document.createElement('div'); btns.className = 'clip-btns';
      const bPlay = document.createElement('button');
      const playing = S.clipPlayingName === c.name;
      bPlay.type = 'button'; bPlay.className = 'clip-btn' + (playing ? ' playing' : '');
      bPlay.textContent = playing ? '■ 停止' : '▶ 试听';
      bPlay.addEventListener('click', () => toggleClipPlay(c));
      const bGo = document.createElement('button');
      bGo.type = 'button'; bGo.className = 'clip-btn go'; bGo.textContent = '音频鉴定';
      bGo.addEventListener('click', () => {
        stopClipAudio();
        if (window.NativeBridge && window.NativeBridge.openAnalyze) {
          closeArchive();
          window.NativeBridge.openAnalyze(c.name);
        } else toast('音频鉴定请在安卓 APP 内使用', 'warn');
      });
      btns.appendChild(bPlay); btns.appendChild(bGo);
      row.appendChild(ico); row.appendChild(meta); row.appendChild(btns);
      box.appendChild(row);
    });
  }

  function openArchive() {
    if (S.archiveOpen) return;
    S.archiveOpen = true;
    showMask($('archiveMask'));
    updateArchiveBuffer();
    renderClipList();
    loadClips(false);
  }
  function closeArchive() {
    if (!S.archiveOpen) return;
    S.archiveOpen = false;
    stopClipAudio();
    hideMask($('archiveMask'));
  }

  // ------------------------------------------------------------------ //
  // 区间测假：录制接下来的 15 秒 → 转圈分析 → 显示可疑度并入档案
  // ------------------------------------------------------------------ //
  function escHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));
  }

  function resetIntervalOnStop(silent) {
    S.interval = null;
    if (S.intervalSheetOpen) {
      S.intervalSheetOpen = false;
      hideMask($('intervalMask'));
    }
    if (!silent) updateButtons();
  }

  function openIntervalSheet() {
    S.intervalSheetOpen = true;
    showMask($('intervalMask'));
    renderIntervalSheet();
  }

  function closeIntervalSheet() {
    const iv = S.interval;
    if (iv && (iv.state === 'done' || iv.state === 'error' || iv.state === 'cancelled')) resetNativeAlarm();
    if (iv && iv.state === 'recording') {
      if (window.NativeBridge && window.NativeBridge.cancelInterval) {
        try { window.NativeBridge.cancelInterval(); } catch (e) { /* ignore */ }
      }
      S.interval = null;
    }
    S.intervalSheetOpen = false;
    hideMask($('intervalMask'));
    if (iv && (iv.state === 'done' || iv.state === 'error' || iv.state === 'cancelled')) S.interval = null;
    updateButtons();
  }

  function intervalStateTitle(state) {
    if (state === 'recording') return '15 秒检测 · 检测中';
    if (state === 'analyzing') return '15 秒检测 · 分析中';
    if (state === 'done') return '15 秒检测 · 结果';
    return '15 秒检测';
  }

  function intervalVerdict(pct, fallback) {
    if (fallback) return fallback;
    if (pct >= 80) return '高度可疑';
    if (pct >= 70) return '可疑偏高';
    if (pct >= 50) return '需要留意';
    if (pct >= 30) return '可疑度偏低';
    return '暂未见异常';
  }

  function renderIntervalSheet() {
    const iv = S.interval;
    const body = $('intervalBody');
    if (!body) return;
    const title = $('intervalTitle');
    const state = iv ? iv.state : 'recording';
    if (title) setText(title, intervalStateTitle(state));
    if (!iv) {
      body.innerHTML = '<div class="iv-empty">准备就绪</div>';
      return;
    }
    const clip = escHtml(iv.clip || '');
    if (iv.state === 'recording') {
      const total = Number(iv.total) || 15;
      const elapsed = clamp(Number(iv.elapsed) || 0, 0, total);
      const remain = Math.max(0, total - elapsed);
      const p = clamp(elapsed / total * 100, 0, 100);
      body.innerHTML =
        '<div class="iv-rec">' +
          '<div class="iv-ring" style="--p:' + p.toFixed(1) + '%">' +
            '<div class="iv-ring-in"><b>' + remain.toFixed(1) + '</b><span>秒</span></div>' +
          '</div>' +
          '<div class="iv-rec-title">正在检测未来 15 秒…</div>' +
          '<div class="iv-rec-sub">只分析按下后的这 15 秒。期间页面与悬浮窗显示实时可疑度，结束后自动转圈分析并存档。</div>' +
          '<div class="iv-bar"><i style="width:' + p.toFixed(1) + '%"></i></div>' +
          '<div class="iv-clip">将保存为：' + clip + '</div>' +
          '<button class="btn iv-primary ghost" type="button" data-act="cancel">取消检测</button>' +
        '</div>';
      return;
    }
    if (iv.state === 'analyzing') {
      const an = iv.analysis || {};
      const prog = clamp(Number(an.progress) || 0, 0, 100);
      const stage = escHtml(an.stage || '正在读取 15 秒录音…');
      body.innerHTML =
        '<div class="iv-analyzing">' +
          '<div class="iv-spinner" aria-label="分析中"><i></i></div>' +
          '<div class="iv-rec-title">正在分析这段 15 秒录音…</div>' +
          '<div class="iv-rec-sub" id="ivStage">' + stage + '</div>' +
          '<div class="iv-bar"><i style="width:' + prog.toFixed(1) + '%"></i></div>' +
          '<div class="iv-clip">录音已保存到档案：' + clip + '</div>' +
        '</div>';
      return;
    }
    if (iv.state === 'done') {
      const pct = clamp(Number(iv.p_ai) || 0, 0, 100);
      const tier = pct >= ALARM_CRIT ? 'critical' : (pct >= ALARM_ON ? 'alarm' : (pct >= 50 ? 'warn' : 'normal'));
      const verdict = escHtml(intervalVerdict(pct, iv.verdict));
      const canRetry = !S.starting && !isDetecting();
      body.innerHTML =
        '<div class="iv-result" data-tier="' + tier + '">' +
          '<div class="iv-result-top">' +
            '<div class="iv-score"><b>' + pct.toFixed(1) + '</b><span>%</span></div>' +
            '<div class="iv-result-meta"><div class="iv-verdict">' + verdict + '</div>' +
              '<div class="iv-sub">这 15 秒的 AI 倾向可疑度</div>' +
              '<div class="iv-sub">最多抽取 5 个 4 秒窗口 · 端侧模型分析</div></div>' +
          '</div>' +
          '<div class="iv-bar ' + tier + '"><i style="width:' + pct.toFixed(1) + '%"></i></div>' +
          '<div class="iv-saved">已自动存入录音档案 · ' + clip + '</div>' +
          '<div class="iv-actions">' +
            '<button class="btn iv-primary" type="button" data-act="retry"' + (canRetry ? '' : ' disabled') + '>' +
              (canRetry ? '再测一次（15 秒）' : '再测一次（15 秒）') + '</button>' +
            '<button class="btn iv-secondary" type="button" data-act="report">查看完整报告</button>' +
            '<button class="btn iv-secondary" type="button" data-act="close">完成</button>' +
          '</div>' +
        '</div>';
      return;
    }
    const msg = escHtml(iv.message || (iv.state === 'cancelled' ? '检测已取消' : '分析失败，请重试'));
    body.innerHTML =
      '<div class="iv-error">' +
        '<div class="iv-error-ico">!</div>' +
        '<div class="iv-rec-title">' + (iv.state === 'cancelled' ? '已取消' : '没有完成分析') + '</div>' +
        '<div class="iv-rec-sub">' + msg + '</div>' +
        '<button class="btn iv-secondary" type="button" data-act="close">关闭</button>' +
      '</div>';
  }

  /**
   * 开始一次 15 秒检测（主按钮 / 结果页「再测一次」共用）。
   * - 已有可用连接且来源为麦克风：直接让原生服务在同一连接上开启新的 15 秒窗口；
   * - 其余情况（首次 / 内录需重新授权 / 连接已断）：关旧连接与旧服务，稍后走完整 startLive 流程。
   */
  function requestNewDetection() {
    if (!ANDROID) { toast('检测请在安卓 APP 内使用', 'warn'); return; }
    if (S.starting) return;
    if (S.running) { toast('正在进行检测，请等待完成或先停止', 'warn'); return; }
    if (S.paused) { toast('请先在悬浮窗点「继续」恢复识别', 'warn'); return; }
    if (isDetecting()) { toast('正在进行检测，请等待完成', 'warn'); return; }
    if (S.recording) finishRecording(true, '已自动结束录制并存入档案');
    closeArchive();
    if (S.source !== 'playback' && S.ws && S.ws.readyState === 1 && window.NativeBridge.startDetection) {
      let res = null;
      try { res = JSON.parse(window.NativeBridge.startDetection() || '{}'); } catch (e) { res = null; }
      if (res && res.ok) {
        resetSessionForStart();
        S.starting = true; S.running = true; S.stage = 'starting';
        updateAll();
        return;
      }
      if (res && res.detail && !res.need_auth) { toast(res.detail, 'warn'); return; }
      // need_auth（内录授权已失效）→ 落到下面的完整重启流程，重新弹出系统内录授权
    }
    if (S.ws) {
      stopSession('restart');
      S.stage = 'idle'; S.stoppedNote = ''; S.errorShort = '';
      resetSessionForStart();
      updateAll();
      setTimeout(() => { if (!S.running && !S.starting) startLive(); }, 480);
    } else {
      startLive();
    }
  }

  function finishDetectionResult(iv) {
    const pct = clamp(Number(iv.p_ai) || 0, 0, 100);
    S.starting = false; S.running = false; S.paused = false;
    S.stage = 'result'; S.hasScore = true; S.pct = pct; S.dispPct = pct;
    S.alarmLatched = pct >= ALARM_ON; S.active = false; S.level = 0; S.silentStreak = 0;
    S.stoppedNote = '本次 15 秒检测：' + pct.toFixed(1) + '%';
    updateAll();
  }

  function applyIntervalDone(iv, d) {
    iv.state = 'done';
    iv.p_ai = clamp(Number(d.p_ai) || 0, 0, 100);
    iv.verdict = d.verdict || '';
    iv.analysis = d;
    if (S.interval !== iv) return;
    finishDetectionResult(iv);
    if (S.intervalSheetOpen) renderIntervalSheet();
    updateButtons();
    loadClips(true);
    const pct = iv.p_ai;
    toast('检测完成：' + pct.toFixed(1) + '% · ' + intervalVerdict(pct, iv.verdict), pct >= ALARM_ON ? 'err' : '');
  }

  function onIntervalState(msg) {
    const state = msg.state;
    const id = msg.id || '';
    if (state === 'recording') {
      if (!S.interval || S.interval.id !== id) {
        S.interval = { state: 'recording', id: id, clip: msg.clip || '', total: Number(msg.total_s) || 15, elapsed: 0, message: '' };
      } else {
        S.interval.state = 'recording';
        S.interval.clip = msg.clip || S.interval.clip;
        S.interval.total = Number(msg.total_s) || S.interval.total;
      }
      // 检测窗口已开始：即使之前在等待原生启动（starting），或这次是从悬浮窗发起的，都同步为检测中
      if (S.starting || !S.running) { S.starting = false; S.running = true; S.stage = 'fast'; }
      openIntervalSheet();
      updateAll();
      return;
    }
    if (!S.interval || (id && S.interval.id && S.interval.id !== id)) {
      // A foreign interval event (e.g. after page reload): still show result once done.
      if (state === 'done') {
        S.interval = { state: 'done', id: id, clip: msg.clip || '', p_ai: Number(msg.p_ai) || 0, verdict: msg.verdict || '', analysis: null };
        finishDetectionResult(S.interval);
        openIntervalSheet(); updateButtons(); loadClips(true);
      } else if (state === 'recording') {
        S.interval = { state: 'recording', id: id, clip: msg.clip || '', total: Number(msg.total_s) || 15, elapsed: 0, message: '' };
        if (S.starting || !S.running) { S.starting = false; S.running = true; S.stage = 'fast'; }
        openIntervalSheet(); updateAll();
      } else if (state === 'cancelled') {
        // 在 APP 弹层里点「取消检测」后 S.interval 已被清空，这里仍要把状态收回
        if (S.starting || S.running) {
          S.starting = false; S.running = false; S.paused = false;
          if (S.stage !== 'result') { S.stage = 'stopped'; S.stoppedNote = msg.message || '已取消本次检测'; }
          updateAll();
        }
        toast(msg.message || '已取消本次检测', 'warn');
      }
      return;
    }
    if (state === 'cancelled') {
      S.interval.state = 'cancelled';
      S.interval.message = msg.message || '检测已取消';
      if (S.intervalSheetOpen) renderIntervalSheet();
      S.starting = false; S.running = false; S.paused = false;
      if (S.stage !== 'result') { S.stage = 'stopped'; S.stoppedNote = S.interval.message; }
      updateAll();
      toast(S.interval.message, 'warn');
    } else if (state === 'analyzing') {
      // 结果事件可能先于 analyzing 到达（模型已就绪时分析很快），不要回退已完成状态。
      if (S.interval.state === 'done' || S.interval.state === 'error') return;
      S.interval.state = 'analyzing';
      if (S.starting || !S.running) { S.starting = false; S.running = true; S.stage = 'fast'; }
      S.interval.jobId = msg.job_id || '';
      S.interval.clip = msg.clip || S.interval.clip;
      if (S.intervalSheetOpen) renderIntervalSheet();
      updateButtons();
      pollIntervalJob();
    } else if (state === 'done') {
      applyIntervalDone(S.interval, msg);
    } else if (state === 'error') {
      S.interval.state = 'error';
      S.interval.message = msg.message || '分析失败，请重试';
      S.starting = false; S.running = false; S.paused = false;
      S.stage = 'error'; S.errorShort = S.interval.message;
      if (S.intervalSheetOpen) renderIntervalSheet();
      updateAll();
      toast(S.interval.message, 'err');
    }
  }

  function onIntervalTick(msg) {
    const iv = S.interval;
    if (!iv || iv.id !== msg.id || iv.state !== 'recording') return;
    iv.elapsed = Number(msg.elapsed_s) || 0;
    if (msg.total_s) iv.total = Number(msg.total_s) || iv.total;
    if (S.intervalSheetOpen) renderIntervalSheet();
  }

  let intervalPollTimer = 0;
  async function pollIntervalJob() {
    clearTimeout(intervalPollTimer);
    const iv = S.interval;
    if (!iv || iv.state !== 'analyzing' || !iv.jobId) return;
    try {
      const r = await fetch('/api/analysis/status?id=' + encodeURIComponent(iv.jobId), { cache: 'no-store' });
      const d = await r.json().catch(() => ({}));
      if (S.interval !== iv || iv.state !== 'analyzing') return;
      if (d && d.state === 'done') { applyIntervalDone(iv, d); return; }
      if (d && d.state === 'error') {
        iv.state = 'error'; iv.message = d.detail || d.stage || '分析失败';
        S.starting = false; S.running = false; S.paused = false;
        S.stage = 'error'; S.errorShort = iv.message;
        if (S.intervalSheetOpen) renderIntervalSheet();
        updateAll();
        toast(iv.message, 'err');
        return;
      }
      if (d && (d.stage || d.progress != null)) {
        iv.analysis = d;
        if (S.intervalSheetOpen) renderIntervalSheet();
      }
    } catch (e) { /* transient; keep polling */ }
    if (S.interval === iv && iv.state === 'analyzing') {
      intervalPollTimer = setTimeout(pollIntervalJob, 450);
    }
  }

  function resumeLive() {
    if (!S.running || !S.paused) return;
    S.paused = false; S.stage = 'fast'; S.hasScore = false; S.pct = 0; S.dispPct = 0; S.silentStreak = 0;
    S.alarmLatched = false; S.errorShort = '';
    updateAll();
    toast('继续识别中 · 重新采集首个复核窗口', '');
    try { if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify({ type: 'resume' })); } catch (e) { /* ignore */ }
    try { if (window.NativeBridge && window.NativeBridge.setPaused) window.NativeBridge.setPaused(false); } catch (e) { /* ignore */ }
  }

  // ------------------------------------------------------------------ //
  // 版本与更新提示
  // ------------------------------------------------------------------ //
  function setVerText(text) { setText($('verText'), text); }
  function refreshVersion() {
    const v = String(S.version || '1.55.0-android').replace(/-android$/, '');
    setVerText('v' + v);
    const dot = $('verDot');
    if (dot) dot.classList.toggle('hidden', !S.updateAvailable);
  }
  async function loadHealth() {
    try {
      const r = await fetch('/api/health', { cache: 'no-store' });
      const d = await r.json();
      if (d && d.version) { S.version = d.version; refreshVersion(); }
      if (d && typeof d.playbackSupported !== 'undefined') caps.playbackSupported = d.playbackSupported;
    } catch (e) { /* ignore */ }
  }
  async function loadUpdate() {
    try {
      const r = await fetch('/api/update/status', { cache: 'no-store' });
      const d = await r.json();
      const st = d && d.state;
      S.updateAvailable = st === 'available' || st === 'ready';
      refreshVersion();
    } catch (e) { /* ignore */ }
  }

  // ------------------------------------------------------------------ //
  // 原生桥回调
  // ------------------------------------------------------------------ //
  window.__vtCaptureReady = function (ok, msg) {
    if (!S.starting && !S.running) return;
    if (ok) {
      S.starting = false; S.running = true;
      if (S.stage === 'starting' || S.stage === 'idle' || S.stage === 'stopped' || S.stage === 'error') S.stage = 'fast';
      updateAll();
      toast(msg || ('已开始检测 · 只测未来 15 秒 · ' + sourceLabel(S.source)), '');
      // 默认行为：开始实时检测后自动打开悬浮窗（可在开始按钮下方的开关里关闭）
      if (autoOverlayOn()) {
        setTimeout(() => {
          if (!S.running || S.starting) return;
          try {
            if (window.NativeBridge && window.NativeBridge.launchOverlay) window.NativeBridge.launchOverlay();
          } catch (e) { /* ignore */ }
        }, 420);
      }
    } else {
      failLive(msg || '无法启动采集');
    }
  };
  window.__vtCaptureStopped = function () { /* 由 stopLive / mic_stopped 更新界面 */ };
  window.__vtOverlayReady = function (ok, msg) {
    if (ok) { S.overlayOpen = true; caps.overlayPermission = true; }
    toast(msg || (ok ? '悬浮窗已开启' : '无法开启悬浮窗'), ok ? '' : 'warn');
  };
  window.__vtModelsChanged = function (ok, msg) { if (msg) toast(msg, ok ? '' : 'warn'); };

  // ------------------------------------------------------------------ //
  // 事件绑定
  // ------------------------------------------------------------------ //
  $('btnLive').addEventListener('click', () => {
    if (S.starting) return;
    if (S.running && S.paused) { resumeLive(); return; }
    if (S.running) { stopLive('user'); toast('已停止检测', ''); return; }
    requestNewDetection();
  });
  const btnIv = $('btnInterval');
  if (btnIv) btnIv.addEventListener('click', requestNewDetection);
  $('intervalClose').addEventListener('click', closeIntervalSheet);
  $('intervalMask').addEventListener('click', (e) => { if (e.target === $('intervalMask')) closeIntervalSheet(); });
  $('intervalBody').addEventListener('click', (e) => {
    const btn = e.target && e.target.closest ? e.target.closest('[data-act]') : null;
    if (!btn) return;
    const act = btn.getAttribute('data-act');
    const iv = S.interval;
    if (act === 'cancel') { closeIntervalSheet(); }
    else if (act === 'retry') { closeIntervalSheet(); S.interval = null; resetNativeAlarm(); requestNewDetection(); }
    else if (act === 'report') {
      resetNativeAlarm();
      const clip = iv && iv.clip;
      if (clip && window.NativeBridge && window.NativeBridge.openAnalyze) window.NativeBridge.openAnalyze(clip);
      else toast('请在录音档案中打开该录音', 'warn');
    } else if (act === 'close') { closeIntervalSheet(); }
  });
  $('btnOverlay').addEventListener('click', () => {
    if (!S.running && S.stage !== 'result') { toast('请先开始检测，再开启悬浮窗', 'warn'); return; }
    if (window.NativeBridge && window.NativeBridge.launchOverlay) window.NativeBridge.launchOverlay();
    else toast('悬浮窗仅在安卓 APP 内可用', 'warn');
  });
  const autoChk = $('autoOverlayChk');
  if (autoChk) {
    autoChk.checked = autoOverlayOn();
    autoChk.addEventListener('change', () => {
      setAutoOverlay(!!autoChk.checked);
      toast(autoChk.checked ? '开始检测后将自动打开悬浮窗' : '已关闭自动悬浮窗，可随时点右侧按钮打开', '');
    });
  }
  document.querySelectorAll('#sourceSeg .seg-btn').forEach((b) => {
    b.addEventListener('click', () => setSource(b.getAttribute('data-source')));
  });
  $('btnRec').addEventListener('click', () => {
    if (S.recording) finishRecording(false);
    else startRecording();
  });
  $('btnSaveRoll').addEventListener('click', saveRollClip);
  $('btnArchive').addEventListener('click', openArchive);
  $('archiveClose').addEventListener('click', closeArchive);
  $('archiveMask').addEventListener('click', (e) => { if (e.target === $('archiveMask')) closeArchive(); });
  $('archiveSave').addEventListener('click', saveRollClip);
  $('archiveOpenDir').addEventListener('click', () => {
    if (window.NativeBridge && window.NativeBridge.openClipDir) window.NativeBridge.openClipDir();
    else toast('打开目录仅在安卓 APP 内可用', 'warn');
  });
  $('btnVer').addEventListener('click', () => openPage('models'));
  document.querySelectorAll('.android-dock [data-page]').forEach((b) => {
    b.addEventListener('click', () => {
      const page = b.getAttribute('data-page');
      if (page && page !== 'live' && !b.classList.contains('active')) openPage(page);
    });
  });
  window.addEventListener('pagehide', () => {
    closeSocket();
    if (S.running || S.starting) { S.running = false; S.starting = false; }
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && S.running) loadUpdate();
  });

  // 初始化
  refreshVersion();
  updateSourceUI();
  updateAll();
  updateRecUI();
  requestAnimationFrame(tick);
  loadClips(true);
  loadHealth().then(refreshVersion);
  loadUpdate();
  setInterval(() => { if (S.recording || S.running) updateRecUI(); }, 300);
  setInterval(loadUpdate, 30000);
})();
