'use strict';

const $ = (s) => document.querySelector(s);

// 所有进 innerHTML 的动态值（模型名/备注/标签/预设名/服务端错误串等）一律过这道转义，
// 含引号，属性插值也安全。目录名、档案字段都可能带 <img onerror=…>。
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// 布局走自然视口（100vw/100vh）：窗口可自由拉伸，CSS 随视口重排；
// WebView2 按系统缩放原生光栅化，任意 dpr 下都清晰，不再注入固定 CSS 盒。
const LS = {
  profile: 'strata.profile',
  update: 'strata.checkUpdate',
  autoStrata: 'strata.autoStrata',
  theme: 'strata.theme',
};
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} },
};

let APP = { profiles: [], gpus: [], status: {}, paths: {} };
let selected = store.get(LS.profile, null);
let logOffset = 0;
let lastState = null;
let lastOk = Date.now();
let failStreak = 0;
let tick = 0;
let framePort = null;

/* ---------------- theme ---------------- */
// The inline script in index.html already put data-theme on <html> before first paint;
// this only mirrors the state onto the button and tells the native window to match.
function currentTheme() {
  return document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
}

function applyTheme(t, persist) {
  const theme = t === 'light' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', theme);
  if (persist !== false) store.set(LS.theme, theme);
  const label = $('#themeLabel');
  if (label) label.textContent = theme === 'light' ? '夜间' : '白天';
  const btn = $('#btnTheme');
  if (btn) btn.title = theme === 'light' ? '切到夜间模式' : '切到白天模式';
  // Keep the title bar in step with the page; harmless in the plain-browser fallback.
  api('/api/theme?t=' + theme).catch(() => {});
}

function toggleTheme() {
  applyTheme(currentTheme() === 'light' ? 'dark' : 'light', true);
}

/* ---------------- data ---------------- */
async function api(path, opts) {
  const r = await fetch(path, Object.assign({ headers: { 'Content-Type': 'application/json' } }, opts || {}));
  let j = null;
  try { j = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error((j && (j.error || j.note)) || ('HTTP ' + r.status));
  return j;
}

function profileById(id) { return APP.profiles.find(p => p.id === id); }
function currentProfile() { return profileById(selected) || APP.profiles[0] || null; }

function knobsOf(id) {
  return store.get('strata.knobs.' + id, {});
}
function setKnob(id, key, val) {
  const k = knobsOf(id); k[key] = val; store.set('strata.knobs.' + id, k);
}
function gpusOf(id) {
  const p = profileById(id);
  const saved = store.get('strata.gpus.' + id, null);
  return saved && saved.length ? saved : (p ? p.gpu_default.slice() : []);
}
function setGpus(id, list) { store.set('strata.gpus.' + id, list); }
function portOf(id) {
  const p = profileById(id);
  return store.get('strata.port.' + id, (p && p.port) || 8080);
}

/* ---------------- 输入校验 ---------------- */
function setFieldValidity(input, err) {
  input.classList.toggle('bad', !!err);
  let m = input.parentElement.querySelector('.valid-msg');
  if (!m) {
    m = document.createElement('span');
    m.className = 'valid-msg';
    input.parentElement.appendChild(m);
  }
  m.textContent = err || '';
  m.style.display = err ? '' : 'none';
}
function splitError(gpus, text) {
  if (gpus.length <= 1) return '';         // 单卡不传 --layer-split，字段不生效，不做要求
  const s = (text || '').trim();
  if (!s) return '';                       // 留空 = auto
  if (s.toLowerCase() === 'auto') return s === 'auto' ? '' : 'auto 请用小写';
  const parts = s.split(',').map(x => x.trim());
  if (parts.some(x => !/^\d+$/.test(x)))
    return '切分点须为英文逗号分隔的非负整数，例如 12,24';
  const nums = parts.map(Number);
  if (nums.some((n, i) => i > 0 && n <= nums[i - 1]))
    return '切分点须严格递增（后续每张卡的起始层号）';
  if (parts.length !== gpus.length - 1)
    return '切分点个数 = 卡数 - 1：当前 ' + gpus.length + ' 张卡，应填 ' + (gpus.length - 1) + ' 个数';
  return '';
}
function validateSplit() {
  const input = $('#layerSplit');
  const err = splitError(gpusOf(selected), input.value);
  setFieldValidity(input, err);
  return err;
}

/* ---------------- bootstrap ---------------- */
async function boot() {
  bindUI();
  applyTheme(currentTheme(), false);
  await refreshState(true);
  startPolling();
  const h = (location.hash || '').replace('#', '');
  if (h && document.querySelector('#page-' + h)) switchPage(h);
}

async function refreshState(first) {
  try {
    const s = await api('/api/state');
    APP = s;
  const _fp = document.getElementById('footPath');
  if (_fp && s.paths && s.paths.launcher) _fp.textContent = s.paths.launcher;
    // WebView2 does not always keep localStorage between launches, so the server file
    // runtime/ui.json is the durable copy; localStorage only wins when it actually has one.
    if (first) {
      const local = store.get(LS.theme, null);
      if (s.theme && (local === null || local === undefined)) applyTheme(s.theme, false);
    }
    if (!selected && APP.profiles.length) {
      selected = store.get(LS.profile, APP.profiles[0].id);
    }
    // A server adopted from a previous run wins: show the model that is actually live.
    if (first && s.status && s.status.state === 'running' && profileById(s.status.profile_id)) {
      selected = s.status.profile_id;
    }
    if (!profileById(selected) && APP.profiles.length) selected = APP.profiles[0].id;
    store.set(LS.profile, selected);
    renderModels();
    renderGpus();
    renderParams();
    renderPresets();
    renderStatus();
    if (s.status && s.status.state === 'running' && !framePort) {
      onReady(s.status.port);
      if (store.get(LS.autoStrata, true)) switchPage('strata');
    }
  } catch (e) {
    setStatus('error', '启动器未连接');
  }
}

function startPolling() {
  setInterval(async () => {
    try {
      const s = await api('/api/status');
      APP.status = s;
      APP.gpus = s.gpus || APP.gpus;
      renderStatus();
      renderGpuMeters(s.gpus);
      if (s.state === 'running' && lastState !== 'running') {
        onReady(s.port);
        // 模型就绪后自动进 Strata 监控页（autoStrata 默认开）
        if (store.get(LS.autoStrata, true)) switchPage('strata');
      }
      if (s.state !== 'running' && lastState === 'running') onDown();
      lastState = s.state;
      lastOk = Date.now(); failStreak = 0;
      // profiles / presets change on disk (a model or preset deleted elsewhere); the light
      // /api/status poll cannot see that, so pull the full state every ~10 s.
      if (++tick % 7 === 0) refreshState(false).catch(() => {});
    } catch (e) {
      // WebView2 can silently lose the connection (or the frame was frozen while the
      // engine ate all the RAM). Nudge it back instead of showing a stale screen.
      failStreak++;
      if (failStreak >= 3 && Date.now() - lastOk > 8000) location.reload();
    }
  }, 1500);
  setInterval(() => {
    if (document.visibilityState === 'visible' && Date.now() - lastOk > 8000) {
      refreshState(false).then(() => { lastOk = Date.now(); }).catch(() => location.reload());
    }
  }, 5000);
  setInterval(pollLog, 1200);
}

/* ---------------- status ---------------- */
function setStatus(kind, text) {
  const pill = $('#statusPill');
  pill.className = 'status ' + kind;
  $('#statusText').textContent = text;
}

function renderStatus() {
  const s = APP.status || {};
  const map = {
    idle: ['', s.message || '未运行'],
    updating: ['busy', '检查更新中'],
    starting: ['busy', '加载模型中'],
    running: ['running', '运行中'],
    stopping: ['busy', '停止中'],
  };
  const m = map[s.state] || ['', '未运行'];
  setStatus(m[0], m[1]);
  const busy = s.state !== 'idle';
  $('#btnStart').disabled = busy;
  $('#btnStop').disabled = !busy;
  $('#btnStart').textContent = s.state === 'idle' ? '启动模型' : '运行中…';
  const p = currentProfile();
  // while something is loading/running the topbar must name *that* model, not the one
  // the user happens to have picked in the list
  const live = (s.state === 'running' || s.state === 'starting' || s.state === 'updating') && s.profile_id
    ? profileById(s.profile_id) : null;
  $('#modelChip').textContent = live
    ? (live.name + ' ' + (live.quant || ''))
    : (p ? (p.name + ' ' + (p.quant || '')) : '未选择模型');
  $('#portChip').textContent = '端口 ' + (live ? (s.port || '—') : (portOf(selected) || '—'));
}

/* ---------------- models ---------------- */
function renderModels() {
  const wrap = $('#modelGrid');
  wrap.innerHTML = '';
  APP.profiles.forEach(p => {
    const el = document.createElement('div');
    el.className = 'model-card' + (p.id === selected ? ' sel' : '');
    el.innerHTML = `
      <div class="mc-main">
        <div class="mc-top"><div class="mc-name">${esc(p.name)}</div><div class="mc-quant">${esc(p.quant || '')}</div></div>
        <div class="mc-note">${esc(p.note || '')}</div>
        <div class="mc-tags">${(p.tags || []).map(t => `<span class="tag">${esc(t)}</span>`).join('')}</div>
      </div>
      <div class="mc-size">${p.size_gb ? esc(p.size_gb) + ' GB' : ''}</div>
      <button class="am-del" title="删除这个模型档案（profile 文件 + tokenizer 缓存）">×</button>`;
    el.onclick = () => {
      selected = p.id;
      store.set(LS.profile, p.id);
      renderModels(); renderGpus(); renderParams(); renderPresets(); renderStatus();
    };
    const del = el.querySelector('.am-del');
    let armed = 0;
    del.onclick = (ev) => {
      ev.stopPropagation();
      if (!armed) {
        armed = setTimeout(() => {
          armed = 0; del.textContent = '×'; del.classList.remove('armed');
        }, 4000);
        del.textContent = '确认删除'; del.classList.add('armed');
        return;
      }
      clearTimeout(armed); armed = 0;
      del.disabled = true; del.textContent = '删除中…';
      fetch('/api/profile/delete', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                     body: JSON.stringify({ id: p.id }) })
        .then(r => r.json())
        .then(j => {
          if (j.ok) { location.reload(); return; }
          del.textContent = '×'; del.classList.remove('armed'); del.disabled = false;
          const m = document.getElementById('amMsg');
          if (m) { m.className = 'am-msg warn'; m.textContent = j.error || '删除失败'; }
        })
        .catch(() => { del.textContent = '×'; del.disabled = false; });
    };
    wrap.appendChild(el);
  });
  if (!APP.profiles.length) {
    wrap.innerHTML = '<div class="panel">profiles 目录里没有可用配置。</div>';
  }
}

/* ---------------- gpus ---------------- */
function gpuName(i) {
  const g = APP.gpus.find(x => x.index === i);
  return g ? g.name : ('GPU ' + i);
}

function renderGpus() {
  const list = gpusOf(selected);
  const box = $('#gpuList');
  box.innerHTML = '';
  if (!APP.gpus.length) {
    box.innerHTML = '<div class="panel">nvidia-smi 没返回显卡。</div>';
    return;
  }
  APP.gpus.forEach(g => {
    const pos = list.indexOf(g.index);
    const on = pos >= 0;
    const el = document.createElement('div');
    el.className = 'gpu-row' + (on ? ' on' : '');
    const pct = g.mem_total ? Math.min(100, g.mem_used / g.mem_total * 100) : 0;
    el.innerHTML = `
      <div class="order">${on ? (pos + 1) : '–'}</div>
      <div class="gpu-main">
        <div class="gpu-name">${esc(g.name)}<span>GPU ${g.index} · PCIe x${esc(g.link_width)}</span>
          ${on && pos === list.length - 1 && list.length > 1 ? '<span class="role-hint">head</span>' : ''}</div>
        <div class="gpu-bars">
          <div class="bar"><i style="width:${pct}%"></i></div>
          <div class="gpu-vram" data-vram="${g.index}">${(g.mem_used / 1024).toFixed(1)} / ${(g.mem_total / 1024).toFixed(1)} GB</div>
        </div>
      </div>
      <div class="gpu-ctrls">
        ${on ? `<button class="mini" data-up="${g.index}">上移</button>
                <button class="mini" data-down="${g.index}">下移</button>` : ''}
      </div>`;
    /* gpuRowToggle */
    el.onclick = (ev) => {
      if (ev.target.closest('button')) return;      // 上移/下移 别顺手改选择
      const l = gpusOf(selected); const i = l.indexOf(g.index);
      if (i >= 0) { if (l.length <= 1) return; l.splice(i, 1); } else l.push(g.index);
      setGpus(selected, l); renderGpus(); renderPresets(); renderStatus();
    };
    box.appendChild(el);
  });
  box.querySelectorAll('[data-up]').forEach(b => b.onclick = () => {
    const l = gpusOf(selected); const i = l.indexOf(+b.dataset.up);
    if (i > 0) { [l[i - 1], l[i]] = [l[i], l[i - 1]]; setGpus(selected, l); renderGpus(); renderPresets(); }
  });
  box.querySelectorAll('[data-down]').forEach(b => b.onclick = () => {
    const l = gpusOf(selected); const i = l.indexOf(+b.dataset.down);
    if (i >= 0 && i < l.length - 1) { [l[i + 1], l[i]] = [l[i], l[i + 1]]; setGpus(selected, l); renderGpus(); renderPresets(); }
  });

  const p = currentProfile();
  $('#layerSplit').value = store.get('strata.split.' + selected, (p && p.layer_split_default) || 'auto');
  $('#layerSplit').oninput = e => { store.set('strata.split.' + selected, e.target.value); validateSplit(); renderPresets(); };
  validateSplit();
}

function renderGpuMeters(gpus) {
  if (!gpus) return;
  gpus.forEach(g => {
    const el = document.querySelector('[data-vram="' + g.index + '"]');
    if (el) el.textContent = (g.mem_used / 1024).toFixed(1) + ' / ' + (g.mem_total / 1024).toFixed(1) + ' GB';
    const bar = el && el.parentElement.querySelector('.bar i');
    if (bar) bar.style.width = Math.min(100, g.mem_used / g.mem_total * 100) + '%';
  });
}

/* ---------------- params ---------------- */
function renderParams() {
  const p = currentProfile();
  const box = $('#paramGroups');
  box.innerHTML = '';
  if (!p) return;
  const saved = knobsOf(p.id);
  const groups = {};
  (p.knobs || []).forEach(k => {
    (groups[k.group] || (groups[k.group] = [])).push(k);
  });
  Object.keys(groups).forEach(gname => {
    const panel = document.createElement('div');
    panel.className = 'panel';
    panel.innerHTML = `<div class="panel-title">${esc(gname)}</div><div class="grid2"></div>`;
    const grid = panel.querySelector('.grid2');
    groups[gname].forEach(k => {
      const v = (k.key in saved) ? saved[k.key] : k.value;
      const f = document.createElement('label');
      f.className = 'field';
      let input;
      if (k.kind === 'choice') {
        input = document.createElement('select');
        (k.choices || []).forEach(c => {
          const o = document.createElement('option');
          o.value = c; o.textContent = c;
          if (String(c) === String(v)) o.selected = true;
          input.appendChild(o);
        });
      } else {
        input = document.createElement('input');
        input.type = (k.kind === 'int' || k.kind === 'float') ? 'number' : 'text';
        if (k.kind === 'float') input.step = '0.01';
        if (k.kind === 'int') input.step = '1';
        input.value = v;
        input.spellcheck = false;
      }
      input.oninput = input.onchange = () => {
        const val = (k.kind === 'int') ? parseInt(input.value, 10)
                  : (k.kind === 'float') ? parseFloat(input.value)
                  : input.value;
        setKnob(p.id, k.key, (k.kind === 'int' || k.kind === 'float') && isNaN(val) ? null : val); renderPresets();
      };
      // 形如「MTP 投机层数 (--spec)」的标签：括起来的引擎参数单独一行，
      // 不跟中文名挤在一起折行
      const lm = /^(.*?)\s*\((--[\w-]+)\)\s*$/.exec(k.label || "");
      const title = document.createElement('span');
      title.textContent = lm ? lm[1] : k.label;
      let flag = null;
      if (lm) {
        flag = document.createElement('code');
        flag.className = 'flagline';
        flag.textContent = lm[2];
      }
      f.appendChild(title);
      if (flag) f.appendChild(flag);
      f.appendChild(input);
      if (k.hint) {
        const h = document.createElement('p');
        h.className = 'hint'; h.textContent = k.hint;
        f.appendChild(h);
      }
      if (k.presets) {
        const pr = document.createElement('div');
        pr.className = 'presets';
        const notes = k.preset_notes || {};
        k.presets.forEach(n => {
          const b = document.createElement('button');
          b.className = 'preset';
          const lab = document.createElement('span');
          lab.textContent = n >= 1048576 ? (Math.round(n / 1048576) + 'M')
                        : n >= 1024 ? (Math.round(n / 1024) + 'K')
                        : String(n);
          b.appendChild(lab);
          if (notes[String(n)]) {
            const sub = document.createElement('span');
            sub.className = 'pn';
            sub.textContent = notes[String(n)];
            b.appendChild(sub);
            b.classList.add('two-line');
          }
          b.onclick = () => { input.value = n; setKnob(p.id, k.key, n); renderPresets(); };
          pr.appendChild(b);
        });
        f.appendChild(pr);
        if (Object.keys(notes).length) {
          const est = document.createElement('p');
          est.className = 'hint est';
          const upd = () => {
            const note = notes[String(input.value)];
            est.textContent = (note ? ('KV 显存 ≈ ' + note + '。') : '') + (k.est_hint || '');
          };
          upd();
          input.addEventListener('input', upd);
          input.addEventListener('change', upd);
          pr.addEventListener('click', () => setTimeout(upd, 10));
          f.appendChild(est);
        }
      }
      grid.appendChild(f);
    });
    box.appendChild(panel);
  });

  // 自动适配报告 + 重适配入口（添加时已跑过一遍；老档案/搬过目录的在这里补）
  const ad = p.adapt || null;
  const ap = document.createElement('div');
  ap.className = 'panel';
  ap.innerHTML = '<div class="panel-title">自动适配</div>';
  const ab = document.createElement('div');
  ab.style.padding = '2px 0 12px';
  const rows = [];
  if (ad) {
    rows.push(['tokenizer', ad.tokenizer ? (ad.tokenizer_src + '：' + ad.tokenizer) : '未决议到来源']);
    rows.push(['专家表', ad.shape ? (ad.shape[0] + '×' + ad.shape[1] + ' 中性 STRP：' + (ad.expert_profile || ''))
                              : '未生成（非 MoE 或读不到形状）']);
    (ad.warnings || []).forEach(w => rows.push(['注意', w]));
  } else {
    rows.push(['状态', '这份档案没有适配记录；点「重新适配」补 tokenizer 与专家表']);
  }
  rows.forEach(r => {
    const d = document.createElement('p');
    d.className = 'hint';
    d.style.margin = '6px 0';
    d.style.wordBreak = 'break-all';
    const k = document.createElement('b');
    k.textContent = r[0] + '：';
    d.appendChild(k);
    d.appendChild(document.createTextNode(r[1]));
    ab.appendChild(d);
  });
  const bb = document.createElement('button');
  bb.className = 'ghost';
  bb.textContent = '重新适配';
  bb.style.marginTop = '8px';
  bb.onclick = async () => {
    bb.disabled = true; bb.textContent = '适配中…';
    try {
      const j = await api('/api/models/adapt', { method: 'POST', body: JSON.stringify({ id: p.id }) });
      if (!j.ok) throw new Error(j.error || '失败');
      await refreshState();
      renderParams();
    } catch (e) {
      bb.disabled = false; bb.textContent = '重新适配';
      alert('适配失败：' + e.message);
    }
  };
  ab.appendChild(bb);
  ap.appendChild(ab);
  box.appendChild(ap);

  const portInput = $('#portInput');
  portInput.value = portOf(p.id);
  portInput.oninput = () => {
    const v = parseInt(portInput.value, 10);
    if (v > 1024 && v < 65536) { store.set('strata.port.' + p.id, v); renderPresets(); renderStatus(); }
  };
  $('#btnResetParams').onclick = () => {
    localStorage.removeItem('strata.knobs.' + p.id);
    localStorage.removeItem('strata.port.' + p.id);
    localStorage.removeItem('strata.split.' + p.id);
    renderParams(); renderPresets(); renderStatus();
  };
}

/* ---------------- presets ---------------- */
function ctxLabel(n) {
  if (!n) return '';
  return n >= 1048576 ? (n / 1048576) + 'M' : (n / 1024) + 'K';
}

function presetSummary(pr) {
  const p = profileById(pr.profile_id);
  const bits = [];
  if (p) bits.push(p.name + ' ' + (p.quant || ''));
  bits.push('GPU ' + (pr.gpus || []).join(' → '));
  bits.push('端口 ' + pr.port);
  const ctx = (pr.knobs || {}).max_context;
  if (ctx) bits.push('上下文 ' + ctxLabel(ctx));
  return bits.join(' · ');
}

function presetMatches(pr) {
  if (!pr || pr.profile_id !== selected) return false;
  const g = gpusOf(selected);
  if ((pr.gpus || []).join(',') !== g.join(',')) return false;
  if (Number(portOf(selected)) !== Number(pr.port)) return false;
  const p = profileById(selected);
  if (!p) return false;
  const split = store.get('strata.split.' + selected, p.layer_split_default || '');
  // single-card runs never pass --layer-split, so the value is irrelevant there
  if (g.length > 1 && (pr.layer_split || '') !== (split || '')) return false;
  const saved = knobsOf(selected);
  return (p.knobs || []).every(k => {
    const want = (k.key in (pr.knobs || {})) ? pr.knobs[k.key] : k.value;
    const have = (k.key in saved) ? saved[k.key] : k.value;
    return String(want) === String(have);
  });
}

function renderPresets() {
  const wrap = $('#presetList');
  if (!wrap) return;
  const list = APP.presets || [];
  wrap.innerHTML = '';
  if (!list.length) {
    wrap.innerHTML = '<div class="panel">还没有预设。到上面把当前配置存一个。</div>';
    return;
  }
  list.forEach(pr => {
    const on = presetMatches(pr);
    const el = document.createElement('div');
    el.className = 'model-card' + (on ? ' sel' : '');
    const tags = [];
    const k = pr.knobs || {};
    if (k.kv) tags.push('KV ' + k.kv);
    if (k.drafting) tags.push('草稿 ' + k.drafting);
    if (k.spec) tags.push('MTP ' + k.spec);
    if ((pr.gpus || []).length > 1) tags.push('分片 ' + (pr.layer_split || 'auto'));
    if (pr.saved_at) tags.push(pr.saved_at);
    el.innerHTML = `
      <div class="mc-top"><div class="mc-name">${esc(pr.name)}</div></div>
      ${on ? '<span class="on-badge">当前</span>' : ''}
      <div class="mc-note">${esc(presetSummary(pr))}</div>
      <div class="mc-tags">${tags.map(t => `<span class="tag">${esc(t)}</span>`).join('')}</div>
      ${pr.note ? `<div class="mc-note" style="margin-top:8px">${esc(pr.note)}</div>` : ''}
      <div class="pc-actions">
        <button class="primary mini" data-run="${esc(pr.id)}">启动</button>
        <button class="mini" data-apply="${esc(pr.id)}"${on ? ' disabled' : ''}>${on ? '已应用' : '应用'}</button>
        <button class="mini" data-del="${esc(pr.id)}">删除</button>
      </div>`;
    el.onclick = (ev) => {
      if (ev.target.closest('button')) return;   // 启动/应用/删除按钮各自的动作优先
      applyPreset(pr);                           // 点卡片=应用该预设：高亮与"当前"徽标随之生效
    };
    wrap.appendChild(el);
  });

  const find = id => (APP.presets || []).find(x => x.id === id);

  wrap.querySelectorAll('[data-apply]').forEach(b => b.onclick = () => {
    applyPreset(find(b.dataset.apply));
    switchPage('params');
  });
  wrap.querySelectorAll('[data-run]').forEach(b => b.onclick = () => {
    if (!applyPreset(find(b.dataset.run))) return;
    startModel();
  });
  wrap.querySelectorAll('[data-del]').forEach(b => b.onclick = async () => {
    const pr = find(b.dataset.del);
    if (!pr) return;
    if (!confirm('删除预设「' + pr.name + '」？')) return;
    try {
      const r = await api('/api/presets', { method: 'POST', body: JSON.stringify({ action: 'delete', id: pr.id }) });
      APP.presets = r.presets || [];
      renderPresets();
    } catch (e) { alert('删除失败：' + e.message); }
  });
}

function applyPreset(pr) {
  if (!pr) return false;
  if (!profileById(pr.profile_id)) {
    alert('这个预设指向的模型配置已经不存在了：' + pr.profile_id);
    return false;
  }
  selected = pr.profile_id;
  store.set(LS.profile, selected);
  store.set('strata.gpus.' + selected, (pr.gpus || []).slice());
  store.set('strata.port.' + selected, pr.port);
  store.set('strata.split.' + selected, pr.layer_split || '');
  store.set('strata.knobs.' + selected, Object.assign({}, pr.knobs || {}));
  renderModels(); renderGpus(); renderParams(); renderStatus(); renderPresets();
  return true;
}

async function savePreset() {
  const p = currentProfile();
  if (!p) return;
  const name = ($('#presetName').value || '').trim();
  if (!name) { alert('先给预设起个名字'); return; }
  const splitErr = validateSplit();
  if (splitErr) { alert('层间切分：' + splitErr); return; }
  const knobs = {};
  (p.knobs || []).forEach(k => {
    const saved = knobsOf(p.id);
    knobs[k.key] = (k.key in saved) ? saved[k.key] : k.value;
  });
  try {
    const r = await api('/api/presets', {
      method: 'POST',
      body: JSON.stringify({
        action: 'save', name, profile_id: p.id,
        gpus: gpusOf(p.id), port: portOf(p.id),
        knobs, layer_split: $('#layerSplit').value || '',
      }),
    });
    APP.presets = r.presets || [];
    $('#presetName').value = '';
    renderPresets();
  } catch (e) { alert('保存失败：' + e.message); }
}

/* ---------------- start / stop ---------------- */
async function startModel() {
  const p = currentProfile();
  if (!p) return;
  const splitErr = validateSplit();
  if (splitErr) { alert('层间切分：' + splitErr); return; }
  const knobs = {};
  (p.knobs || []).forEach(k => {
    const saved = knobsOf(p.id);
    knobs[k.key] = (k.key in saved) ? saved[k.key] : k.value;
  });
  const payload = {
    profile_id: p.id,
    gpus: gpusOf(p.id),
    port: portOf(p.id),
    knobs,
    layer_split: $('#layerSplit').value || 'auto',
  };
  try {
    await api('/api/start', { method: 'POST', body: JSON.stringify(payload) });
    logOffset = 0;
    $('#logBox').textContent = '';
    switchPage('log');
    refreshSoon();
  } catch (e) {
    alert('启动失败：' + e.message);
  }
}

async function stopModel() {
  try {
    await api('/api/stop', { method: 'POST', body: '{}' });
    refreshSoon();
  } catch (e) { alert('停止失败：' + e.message); }
}

function refreshSoon() { setTimeout(() => refreshState(false).catch(() => {}), 300); }

/* ---------------- log ---------------- */
async function pollLog() {
  if (!$('#page-log').classList.contains('active') && !$('#page-strata').classList.contains('active')) return;
  try {
    const r = await api('/api/log?offset=' + logOffset);
    if (r.text) {
      const box = $('#logBox');
      box.textContent += r.text;
      if ($('#autoScroll').checked) box.scrollTop = box.scrollHeight;
    }
    logOffset = r.offset;
  } catch (e) {}
}

/* ---------------- strata iframe ---------------- */
function onReady(port) {
  framePort = port;
  const url = 'http://localhost:' + port + '/#monitor';
  $('#frameUrl').value = url;
  const f = $('#strataFrame');
  f.src = url;
  f.classList.add('on');
  $('#frameEmpty').classList.add('hide');
}

function onDown() {
  $('#frameUrl').value = '';
  const f = $('#strataFrame');
  f.classList.remove('on');
  f.src = 'about:blank';
  $('#frameEmpty').classList.remove('hide');
  framePort = null;
}

/* ---------------- ui wiring ---------------- */
function switchPage(name) {
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.toggle('active', b.dataset.page === name));
  document.querySelectorAll('.page').forEach(p => p.classList.toggle('active', p.id === 'page-' + name));
  if (name === 'log') pollLog();
  if (name === 'strata' && framePort) {
    $('#strataFrame').src = 'http://localhost:' + framePort + '/#monitor';
  }
}

function bindUI() {
  document.querySelectorAll('.nav-btn').forEach(b => b.onclick = () => switchPage(b.dataset.page));
  $('#btnStart').onclick = startModel;
  $('#btnStop').onclick = stopModel;
  $('#btnTheme').onclick = toggleTheme;
  $('#btnClearLog').onclick = async () => {
    await api('/api/clear-log', { method: 'POST', body: '{}' });
    $('#logBox').textContent = ''; logOffset = 0;
  };
  $('#btnOpenLogDir').onclick = async () => {
    try { await api('/api/open-log', { method: 'POST', body: '{}' }); } catch (e) { alert(e.message); }
  };
  $('#btnReloadFrame').onclick = () => {
    if (!framePort) return;
    const f = $('#strataFrame');
    f.src = 'http://localhost:' + framePort + '/#monitor?t=' + Date.now();
  };
  $('#btnOpenFrame').onclick = () => {
    if (framePort) window.open('http://localhost:' + framePort + '/#monitor', '_blank');
  };
  // 「检查更新」按钮由 addmodel.js 绑定（打开更新弹窗）；这里不再重复绑定
  $('#btnSavePreset').onclick = savePreset;
}

boot();

