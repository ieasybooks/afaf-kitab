pub mod bundle;
pub mod geometry;
pub mod patcher;

use std::cell::RefCell;

use bundle::AfafBundle;
use patcher::{patch_ttf_with_bundle, PatchOutput};

/// Hard safety limits against oversized/malicious font uploads or WOFF1 zip-bombs in WASM.
pub const MAX_INPUT_FONT_BYTES: usize = 32 * 1024 * 1024;
pub const MAX_DECODED_SFNT_BYTES: usize = 64 * 1024 * 1024;

pub fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

/// Auto-decode `.woff` / `.woff2` inputs into raw SFNT `.ttf` bytes (or pass `.ttf` through unchanged),
/// enforcing strict input and decompressed memory ceilings.
pub fn decode_to_sfnt(input: &[u8]) -> Result<Vec<u8>, String> {
    if input.len() < 4 {
        return Err("File is too small to be a valid font.".into());
    }
    if input.len() > MAX_INPUT_FONT_BYTES {
        return Err(format!(
            "Font file exceeds maximum supported size ({} MB).",
            MAX_INPUT_FONT_BYTES / (1024 * 1024)
        ));
    }
    let decoded = match &input[0..4] {
        b"wOF2" => {
            // Check declared WOFF2 totalSfntSize (bytes 16..20, big-endian u32) BEFORE allocating/decoding!
            if input.len() < 48 {
                return Err("Truncated WOFF2 header.".into());
            }
            let declared_sfnt = u32::from_be_bytes([input[16], input[17], input[18], input[19]]) as usize;
            if declared_sfnt > MAX_DECODED_SFNT_BYTES {
                return Err(format!(
                    "WOFF2 declared font size ({declared_sfnt} bytes) exceeds maximum limit ({} MB).",
                    MAX_DECODED_SFNT_BYTES / (1024 * 1024)
                ));
            }
            wuff::decompress_woff2(input)
                .map_err(|e| format!("Failed to decompress WOFF2 font: {e:?}"))?
        }
        b"wOFF" => {
            // Check declared WOFF1 totalSfntSize (bytes 16..20) AND enforce cumulative budget across tables!
            if input.len() < 44 {
                return Err("Truncated WOFF header.".into());
            }
            let declared_sfnt = u32::from_be_bytes([input[16], input[17], input[18], input[19]]) as usize;
            if declared_sfnt > MAX_DECODED_SFNT_BYTES {
                return Err(format!(
                    "WOFF declared font size ({declared_sfnt} bytes) exceeds maximum limit ({} MB).",
                    MAX_DECODED_SFNT_BYTES / (1024 * 1024)
                ));
            }
            let mut cumulative_bytes: usize = 0;
            wuff::decompress_woff1_with_custom_z(input, &mut |data, expected| {
                let remaining = MAX_DECODED_SFNT_BYTES.saturating_sub(cumulative_bytes);
                if expected > remaining {
                    return Err(format!(
                        "WOFF cumulative decompressed size exceeds maximum limit ({} MB)",
                        MAX_DECODED_SFNT_BYTES / (1024 * 1024)
                    )
                    .into());
                }
                let out = miniz_oxide::inflate::decompress_to_vec_zlib_with_limit(data, expected)
                    .map_err(|e| -> Box<dyn std::error::Error> { format!("zlib error: {e:?}").into() })?;
                cumulative_bytes = cumulative_bytes.saturating_add(out.len());
                Ok(out)
            })
            .map_err(|e| format!("Failed to decompress WOFF font: {e:?}"))?
        }
        _ => input.to_vec(),
    };
    if decoded.len() > MAX_DECODED_SFNT_BYTES {
        return Err(format!(
            "Decompressed font exceeds maximum supported size ({} MB).",
            MAX_DECODED_SFNT_BYTES / (1024 * 1024)
        ));
    }
    Ok(decoded)
}

/// Patch any `.ttf`, `.woff`, or `.woff2` Arabic font using the embedded Afaf v2.1 symbolic bundle.
pub fn patch_afaf_default(
    font_bytes: &[u8],
    custom_family: Option<&str>,
) -> Result<PatchOutput, String> {
    let sfnt = decode_to_sfnt(font_bytes)?;
    let bundle = AfafBundle::load_default()?;
    patch_ttf_with_bundle(&sfnt, &bundle, custom_family)
}

/// Encode raw patched `.ttf` bytes into a `.woff2` web font using pure-Rust `woff2-rs`.
pub fn encode_ttf_to_woff2(ttf_bytes: &[u8]) -> Result<Vec<u8>, String> {
    woff2_rs::encode(ttf_bytes).map_err(|e| format!("WOFF2 encoding failed: {e}"))
}

// ---------------------------------------------------------------------------
// Zero-dependency C-ABI WASM exports (works cleanly under strict CSP!)
// ---------------------------------------------------------------------------
thread_local! {
    static LAST_RESULT: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
    static LAST_WOFF2: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
    static LAST_STATS: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
    static LAST_ERROR: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
}

/// Allocate `len` bytes in WASM linear memory for passing input buffers to `afaf_patch_font`.
/// Caller owns the allocation and MUST release it via `afaf_free(ptr, len)` with the exact same `len`.
#[no_mangle]
pub extern "C" fn afaf_alloc(len: usize) -> *mut u8 {
    if len == 0 || len > MAX_INPUT_FONT_BYTES {
        return std::ptr::null_mut();
    }
    let mut buf = Vec::<u8>::with_capacity(len);
    let ptr = buf.as_mut_ptr();
    std::mem::forget(buf);
    ptr
}

/// # Safety
/// `ptr` must have been returned by `afaf_alloc(len)` with the exact same `len` and must not have
/// been freed already. Calling with a null pointer or `len == 0` is a safe no-op.
#[no_mangle]
pub unsafe extern "C" fn afaf_free(ptr: *mut u8, len: usize) {
    if !ptr.is_null() && len > 0 {
        drop(Vec::from_raw_parts(ptr, 0, len));
    }
}

/// Patch font bytes (`.ttf`, `.woff`, or `.woff2`) at `(ptr, len)`.
///
/// # Safety
/// `ptr` must point to at least `len` valid readable bytes in WASM memory for the duration of the call.
/// Returned pointers (`afaf_result_ptr`, `afaf_stats_ptr`, `afaf_error_ptr`, `afaf_woff2_ptr`) borrow
/// thread-local buffers that remain valid until the next call to `afaf_patch_font` or `afaf_encode_last_woff2`.
///
/// Returns `0` on success or `1` on error.
#[no_mangle]
pub unsafe extern "C" fn afaf_patch_font(ptr: *const u8, len: usize) -> i32 {
    LAST_RESULT.with(|b| b.borrow_mut().clear());
    LAST_WOFF2.with(|b| b.borrow_mut().clear());
    LAST_STATS.with(|b| b.borrow_mut().clear());
    LAST_ERROR.with(|b| b.borrow_mut().clear());

    if ptr.is_null() || len == 0 {
        LAST_ERROR.with(|b| *b.borrow_mut() = b"Empty font buffer".to_vec());
        return 1;
    }
    if len > MAX_INPUT_FONT_BYTES {
        LAST_ERROR.with(|b| {
            *b.borrow_mut() = format!(
                "Font file exceeds maximum supported size ({} MB).",
                MAX_INPUT_FONT_BYTES / (1024 * 1024)
            )
            .into_bytes()
        });
        return 1;
    }
    let input = std::slice::from_raw_parts(ptr, len);
    match patch_afaf_default(input, None) {
        Ok(out) => {
            let stats_json = serde_json::to_vec(&out.stats).unwrap_or_default();
            LAST_RESULT.with(|b| *b.borrow_mut() = out.font_bytes);
            LAST_STATS.with(|b| *b.borrow_mut() = stats_json);
            0
        }
        Err(msg) => {
            LAST_ERROR.with(|b| *b.borrow_mut() = msg.into_bytes());
            1
        }
    }
}

/// Encode the most recently patched TTF (stored in LAST_RESULT) into WOFF2 on demand.
/// Returns 0 on success (read WOFF2 via `afaf_woff2_ptr/len`), or 1 on error.
#[no_mangle]
pub extern "C" fn afaf_encode_last_woff2() -> i32 {
    LAST_WOFF2.with(|b| b.borrow_mut().clear());
    LAST_ERROR.with(|b| b.borrow_mut().clear());

    let res = LAST_RESULT.with(|b| {
        let borrow = b.borrow();
        if borrow.is_empty() {
            return Err("No patched font available to encode.".to_string());
        }
        encode_ttf_to_woff2(&borrow)
    });
    match res {
        Ok(w2) => {
            LAST_WOFF2.with(|b| *b.borrow_mut() = w2);
            0
        }
        Err(msg) => {
            LAST_ERROR.with(|b| *b.borrow_mut() = msg.into_bytes());
            1
        }
    }
}

#[no_mangle]
pub extern "C" fn afaf_result_ptr() -> *const u8 {
    LAST_RESULT.with(|b| b.borrow().as_ptr())
}

#[no_mangle]
pub extern "C" fn afaf_result_len() -> usize {
    LAST_RESULT.with(|b| b.borrow().len())
}

#[no_mangle]
pub extern "C" fn afaf_woff2_ptr() -> *const u8 {
    LAST_WOFF2.with(|b| b.borrow().as_ptr())
}

#[no_mangle]
pub extern "C" fn afaf_woff2_len() -> usize {
    LAST_WOFF2.with(|b| b.borrow().len())
}

#[no_mangle]
pub extern "C" fn afaf_stats_ptr() -> *const u8 {
    LAST_STATS.with(|b| b.borrow().as_ptr())
}

#[no_mangle]
pub extern "C" fn afaf_stats_len() -> usize {
    LAST_STATS.with(|b| b.borrow().len())
}

#[no_mangle]
pub extern "C" fn afaf_error_ptr() -> *const u8 {
    LAST_ERROR.with(|b| b.borrow().as_ptr())
}

#[no_mangle]
pub extern "C" fn afaf_error_len() -> usize {
    LAST_ERROR.with(|b| b.borrow().len())
}
