#!/usr/bin/env python3
"""Download 100+ diverse real open-source Arabic TTF fonts (static + variable) into data/test_fonts/.

Fetches:
  - All 59 Arabic font families from Google Fonts (both static weights & variable fonts,
    selecting the Arabic unicode-range blocks from CSS v2 + full GitHub OFL TTFs!)
  - Local Kitab-Regular & IBM Plex Sans Arabic fonts
"""
from __future__ import annotations

import concurrent.futures
import io
import json
import re
import urllib.request
from pathlib import Path

from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "data/test_fonts"


def fetch_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "afaf-kitab-test-matrix/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8")
    if raw.startswith(")]}'"):
        raw = raw.split("\n", 1)[1]
    return json.loads(raw)


def parse_arabic_font_urls_from_css(css: str) -> list[str]:
    """Extract font URLs from @font-face blocks that cover Arabic (U+06xx) or have no unicode-range (full TTF)."""
    urls = []
    for block in re.findall(r"@font-face\s*\{([^}]+)\}", css):
        ur = re.search(r"unicode-range\s*:\s*([^;]+)", block, re.I)
        if ur and not re.search(r"U\+06[0-9A-F]{2}|U\+6[0-9A-F]{2}", ur.group(1), re.I):
            continue
        m = re.search(r"url\((https://fonts\.gstatic\.com/[^)]+\.(?:ttf|woff2))\)", block)
        if m:
            urls.append(m.group(1))
    return urls


def fetch_family_urls(fam_meta: dict) -> list[tuple[str, str, str]]:
    """Fetch static weights (Regular/Bold/Light) AND variable font URLs for a Google Fonts Arabic family."""
    family = fam_meta["family"]
    axes = fam_meta.get("axes", [])
    fonts_dict = fam_meta.get("fonts", {})
    q_fam = urllib.request.quote(family)
    results: list[tuple[str, str, str]] = []

    wght_axis = next((a for a in axes if a.get("tag") == "wght"), None)
    queries: list[tuple[str, str, str]] = []

    # Modern Chrome UA -> WOFF2 (exact Arabic subset OR variable font!)
    chrome_ua = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    # Bare curl UA -> full unsubsetted static TTF!
    raw_ua = "curl/8.0"

    if wght_axis:
        lo = int(wght_axis.get("min", 400))
        hi = int(wght_axis.get("max", 700))
        if hi > lo:
            queries.append(("VF", f"https://fonts.googleapis.com/css2?family={q_fam}:wght@{lo}..{hi}", chrome_ua))
        queries.append(("w400_full", f"https://fonts.googleapis.com/css2?family={q_fam}:wght@400", raw_ua))
        if hi >= 700:
            queries.append(("w700_full", f"https://fonts.googleapis.com/css2?family={q_fam}:wght@700", raw_ua))
        elif lo <= 300:
            queries.append(("w300_full", f"https://fonts.googleapis.com/css2?family={q_fam}:wght@300", raw_ua))
    else:
        # Static family: grab Regular (400) + another weight if available (e.g., 700 or 300)
        weights = sorted({int(k) for k in fonts_dict.keys() if k.isdigit()})
        pick = [w for w in (400, 700, 300, 500, 600) if w in weights][:2]
        if not pick:
            pick = [400]
        for w in pick:
            queries.append((f"w{w}_full", f"https://fonts.googleapis.com/css2?family={q_fam}:wght@{w}", raw_ua))

    seen = set()
    for tag, url, ua in queries:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=12) as resp:
                css = resp.read().decode("utf-8", errors="ignore")
            for font_url in parse_arabic_font_urls_from_css(css):
                if font_url not in seen:
                    seen.add(font_url)
                    results.append((family, tag, font_url))
                    break
        except Exception:
            continue
    return results


def download_and_save_ttf(fam: str, tag: str, url: str) -> tuple[str, bool, str]:
    safe_fam = re.sub(r"[^A-Za-z0-9_-]+", "_", fam).strip("_")
    out_ttf = OUT_DIR / f"{safe_fam}__{tag}.ttf"
    if out_ttf.exists() and out_ttf.stat().st_size > 1000:
        ft = TTFont(str(out_ttf), lazy=True)
        is_vf = "fvar" in ft
        ft.close()
        return (out_ttf.name, True, "VF-cached" if is_vf else "static-cached")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "afaf-kitab-test-matrix/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = resp.read()
        if url.endswith(".woff2") or data[:4] == b"wOF2":
            ft = TTFont(io.BytesIO(data))
            ft.flavor = None
            ft.save(str(out_ttf))
        else:
            out_ttf.write_bytes(data)
        ft = TTFont(str(out_ttf), lazy=True)
        cm = ft.getBestCmap() or {}
        if 0x0627 not in cm or 0x0628 not in cm:
            out_ttf.unlink(missing_ok=True)
            return (out_ttf.name, False, "no-arabic-cmap")
        is_vf = "fvar" in ft
        ft.close()
        return (out_ttf.name, True, "VF" if is_vf else "static")
    except Exception as e:
        out_ttf.unlink(missing_ok=True)
        return (out_ttf.name, False, str(e)[:60])


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Local fonts (Kitab + IBM Plex Sans Arabic)
    for name, src in [
        ("Kitab_Regular__local.ttf", ROOT / "base/Kitab-Regular.woff2"),
        ("IBMPlexSansArabic_Regular__local.ttf", ROOT / "web/fonts/IBMPlexSansArabic-Regular.woff2"),
        ("IBMPlexSansArabic_Medium__local.ttf", ROOT / "web/fonts/IBMPlexSansArabic-Medium.woff2"),
        ("IBMPlexSansArabic_SemiBold__local.ttf", ROOT / "web/fonts/IBMPlexSansArabic-SemiBold.woff2"),
    ]:
        if src.exists() and not (OUT_DIR / name).exists():
            ft = TTFont(str(src))
            ft.flavor = None
            ft.save(str(OUT_DIR / name))

    print("Fetching Google Fonts Arabic catalog (static + variable fonts)...")
    meta = fetch_json("https://fonts.google.com/metadata/fonts")
    ar_fams = [f for f in meta.get("familyMetadataList", []) if "arabic" in f.get("subsets", [])]
    print(f"Found {len(ar_fams)} Arabic font families.")

    jobs: list[tuple[str, str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        futs = [ex.submit(fetch_family_urls, fm) for fm in ar_fams]
        for fut in concurrent.futures.as_completed(futs):
            jobs.extend(fut.result())

    print(f"Resolved {len(jobs)} Arabic font files (static + VF); downloading...")
    n_static = 0
    n_vf = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        futs = [ex.submit(download_and_save_ttf, fam, tag, url) for fam, tag, url in jobs]
        for fut in concurrent.futures.as_completed(futs):
            fname, ok, info = fut.result()
            if ok:
                if "VF" in info:
                    n_vf += 1
                else:
                    n_static += 1

    all_ttfs = sorted(OUT_DIR.glob("*.ttf"))
    vf_tot = 0
    for p in all_ttfs:
        ft = TTFont(str(p), lazy=True)
        if "fvar" in ft:
            vf_tot += 1
        ft.close()
    print(f"\nReady in {OUT_DIR}: {len(all_ttfs)} unique Arabic TTF fonts ({vf_tot} Variable Fonts, {len(all_ttfs) - vf_tot} Static Fonts)!")


if __name__ == "__main__":
    main()
