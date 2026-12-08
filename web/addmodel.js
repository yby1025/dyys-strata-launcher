
// 模型页内联「添加模型」：选目录 -> 扫描 -> 选中候选 -> 一键写档案。首启不再走全屏向导。
(function () {
  function ready(fn) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', fn);
    else fn();
  }

  ready(function () {
    const page = document.getElementById('page-model');
    const grid = document.getElementById('modelGrid');
    if (!page || !grid || document.getElementById('amPanel')) return;

    const panel = document.createElement('div');
    panel.className = 'panel';
    panel.id = 'amPanel';
    panel.innerHTML = `
      <div class="panel-title">添加模型</div>
      <div class="am-row">
        <input id="amDir" type="text" readonly placeholder="点“选择目录…”挑模型根目录，例如 D:\AI\Models">
        <button class="ghost" id="amPick">选择目录…</button>
        <button class="ghost" id="amScan">扫描</button>
        <button class="ghost" id="amCancel" style="display:none">取消</button>
      </div>
      <div class="am-msg" id="amMsg"></div>
      <div class="am-cands" id="amCands"></div>
      <div class="am-form" id="amForm">
        <div class="am-out" id="amPickInfo"></div>
        <div class="am-actions">
          <button class="primary" id="amMake">添加这个模型</button>
          <span class="am-out" id="amMakeMsg"></span>
        </div>
      </div>`;
    page.insertBefore(panel, grid);

    const $ = (id) => panel.querySelector('#' + id);
    let cand = null, job = null;

    // esc() comes from app.js (loaded first); directory names and server error strings
    // are untrusted and always go through it before innerHTML.

    function setMsg(text, cls) {
      const m = $('amMsg');
      m.className = 'am-msg' + (cls ? ' ' + cls : '');
      m.textContent = text;
    }

    async function post(url, body) {
      const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                   body: JSON.stringify(body || {}) });
      return r.json();
    }

    async function pick() {
      setMsg('等你选目录…（对话框会盖在启动器上面，没看到就点一下任务栏）');
      try {
        const j = await post('/api/setup/pick-dir', { initial: $('amDir').value });
        if (!j.ok) return setMsg(j.error || '打开对话框失败', 'warn');
        if (!j.path) return setMsg('取消了。');
        $('amDir').value = j.path;
        $('amCands').innerHTML = '';
        $('amForm').classList.remove('on');
        cand = null;
        setMsg('已选：' + j.path + '，点“扫描”看看里面有什么。');
      } catch (e) {
        setMsg('选目录失败：' + e, 'warn');
      }
    }

    function renderCands(list, note) {
      const box = $('amCands');
      box.innerHTML = '';
      if (!list.length) {
        setMsg(note === 'truncated'
          ? '扫到时间上限还没找到候选（目录太大），把模型放到更浅一层再扫。'
          : '这个目录下没找到 pack/、*.gguf 或 *.strata。换个目录，或把模型放进去再扫。', 'warn');
        return;
      }
      setMsg('找到 ' + list.length + ' 个候选' +
             (note === 'truncated' ? '（扫到时间上限就停了，可能不全）' : '') + '，点一个加到下面。');
      list.forEach(c => {
        const el = document.createElement('div');
        el.className = 'am-cand' + (c.needs_prepare && !c.can_prepare ? ' off' : '');
        const kind = c.has_pack ? 'pack 布局'
                   : (c.stratas && c.stratas.length) ? 'strata 文件'
                   : c.prepared ? '已备好 trunk40 + pack'
                   : c.can_prepare ? '分片 gguf · 可在包内准备'
                   : c.needs_prepare ? '分片 gguf · 要先 prepare'
                   : c.ggufs.length + ' 个 gguf';
        el.innerHTML = '<div><b>' + esc(c.name) + '</b><br><small>' + esc(c.path) + '</small></div>' +
                       '<div style="text-align:right"><b>' + (c.size_capped ? '≥ ' : '') + esc(c.size_gb) +
                       ' GB</b><br><small>' + esc(kind) + '</small>' +
                       (c.can_prepare ? '<br><button class="ghost am-prep" style="margin-top:6px">准备模型（约 25 GB）</button>' : '') +
                       '</div>';
        const prepBtn = el.querySelector('.am-prep');
        if (prepBtn) prepBtn.onclick = (ev) => { ev.stopPropagation(); prepare(c, prepBtn); };
        el.onclick = () => {
          if (c.needs_prepare) {
            setMsg(c.can_prepare
              ? '点右边「准备模型」：包内工具会把分片加工成 trunk40 + pack + 专家表（写进 data\\prepared\\，约 25 GB、几分钟），完成后这张卡就能点了。'
              : '这个只有分片 gguf：引擎不直接吃分片，先用官方 setup prepare 成 pack/ 或 .strata 再加。', 'warn');
            return;
          }
          box.querySelectorAll('.am-cand').forEach(x => x.classList.remove('sel'));
          el.classList.add('sel');
          cand = c;
          $('amPickInfo').textContent = '已选 ' + c.name + '（' + (c.size_capped ? '≥ ' : '') +
                                        c.size_gb + ' GB）· 直接点「添加这个模型」就行，端口和参数都用默认。';
          $('amForm').classList.add('on');
          $('amMakeMsg').textContent = '';
        };
        box.appendChild(el);
      });
    }

    let prepJob = null, prepBtn = null;
    async function prepare(c, btn) {
      if (prepJob) {
        if (btn !== prepBtn) {             // 只有正在跑的那个按钮能取消；点别的候选不误杀任务
          setMsg('已有一个准备任务在跑，先点它那张卡上的「取消准备」。', 'warn');
          return;
        }
        try { await post('/api/setup/prepare/cancel', { job: prepJob }); } catch (e) {}
        setMsg('已取消，正在收尾…');
        return;
      }
      prepBtn = btn;
      btn.textContent = '取消准备';
      setMsg('准备中… 启动任务');
      try {
        const j = await post('/api/setup/prepare', { path: c.path });
        if (!j.ok) { setMsg(j.error || '准备任务没起来', 'warn'); btn.textContent = '准备模型（约 25 GB）'; return; }
        prepJob = j.job;
        for (;;) {
          await new Promise(r => setTimeout(r, 1000));
          let s;
          try {
            s = await (await fetch('/api/setup/prepare?id=' + encodeURIComponent(prepJob))).json();
          } catch (e) { setMsg('读准备进度失败：' + e, 'warn'); break; }
          if (s.state === 'running') {
            setMsg('准备中 · ' + s.step + ' · ' + s.elapsed + 's\n' + (s.lines || []).slice(-2).join('\n'));
            continue;
          }
          if (s.cancelled) { setMsg('已取消。'); break; }
          if (s.error) { setMsg('准备失败：' + s.error, 'warn'); break; }
          setMsg('准备完成（' + s.elapsed + 's），产物在包内 data\\prepared\\。正在重扫…', 'ok');
          prepJob = null;
          await scan();
          return;
        }
      } catch (e) {
        setMsg('准备出错：' + e, 'warn');
      } finally {
        prepJob = null;
        if (btn === prepBtn) prepBtn = null;
        btn.textContent = '准备模型（约 25 GB）';
      }
    }

    async function scan() {
      const root = $('amDir').value.trim();
      const btn = $('amScan'), cancel = $('amCancel');
      if (!root) return setMsg('先点“选择目录…”挑一个目录。', 'warn');
      $('amCands').innerHTML = '';
      btn.disabled = true; btn.textContent = '扫描中';
      cancel.style.display = '';
      setMsg('扫描中…');
      const t0 = Date.now();
      try {
        const j = await post('/api/setup/scan', { models_dir: root });
        if (!j.job) return setMsg(j.error || '扫描没起来', 'warn');
        job = j.job;
        for (;;) {
          await new Promise(r => setTimeout(r, 400));
          let s;
          try {
            s = await (await fetch('/api/setup/scan?id=' + encodeURIComponent(job))).json();
          } catch (e) {
            return setMsg('读扫描进度失败：' + e, 'warn');
          }
          if (s.state === 'running') {
            setMsg('扫描中… 已看 ' + s.visited + ' 个目录，发现 ' + s.found + ' 个候选 · ' +
                   ((Date.now() - t0) / 1000).toFixed(0) + 's' + (s.at ? '\n' + s.at : ''));
            continue;
          }
          if (s.state !== 'done') return setMsg('扫描任务丢了（启动器重启过？）再点一次扫描。', 'warn');
          if (s.error) return setMsg(s.error, 'warn');
          renderCands(s.candidates || [], s.note);
          return;
        }
      } catch (e) {
        setMsg('扫描出错：' + e, 'warn');
      } finally {
        job = null;
        btn.disabled = false; btn.textContent = '扫描';
        cancel.style.display = 'none';
      }
    }

    async function cancelScan() {
      if (!job) return;
      try { await post('/api/setup/scan/cancel', { job: job }); } catch (e) {}
      setMsg('已取消，正在收尾…');
    }

    async function make() {
      if (!cand) return;
      const btn = $('amMake');
      btn.disabled = true;
      $('amMakeMsg').textContent = '写档案中…';
      try {
        // 参数全部走默认：端口 8080、上下文 32768、KV 由引擎按家族自己定，显卡用当前全部卡
        let gpus = [];
        try {
          const s = await (await fetch('/api/state')).json();
          gpus = (s.gpus || []).map(g => g.index);
        } catch (e) {}
        const j = await post('/api/setup/profile', {
          path: cand.path,
          name: cand.name,
          port: 8080,
          gpus: gpus,
        });
        if (!j.ok) { $('amMakeMsg').innerHTML = '<span class="warn">' + esc(j.error || '失败') + '</span>'; btn.disabled = false; return; }
        const ad = j.adapt || {};
        const bits = [];
        if (ad.tokenizer_src) bits.push('tokenizer ' + ad.tokenizer_src);
        if (ad.shape) bits.push('专家表 ' + ad.shape[0] + '×' + ad.shape[1]);
        (ad.warnings || []).forEach(w => bits.push('注意：' + w));
        $('amMakeMsg').innerHTML = '<span class="ok">已添加 ' + esc(j.profile) +
          (bits.length ? '（' + esc(bits.join('；')) + '）' : '') + '，正在刷新…</span>';
        setTimeout(() => location.reload(), 800);
      } catch (e) {
        $('amMakeMsg').innerHTML = '<span class="warn">出错：' + esc(e) + '</span>';
        btn.disabled = false;
      }
    }

    $('amPick').onclick = pick;
    $('amScan').onclick = scan;
    $('amCancel').onclick = cancelScan;
    $('amMake').onclick = make;
  });
})();

/* ---------------- 一键更新：引擎（走包里自带的签名 feed 更新器） ---------------- */
(function () {
  const $ = (id) => document.getElementById(id);
  let poll = null;

  function open() {
    const mask = $('updMask');
    if (!mask) return;
    mask.classList.remove('hide');
    check();
  }
  function close() {
    $('updMask').classList.add('hide');
    if (poll) { clearInterval(poll); poll = null; }
  }
  function mb(n) { return Math.max(1, Math.round((n || 0) / 1e6)) + ' MB'; }

  async function check() {
    $('umBody').innerHTML = '<div class="um-row"><span class="k">更新源</span><span class="v" id="umWait">正在读签名 feed…</span></div>';
    $('umRun').disabled = true;
    $('umRecheck').disabled = true;
    try {
      const j = await (await fetch('/api/upd/check', { method: 'POST' })).json();
      if (!j.ok) throw new Error(j.error || '检查失败');
    } catch (e) {
      $('umBody').innerHTML = '<div class="um-row"><span class="k">更新源</span><span class="v um-bad">' + esc(e.message) + '</span></div>';
      $('umRecheck').disabled = false;
      return;
    }
    if (poll) clearInterval(poll);
    poll = setInterval(waitTick, 500);
    waitTick();
  }

  // 检查在后台跑（github 慢的时候要 30 多秒），这里只显示已等待多久
  async function waitTick() {
    let st;
    try {
      st = await (await fetch('/api/upd/status')).json();
    } catch (e) { return; }
    const chk = st.check || {};
    const wait = $('umWait');
    if (chk.state === 'running') {
      if (wait) wait.textContent = '正在读签名 feed… 已等待 ' + (chk.elapsed || 0) + ' 秒';
      return;
    }
    clearInterval(poll); poll = null;
    $('umRecheck').disabled = false;
    if (chk.state === 'done' && st.summary) {
      render(st.summary);
    } else if (st.summary) {
      render(st.summary);
      warnRow(chk.error || '这次没能连上更新源');
    } else {
      $('umBody').innerHTML = '<div class="um-row"><span class="k">更新源</span><span class="v um-bad">' +
        esc(chk.error || '检查失败') + '</span></div>';
    }
  }

  function warnRow(msg) {
    const body = $('umBody');
    if (!body) return;
    const d = document.createElement('div');
    d.className = 'um-row';
    d.innerHTML = '<span class="k">注意</span><span class="v um-bad">' + esc(msg) +
      '　下面是上次成功检查的结果（' + esc(($('umBody').dataset.at || '')) + '）</span>';
    body.insertBefore(d, body.firstChild);
  }

  function render(s) {
    $('umBody').dataset.at = s.at || '';
    const rows = [];
    rows.push('<div class="um-row"><span class="k">更新源</span><span class="v">签名 feed <code>#' +
      esc(s.feed.sequence || '-') + '</code> · ' + esc(s.feed.generated_at || '') +
      (s.feed.source ? '<br><span class="um-note">' + esc(s.feed.source) + '</span>' : '') + '</span></div>');
    let newer = false;
    (s.shapes || []).forEach(sh => {
      const cur = sh.status === 'current';
      if (!cur) newer = true;
      rows.push('<div class="um-row"><span class="k">' + esc(sh.title || sh.shape) + ' 引擎</span><span class="v ' +
        (cur ? 'um-ok' : 'um-new') + '">已装 <code>' + esc(sh.installed || '无') + '</code> · 最新 <code>' +
        esc(sh.offered || '-') + '</code> · ' + (cur ? '已是最新' : '可更新，约 ' + mb(sh.bytes)) + '</span></div>');
    });
    if (!(s.shapes || []).length) {
      rows.push('<div class="um-row"><span class="k">形状引擎</span><span class="v">这个包里还没有形状引擎，先添加一个模型再说</span></div>');
    }
    rows.push('<div class="um-row"><span class="k">通用引擎</span><span class="v">' +
      (s.engine.installed ? '已装 <code>' + esc(s.engine.installed) + '</code>' : '未使用（只装形状引擎的机器会跳过）') + '</span></div>');
    rows.push('<div class="um-row"><span class="k">Control</span><span class="v">' +
      (s.control.installed ? '已装 <code>' + esc(s.control.installed) + '</code>' : '未安装') +
      ' · 新版 <code>' + esc(s.control.offered || '-') + '</code>（便携版不跟着换 Python 侧，避免把包搞坏）</span></div>');
    rows.push('<div class="um-note">更新只动 <code>engine/shapes/</code> 下的引擎：下载 → 验签 → 逐个文件比对 SHA-256 → ' +
      '试启动一次 → 通过了才放到旧版旁边（旧版留着可回滚）。模型、配置、profiles 一律不碰。</div>');
    rows.push('<div class="um-row"><span class="k">换源</span><span class="v">' +
      '<input id="umFeed" type="text" placeholder="留空 = GitHub 官方 Release；也可填镜像 URL 或本地目录">' +
      '<button class="ghost" id="umSaveFeed">用这个源</button></span></div>');
    $('umBody').innerHTML = rows.join('');
    $('umRun').disabled = !newer;
    $('umRun').textContent = newer ? '立即更新' : '已是最新';
    const save = $('umSaveFeed');
    if (save) save.onclick = async () => {
      save.disabled = true;
      try {
        await fetch('/api/upd/feed', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                       body: JSON.stringify({ url: ($('umFeed').value || '').trim() }) });
      } catch (e) { /* 忽略：下一次检查会把错误说清楚 */ }
      save.disabled = false;
      check();
    };
  }

  async function run() {
    $('umRun').disabled = true;
    $('umRecheck').disabled = true;
    $('umBody').innerHTML =
      '<div class="um-row"><span class="k">进度</span><span class="v" id="umMsg">准备中…</span></div>' +
      '<div class="um-bar"><i id="umFill"></i></div>' +
      '<div class="um-log" id="umLog"></div>';
    try {
      const r = await fetch('/api/upd/run', { method: 'POST' });
      const j = await r.json();
      if (!j.ok) throw new Error(j.error || '启动更新失败');
    } catch (e) {
      $('umMsg').textContent = e.message;
      $('umRecheck').disabled = false;
      return;
    }
    if (poll) clearInterval(poll);
    poll = setInterval(tick, 600);
    tick();
  }

  async function tick() {
    let j;
    try {
      j = await (await fetch('/api/upd/status')).json();
    } catch (e) { return; }
    const fill = $('umFill'), msg = $('umMsg'), logBox = $('umLog');
    if (!fill) { clearInterval(poll); poll = null; return; }
    fill.style.width = (j.percent || 0) + '%';
    if (msg) msg.textContent = j.message || '';
    if (logBox) {
      logBox.textContent = (j.lines || []).slice(-8).join('\n');
      logBox.scrollTop = logBox.scrollHeight;
    }
    if (j.state === 'done' || j.state === 'failed') {
      clearInterval(poll); poll = null;
      const rows = (j.result && j.result.rows) || [];
      $('umBody').innerHTML =
        '<div class="um-row"><span class="k">结果</span><span class="v ' + (j.state === 'done' ? 'um-ok' : 'um-bad') + '">' +
        rows.map(esc).join('<br>') + '</span></div>' +
        '<div class="um-note">' + (j.state === 'done'
          ? '下次启动模型就用新引擎；想回退到旧版：停止模型后在这里再检查一次，或手动把旧版本目录改回来。'
          : '旧引擎没动，还能照常启动。看 <code>runtime/current.log</code> 里的 update 行了解细节。') + '</div>';
      $('umRecheck').disabled = false;
      setTimeout(check, 900);
    }
  }

  const btn = $('btnUpdate');
  if (btn) btn.onclick = open;
  const x = $('umX');
  if (x) x.onclick = close;
  const recheck = $('umRecheck');
  if (recheck) recheck.onclick = check;
  const runBtn = $('umRun');
  if (runBtn) runBtn.onclick = run;
  const mask = $('updMask');
  if (mask) mask.onclick = (e) => { if (e.target === mask) close(); };
})();
