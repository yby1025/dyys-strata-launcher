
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
        <button class="ghost" id="amGet">获取模型</button>
        <button class="ghost" id="amCancel" style="display:none">取消</button>
      </div>
      <div class="am-msg" id="amMsg"></div>
      <div class="am-cat" id="amCat"></div>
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
      return asJson(r);
    }

    // 启动器还是旧进程时，接口会返回 404 的 HTML 页面；这里换成一句人话
    async function asJson(r) {
      const t = await r.text();
      try {
        return JSON.parse(t);
      } catch (e) {
        throw new Error('启动器还在用旧进程（新接口没生效）：把启动器窗口整个关掉，再用快捷方式重开一次');
      }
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

    /* ---------------- 获取模型：列引擎支持的模型目录 + 逐文件下载 ---------------- */
    let catItems = null, catBusy = false, dlDir = '', queue = [], dlRunning = false;
    let dlJob = null, dlCur = null, lastCancel = false;

    function fmtSize(b) {
      if (!b) return '未知体积';
      const u = ['B', 'KB', 'MB', 'GB', 'TB'];
      let i = 0, v = b;
      while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
      return (i >= 3 ? v.toFixed(2) : v.toFixed(0)) + ' ' + u[i];
    }

    function toggleCat() {
      const box = $('amCat');
      const shown = box.classList.contains('on');
      box.classList.toggle('on', !shown);
      if (shown) return;
      if (!catItems) loadCatalog(); else renderCat();
    }

    async function loadCatalog() {
      if (catBusy) return;
      catBusy = true;
      const box = $('amCat');
      box.classList.add('on');
      box.innerHTML = '<div class="am-chead">正在问模型库有哪些能下的…</div>';
      try {
        const j = await post('/api/catalog', {});
        if (!j.ok || !j.job) { box.innerHTML = ''; return setMsg(j.error || '取目录没起来', 'warn'); }
        for (;;) {
          await new Promise(r => setTimeout(r, 800));
          let s;
          try { s = await asJson(await fetch('/api/catalog?id=' + encodeURIComponent(j.job))); }
          catch (e) { box.innerHTML = ''; return setMsg('读取模型目录失败：' + e.message, 'warn'); }
          if (s.state === 'running') {
            setMsg('取目录中… ' + (s.done || 0) + '/' + (s.total || '?') + ' 个仓库');
            continue;
          }
          catItems = s.items || [];
          setMsg('模型目录取回来了：' + catItems.length + ' 个仓库。');
          renderCat(s.error);
          break;
        }
      } catch (e) {
        setMsg('取目录出错：' + e.message, 'warn');
      } finally {
        catBusy = false;
      }
    }

    async function renderCat(err) {
      const box = $('amCat');
      const list = catItems || [];
      if (!dlDir) {
        try {
          const st = await asJson(await fetch('/api/state'));
          dlDir = st.dl_dir || (st.paths && st.paths.models) || '';
        } catch (e) {}
      }
      const nfile = list.reduce((n, it) => n + (it.files || []).length, 0);
      const h = [];
      h.push('<div class="am-chead"><b>引擎支持的模型</b><span>' + list.length + ' 个仓库 · ' +
             nfile + ' 个文件</span><span class="am-dir">保存到 <code id="amDlDir">' +
             esc(dlDir || '还没选目录') + '</code></span>' +
             '<button class="ghost" id="amDlPick">换保存目录</button>' +
             '<button class="ghost" id="amDlRefresh">刷新目录</button>' +
             (dlRunning || queue.length ? '<button class="ghost am-danger" id="amDlCancel">取消下载</button>' : '') +
             '</div>');
      if (err) h.push('<div class="am-err">' + esc(err) + '</div>');
      list.forEach((it, i) => {
        const files = it.files || [];
        const size = files.reduce((n, f) => n + (f.size || 0), 0);
        h.push('<div class="am-mrow"><div class="am-mhead"><span><b>' + esc(it.name || it.repo) + '</b>' +
               (it.downloads ? ' <span class="am-tag">↓' + esc(it.downloads) + '</span>' : '') + '</span>' +
               '<span class="am-repo">' + esc(it.repo) + '</span>' +
               '<span class="am-out">' + (files.length
                 ? files.length + ' 个文件 · ' + esc(fmtSize(size))
                 : esc(it.error || '没有可下载的文件')) + '</span>' +
               (files.length ? '<button class="ghost am-all" data-i="' + i + '">整包下载</button>' : '') +
               '</div>');
        if (files.length) {
          h.push('<div class="am-files">');
          files.forEach((f, k) => {
            h.push('<div class="am-file" data-i="' + i + '" data-k="' + k + '">' +
                   '<span class="am-fname" title="' + esc(f.name) + '">' + esc(f.name) + '</span>' +
                   (f.local ? '<span class="am-tag am-local">本机已有</span>' : '') +
                   '<span class="am-pinfo">' + esc(fmtSize(f.size)) + '</span>' +
                   '<span class="am-prog"><i></i></span>' +
                   '<button class="ghost am-dl" data-i="' + i + '" data-k="' + k + '">下载</button></div>');
          });
          h.push('</div>');
        }
        h.push('</div>');
      });
      if (!list.length) h.push('<div class="am-err">没拿到任何仓库，点「刷新目录」再试一次。</div>');
      box.innerHTML = h.join('');

      const pick = $('amDlPick');
      if (pick) pick.onclick = pickSaveDir;
      const ref = $('amDlRefresh');
      if (ref) ref.onclick = () => { catItems = null; loadCatalog(); };
      const can = $('amDlCancel');
      if (can) can.onclick = cancelAll;

      box.querySelectorAll('.am-all').forEach(b => {
        b.onclick = () => {
          const i = +b.dataset.i;
          const repo = catItems[i].repo;
          enqueue((catItems[i].files || []).map((f, k) => ({ i, k, repo, file: f.name, size: f.size })));
        };
      });
      box.querySelectorAll('.am-dl').forEach(b => {
        const i = +b.dataset.i, k = +b.dataset.k;
        const it = (catItems[i].files || [])[k];
        if (it) b.onclick = () => onRowBtn(i, k, it);
      });
      updateBtns();
      if (dlCur) refreshHeader();
    }

    // 顶部「取消下载」按钮只在有任务时才有，任务状态变了要重画一次
    function refreshHeader() {
      const head = $('amCat').querySelector('.am-chead');
      if (!head) return;
      const has = dlRunning || queue.length > 0;
      let btn = head.querySelector('#amDlCancel');
      if (has && !btn) {
        btn = document.createElement('button');
        btn.className = 'ghost am-danger';
        btn.id = 'amDlCancel';
        btn.textContent = '取消下载';
        btn.onclick = cancelAll;
        head.appendChild(btn);
      } else if (!has && btn) {
        btn.remove();
      }
    }

    function updateBtns() {
      $('amCat').querySelectorAll('.am-file').forEach(row => {
        const i = +row.dataset.i, k = +row.dataset.k;
        const b = row.querySelector('.am-dl');
        if (!b) return;
        const isCur = dlCur && dlCur.i === i && dlCur.k === k;
        const inQ = queue.some(q => q.i === i && q.k === k);
        b.classList.remove('am-danger');
        if (row.classList.contains('am-done')) {
          b.textContent = '已下载'; b.disabled = true; return;
        }
        b.disabled = false;
        if (isCur) { b.textContent = '取消'; b.classList.add('am-danger'); }
        else if (inQ) { b.textContent = '取消排队'; }
        else { b.textContent = '下载'; }
      });
    }

    async function pickSaveDir() {
      setMsg('等你选保存目录…（对话框会盖在启动器上面）');
      try {
        const j = await post('/api/setup/pick-dir', { initial: dlDir || '', desc: '选模型保存目录' });
        if (!j.ok) { setMsg(j.error || '打开对话框失败', 'warn'); return ''; }
        if (!j.path) { setMsg('取消了。'); return ''; }
        dlDir = j.path;
        if ($('amDir')) $('amDir').value = dlDir;
        await renderCat();
        setMsg('之后的下载都存到 ' + dlDir);
        return dlDir;
      } catch (e) {
        setMsg('选目录失败：' + e.message, 'warn');
        return '';
      }
    }

    function rowOf(i, k) {
      return $('amCat').querySelector('.am-file[data-i="' + i + '"][data-k="' + k + '"]');
    }

    function paint(row, got, total, speed, note) {
      if (!row) return;
      const pct = total ? Math.min(100, got * 100 / total) : 0;
      const bar = row.querySelector('.am-prog i');
      const info = row.querySelector('.am-pinfo');
      if (bar) bar.style.width = pct.toFixed(1) + '%';
      if (info) {
        info.textContent = (total ? pct.toFixed(1) + '% · ' : '') + fmtSize(got) +
          (total ? ' / ' + fmtSize(total) : '') + (speed ? ' · ' + fmtSize(speed) + '/s' : '') +
          (note ? ' · ' + note : '');
      }
    }

    function onRowBtn(i, k, it) {
      if (dlCur && dlCur.i === i && dlCur.k === k) { cancelOne(); return; }
      const at = queue.findIndex(q => q.i === i && q.k === k);
      if (at >= 0) {
        queue.splice(at, 1);
        updateBtns();
        refreshHeader();
        setMsg('已把 ' + it.name + ' 从队列里去掉。');
        return;
      }
      enqueue([{ i, k, repo: catItems[i].repo, file: it.name, size: it.size }]);
    }

    async function enqueue(items) {
      items.forEach(it => {
        if (!queue.some(q => q.repo === it.repo && q.file === it.file)) queue.push(it);
      });
      if (!dlDir) {
        const ok = await pickSaveDir();
        if (!ok) { queue = []; return; }
      }
      setMsg('队列 ' + queue.length + ' 个文件，存在 ' + dlDir + '。');
      updateBtns();
      refreshHeader();
      runQueue();
    }

    async function cancelOne() {
      if (!dlJob) return;
      setMsg('取消中…');
      try { await post('/api/dl/cancel', { job: dlJob }); } catch (e) { setMsg('取消失败：' + e.message, 'warn'); }
    }

    async function cancelAll() {
      if (!dlJob && !queue.length) return;
      queue = [];
      updateBtns();
      if (!dlJob) { refreshHeader(); setMsg('队列已清空。'); return; }
      setMsg('取消中…');
      try { await post('/api/dl/cancel', { job: dlJob }); } catch (e) { setMsg('取消失败：' + e.message, 'warn'); }
    }

    async function runQueue() {
      if (dlRunning) return;
      dlRunning = true;
      lastCancel = false;
      try {
        while (queue.length) {
          const it = queue[0];
          const row = rowOf(it.i, it.k);
          setMsg('下载中 · ' + it.file + '（队列剩 ' + queue.length + ' 个）');
          let j;
          try {
            j = await post('/api/dl', { repo: it.repo, file: it.file, size: it.size, dir: dlDir });
          } catch (e) { setMsg('下载请求失败：' + e.message, 'warn'); break; }
          if (!j.ok) { setMsg(j.error || '下载没起来', 'warn'); break; }
          if (j.state === 'done') {
            if (row) { paint(row, it.size, it.size, 0, '已在目录里'); row.classList.add('am-done'); }
            queue.shift();
            updateBtns();
            continue;
          }
          dlJob = j.job;
          dlCur = it;
          updateBtns();
          refreshHeader();
          let stop = false;
          for (;;) {
            await new Promise(r => setTimeout(r, 700));
            let s;
            try { s = await asJson(await fetch('/api/dl?id=' + encodeURIComponent(j.job))); }
            catch (e) { setMsg('读下载进度失败：' + e.message, 'warn'); stop = true; break; }
            if (s.state === 'running') { paint(row, s.got, s.total, s.speed); continue; }
            if (s.state === 'done') {
              paint(row, s.total || s.got, s.total, 0, '完成');
              if (row) row.classList.add('am-done');
              setMsg('已保存：' + s.target, 'ok');
              break;
            }
            if (s.state === 'cancelled') {
              lastCancel = true;
              paint(row, s.got, s.total, 0, '已取消');
              setMsg('已取消 ' + it.file + '（已下的部分留在 .part 里，再点下载会接着下）。', 'warn');
              stop = true;
              break;
            }
            setMsg('下载失败：' + (s.error || '未知原因'), 'warn');
            paint(row, s.got, s.total, 0, '失败');
            stop = true;
            break;
          }
          dlJob = null;
          dlCur = null;
          if (stop) { queue = []; break; }
          queue.shift();
          updateBtns();
        }
      } finally {
        dlRunning = false;
        dlCur = null;
        dlJob = null;
        updateBtns();
        refreshHeader();
      }
      if (queue.length) setMsg('队列还剩 ' + queue.length + ' 个没下完，点对应文件的「下载」继续。', 'warn');
      else if (!lastCancel && dlDir) setMsg('下完了，文件在 ' + dlDir + '。点上面的「扫描」就能把它们加进模型页。', 'ok');
    }

    $('amGet').onclick = toggleCat;
    // 调试用：地址后加 #getmodel 直接展开模型目录
    if (location.hash === '#getmodel') setTimeout(toggleCat, 300);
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
