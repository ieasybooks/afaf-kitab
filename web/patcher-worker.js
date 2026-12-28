'use strict';

const MAX_INPUT_BYTES = 32 * 1024 * 1024;

let wasmInst = null;
let wasmInitPromise = null;
let lastJobId = 0;
let jobChain = Promise.resolve();

async function ensureWasm() {
  if (wasmInst) return wasmInst;
  if (!wasmInitPromise) {
    wasmInitPromise = (async () => {
      const resp = await fetch('./afaf_engine.wasm?v=2.7');
      if (!resp.ok) throw new Error(`HTTP ${resp.status} loading afaf_engine.wasm`);
      const bytes = await resp.arrayBuffer();
      const { instance } = await WebAssembly.instantiate(bytes, {});
      wasmInst = instance.exports;
      return wasmInst;
    })().catch((err) => {
      wasmInitPromise = null;
      wasmInst = null;
      throw err;
    });
  }
  return wasmInitPromise;
}

function readWasmBytes(mem, ptr, len) {
  return new Uint8Array(mem.buffer.slice(ptr, ptr + len));
}

function readWasmString(mem, ptr, len) {
  return new TextDecoder('utf-8').decode(readWasmBytes(mem, ptr, len));
}

async function handleMessage(msg) {
  const { id, type } = msg;
  try {
    if (type === 'patch') {
      const inputBytes = new Uint8Array(msg.bytes);
      if (inputBytes.length === 0) {
        throw new Error('ملف الخط فارغ.');
      }
      if (inputBytes.length > MAX_INPUT_BYTES) {
        throw new Error('يتجاوز حجم ملف الخط الحد الأقصى المسموح به (32 MB).');
      }

      const wasm = await ensureWasm();
      const t0 = performance.now();
      let ptr = 0;
      let rc = 1;
      try {
        ptr = wasm.afaf_alloc(inputBytes.length);
        if (!ptr) {
          throw new Error('تعذّر حجز الذاكرة داخل WebAssembly لهذا الملف.');
        }
        new Uint8Array(wasm.memory.buffer, ptr, inputBytes.length).set(inputBytes);
        rc = wasm.afaf_patch_font(ptr, inputBytes.length);
      } catch (err) {
        // Reset trapped/corrupted WASM instance so future jobs recover cleanly!
        wasmInst = null;
        wasmInitPromise = null;
        lastJobId = 0;
        throw err;
      } finally {
        if (ptr && wasmInst) {
          wasm.afaf_free(ptr, inputBytes.length);
        }
      }

      if (rc !== 0) {
        const errMsg = readWasmString(wasm.memory, wasm.afaf_error_ptr(), wasm.afaf_error_len());
        throw new Error(errMsg || 'تعذّر ترقيع هذا الخط.');
      }

      const elapsedMs = Math.round(performance.now() - t0);
      const ttfBytes = readWasmBytes(wasm.memory, wasm.afaf_result_ptr(), wasm.afaf_result_len());
      const statsJson = readWasmString(wasm.memory, wasm.afaf_stats_ptr(), wasm.afaf_stats_len());
      const stats = JSON.parse(statsJson);
      lastJobId = id;

      self.postMessage(
        { id, ok: true, type: 'patch', elapsedMs, stats, ttfBuffer: ttfBytes.buffer },
        [ttfBytes.buffer]
      );
      return;
    }

    if (type === 'encode_woff2') {
      if (!wasmInst || msg.forJobId !== lastJobId) {
        throw new Error('تغيّر الخط الحالي قبل اكتمال الضغط؛ يرجى إعادة الضغط للخط المعروض الآن.');
      }
      const wasm = wasmInst;
      const t0 = performance.now();
      let rc = 1;
      try {
        rc = wasm.afaf_encode_last_woff2();
      } catch (err) {
        wasmInst = null;
        wasmInitPromise = null;
        lastJobId = 0;
        throw err;
      }
      if (rc !== 0) {
        const errMsg = readWasmString(wasm.memory, wasm.afaf_error_ptr(), wasm.afaf_error_len());
        throw new Error(errMsg || 'تعذّر ضغط WOFF2.');
      }
      const elapsedMs = Math.round(performance.now() - t0);
      const w2Bytes = readWasmBytes(wasm.memory, wasm.afaf_woff2_ptr(), wasm.afaf_woff2_len());
      self.postMessage(
        { id, ok: true, type: 'encode_woff2', forJobId: msg.forJobId, elapsedMs, woff2Buffer: w2Bytes.buffer },
        [w2Bytes.buffer]
      );
    }
  } catch (err) {
    self.postMessage({ id, ok: false, type, error: err && err.message ? err.message : String(err) });
  }
}

// Serialize ALL worker operations strictly in FIFO order so WASM is fetched once and jobs never race!
self.addEventListener('message', (ev) => {
  const msg = ev.data || {};
  jobChain = jobChain.then(() => handleMessage(msg));
});
