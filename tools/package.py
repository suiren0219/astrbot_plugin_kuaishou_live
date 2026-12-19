from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import stat
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = (
    "__init__.py",
    "main.py",
    "monitor.py",
    "kuaishou.py",
    "service.py",
    "panel.py",
    "metadata.yaml",
    "_conf_schema.json",
    "requirements.txt",
    "README.md",
    "views/dashboard/index.html",
    "views/dashboard/style.css",
    "views/dashboard/app.js",
)
FIXED_TIME = (2026, 1, 1, 0, 0, 0)


def sources() -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    for name in REQUIRED:
        path = ROOT / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"缺少普通文件或发现符号链接：{name}")
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"不是普通文件：{name}")
        result[name] = path.read_bytes()
    return result


def validate(files: dict[str, bytes]) -> None:
    for name, body in files.items():
        if name.endswith(".py"):
            ast.parse(body.decode("utf-8"), filename=name, feature_version=(3, 10))
    schema = json.loads(files["_conf_schema.json"])
    if schema.get("kuaishou_cookie", {}).get("default") != "":
        raise ValueError("Cookie 默认值必须为空")
    if schema["kuaishou_cookie"].get("secret") is not True:
        raise ValueError("Cookie 必须启用界面遮罩")
    metadata = files["metadata.yaml"].decode("utf-8")
    if not re.search(r"^version:\s*v0\.3\.0\s*$", metadata, re.M):
        raise ValueError("版本不是 v0.3.0")
    page = files["views/dashboard/index.html"].decode("utf-8")
    script = files["views/dashboard/app.js"].decode("utf-8")
    if not re.search(r'<script\s+type="module"\s+src="\./app\.js"', page):
        raise ValueError("视图脚本入口不正确")
    if not re.search(r'<link\s+rel="stylesheet"\s+href="\./style\.css"', page):
        raise ValueError("视图样式入口不正确")
    if re.search(
        r"<\s*(?:script|link|img|iframe|source|video|audio|object|embed)\b[^>]*\b(?:src|href)\s*=\s*['\"]\s*(?:https?:)?//",
        page,
        re.I,
    ):
        raise ValueError("视图页面包含外部资源")
    if re.search(
        r"@import|url\s*\(\s*['\"]?\s*(?:https?:)?//",
        files["views/dashboard/style.css"].decode("utf-8"),
        re.I,
    ):
        raise ValueError("视图样式包含外部资源")
    if re.search(
        r"^\s*import\s|\bimport\s*\(|\bimportScripts\s*\(|new\s+(?:WebSocket|EventSource)\s*\(",
        script,
        re.M,
    ):
        raise ValueError("视图脚本包含外部导入或连接")
    for required_id in ("channel-list", "settings-form", "add-form", "confirm-dialog", "csrf"):
        if required_id not in (page if required_id != "csrf" else script):
            raise ValueError(f"缺少必要界面契约：{required_id}")


def payload(files: dict[str, bytes]) -> bytes:
    from io import BytesIO

    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in REQUIRED:
            info = zipfile.ZipInfo(name, date_time=FIXED_TIME)
            info.create_system = 3
            info.external_attr = (0o100644 & 0xFFFF) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, files[name])
    return output.getvalue()


def build(output: Path) -> tuple[int, str]:
    files = sources()
    validate(files)
    data = payload(files)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as handle:
        handle.write(data)
    return len(data), hashlib.sha256(data).hexdigest()


def verify(archive: Path) -> tuple[int, str]:
    files = sources()
    validate(files)
    body = archive.read_bytes()
    with zipfile.ZipFile(archive) as z:
        if z.testzip() is not None or z.namelist() != list(REQUIRED):
            raise ValueError("ZIP 完整性或白名单顺序不一致")
        if any(z.read(name) != files[name] for name in REQUIRED):
            raise ValueError("ZIP 内容与当前源码不一致")
    if body != payload(files):
        raise ValueError("归档不是当前源码的确定性产物")
    return len(body), hashlib.sha256(body).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="校验或打包快手直播监控插件")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--output", type=Path)
    mode.add_argument("--verify", type=Path)
    args = parser.parse_args()
    try:
        if args.check:
            files = sources()
            validate(files)
            print(f"检查通过：{len(REQUIRED)} 个文件，{sum(map(len, files.values()))} 字节")
        elif args.output:
            size, digest = build(args.output)
            print(f"已创建：{args.output}，{size} 字节，SHA-256 {digest}")
        else:
            size, digest = verify(args.verify)
            print(f"验证通过：{args.verify}，{size} 字节，SHA-256 {digest}")
    except (OSError, ValueError, SyntaxError, UnicodeError) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
