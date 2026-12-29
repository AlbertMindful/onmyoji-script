"""一键构建 macOS (.dmg) 与 Windows (.zip) 双平台零门槛安装包。

用法：
    .venv/bin/python scripts/build_installers.py
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build" / "installers"
PACKAGING_DIR = ROOT / "packaging"
ICONS_DIR = ROOT / "desktop" / "src-tauri" / "icons"

APP_DISPLAY_NAME = "Onmyoji Script"
MACOS_DMG_NAME = f"{APP_DISPLAY_NAME}-macOS-安装包.dmg"
WINDOWS_ZIP_NAME = f"{APP_DISPLAY_NAME}-Windows-安装包.zip"

INCLUDE_DIRS = ("src", "scripts", "templates")
INCLUDE_FILES = ("pyproject.toml", "README.md")
IGNORE_PATTERNS = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".DS_Store",
    "*.tmp",
    "*.log",
)


def _bundle_version() -> str:
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT),
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        sha = str(int(time.time()))
    return f"0.2.0-{sha}\n"


def _copy_clean_app(target_dir: Path) -> None:
    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    for dirname in INCLUDE_DIRS:
        src = ROOT / dirname
        if src.is_dir():
            shutil.copytree(src, target_dir / dirname, ignore=IGNORE_PATTERNS)

    for filename in INCLUDE_FILES:
        src = ROOT / filename
        if src.is_file():
            shutil.copy2(src, target_dir / filename)

    (target_dir / "configs").mkdir(exist_ok=True)
    (target_dir / "logs").mkdir(exist_ok=True)
    (target_dir / ".bundle_version").write_text(_bundle_version(), encoding="utf-8")


def _build_icns(output_icns: Path) -> bool:
    prebuilt_icns = ICONS_DIR / "icon.icns"
    if prebuilt_icns.is_file():
        shutil.copy2(prebuilt_icns, output_icns)
        return output_icns.is_file()

    src_png = ICONS_DIR / "icon.png"
    if not src_png.is_file() or sys.platform != "darwin":
        return False
    if not shutil.which("sips") or not shutil.which("iconutil"):
        return False

    iconset_dir = BUILD_DIR / "AppIcon.iconset"
    if iconset_dir.exists():
        shutil.rmtree(iconset_dir)
    iconset_dir.mkdir(parents=True, exist_ok=True)

    sizes = (
        (16, "icon_16x16.png"),
        (32, "icon_16x16@2x.png"),
        (32, "icon_32x32.png"),
        (64, "icon_32x32@2x.png"),
        (128, "icon_128x128.png"),
        (256, "icon_128x128@2x.png"),
        (256, "icon_256x256.png"),
        (512, "icon_256x256@2x.png"),
        (512, "icon_512x512.png"),
        (1024, "icon_512x512@2x.png"),
    )
    for px, fname in sizes:
        subprocess.run(
            [
                "sips",
                "-s",
                "format",
                "png",
                "-z",
                str(px),
                str(px),
                str(src_png),
                "--out",
                str(iconset_dir / fname),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    res = subprocess.run(
        ["iconutil", "-c", "icns", str(iconset_dir), "-o", str(output_icns)],
        check=False,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        # 某些精简 PNG 色彩空间下 iconutil 可能报错，回退使用 sips 直接转 icns
        res2 = subprocess.run(
            ["sips", "-s", "format", "icns", str(src_png), "--out", str(output_icns)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return res2.returncode == 0 and output_icns.is_file()
    return output_icns.is_file()


def build_macos_installer() -> list[Path]:
    if sys.platform != "darwin":
        raise RuntimeError("macOS 安装包需要在 macOS 上构建")

    stage_dir = BUILD_DIR / "macos_dmg_stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    app_bundle = stage_dir / f"{APP_DISPLAY_NAME}.app"
    contents = app_bundle / "Contents"
    macos_dir = contents / "MacOS"
    res_dir = contents / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)

    shutil.copy2(PACKAGING_DIR / "macos" / "Info.plist", contents / "Info.plist")

    launcher_dst = macos_dir / "OnmyojiConsole"
    shutil.copy2(PACKAGING_DIR / "macos" / "launch_app.sh", launcher_dst)
    launcher_dst.chmod(launcher_dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    _build_icns(res_dir / "AppIcon.icns")
    _copy_clean_app(res_dir / "app")

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []

    # 1. 构建标准 macOS .pkg 安装包（双击即可自动安装到 /Applications）
    pkg_path = DIST_DIR / f"{APP_DISPLAY_NAME}-macOS-安装包.pkg"
    if pkg_path.exists():
        pkg_path.unlink()
    if shutil.which("pkgbuild"):
        pkg_res = subprocess.run(
            [
                "pkgbuild",
                "--component",
                str(app_bundle),
                "--install-location",
                "/Applications",
                "--identifier",
                "io.onmyoji.console",
                "--version",
                "0.2.0",
                str(pkg_path),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        if pkg_res.returncode == 0 and pkg_path.is_file():
            outputs.append(pkg_path)

    # 2. 尝试构建 .dmg 镜像（在非受限终端或 CI 中可用）
    os.symlink("/Applications", stage_dir / "Applications")
    dmg_path = DIST_DIR / MACOS_DMG_NAME
    if dmg_path.exists():
        dmg_path.unlink()
    if shutil.which("hdiutil"):
        dmg_res = subprocess.run(
            [
                "hdiutil",
                "create",
                "-volname",
                APP_DISPLAY_NAME,
                "-srcfolder",
                str(stage_dir),
                "-ov",
                "-format",
                "UDZO",
                str(dmg_path),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        if dmg_res.returncode == 0 and dmg_path.is_file():
            outputs.append(dmg_path)

    if not outputs:
        # 兜底：使用 ditto 保留可执行权限打包 .app.zip
        mac_zip = DIST_DIR / f"{APP_DISPLAY_NAME}-macOS-免安装版.zip"
        if mac_zip.exists():
            mac_zip.unlink()
        subprocess.run(
            ["ditto", "-c", "-k", "--keepParent", str(app_bundle), str(mac_zip)],
            check=True,
        )
        outputs.append(mac_zip)

    return outputs


def _write_win_text(src: Path, dst: Path, *, encoding: str) -> None:
    text = src.read_text(encoding="utf-8")
    crlf = text.replace("\r\n", "\n").replace("\n", "\r\n")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(crlf.encode(encoding))


def build_windows_zip() -> Path:
    stage_root = BUILD_DIR / "windows_stage"
    pkg_dir = stage_root / f"{APP_DISPLAY_NAME}-Windows"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    pkg_dir.mkdir(parents=True, exist_ok=True)

    win_tpl = PACKAGING_DIR / "windows"
    # .bat 使用 UTF-8 无 BOM + chcp 65001 + CRLF
    for bat_name in ("安装到电脑.bat", "一键启动.bat", "卸载.bat"):
        _write_win_text(win_tpl / bat_name, pkg_dir / bat_name, encoding="utf-8")

    # .ps1 使用 UTF-8 with BOM + CRLF（兼容 Windows PowerShell 5.1 中文输出）
    _write_win_text(
        win_tpl / "install_windows.ps1",
        pkg_dir / "scripts_win" / "install_windows.ps1",
        encoding="utf-8-sig",
    )

    # .vbs 使用 UTF-16 LE with BOM + CRLF（确保 wscript 中文弹窗不乱码）
    _write_win_text(win_tpl / "启动后台.vbs", pkg_dir / "启动后台.vbs", encoding="utf-16")

    # 说明文档使用 UTF-8 with BOM + CRLF（记事本直接打开不乱码）
    _write_win_text(win_tpl / "使用说明.txt", pkg_dir / "使用说明.txt", encoding="utf-8-sig")

    app_dir = pkg_dir / "app"
    _copy_clean_app(app_dir)

    icon_ico = ICONS_DIR / "icon.ico"
    if icon_ico.is_file():
        shutil.copy2(icon_ico, app_dir / "icon.ico")

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = DIST_DIR / WINDOWS_ZIP_NAME
    if zip_path.exists():
        zip_path.unlink()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(stage_root.rglob("*")):
            if file_path.is_file():
                arcname = file_path.relative_to(stage_root).as_posix()
                zf.write(file_path, arcname)

    return zip_path


def main() -> None:
    print("正在构建跨平台安装包...")
    win_zip = build_windows_zip()
    print(f"  [Windows] 已生成: {win_zip} ({win_zip.stat().st_size / (1024 * 1024):.2f} MB)")

    if sys.platform == "darwin":
        for out_path in build_macos_installer():
            print(f"  [macOS]   已生成: {out_path} ({out_path.stat().st_size / (1024 * 1024):.2f} MB)")
    else:
        print("  [macOS]   当前非 macOS 环境，跳过 macOS 安装包构建")


if __name__ == "__main__":
    main()
