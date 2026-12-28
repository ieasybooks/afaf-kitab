(() => {
  'use strict';

  const MAX_INPUT_BYTES = 32 * 1024 * 1024;

  const dropzone = document.getElementById('patcher-dropzone');
  const fileInput = document.getElementById('patcher-file');
  const btnSamplePlex = document.getElementById('btn-patch-plex');
  const statusEl = document.getElementById('patcher-status');
  const resultBox = document.getElementById('patcher-result');
  const statsGrid = document.getElementById('patcher-stats');
  const compatNote = document.getElementById('patcher-compat-note');
  const previewInput = document.getElementById('patcher-preview');
  const btnDlTtf = document.getElementById('btn-dl-ttf');
  const btnDlWoff2 = document.getElementById('btn-dl-woff2');
  const cssOut = document.getElementById('patcher-css');
  const copyPatcherCss = document.getElementById('copy-patcher-css');
  const palButtons = document.querySelectorAll('[data-ppal]');

  if (!dropzone || !fileInput) return;

  let worker = null;
  let seqId = 0;
  let activeJobId = 0;
  let pending = new Map();
  let currentResult = null; // { jobId, slug, ttfBytes, woff2Bytes, stats }

  function ensureWorker() {
    if (worker) return worker;
    worker = new Worker('./patcher-worker.js?v=2.7');
    worker.addEventListener('message', (ev) => {
      const msg = ev.data || {};
      const entry = pending.get(msg.id);
      if (!entry) return;
      pending.delete(msg.id);
      if (msg.ok) entry.resolve(msg);
      else entry.reject(new Error(msg.error || 'Worker error'));
    });
    worker.addEventListener('error', (ev) => {
      const err = new Error(ev.message || 'WebAssembly worker error');
      for (const entry of pending.values()) entry.reject(err);
      pending.clear();
      worker.terminate();
      worker = null;
    });
    return worker;
  }

  function runWorkerTask(payload, transfer = []) {
    const id = ++seqId;
    const w = ensureWorker();
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject });
      w.postMessage({ ...payload, id }, transfer);
    });
  }

  function setStatus(msg, kind = 'info') {
    statusEl.textContent = msg;
    statusEl.className = `patcher-status status-${kind}`;
    statusEl.classList.remove('hidden');
  }

  function triggerDownload(bytes, filename, mime) {
    const blob = new Blob([bytes], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  }

  function makeSlug(familyName, subfamilyName, fallbackName) {
    const fam = (familyName || fallbackName || 'AfafFont')
      .replace(/\.[^.]+$/, '')
      .replace(/[^A-Za-z0-9_-]+/g, '')
      .trim() || 'AfafFont';
    const sub = (subfamilyName || '')
      .replace(/[^A-Za-z0-9]+/g, '')
      .trim();
    if (sub && sub.toLowerCase() !== 'regular' && !fam.toLowerCase().endsWith(sub.toLowerCase())) {
      return `${fam}-${sub}`;
    }
    return fam;
  }

  function buildCssSnippet(stats, slug) {
    const weightDecl =
      stats.is_variable && stats.wght_min != null && stats.wght_max != null
        ? `  font-weight: ${stats.wght_min} ${stats.wght_max};\n`
        : `  font-weight: ${stats.weight_class || 400};\n`;
    const styleDecl = stats.is_italic ? '  font-style: italic;\n' : '  font-style: normal;\n';
    return (
      `@font-face {\n` +
      `  font-family: "${stats.family_name}";\n` +
      `  src: url("./${slug}.woff2") format("woff2");\n` +
      weightDecl +
      styleDecl +
      `  font-display: block;\n` +
      `}\n` +
      `.arabic { font-family: "${stats.family_name}", sans-serif; }\n` +
      `/* Safari / WebKit: prevent RTL pre-wrap space splitting on textareas */\n` +
      `textarea.arabic { white-space: pre-line; }`
    );
  }

  function clearStaleResult() {
    currentResult = null;
    btnDlTtf.disabled = true;
    btnDlWoff2.disabled = true;
    resultBox.classList.add('hidden');
  }

  async function patchFontBytes(inputBytes, origFileName, requestId) {
    const thisRequest = requestId ?? ++activeJobId;
    if (thisRequest !== activeJobId) return;
    clearStaleResult();
    if (inputBytes.length === 0) {
      setStatus('ملف الخط فارغ.', 'err');
      return;
    }
    if (inputBytes.length > MAX_INPUT_BYTES) {
      setStatus('يتجاوز حجم ملف الخط الحد الأقصى المسموح به (32 MB).', 'err');
      return;
    }

    setStatus(`جارٍ ترقيع «${origFileName}» محليًا في الخلفية (WebAssembly Worker)...`, 'info');

    try {
      const copy = new Uint8Array(inputBytes);
      const res = await runWorkerTask({ type: 'patch', bytes: copy.buffer }, [copy.buffer]);

      // Drop stale response if a newer font upload started meanwhile
      if (thisRequest !== activeJobId) return;

      const ttfBytes = new Uint8Array(res.ttfBuffer);
      const stats = res.stats;
      const slug = makeSlug(stats.family_name, stats.subfamily_name, origFileName);

      // Load patched font into browser via FontFace API (validates Chrome/Firefox/Safari OTS too!)
      for (const existing of [...document.fonts]) {
        if (existing.family === 'Afaf User Font' || existing.family === '"Afaf User Font"') {
          document.fonts.delete(existing);
        }
      }
      const previewFace = new FontFace('Afaf User Font', ttfBytes);
      await previewFace.load();
      if (thisRequest !== activeJobId) return;
      document.fonts.add(previewFace);

      currentResult = { jobId: res.id, slug, ttfBytes, woff2Bytes: null, stats };
      btnDlTtf.disabled = false;
      btnDlWoff2.disabled = false;

      // Render stats cards
      const kbTtf = (ttfBytes.length / 1024).toFixed(1);
      const kindLbl = stats.is_variable
        ? `متغيّر (${stats.wght_min ?? 100}–${stats.wght_max ?? 900})`
        : `${stats.subfamily_name || 'Regular'} (${stats.weight_class || 400})`;

      statsGrid.textContent = '';
      const cards = [
        { val: `${res.elapsedMs} ms`, lbl: 'زمن الترقيع (Worker)' },
        { val: `${kbTtf} KB`, lbl: 'حجم TTF المرقع' },
        { val: `${stats.total_glyphs.toLocaleString('en-US')}`, lbl: `رمزًا (+${stats.added_glyphs.toLocaleString('en-US')})` },
        { val: stats.is_variable ? 'VF' : 'Static', lbl: kindLbl },
      ];
      for (const c of cards) {
        const div = document.createElement('div');
        div.className = 'pstat';
        const v = document.createElement('div');
        v.className = 'pstat-val';
        v.dir = 'ltr';
        v.textContent = c.val;
        const l = document.createElement('div');
        l.className = 'pstat-lbl';
        l.textContent = c.lbl;
        div.append(v, l);
        statsGrid.appendChild(div);
      }

      // Color-font & stylistic-set transparency notes
      const notes = [];
      if (!stats.has_colr_palettes) {
        notes.push('هذا الخط يحتوي مسبقًا على جدول ألوان COLR/CPAL؛ حُفظت ألوان الخط الأصلية وستظهر أشرطة الحجب بلون النص العادي.');
      }
      if (stats.host_stylistic_sets && stats.host_stylistic_sets.length > 0) {
        notes.push(`ملاحظة: الخط الأصلي يستعمل الميزات (${stats.host_stylistic_sets.join(', ')}) لبعض الأشكال البديلة، لذا تفعيلها يشغّل ميزتَي الخط الأصلي وعفاف معًا.`);
      }
      palButtons.forEach((b) => {
        b.disabled = !stats.has_colr_palettes;
      });
      if (compatNote) {
        if (notes.length > 0) {
          compatNote.textContent = notes.join(' ');
          compatNote.classList.remove('hidden');
        } else {
          compatNote.classList.add('hidden');
        }
      }

      cssOut.textContent = buildCssSnippet(stats, slug);
      resultBox.classList.remove('hidden');
      setStatus(`تم ترقيع «${stats.family_name}» (${stats.subfamily_name}) بنجاح خلال ${res.elapsedMs} مللي ثانية!`, 'ok');
    } catch (err) {
      if (thisRequest !== activeJobId) return;
      resultBox.classList.add('hidden');
      setStatus(`فشل الترقيع: ${err.message || String(err)}`, 'err');
    }
  }

  async function handleFile(file) {
    if (!file) return;
    // Assign request ID BEFORE async arrayBuffer() so earlier slow file reads can never overwrite newer picks!
    const requestId = ++activeJobId;
    clearStaleResult();
    if (file.size === 0) {
      setStatus('ملف الخط فارغ.', 'err');
      return;
    }
    if (file.size > MAX_INPUT_BYTES) {
      setStatus('يتجاوز حجم ملف الخط الحد الأقصى المسموح به (32 MB).', 'err');
      return;
    }
    try {
      const buf = new Uint8Array(await file.arrayBuffer());
      if (requestId !== activeJobId) return;
      await patchFontBytes(buf, file.name, requestId);
    } catch (err) {
      if (requestId === activeJobId) {
        clearStaleResult();
        setStatus(`تعذّر قراءة ملف الخط: ${err && err.message ? err.message : String(err)}`, 'err');
      }
    }
  }

  dropzone.addEventListener('click', () => fileInput.click());
  dropzone.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      fileInput.click();
    }
  });
  fileInput.addEventListener('change', () => {
    if (fileInput.files && fileInput.files[0]) {
      handleFile(fileInput.files[0]);
      fileInput.value = '';
    }
  });

  ['dragenter', 'dragover'].forEach((ev) => {
    dropzone.addEventListener(ev, (e) => {
      e.preventDefault();
      dropzone.classList.add('dragover');
    });
  });
  ['dragleave', 'drop'].forEach((ev) => {
    dropzone.addEventListener(ev, (e) => {
      e.preventDefault();
      dropzone.classList.remove('dragover');
    });
  });
  dropzone.addEventListener('drop', (e) => {
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) handleFile(file);
  });

  if (btnSamplePlex) {
    btnSamplePlex.addEventListener('click', async () => {
      const requestId = ++activeJobId;
      clearStaleResult();
      try {
        setStatus('جارٍ تحميل خط IBM Plex Sans Arabic للمعاينة...', 'info');
        const resp = await fetch('./fonts/IBMPlexSansArabic-Regular.woff2');
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const bytes = new Uint8Array(await resp.arrayBuffer());
        if (requestId !== activeJobId) return;
        await patchFontBytes(bytes, 'IBMPlexSansArabic-Regular.woff2', requestId);
      } catch (e) {
        if (requestId === activeJobId) {
          clearStaleResult();
          setStatus(`تعذّر تحميل خط التجربة: ${e.message}`, 'err');
        }
      }
    });
  }

  // Accessible radio/mode controls inside patcher preview
  const allModes = ['mode-default', 'mode-strict', 'mode-stars', 'mode-hint', 'mode-reveal'];
  const pmodeBtns = [...document.querySelectorAll('[data-pmode]')];
  function selectPmode(btn) {
    pmodeBtns.forEach((b) => {
      const active = b === btn;
      b.classList.toggle('active', active);
      b.setAttribute('aria-checked', String(active));
      b.tabIndex = active ? 0 : -1;
    });
    previewInput.classList.remove(...allModes);
    previewInput.classList.add(btn.dataset.pmode);
  }
  pmodeBtns.forEach((btn, i) => {
    btn.addEventListener('click', () => selectPmode(btn));
    btn.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault();
        const dir = e.key === 'ArrowLeft' ? 1 : -1; // RTL
        const next = pmodeBtns[(i + dir + pmodeBtns.length) % pmodeBtns.length];
        selectPmode(next);
        next.focus();
      }
    });
  });

  const allPals = ['pal-ink', 'pal-dark', 'pal-mist', 'pal-crimson'];
  palButtons.forEach((btn) => {
    btn.addEventListener('click', () => {
      if (btn.disabled) return;
      palButtons.forEach((b) => {
        b.classList.remove('active');
        b.setAttribute('aria-pressed', 'false');
      });
      btn.classList.add('active');
      btn.setAttribute('aria-pressed', 'true');
      previewInput.classList.remove(...allPals);
      previewInput.classList.add(btn.dataset.ppal);
    });
  });

  if (copyPatcherCss) {
    copyPatcherCss.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(cssOut.textContent);
        copyPatcherCss.textContent = 'تم النسخ';
        setTimeout(() => { copyPatcherCss.textContent = 'نسخ الكود'; }, 1600);
      } catch {
        copyPatcherCss.textContent = 'انسخ يدويًا';
      }
    });
  }

  btnDlTtf.addEventListener('click', () => {
    if (!currentResult) return;
    triggerDownload(currentResult.ttfBytes, `${currentResult.slug}.ttf`, 'font/ttf');
  });

  btnDlWoff2.addEventListener('click', async () => {
    const snap = currentResult;
    if (!snap) return;
    if (snap.woff2Bytes) {
      triggerDownload(snap.woff2Bytes, `${snap.slug}.woff2`, 'font/woff2');
      return;
    }
    const origLbl = btnDlWoff2.textContent;
    btnDlWoff2.disabled = true;
    btnDlWoff2.textContent = 'جارٍ ضغط WOFF2 في الخلفية...';
    try {
      const res = await runWorkerTask({ type: 'encode_woff2', forJobId: snap.jobId });
      const w2 = new Uint8Array(res.woff2Buffer);
      snap.woff2Bytes = w2;
      triggerDownload(w2, `${snap.slug}.woff2`, 'font/woff2');
      if (currentResult && currentResult.jobId === snap.jobId) {
        setStatus(`تم ضغط وتنزيل ${snap.slug}.woff2 (${(w2.length / 1024).toFixed(1)} KB خلال ${res.elapsedMs} ms)!`, 'ok');
      }
    } catch (e) {
      if (currentResult && currentResult.jobId === snap.jobId) {
        setStatus(`فشل ضغط WOFF2: ${e.message}`, 'err');
      }
    } finally {
      btnDlWoff2.disabled = false;
      btnDlWoff2.textContent = origLbl;
    }
  });
})();
