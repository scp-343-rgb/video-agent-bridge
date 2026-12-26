"""Security, approved-directory path sandbox, token auth, and media decode verification."""

from __future__ import annotations

import hashlib
import mimetypes
import os
import re
import secrets
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any


def guess_mime_type(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    if mime:
        return mime
    ext = path.suffix.lower()
    fallback = {
        ".webp": "image/webp",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
        ".webm": "video/webm",
        ".mkv": "video/x-matroska",
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".srt": "text/plain",
        ".json": "application/json",
        ".md": "text/markdown",
        ".txt": "text/plain",
    }
    return fallback.get(ext, "application/octet-stream")


def _is_reparse_or_symlink(path: Path) -> bool:
    """Return True if path is a symlink, NTFS junction, or Windows reparse point."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return True
        attrs = getattr(st, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        if attrs & reparse_flag:
            return True
    except OSError:
        return False
    return False


def _has_symlink_component(raw_path: Path, stop_at: Path | None = None) -> bool:
    """Check path and ancestors up to stop_at (or filesystem root) for symlinks/junctions."""
    cur = Path(os.path.abspath(str(raw_path)))
    stop_norm = os.path.normcase(os.path.abspath(str(stop_at))) if stop_at else None
    seen: set[str] = set()
    while True:
        cur_str = os.path.normcase(str(cur))
        if cur_str in seen:
            break
        seen.add(cur_str)
        if stop_norm and cur_str == stop_norm:
            break
        # Drive root like C:\ is not a user symlink target
        if cur.parent == cur:
            break
        if _is_reparse_or_symlink(cur):
            return True
        cur = cur.parent
    return False


def normalize_approved_roots(roots: list[str] | None, workspace_dir: str = "") -> list[Path]:
    """Resolve user-approved project directories (rejecting non-directories)."""
    candidates: list[str] = []
    if roots:
        candidates.extend(r for r in roots if r and str(r).strip())
    if workspace_dir and workspace_dir.strip():
        candidates.append(workspace_dir.strip())
    env_roots = os.environ.get("VIDEO_BRIDGE_ALLOWED_ROOTS", "").strip()
    if env_roots:
        for part in env_roots.split(os.pathsep):
            if part.strip():
                candidates.append(part.strip())

    resolved: list[Path] = []
    seen: set[str] = set()
    for raw in candidates:
        p = Path(raw).expanduser()
        try:
            real = Path(os.path.realpath(str(p)))
        except OSError:
            continue
        key = os.path.normcase(str(real))
        if key not in seen:
            seen.add(key)
            resolved.append(real)
    return resolved


def validate_approved_file(
    raw_path: str | Path,
    allowed_roots: list[str] | None,
    workspace_dir: str = "",
) -> Path:
    """Strictly validate that a file exists, is a regular file, has no symlink/junction escape,
    and resides strictly inside one of the room's user-approved directories.
    """
    roots = normalize_approved_roots(allowed_roots, workspace_dir)
    if not roots:
        raise PermissionError(
            "该项目室尚未配置用户批准的本地文件目录（allowed_roots / workspace_dir），已拒绝访问本地文件。"
        )

    raw = Path(str(raw_path).strip()).expanduser()
    if not str(raw).strip():
        raise ValueError("文件路径不能为空。")

    abs_raw = Path(os.path.abspath(str(raw)))

    # Reject symlinks / NTFS junctions on the file or any intermediate directory inside allowed roots
    if _is_reparse_or_symlink(abs_raw):
        raise PermissionError(f"拒绝符号链接或目录联结重定向文件：{raw_path}")

    if not abs_raw.exists():
        raise FileNotFoundError(f"附件文件不存在：{raw_path}")
    if not abs_raw.is_file():
        raise PermissionError(f"附件路径不是普通文件：{raw_path}")

    real_file = Path(os.path.realpath(str(abs_raw)))
    if _is_reparse_or_symlink(real_file):
        raise PermissionError(f"拒绝重定向目标文件：{raw_path}")

    # Verify real_file is inside at least one approved root AND no symlink component sits beneath that root
    matched_root: Path | None = None
    real_case = os.path.normcase(str(real_file))
    for root in roots:
        root_case = os.path.normcase(str(root))
        try:
            Path(real_case).relative_to(Path(root_case))
            matched_root = root
            break
        except ValueError:
            continue

    if matched_root is None:
        allowed_str = ", ".join(str(r) for r in roots)
        raise PermissionError(
            f"拒绝越权路径：文件 `{real_file}` 不在项目室批准目录 [{allowed_str}] 内。"
        )

    # Also check raw input path did not traverse a symlink/junction inside or outside the approved root
    if os.path.normcase(str(abs_raw)) != real_case or _has_symlink_component(abs_raw, stop_at=matched_root):
        raise PermissionError(f"拒绝通过符号链接或目录联结访问文件：{raw_path}")

    return real_file


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg")


def verify_media_file(path: Path) -> dict[str, Any]:
    """Verify a local file exists, compute SHA-256, and actually decode images/videos."""
    if not path.exists() or not path.is_file():
        return {"ok": False, "decodable": False, "error": "文件不存在或不是普通文件"}

    size = path.stat().st_size
    mime = guess_mime_type(path)
    digest = sha256_file(path)

    info: dict[str, Any] = {
        "ok": False,
        "decodable": False,
        "path": str(path),
        "filename": path.name,
        "mime_type": mime,
        "size_bytes": size,
        "sha256": digest,
    }

    if size <= 0:
        info["error"] = "文件为空（0 字节）"
        return info

    if mime.startswith("image/"):
        try:
            from PIL import Image

            with Image.open(path) as im:
                im.verify()
            with Image.open(path) as im2:
                info["width"], info["height"] = im2.size
                info["format"] = im2.format
                info["mode"] = im2.mode
            info["ok"] = True
            info["decodable"] = True
            return info
        except Exception as exc:
            info["error"] = f"图片解码校验失败：{exc}"
            return info

    if mime.startswith("video/"):
        ffmpeg = _find_ffmpeg()
        if not ffmpeg:
            info["error"] = "未找到 ffmpeg 可执行文件，无法执行视频解码校验"
            return info
        try:
            # 1) Probe metadata
            probe = subprocess.run(
                [ffmpeg, "-hide_banner", "-i", str(path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            stderr = probe.stderr or ""
            dur_m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
            if dur_m:
                h, m, s = int(dur_m.group(1)), int(dur_m.group(2)), float(dur_m.group(3))
                info["duration_seconds"] = round(h * 3600 + m * 60 + s, 3)
            res_m = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", stderr)
            if res_m:
                info["width"] = int(res_m.group(1))
                info["height"] = int(res_m.group(2))

            # 2) Actually decode first frame to prove stream is decodable
            dec = subprocess.run(
                [ffmpeg, "-v", "error", "-i", str(path), "-frames:v", "1", "-f", "null", "-"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if dec.returncode != 0:
                info["error"] = f"视频首帧解码失败：{(dec.stderr or '').strip()[:300]}"
                return info
            if "width" not in info or "height" not in info:
                info["error"] = "未检测到有效视频流分辨率"
                return info
            info["ok"] = True
            info["decodable"] = True
            return info
        except Exception as exc:
            info["error"] = f"视频解码检验异常：{exc}"
            return info

    # Text / report / subtitle / generic file
    info["ok"] = True
    info["decodable"] = True
    return info


def sanitize_filename(name: str, fallback: str = "output.bin") -> str:
    clean = Path(name or "").name
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", clean).strip(" .")
    return clean or fallback


def load_or_create_hub_token(db_path: Path) -> str:
    env_tok = os.environ.get("VIDEO_BRIDGE_TOKEN", "").strip()
    if env_tok:
        return env_tok
    token_file = db_path.parent / ".hub_token"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if token_file.is_file():
        existing = token_file.read_text(encoding="utf-8").strip()
        if len(existing) >= 24:
            return existing
    token = secrets.token_urlsafe(32)
    token_file.write_text(token, encoding="utf-8")
    try:
        os.chmod(token_file, 0o600)
    except OSError:
        pass
    return token
