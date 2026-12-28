use std::env;
use std::fs;
use std::process;
use std::time::Instant;

use afaf_engine::bundle::AfafBundle;
use afaf_engine::patcher::patch_ttf_with_bundle;
use afaf_engine::{decode_to_sfnt, encode_ttf_to_woff2};

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 3 {
        eprintln!("Usage: afaf-patch <input.ttf|woff|woff2> <output.ttf> [--woff2 <output.woff2>] [--bundle <afaf_bundle.json>] [--name <Family>]");
        process::exit(2);
    }
    let input_path = &args[1];
    let output_path = &args[2];
    let mut bundle_path: Option<&str> = None;
    let mut custom_name: Option<&str> = None;
    let mut woff2_path: Option<&str> = None;

    let mut i = 3;
    while i < args.len() {
        match args[i].as_str() {
            "--bundle" if i + 1 < args.len() => {
                bundle_path = Some(&args[i + 1]);
                i += 2;
            }
            "--name" if i + 1 < args.len() => {
                custom_name = Some(&args[i + 1]);
                i += 2;
            }
            "--woff2" if i + 1 < args.len() => {
                woff2_path = Some(&args[i + 1]);
                i += 2;
            }
            other => {
                eprintln!("Unknown argument: {other}");
                process::exit(2);
            }
        }
    }

    let t0 = Instant::now();
    let raw_bytes = fs::read(input_path).unwrap_or_else(|e| {
        eprintln!("Error reading {input_path}: {e}");
        process::exit(1);
    });
    let font_bytes = decode_to_sfnt(&raw_bytes).unwrap_or_else(|e| {
        eprintln!("Error decoding font {input_path}: {e}");
        process::exit(1);
    });

    let bundle = match bundle_path {
        Some(p) => {
            let s = fs::read_to_string(p).unwrap_or_else(|e| {
                eprintln!("Error reading bundle {p}: {e}");
                process::exit(1);
            });
            AfafBundle::from_json(&s)
        }
        None => AfafBundle::load_default(),
    }
    .unwrap_or_else(|e| {
        eprintln!("Bundle error: {e}");
        process::exit(1);
    });

    let out = patch_ttf_with_bundle(&font_bytes, &bundle, custom_name).unwrap_or_else(|e| {
        eprintln!("Patch failed: {e}");
        process::exit(1);
    });

    fs::write(output_path, &out.font_bytes).unwrap_or_else(|e| {
        eprintln!("Error writing {output_path}: {e}");
        process::exit(1);
    });

    if let Some(wp) = woff2_path {
        let w2 = encode_ttf_to_woff2(&out.font_bytes).unwrap_or_else(|e| {
            eprintln!("WOFF2 encode failed: {e}");
            process::exit(1);
        });
        fs::write(wp, &w2).unwrap_or_else(|e| {
            eprintln!("Error writing {wp}: {e}");
            process::exit(1);
        });
    }

    let ms = t0.elapsed().as_secs_f64() * 1000.0;
    println!(
        "{}",
        serde_json::json!({
            "ok": true,
            "elapsed_ms": (ms * 10.0).round() / 10.0,
            "stats": out.stats,
        })
    );
}
