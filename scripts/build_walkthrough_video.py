"""Build a crisp 1280x720 H.264 MP4 walkthrough video of the 3-service procurement stack.

Uses real committed screenshots from BOMGuard, FlowEngine, and AutoForge plus the
P7 single-origin gateway portal screenshot, framed with editorial chapter headers and
verified metric callouts, then encoded via ffmpeg with xfade transitions.

Run from autoforge repository:
    .venv/Scripts/python.exe scripts/build_walkthrough_video.py
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
PORTFOLIO = ROOT.parent
W, H = 1280, 720

FONT_PATHS = [
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
]
FONT_BOLD_PATHS = [
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
]
FONT_MONO_PATHS = [
    r"C:\Windows\Fonts\consola.ttf",
    r"C:\Windows\Fonts\cour.ttf",
]


def load_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for p in candidates:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def draw_title_card(
    out_path: Path, eyebrow: str, title: str, subtitle: str, pills: list[str], footer: str
) -> None:
    img = Image.new("RGB", (W, H), "#0b1220")
    d = ImageDraw.Draw(img)

    # Subtle accent bar at top
    d.rectangle([0, 0, W, 6], fill="#2563eb")
    # Decorative subtle grid box
    d.rounded_rectangle([64, 68, W - 64, H - 68], radius=20, fill="#111c33", outline="#1e3a5f", width=2)

    f_eye = load_font(FONT_MONO_PATHS, 18)
    f_title = load_font(FONT_BOLD_PATHS, 46)
    f_sub = load_font(FONT_PATHS, 23)
    f_pill = load_font(FONT_BOLD_PATHS, 18)
    f_foot = load_font(FONT_MONO_PATHS, 17)

    d.text((112, 128), eyebrow, fill="#38bdf8", font=f_eye)

    # Title (up to 2 lines)
    y = 178
    for line in title.split("\n"):
        d.text((112, y), line, fill="#f8fafc", font=f_title)
        y += 58

    y += 14
    for line in subtitle.split("\n"):
        d.text((112, y), line, fill="#cbd5e1", font=f_sub)
        y += 34

    # Metric pills
    px, py = 112, 460
    for pill in pills:
        bbox = d.textbbox((0, 0), pill, font=f_pill)
        pw = (bbox[2] - bbox[0]) + 34
        if px + pw > W - 112:
            px = 112
            py += 50
        d.rounded_rectangle([px, py, px + pw, py + 38], radius=10, fill="#1e293b", outline="#38bdf8", width=1)
        d.text((px + 17, py + 8), pill, fill="#e0f2fe", font=f_pill)
        px += pw + 14

    d.text((112, H - 118), footer, fill="#94a3b8", font=f_foot)
    img.save(out_path)


def draw_screenshot_scene(
    out_path: Path,
    step_badge: str,
    title: str,
    caption: str,
    metric: str,
    shot_path: Path,
) -> None:
    img = Image.new("RGB", (W, H), "#0b1220")
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 5], fill="#2563eb")

    f_badge = load_font(FONT_MONO_PATHS, 16)
    f_title = load_font(FONT_BOLD_PATHS, 26)
    f_cap = load_font(FONT_PATHS, 18)
    f_metric = load_font(FONT_MONO_PATHS, 16)

    # Top header bar (0..78)
    d.rounded_rectangle([32, 20, 146, 54], radius=8, fill="#1d4ed8")
    d.text((46, 28), step_badge, fill="#ffffff", font=f_badge)
    d.text((164, 21), title, fill="#f8fafc", font=f_title)

    # Framed real UI screenshot (y: 72..598)
    box_x, box_y, box_w, box_h = 36, 70, W - 72, 526
    d.rounded_rectangle(
        [box_x - 2, box_y - 2, box_x + box_w + 2, box_y + box_h + 2],
        radius=12,
        fill="#1e293b",
        outline="#334155",
        width=2,
    )

    shot = Image.open(shot_path).convert("RGB")
    # For tall full-page screenshots, show the crisp above-the-fold desktop viewport.
    max_h = int(shot.width * 0.64)
    if shot.height > max_h:
        shot = shot.crop((0, 0, shot.width, max_h))
    scale = min((box_w - 8) / shot.width, (box_h - 8) / shot.height)
    nw, nh = int(shot.width * scale), int(shot.height * scale)
    resized = shot.resize((nw, nh), Image.Resampling.LANCZOS)
    ox = box_x + (box_w - nw) // 2
    oy = box_y + (box_h - nh) // 2
    img.paste(resized, (ox, oy))

    # Bottom caption bar (612..704)
    d.rounded_rectangle([36, 610, W - 36, 704], radius=12, fill="#111c33", outline="#1e3a5f", width=1)
    d.text((54, 622), caption, fill="#f1f5f9", font=f_cap)
    d.text((54, 660), metric, fill="#38bdf8", font=f_metric)
    img.save(out_path)


def main() -> int:
    scenes = [
        (
            "title",
            5.0,
            {
                "eyebrow": "THREE-SERVICE ENGINEERING WALKTHROUGH  ·  P1–P8 CI VERIFIED",
                "title": "Procurement Verification Stack\nBOMGuard · FlowEngine · AutoForge",
                "subtitle": "Deterministic quote auditing, PostgreSQL lease-takeover DAG execution,\nand crash-recoverable supplier-isolated drafting behind one Nginx gateway.",
                "pills": [
                    "Go + PostgreSQL SKIP LOCKED",
                    "Python FastAPI + React",
                    "7-Container Docker + Prometheus",
                    "0 False Accepts on Blind Eval",
                ],
                "footer": "github.com/weide0619   ·   weide0619.github.io   ·   Real UI captures & CI-verified evidence",
            },
        ),
        (
            "shot",
            7.0,
            {
                "step_badge": "STEP 1 / 5",
                "title": "BOMGuard · Read-Only PDF & Email Intake with Evidence",
                "caption": "Extracts supplier, MPN, packaging & quantities with exact page/line snippets before any DB write.",
                "metric": "VERIFIED: Orion REV-C 30-case blind eval 6/30 -> 30/30 (0 false accepts)  |  85 tests (94.55% cov)  |  4 Chrome E2E",
                "shot_path": PORTFOLIO / "bomguard" / "docs" / "screenshots" / "09-intake-preview.png",
            },
        ),
        (
            "shot",
            7.0,
            {
                "step_badge": "STEP 2 / 5",
                "title": "FlowEngine · 5-Node Multi-Line Batch DAG & Lease Takeover",
                "caption": "PostgreSQL SKIP LOCKED workers execute 17 union shortage lines and emit flowengine.receipt/v2.",
                "metric": "VERIFIED: 2,700 receipts / 13,500 attempts  |  STALE_ATTEMPT fencing  |  go test -race + Docker Compose CI",
                "shot_path": ROOT / "docs" / "batch-flowengine.png",
            },
        ),
        (
            "shot",
            7.0,
            {
                "step_badge": "STEP 3 / 5",
                "title": "AutoForge · Per-Supplier Isolation Under Partial Failure",
                "caption": "Supplier B fails during drafting (PARTIAL), while Supplier A approves and exports independently.",
                "metric": "VERIFIED: Zero cross-supplier data leakage  |  Digest-bound approvals  |  Live 409 STALE_SOURCE re-checks",
                "shot_path": ROOT / "docs" / "batch-partial.png",
            },
        ),
        (
            "shot",
            7.0,
            {
                "step_badge": "STEP 4 / 5",
                "title": "AutoForge · Crash-Window Recovery & Concurrency Hardening",
                "caption": "Targeted recovery retries only Supplier B on attempt 2; same-key replay resumes killed PENDING batches.",
                "metric": "VERIFIED: os._exit(137) crash drills 12/12  |  Live HTTP races 8/8  |  Orion blind 30/30 x 3  |  92 tests (91.13% cov)",
                "shot_path": ROOT / "docs" / "batch-completed.png",
            },
        ),
        (
            "shot",
            7.0,
            {
                "step_badge": "STEP 5 / 5",
                "title": "Unified Nginx Gateway · Auth, Rate Limiting & Prometheus",
                "caption": "Single-origin /bomguard/, /flowengine/, /autoforge/ with Basic/Bearer auth, 429 limits & internal /metrics.",
                "metric": "VERIFIED: 7-container Compose stack (PG16 + 2 workers + Nginx + Prometheus) 7/7 gateway E2E in GitHub Actions",
                "shot_path": ROOT / "docs" / "gateway-portal.png",
            },
        ),
        (
            "title",
            5.0,
            {
                "eyebrow": "REPRODUCIBLE PROOF  ·  OPEN SOURCE (MIT)",
                "title": "Every Failure Reproducible.\nEvery Recovery Verified in CI.",
                "subtitle": "Explore all 10 repositories, benchmark JSONs, blind evaluation reports,\nand the 10-minute external user trial guide on GitHub.",
                "pills": [
                    "10 Public Repos · 100% CI Green",
                    "BOMGuard 85 Tests (94.55%)",
                    "AutoForge 92 Tests (91.13%)",
                    "FlowEngine PG + Race + Compose",
                ],
                "footer": "https://weide0619.github.io/   ·   https://github.com/weide0619",
            },
        ),
    ]

    with tempfile.TemporaryDirectory(prefix="walkthrough-vid-") as tmp:
        tmp_dir = Path(tmp)
        inputs: list[str] = []
        durations: list[float] = []
        for idx, (kind, dur, cfg) in enumerate(scenes):
            png = tmp_dir / f"scene_{idx:02d}.png"
            if kind == "title":
                draw_title_card(png, **cfg)
            else:
                draw_screenshot_scene(png, **cfg)
            inputs.extend(["-loop", "1", "-t", str(dur), "-i", str(png)])
            durations.append(dur)

        fade = 0.6
        filter_parts = []
        offset = durations[0] - fade
        prev = "[0:v]"
        for i in range(1, len(scenes)):
            nxt = f"[{i}:v]"
            out = f"[v{i}]" if i < len(scenes) - 1 else "[vout]"
            filter_parts.append(f"{prev}{nxt}xfade=transition=fade:duration={fade}:offset={offset:.2f}{out}")
            prev = out
            offset += durations[i] - fade

        out_mp4 = ROOT / "docs" / "walkthrough.mp4"
        cmd = [
            "ffmpeg",
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[vout]",
            "-r",
            "30",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "22",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        shutil.copy2(out_mp4, PORTFOLIO / "DEMO_WALKTHROUGH.mp4")
        print(f"Built walkthrough video: {out_mp4} ({out_mp4.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
