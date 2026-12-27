#!/usr/bin/env python3
"""Official Bilibili Web QR-code login helper for NoteEasy.

Unlocks 1080P H.264 streams and AI subtitles (ai-zh) on Windows/macOS/Linux
without browser cookie decryption issues (Chrome/Edge v20 App-Bound Encryption).
Cookies are stored strictly locally under ~/.noteeasy/cookies/bilibili.txt.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    DEFAULT_UA,
    LOCAL_CONFIG_WARNINGS,
    configure_stdio_utf8,
    get_bilibili_cookie_path,
    get_logger,
    get_noteeasy_home,
)

_LOG = get_logger("noteeasy.auth_bilibili")

QR_GENERATE_API = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
QR_POLL_API = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
NAV_USER_API = "https://api.bilibili.com/x/web-interface/nav"


def _build_opener(cookie_jar: http.cookiejar.CookieJar | None = None) -> urllib.request.OpenerDirector:
    handlers = []
    if cookie_jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(cookie_jar))
    opener = urllib.request.build_opener(*handlers)
    opener.addheaders = [
        ("User-Agent", DEFAULT_UA),
        ("Referer", "https://www.bilibili.com/"),
    ]
    return opener


def check_session_status(cookie_path: Path | None = None) -> dict:
    target = cookie_path or get_bilibili_cookie_path()
    if not target.is_file():
        return {"logged_in": False, "cookie_path": str(target), "reason": "cookie_file_not_found"}

    jar = http.cookiejar.MozillaCookieJar(str(target))
    try:
        jar.load(ignore_discard=True, ignore_expires=True)
    except Exception as exc:
        return {"logged_in": False, "cookie_path": str(target), "reason": f"invalid_cookie_file: {exc}"}

    opener = _build_opener(jar)
    try:
        with opener.open(NAV_USER_API, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        data = payload.get("data") or {}
        if payload.get("code") == 0 and data.get("isLogin"):
            return {
                "logged_in": True,
                "cookie_path": str(target),
                "uname": data.get("uname"),
                "mid": data.get("mid"),
                "vip_status": data.get("vipStatus"),
            }
        return {"logged_in": False, "cookie_path": str(target), "reason": "session_expired_or_guest"}
    except Exception as exc:
        return {"logged_in": False, "cookie_path": str(target), "reason": f"network_error: {exc}"}


def save_qr_image(qr_url: str, qr_out: Path) -> Path:
    qr_out.parent.mkdir(parents=True, exist_ok=True)
    import qrcode

    qr = qrcode.QRCode(border=2, box_size=8)
    qr.add_data(qr_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    img.save(str(qr_out))
    return qr_out


def generate_qr(qr_out: Path, state_out: Path) -> dict:
    opener = _build_opener()
    with opener.open(QR_GENERATE_API, timeout=10) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    if payload.get("code") != 0 or not payload.get("data"):
        raise RuntimeError(f"Bilibili QR generate failed: {payload}")

    qr_url = payload["data"]["url"]
    qrcode_key = payload["data"]["qrcode_key"]
    save_qr_image(qr_url, qr_out)

    state = {
        "qrcode_key": qrcode_key,
        "qr_url": qr_url,
        "qr_image": str(qr_out.resolve()),
        "created_at": int(time.time()),
    }
    state_out.parent.mkdir(parents=True, exist_ok=True)
    state_out.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return state


def _write_netscape_cookies(
    jar: http.cookiejar.MozillaCookieJar, cross_domain_url: str, cookie_out: Path
) -> None:
    """Persist cookies from Set-Cookie headers AND fallback crossDomain URL query parameters."""
    cookie_out.parent.mkdir(parents=True, exist_ok=True)
    parsed = urllib.parse.urlparse(cross_domain_url or "")
    qs = dict(urllib.parse.parse_qsl(parsed.query))
    expires_ts = int(qs.get("Expires") or (int(time.time()) + 86400 * 180))

    existing_names = {c.name for c in jar}
    for key in ("DedeUserID", "DedeUserID__ckMd5", "SESSDATA", "bili_jct", "sid"):
        val = qs.get(key)
        if val and key not in existing_names:
            cookie = http.cookiejar.Cookie(
                version=0,
                name=key,
                value=val,
                port=None,
                port_specified=False,
                domain=".bilibili.com",
                domain_specified=True,
                domain_initial_dot=True,
                path="/",
                path_specified=True,
                secure=(key == "SESSDATA"),
                expires=expires_ts,
                discard=False,
                comment=None,
                comment_url=None,
                rest={"HttpOnly": ""} if key == "SESSDATA" else {},
                rfc2109=False,
            )
            jar.set_cookie(cookie)

    jar.save(str(cookie_out), ignore_discard=True, ignore_expires=True)
    try:
        os.chmod(cookie_out, 0o600)
    except OSError as exc:
        _LOG.debug("Unable to chmod 600 on %s (expected on some Windows FS): %s", cookie_out, exc)


def poll_qr(qrcode_key: str, timeout_sec: int = 180, cookie_out: Path | None = None) -> dict:
    target_cookie = cookie_out or get_bilibili_cookie_path()
    jar = http.cookiejar.MozillaCookieJar(str(target_cookie))
    opener = _build_opener(jar)
    warnings: list[str] = list(LOCAL_CONFIG_WARNINGS)

    # Prime buvid cookies from bilibili homepage for cleaner WBI compatibility
    try:
        opener.open("https://www.bilibili.com/", timeout=8).read(512)
    except Exception as exc:
        msg = f"预热 B站主页 buvid Cookie 失败（不影响扫码主流程）: {exc}"
        warnings.append(msg)
        _LOG.warning(msg)

    deadline = time.time() + timeout_sec
    poll_url = f"{QR_POLL_API}?{urllib.parse.urlencode({'qrcode_key': qrcode_key})}"

    while time.time() < deadline:
        with opener.open(poll_url, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        data = payload.get("data") or {}
        code = data.get("code")

        if code == 0:
            _write_netscape_cookies(jar, data.get("url", ""), target_cookie)
            status = check_session_status(target_cookie)
            status["status"] = "success"
            status["warnings"] = warnings
            return status
        if code == 86038:
            return {"status": "expired", "logged_in": False, "message": "二维码已过期，请重新生成", "warnings": warnings}
        time.sleep(2.0)

    return {"status": "timeout", "logged_in": False, "message": "等待扫码超时", "warnings": warnings}


def main() -> int:
    configure_stdio_utf8()
    parser = argparse.ArgumentParser(description="Bilibili QR login helper for NoteEasy")
    parser.add_argument("--status", action="store_true", help="Check current cached Bilibili login")
    parser.add_argument("--logout", action="store_true", help="Remove local Bilibili cookie cache")
    parser.add_argument(
        "--generate",
        action="store_true",
        help="Generate QR PNG and state file immediately (non-blocking for AI Agents)",
    )
    parser.add_argument(
        "--poll",
        action="store_true",
        help="Poll for QR scan completion using --qrcode-key or saved state file",
    )
    parser.add_argument("--qrcode-key", help="Explicit qrcode_key to poll")
    parser.add_argument(
        "--qr-out",
        default=str(get_noteeasy_home() / "bilibili_qr.png"),
        help="Path to write QR code PNG",
    )
    parser.add_argument(
        "--state-file",
        default=str(get_noteeasy_home() / "bilibili_qr_state.json"),
        help="Path to write/read temporary QR state JSON",
    )
    parser.add_argument("--timeout", type=int, default=180, help="Poll timeout in seconds")
    args = parser.parse_args()

    cookie_path = get_bilibili_cookie_path()
    if args.logout:
        if cookie_path.is_file():
            cookie_path.unlink()
        print(json.dumps({"logged_out": True, "cookie_path": str(cookie_path)}, ensure_ascii=False))
        return 0

    if args.status:
        res = check_session_status(cookie_path)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("logged_in") else 1

    qr_out = Path(args.qr_out)
    state_file = Path(args.state_file)

    if args.generate:
        state = generate_qr(qr_out, state_file)
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 0

    if args.poll:
        key = args.qrcode_key
        if not key and state_file.is_file():
            key = json.loads(state_file.read_text(encoding="utf-8")).get("qrcode_key")
        if not key:
            print(json.dumps({"error": "Missing qrcode_key; run --generate first"}, ensure_ascii=False))
            return 2
        res = poll_qr(key, timeout_sec=args.timeout, cookie_out=cookie_path)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("logged_in") else 1

    # Interactive CLI flow: generate + wait
    state = generate_qr(qr_out, state_file)
    print(f"请使用手机哔哩哔哩 App 扫描二维码图片登录: {state['qr_image']}")
    res = poll_qr(state["qrcode_key"], timeout_sec=args.timeout, cookie_out=cookie_path)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("logged_in") else 1


if __name__ == "__main__":
    raise SystemExit(main())
