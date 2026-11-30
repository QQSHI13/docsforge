"""Render the social preview through Chromium at 2x, then downsample.

cairosvg rasterises text with weak antialiasing and silently drops weights it
cannot match (800 -> Regular), which is why the first PNG looked soft when
GitHub scaled it. Chromium uses the real font engine and hinting.
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path("/home/qq/.openclaw/workspace/projects/docsforge/docs/docs/assets/images")
SVG = ROOT / "social-preview.svg"
PNG = ROOT / "social-preview.png"
SCALE = 2  # render 2x, downsample with LANCZOS for crisp edges


def main() -> None:
    svg_text = SVG.read_text(encoding="utf-8")
    html = f"""<!doctype html><html><head>
<style>
  html,body{{margin:0;padding:0;background:#0b1119;}}
  svg{{display:block;width:1280px;height:640px;}}
</style></head><body>{svg_text}</body></html>"""

    tmp = ROOT.parent / "_render.html"
    tmp.write_text(html, encoding="utf-8")

    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/usr/bin/thorium-browser",
            args=["--force-device-scale-factor=2", "--font-render-hinting=full"],
        )
        page = browser.new_page(
            viewport={"width": 1280, "height": 640},
            device_scale_factor=SCALE,
        )
        page.goto(tmp.as_uri(), wait_until="networkidle")
        page.wait_for_timeout(700)
        page.screenshot(path=str(ROOT / "_render@2x.png"))
        browser.close()
    tmp.unlink(missing_ok=True)

    from PIL import Image
    hi = Image.open(ROOT / "_render@2x.png").convert("RGB")
    print("2x size:", hi.size)
    out = hi.resize((1280, 640), Image.LANCZOS)
    out.save(PNG, "PNG", optimize=True)
    (ROOT / "_render@2x.png").unlink(missing_ok=True)
    print("final:", PNG, PNG.stat().st_size, "bytes")


if __name__ == "__main__":
    sys.exit(main())
