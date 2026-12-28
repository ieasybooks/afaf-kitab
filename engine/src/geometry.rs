use std::f64::consts::PI;

use read_fonts::{
    tables::{
        glyf::Glyph as ReadGlyph,
        gvar::Gvar as ReadGvar,
        loca::Loca as ReadLoca,
    },
    types::GlyphId,
    FontRead, FontRef, TableProvider,
};
use write_fonts::{
    dump_table,
    tables::glyf::{Bbox, Contour, SimpleGlyph},
    tables::loca::LocaFormat,
};

#[derive(Debug, Clone, Copy)]
pub struct BarMetrics {
    pub upm: u16,
    pub y0: i16,
    pub y1: i16,
    pub radius: i16,
    pub overlap: i16,
    pub pad: i16,
    pub star_adv: u16,
    pub star_cy: i16,
    pub star_r_outer: i16,
    pub star_r_inner: i16,
}

/// Derive proportional redaction bar & star metrics directly from the target font's UPM & Arabic outlines.
pub fn compute_bar_metrics(font: &FontRef<'_>) -> BarMetrics {
    let upm = font.head().map(|h| h.units_per_em()).unwrap_or(1000).max(256);
    let scale = upm as f64 / 2048.0;

    // Sample Arabic letter bounding boxes if glyf/loca are available to calibrate bar height naturally
    let mut alif_top: Option<i16> = None;
    let mut body_tops: Vec<i16> = Vec::new();
    let mut body_bots: Vec<i16> = Vec::new();

    if let (Ok(cmap), Ok(loca), Ok(glyf)) = (font.cmap(), font.loca(None), font.glyf()) {
        if let Some(gid) = cmap.map_codepoint(0x0627u32) {
            if let Ok(Some(g)) = loca.get_glyf(gid, &glyf) {
                alif_top = Some(g.y_max());
            }
        }
        for cp in [0x0628u32, 0x062A, 0x0633, 0x0645, 0x0647, 0x0648, 0x0646] {
            if let Some(gid) = cmap.map_codepoint(cp) {
                if let Ok(Some(g)) = loca.get_glyf(gid, &glyf) {
                    body_tops.push(g.y_max());
                    body_bots.push(g.y_min());
                }
            }
        }
    }

    // Calibrate y1 (~76% of alif top, clamped within clean UPM bounds) and y0 (gentle descender coverage)
    let default_y1 = (1000.0 * scale).round() as i16;
    let default_y0 = (-140.0 * scale).round() as i16;

    let y1 = if let Some(at) = alif_top {
        let est = (at as f64 * 0.78).round() as i16;
        est.clamp((upm as f64 * 0.38) as i16, (upm as f64 * 0.62) as i16)
    } else if !body_tops.is_empty() {
        body_tops.sort();
        let med = body_tops[body_tops.len() / 2];
        ((med as f64 * 1.15).round() as i16)
            .clamp((upm as f64 * 0.38) as i16, (upm as f64 * 0.60) as i16)
    } else {
        default_y1
    };

    let y0 = if !body_bots.is_empty() {
        body_bots.sort();
        let p25 = body_bots[body_bots.len() / 4];
        let est = (p25 as f64 * 0.35).round() as i16;
        est.clamp(-((upm as f64 * 0.14) as i16), -((upm as f64 * 0.04) as i16))
    } else {
        default_y0
    };

    let height = (y1 - y0).max((upm as f64 * 0.35) as i16);
    let radius = ((height as f64 * 0.17).round() as i16).max(20);
    let overlap = ((upm as f64 * 0.047).round() as i16).max(40);
    let pad = ((upm as f64 * 0.020).round() as i16).max(16);

    let star_cy = ((y0 as f64 + y1 as f64) * 0.5).round() as i16;
    let star_r_outer = ((height as f64 * 0.24).round() as i16).max(40);
    let star_r_inner = ((star_r_outer as f64 * 0.43).round() as i16).max(18);
    let star_adv = ((upm as f64 * 0.36).round() as u16).max(120);

    BarMetrics {
        upm,
        y0,
        y1,
        radius,
        overlap,
        pad,
        star_adv,
        star_cy,
        star_r_outer,
        star_r_inner,
    }
}

fn build_polygon_simple_glyph(pts: &[(i16, i16)]) -> SimpleGlyph {
    use read_fonts::tables::glyf::CurvePoint;

    let mut clean: Vec<(i16, i16)> = Vec::with_capacity(pts.len());
    for &p in pts {
        if clean.last().copied() != Some(p) {
            clean.push(p);
        }
    }
    if clean.len() > 1 && clean.first() == clean.last() {
        clean.pop();
    }

    let mut x_min = i16::MAX;
    let mut y_min = i16::MAX;
    let mut x_max = i16::MIN;
    let mut y_max = i16::MIN;
    let mut curve_pts = Vec::with_capacity(clean.len());
    for (x, y) in clean {
        x_min = x_min.min(x);
        y_min = y_min.min(y);
        x_max = x_max.max(x);
        y_max = y_max.max(y);
        curve_pts.push(CurvePoint::on_curve(x, y));
    }

    SimpleGlyph {
        bbox: Bbox {
            x_min,
            y_min,
            x_max,
            y_max,
        },
        contours: vec![Contour::from(curve_pts)],
        instructions: Vec::new(),
    }
}

fn rounded_rect_points(x0: f64, y0: f64, x1: f64, y1: f64, r_left: f64, r_right: f64) -> Vec<(i16, i16)> {
    let half_h = ((y1 - y0) * 0.5).max(1.0);
    let half_w = ((x1 - x0) * 0.5).max(1.0);
    let rl = r_left.min(half_h).min(half_w).max(0.0);
    let rr = r_right.min(half_h).min(half_w).max(0.0);
    let mut pts: Vec<(i16, i16)> = Vec::new();

    let push_arc = |pts: &mut Vec<(i16, i16)>, cx: f64, cy: f64, r: f64, a0: f64, a1: f64| {
        let steps = 5;
        for k in 0..=steps {
            let ang = a0 + (a1 - a0) * (k as f64 / steps as f64);
            pts.push(((cx + r * ang.cos()).round() as i16, (cy + r * ang.sin()).round() as i16));
        }
    };

    // Clockwise TrueType outer contour
    if rl > 0.5 {
        push_arc(&mut pts, x0 + rl, y0 + rl, rl, -PI / 2.0, -PI);
        push_arc(&mut pts, x0 + rl, y1 - rl, rl, PI, PI / 2.0);
    } else {
        pts.push((x0.round() as i16, y0.round() as i16));
        pts.push((x0.round() as i16, y1.round() as i16));
    }

    if rr > 0.5 {
        push_arc(&mut pts, x1 - rr, y1 - rr, rr, PI / 2.0, 0.0);
        push_arc(&mut pts, x1 - rr, y0 + rr, rr, 0.0, -PI / 2.0);
    } else {
        pts.push((x1.round() as i16, y1.round() as i16));
        pts.push((x1.round() as i16, y0.round() as i16));
    }

    pts
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum CapMode {
    Start,
    Mid,
    End,
    Single,
}

/// Build a TrueType SimpleGlyph for a seamless RTL redaction bar segment.
pub fn make_bar_glyph(adv: u16, cap: CapMode, m: BarMetrics) -> SimpleGlyph {
    let adv_f = adv as f64;
    let y0 = m.y0 as f64;
    let y1 = m.y1 as f64;
    let r = m.radius as f64;
    let ov = m.overlap as f64;
    let pad = (m.pad as f64).min(adv_f * 0.22);

    let pts = match cap {
        CapMode::Start => rounded_rect_points(-ov, y0, (adv_f - pad).max(40.0), y1, 0.0, r),
        CapMode::Mid => rounded_rect_points(-ov, y0, adv_f + ov, y1, 0.0, 0.0),
        CapMode::End => rounded_rect_points(pad, y0, adv_f + ov, y1, r, 0.0),
        CapMode::Single => rounded_rect_points(pad, y0, (adv_f - pad).max(pad + 40.0), y1, r, r),
    };
    build_polygon_simple_glyph(&pts)
}

/// Build a crisp 6-point typographic star TrueType SimpleGlyph.
pub fn make_star_glyph(m: BarMetrics) -> SimpleGlyph {
    let cx = m.star_adv as f64 * 0.5;
    let cy = m.star_cy as f64;
    let n_pts = 6;
    let mut pts = Vec::with_capacity(n_pts * 2);
    for i in 0..(n_pts * 2) {
        let ang = PI / 2.0 - (i as f64) * (PI / n_pts as f64);
        let r = if i % 2 == 0 {
            m.star_r_outer as f64
        } else {
            m.star_r_inner as f64
        };
        pts.push(((cx + r * ang.cos()).round() as i16, (cy + r * ang.sin()).round() as i16));
    }
    build_polygon_simple_glyph(&pts)
}

/// Build a zero-area, non-empty self-canceling 2x2 glyph for trailing COLR 0xFFFF reset layers.
///
/// Workaround for Apple WebKit Bug #304249 / #281739 (affecting Safari 18.0-18.3, Safari
/// 26.2-26.3.1, and wide-gamut display-p3/oklch text colors even in Safari 27.0.1), where
/// replaying a cached GlyphDisplayList ending on a COLR palette color leaks that fill color into
/// subsequent lines/elements. Placing two identical opposite-winding contours (CW + CCW) centered
/// at `(cx, cy)` inside the solid bar/star interior gives a non-empty glyf/bbox/CGPath so CoreText
/// emits SetState(foreground) without painting any pixel in antialiased NonZero (+1 - 1 = 0) or
/// EvenOdd (2 mod 2 = 0) rasterizers (legacy 1-bit monochrome dropout modes may still ink it).
pub fn make_colr_reset_glyph(cx: i16, cy: i16) -> SimpleGlyph {
    use read_fonts::tables::glyf::CurvePoint;

    let x0 = cx.saturating_sub(1);
    let y0 = cy.saturating_sub(1);
    let x1 = cx.saturating_add(1);
    let y1 = cy.saturating_add(1);

    let cw = Contour::from(vec![
        CurvePoint::on_curve(x0, y0),
        CurvePoint::on_curve(x0, y1),
        CurvePoint::on_curve(x1, y1),
        CurvePoint::on_curve(x1, y0),
    ]);
    let ccw = Contour::from(vec![
        CurvePoint::on_curve(x0, y0),
        CurvePoint::on_curve(x1, y0),
        CurvePoint::on_curve(x1, y1),
        CurvePoint::on_curve(x0, y1),
    ]);
    SimpleGlyph {
        bbox: Bbox {
            x_min: x0,
            y_min: y0,
            x_max: x1,
            y_max: y1,
        },
        contours: vec![cw, ccw],
        instructions: Vec::new(),
    }
}

/// Append empty and SimpleGlyph entries to an existing `glyf` + `loca` pair WITHOUT touching
/// or re-encoding a single byte of any original glyph (100% hinting & composite lossless!).
/// Always emits Long (32-bit) `loca` format so large fonts never overflow 16-bit offsets.
pub fn append_glyf_loca_lossless(
    font: &FontRef<'_>,
    old_num_glyphs: usize,
    new_glyphs: &[Option<SimpleGlyph>],
) -> Result<(Vec<u8>, Vec<u8>, LocaFormat, u16, u16), String> {
    let orig_glyf_bytes = font
        .table_data(read_fonts::types::Tag::new(b"glyf"))
        .ok_or("Missing glyf table")?
        .as_bytes();
    let orig_loca = font.loca(None).map_err(|e| format!("Cannot read loca: {e}"))?;

    // Extract original offsets (length = old_num_glyphs + 1)
    let mut offsets: Vec<u32> = Vec::with_capacity(old_num_glyphs + new_glyphs.len() + 1);
    match orig_loca {
        ReadLoca::Short(slice) => {
            for i in 0..=old_num_glyphs {
                let off = slice
                    .get(i)
                    .map(|v| (v.get() as u32) * 2)
                    .unwrap_or(orig_glyf_bytes.len() as u32);
                offsets.push(off);
            }
        }
        ReadLoca::Long(slice) => {
            for i in 0..=old_num_glyphs {
                let off = slice
                    .get(i)
                    .map(|v| v.get())
                    .unwrap_or(orig_glyf_bytes.len() as u32);
                offsets.push(off);
            }
        }
    }

    // Copy original glyf bytes up to orig_end WITHOUT mutating offsets[old_num_glyphs]!
    // Chrome's strict OTS rejects any extra zero bytes appended inside a composite glyph's slice.
    // Long (32-bit) `loca` allows arbitrary byte offsets, so keeping exact `orig_end` is 100% lossless!
    let orig_end = (*offsets.last().unwrap_or(&0) as usize).min(orig_glyf_bytes.len());
    let mut glyf_out = Vec::with_capacity(orig_end + new_glyphs.len() * 8 + 4096);
    glyf_out.extend_from_slice(&orig_glyf_bytes[..orig_end]);

    let mut max_new_points: u16 = 0;
    let mut max_new_contours: u16 = 0;

    for g_opt in new_glyphs {
        if let Some(sg) = g_opt {
            let bytes = dump_table(sg).map_err(|e| format!("Failed serializing SimpleGlyph: {e}"))?;
            let pts: u16 = sg.contours.iter().map(|c| c.len() as u16).sum();
            max_new_points = max_new_points.max(pts);
            max_new_contours = max_new_contours.max(sg.contours.len() as u16);

            // Pad to 4-byte boundary cleanly ONLY on SimpleGlyphs we own (never inside an original composite!)
            glyf_out.extend_from_slice(&bytes);
            while glyf_out.len() % 4 != 0 {
                glyf_out.push(0);
            }
            offsets.push(glyf_out.len() as u32);
        } else {
            // Empty glyph: start == end (0 bytes!)
            offsets.push(glyf_out.len() as u32);
        }
    }

    // Ensure glyf is never 0 bytes (OTS requires non-empty glyf)
    if glyf_out.is_empty() {
        glyf_out.extend_from_slice(&[0u8; 4]);
    }

    // Encode loca as Format 1 (32-bit big-endian offsets)
    let mut loca_out = Vec::with_capacity(offsets.len() * 4);
    for off in offsets {
        loca_out.extend_from_slice(&off.to_be_bytes());
    }

    Ok((glyf_out, loca_out, LocaFormat::Long, max_new_points, max_new_contours))
}

/// Losslessly pad an existing TrueType Variable Font `gvar` table with `added_glyphs` empty
/// (zero-delta) glyph variation entries so `gvar.glyphCount == maxp.numGlyphs` passes OTS!
pub fn pad_gvar_lossless(font: &FontRef<'_>, added_glyphs: usize) -> Result<Option<Vec<u8>>, String> {
    let Some(raw_data) = font.table_data(read_fonts::types::Tag::new(b"gvar")) else {
        return Ok(None);
    };
    let bytes = raw_data.as_bytes();
    if bytes.len() < 20 {
        return Err("Corrupt gvar table (< 20 bytes)".into());
    }

    // Parse header directly per OpenType gvar spec
    let major = u16::from_be_bytes([bytes[0], bytes[1]]);
    let minor = u16::from_be_bytes([bytes[2], bytes[3]]);
    let axis_count = u16::from_be_bytes([bytes[4], bytes[5]]);
    let shared_tuple_count = u16::from_be_bytes([bytes[6], bytes[7]]);
    let shared_tuples_offset = u32::from_be_bytes([bytes[8], bytes[9], bytes[10], bytes[11]]) as usize;
    let old_glyph_count = u16::from_be_bytes([bytes[12], bytes[13]]) as usize;
    let old_flags = u16::from_be_bytes([bytes[14], bytes[15]]);
    let data_array_offset = u32::from_be_bytes([bytes[16], bytes[17], bytes[18], bytes[19]]) as usize;

    let new_glyph_count = old_glyph_count + added_glyphs;
    if new_glyph_count > u16::MAX as usize {
        return Err("Total glyphs exceed 65535 for gvar".into());
    }

    let is_long = (old_flags & 1) != 0;
    let old_off_entry_size = if is_long { 4 } else { 2 };
    let old_off_array_len = (old_glyph_count + 1) * old_off_entry_size;
    if 20 + old_off_array_len > bytes.len() {
        return Err("Truncated gvar offset array".into());
    }

    let mut offsets: Vec<u32> = Vec::with_capacity(new_glyph_count + 1);
    for i in 0..=old_glyph_count {
        let p = 20 + i * old_off_entry_size;
        let off = if is_long {
            u32::from_be_bytes([bytes[p], bytes[p + 1], bytes[p + 2], bytes[p + 3]])
        } else {
            (u16::from_be_bytes([bytes[p], bytes[p + 1]]) as u32) * 2
        };
        offsets.push(off);
    }
    let last_off = *offsets.last().unwrap_or(&0);
    for _ in 0..added_glyphs {
        offsets.push(last_off);
    }

    // Preserve everything after the offset array (sharedTuples + glyphVariationData) verbatim!
    let tail_start = 20 + old_off_array_len;
    let tail_bytes = &bytes[tail_start..];

    // Always write 32-bit offsets (flags = old_flags | 1) to avoid any 16-bit odd-length/size limits
    let new_flags = old_flags | 1;
    let new_off_array_len = (new_glyph_count + 1) * 4;
    let shift = new_off_array_len as isize - old_off_array_len as isize;

    let new_shared_tuples_off = if shared_tuples_offset >= tail_start {
        (shared_tuples_offset as isize + shift) as u32
    } else {
        shared_tuples_offset as u32
    };
    let new_data_array_off = if data_array_offset >= tail_start {
        (data_array_offset as isize + shift) as u32
    } else {
        data_array_offset as u32
    };

    let mut out = Vec::with_capacity(20 + new_off_array_len + tail_bytes.len());
    out.extend_from_slice(&major.to_be_bytes());
    out.extend_from_slice(&minor.to_be_bytes());
    out.extend_from_slice(&axis_count.to_be_bytes());
    out.extend_from_slice(&shared_tuple_count.to_be_bytes());
    out.extend_from_slice(&new_shared_tuples_off.to_be_bytes());
    out.extend_from_slice(&(new_glyph_count as u16).to_be_bytes());
    out.extend_from_slice(&new_flags.to_be_bytes());
    out.extend_from_slice(&new_data_array_off.to_be_bytes());
    for off in offsets {
        out.extend_from_slice(&off.to_be_bytes());
    }
    out.extend_from_slice(tail_bytes);

    // Quick sanity check that read_fonts parses our padded gvar cleanly!
    let _ = ReadGvar::read(read_fonts::FontData::new(&out))
        .map_err(|e| format!("Padded gvar verification failed: {e}"))?;

    Ok(Some(out))
}

#[allow(dead_code)]
fn _check_glyph_import(_: ReadGlyph<'_>, _: GlyphId) {}
