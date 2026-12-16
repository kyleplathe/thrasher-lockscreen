#!/usr/bin/env python3
"""
Send a fun notification email when new cover(s) land (meant for GitHub Actions).

Requires secrets:
  RESEND_API_KEY  — from https://resend.com (free tier OK)
  NOTIFY_EMAIL    — recipient (e.g. your iCloud address)

Optional:
  EMAIL_FROM      — verified sender, e.g. "Thrasher Covers <news@yourdomain.com>"
                    If unset, uses Resend's test sender (only works for testing rules on Resend).

Skips quietly if RESEND_API_KEY is not set.

Optional:
  SHORTCUTS_URL    — override iCloud Shortcuts link (default is set in this file).
  SEND_TEST_EMAIL  — if "1" and this commit has no new cover JPG, email the latest
                     monthly cover anyway (used to verify Resend without a new issue).

Sends with curl. api.resend.com sits behind Cloudflare, which returns 403 / error
1010 for Python urllib's default User-Agent. curl from GitHub Actions is allowed.
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import subprocess
import sys

MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]

SUBJECT_EMOJIS = [
    "🛹🔥📸",
    "🛹✨🗓️",
    "🔥📰🛹",
    "🛼💥📸",
    "🛹🖤✨",
    "📸🔥🛹",
]

# Thrasher Cover Shortcut (iOS) — share with anyone who gets this email.
# Override with SHORTCUTS_URL env / GitHub secret if the link ever changes.
DEFAULT_SHORTCUTS_URL = (
    "https://www.icloud.com/shortcuts/f7b91ae83200412b9c211e7b6b73f53a"
)

# Public copies of the files this repo commits. Used as the tap-through target.
GITHUB_RAW = (
    "https://raw.githubusercontent.com/kyleplathe/thrasher-lockscreen/main"
)


def git_changed_files() -> list[str]:
    out = subprocess.run(
        ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.strip() for line in out.stdout.splitlines() if line.strip()]


def load_json(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def parse_cover_filename(name: str) -> tuple[str, str] | None:
    """Return (label, sort_key) for display, or None if not a cover we describe."""
    base = name.split("/")[-1]
    m = re.match(r"^(?P<y>\d{4})_(?P<mm>\d{2})\.jpg$", base, re.I)
    if m:
        y, mm = m.group("y"), m.group("mm")
        mi = int(mm)
        if 1 <= mi <= 12:
            label = f"{MONTHS[mi - 1]} {y}"
            return label, f"{y}-{mm}"
    m2 = re.match(r"^(?P<y>\d{4})_(?P<sp>Summer|PhotoIssue)\.jpg$", base, re.I)
    if m2:
        y, sp = m2.group("y"), m2.group("sp")
        if sp.lower() == "summer":
            return f"Summer {y}", f"{y}-summer"
        return f"Photo Issue {y}", f"{y}-photo"
    return None


def metadata_blurb(filename: str, data: dict) -> str:
    for img in data.get("images", []):
        if img.get("filename") != filename:
            continue
        meta = img.get("metadata") or {}
        bits: list[str] = []
        sk = (meta.get("skater") or "").strip()
        tr = (meta.get("trick") or "").strip()
        loc = (meta.get("location") or "").strip()
        spot = (meta.get("spot") or "").strip()
        photographer = (meta.get("photographer") or "").strip()
        if sk:
            bits.append(sk)
        if tr:
            bits.append(tr)
        place = " · ".join(part for part in (spot, loc) if part)
        if place:
            bits.append(f"📍 {place}")
        filmer = (meta.get("filmer") or "").strip()
        if photographer:
            bits.append(f"📷 {photographer}")
        if filmer:
            bits.append(f"🎥 {filmer}")
        if bits:
            return " · ".join(bits[:6])
    return ""


def shortcuts_url() -> str:
    return (os.environ.get("SHORTCUTS_URL") or "").strip() or DEFAULT_SHORTCUTS_URL


def collect_new_covers(changed: list[str], data: dict) -> list[tuple[str, str, str]]:
    """Unique (filename, label, blurb) for new cover JPGs in this commit."""
    covers: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for path in changed:
        if not (
            "images/optimized_final_with_text/" in path
            or path.startswith("images/original/")
            or "/optimized_final_with_text/" in path
        ):
            continue
        if not path.lower().endswith(".jpg"):
            continue
        base = path.split("/")[-1]
        if base in seen:
            continue
        parsed = parse_cover_filename(base)
        if not parsed:
            continue
        label, _ = parsed
        seen.add(base)
        covers.append((base, label, metadata_blurb(base, data)))
    covers.sort(key=lambda x: x[0])
    return covers


def latest_monthly_cover(data: dict) -> list[tuple[str, str, str]]:
    """Newest YYYY_MM.jpg in the shortcut feed, for a Resend connectivity test."""
    best: tuple[tuple[int, int], str, str, str] | None = None
    for img in data.get("images", []):
        filename = img.get("filename") or ""
        match = re.match(r"^(?P<y>\d{4})_(?P<mm>\d{2})\.jpg$", filename, re.I)
        if not match:
            continue
        month = int(match.group("mm"))
        if not 1 <= month <= 12:
            continue
        key = (int(match.group("y")), month)
        if best is None or key > best[0]:
            label = f"{MONTHS[month - 1]} {key[0]}"
            best = (key, filename, label, metadata_blurb(filename, data))
    if best is None:
        return []
    _key, filename, label, blurb = best
    return [(filename, label, blurb)]


def local_cover_file(filename: str) -> str | None:
    """Magazine cover first, lock-screen render if the original is not in the checkout."""
    for rel in (
        f"images/original/{filename}",
        f"images/optimized_final_with_text/{filename}",
    ):
        if os.path.isfile(rel):
            return rel
    return None


def public_cover_url(filename: str, local_path: str | None) -> str:
    folder = "images/original"
    if local_path and "optimized_final_with_text" in local_path:
        folder = "images/optimized_final_with_text"
    return f"{GITHUB_RAW}/{folder}/{filename}"


def inline_cover(filename: str) -> tuple[str, str, dict | None]:
    """Return (img src, public url, optional Resend inline attachment)."""
    local_path = local_cover_file(filename)
    public_url = public_cover_url(filename, local_path)
    if not local_path:
        return public_url, public_url, None
    with open(local_path, "rb") as handle:
        encoded = base64.b64encode(handle.read()).decode("ascii")
    content_id = "cover-" + re.sub(r"[^A-Za-z0-9]", "", filename)
    attachment = {
        "filename": os.path.basename(local_path),
        "content": encoded,
        "content_type": "image/jpeg",
        "content_id": content_id,
    }
    return f"cid:{content_id}", public_url, attachment


def build_email(covers: list[tuple[str, str, str]]) -> tuple[str, str, list[dict]]:
    link = shortcuts_url()
    emoji = random.choice(SUBJECT_EMOJIS)
    if len(covers) == 1:
        _base, label, _blurb = covers[0]
        subject = f"{emoji} New cover live — {label} · Thrasher shortcut"
    else:
        subject = f"{emoji} {len(covers)} new covers · Thrasher Cover shortcut"

    lines = [
        "<div style='font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; max-width: 560px; color:#111;'>",
        "<p style='font-size:11px; letter-spacing:0.12em; text-transform:uppercase; color:#888; margin:0 0 8px;'>",
        "Thrasher cover · lock screen automation",
        "</p>",
        "<h1 style='font-size:22px; line-height:1.25; margin:0 0 14px; font-weight:800;'>",
        "Fresh ink just hit the repo 🔥",
        "</h1>",
        "<p style='font-size:16px; line-height:1.5; margin:0 0 18px; color:#333;'>",
        "Your <strong>Thrasher Cover Shortcut Automation</strong> pipeline pulled in a new magazine cover—optimized, "
        "text overlay and all—ready for your iPhone wallpaper rotation.",
        "</p>",
        "<p style='font-size:15px; line-height:1.5; margin:0 0 22px; color:#444;'>",
        "Tap through with the shortcut below: random cover, same layout you love, zero hunting on Instagram.",
        "</p>",
    ]
    attachments: list[dict] = []
    for base, label, blurb in covers:
        img_src, public_url, attachment = inline_cover(base)
        if attachment:
            attachments.append(attachment)
        lines.append(
            "<div style='border:1px solid #e5e5e5; border-radius:14px; padding:16px 18px; margin:14px 0; "
            "background:linear-gradient(180deg,#fafafa 0%,#fff 100%); text-align:center;'>"
        )
        lines.append(f"<p style='margin:0 0 12px; font-size:12px; color:#888; text-align:left;'>Just added</p>")
        lines.append(
            f"<a href=\"{public_url}\" style=\"text-decoration:none;\">"
            f"<img src=\"{img_src}\" alt=\"{label} Thrasher cover\" width=\"320\" "
            "style=\"display:block; width:100%; max-width:320px; height:auto; margin:0 auto 14px; "
            "border-radius:6px; border:1px solid #ddd;\" />"
            "</a>"
        )
        lines.append(f"<p style='margin:0 0 8px; font-size:19px; font-weight:800; text-align:left;'>{label}</p>")
        lines.append(
            f"<p style='margin:0; color:#666; font-size:13px; font-family:ui-monospace,monospace; text-align:left;'>{base}</p>"
        )
        if blurb:
            lines.append(
                f"<p style='margin:12px 0 0; font-size:15px; color:#222; line-height:1.45; text-align:left;'>{blurb}</p>"
            )
        else:
            lines.append(
                "<p style='margin:12px 0 0; font-size:14px; color:#666; line-height:1.45; text-align:left;'>"
                "Full skater / trick metadata shows up in the feed when it’s in the JSON—either way, the cover art "
                "is ready to roll.</p>"
            )
        lines.append("</div>")

    lines.extend(
        [
            "<div style='margin:26px 0 18px; padding:20px 22px; border-radius:14px; background:#111; color:#fff;'>",
            "<p style='margin:0 0 10px; font-size:15px; font-weight:700;'>Get the Thrasher Cover shortcut</p>",
            "<p style='margin:0 0 16px; font-size:14px; line-height:1.5; opacity:0.92;'>",
            "One tap → pull from the live cover list → set your lock screen. Share it with friends who actually skate.",
            "</p>",
            f"<a href=\"{link}\" style=\"display:inline-block; background:#fff; color:#111; padding:12px 22px; "
            "border-radius:999px; text-decoration:none; font-weight:800; font-size:15px;\">",
            "Open in Shortcuts →",
            "</a>",
            "</div>",
            f"<p style='font-size:12px; color:#999; margin:0 0 6px; word-break:break-all;'>{link}</p>",
            "<p style='font-size:13px; color:#888; margin:18px 0 0; line-height:1.45;'>",
            "This email fires when GitHub Actions ships a real update—same automation that keeps your shortcut JSON "
            "and images in sync. Skate and destroy. 🛹",
            "</p>",
            "</div>",
        ]
    )
    html = "\n".join(lines)
    return subject, html, attachments


def send_resend(
    api_key: str,
    to_addr: str,
    from_addr: str,
    subject: str,
    html: str,
    attachments: list[dict] | None = None,
) -> str:
    """POST the email via curl. Returns the Resend response body."""
    message: dict = {
        "from": from_addr,
        "to": [to_addr],
        "subject": subject,
        "html": html,
    }
    if attachments:
        message["attachments"] = attachments
    payload = json.dumps(message)
    proc = subprocess.run(
        [
            "curl",
            "--silent",
            "--show-error",
            "--fail-with-body",
            "--max-time",
            "30",
            "-X",
            "POST",
            "https://api.resend.com/emails",
            "-H",
            f"Authorization: Bearer {api_key}",
            "-H",
            "Content-Type: application/json",
            "-H",
            "User-Agent: thrasher-lockscreen-notify/1.0",
            "--data-binary",
            "@-",
        ],
        input=payload,
        capture_output=True,
        text=True,
        check=False,
    )
    body = (proc.stdout or "").strip()
    if proc.returncode != 0:
        detail = body or (proc.stderr or "").strip() or f"curl exit {proc.returncode}"
        raise RuntimeError(detail[:500])
    return body


def main() -> int:
    api_key = (os.environ.get("RESEND_API_KEY") or "").strip()
    to_addr = (os.environ.get("NOTIFY_EMAIL") or "").strip()
    if not api_key or not to_addr:
        print(
            "Skipping email: set RESEND_API_KEY and NOTIFY_EMAIL secrets "
            "(see scripts/AUTOMATION_SETUP.md)."
        )
        return 0

    from_addr = (os.environ.get("EMAIL_FROM") or "").strip()
    if not from_addr:
        from_addr = "Thrasher Lock Screen <onboarding@resend.dev>"

    try:
        changed = git_changed_files()
    except subprocess.CalledProcessError as e:
        print("git diff-tree failed:", e, file=sys.stderr)
        return 1

    json_path = "shortcuts_text_overlay_covers.json"
    if not os.path.isfile(json_path):
        print("No shortcuts_text_overlay_covers.json", file=sys.stderr)
        return 1

    data = load_json(json_path)
    test_mode = (os.environ.get("SEND_TEST_EMAIL") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    covers = collect_new_covers(changed, data)
    used_latest = False
    if not covers and test_mode:
        covers = latest_monthly_cover(data)
        used_latest = True
    if not covers:
        print("No new cover JPGs in HEAD — skipping email (metadata-only commit).")
        return 0

    subject, html, attachments = build_email(covers)
    if used_latest:
        subject = f"Test: {subject}"

    try:
        response = send_resend(api_key, to_addr, from_addr, subject, html, attachments)
    except Exception as e:
        print(f"Resend error: {e}", file=sys.stderr)
        return 1

    print("Email sent OK.")
    if response:
        print(response)
    return 0


if __name__ == "__main__":
    sys.exit(main())
