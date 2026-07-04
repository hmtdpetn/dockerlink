#!/usr/bin/env python3
import argparse
import io
import os
import re
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None


APP_ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", APP_ROOT))
ROOT = APP_ROOT
TEMPLATE = RESOURCE_ROOT / "dockerlink"
DEFAULT_OUTPUT = APP_ROOT / "dist"
PAYLOAD_DIRS = ("app",)
TOP_FILES = ("INFO", "PACKAGE_ICON.PNG", "PACKAGE_ICON_256.PNG")
SCRIPT_FILES = ("postinst", "postuninst", "start-stop-status")


def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{prompt}{suffix}: ").strip()
    return value or default


def normalized(path: Path) -> str:
    return path.as_posix()


def package_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "", value)
    if not cleaned:
        cleaned = "DockerLink"
    if cleaned[0].isdigit():
        cleaned = "DockerLink" + cleaned
    return cleaned


def render_text(text: str, replacements: dict[str, str]) -> str:
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text


def render_template_file(src: Path, dest: Path, replacements: dict[str, str]) -> None:
    text = src.read_text(encoding="utf-8")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(render_text(text, replacements), encoding="utf-8", newline="\n")


def copy_or_render_tree(staging: Path, replacements: dict[str, str]) -> None:
    for current, dirnames, filenames in os.walk(TEMPLATE):
        current_path = Path(current)
        rel_dir = current_path.relative_to(TEMPLATE)
        dirnames[:] = sorted(name for name in dirnames if name != "_build")
        for filename in sorted(filenames):
            src = current_path / filename
            rel = src.relative_to(TEMPLATE)
            if filename.endswith(".template"):
                dest_rel = rel.with_name(filename.removesuffix(".template"))
                render_template_file(src, staging / dest_rel, replacements)
            else:
                dest = staging / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)


def add_path(tar: tarfile.TarFile, src: Path, arcname: str, mode: int) -> None:
    info = tar.gettarinfo(str(src), arcname)
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mode = mode
    if src.is_file():
        with src.open("rb") as fh:
            tar.addfile(info, fh)
    else:
        tar.addfile(info)


def add_tree(tar: tarfile.TarFile, root: Path, base: str) -> None:
    base_path = root / base
    add_path(tar, base_path, base, 0o755)
    for current, dirnames, filenames in os.walk(base_path):
        current_path = Path(current)
        dirnames.sort()
        filenames.sort()
        rel_dir = current_path.relative_to(root)
        if normalized(rel_dir) != base:
            add_path(tar, current_path, normalized(rel_dir), 0o755)
        for filename in filenames:
            src = current_path / filename
            rel = normalized(src.relative_to(root))
            add_path(tar, src, rel, 0o644)


def add_bytes(tar: tarfile.TarFile, data: bytes, arcname: str, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(arcname)
    info.size = len(data)
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mode = mode
    tar.addfile(info, io.BytesIO(data))


def make_package_tgz(source: Path) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", format=tarfile.USTAR_FORMAT) as tar:
        for dirname in PAYLOAD_DIRS:
            add_tree(tar, source, dirname)
    return buffer.getvalue()


def convert_icon(icon: Path, dest: Path, size: int | None = None) -> None:
    suffix = icon.suffix.lower()
    if suffix == ".png" and size is None:
        shutil.copy2(icon, dest)
        return

    if Image is None:
        if suffix == ".png":
            shutil.copy2(icon, dest)
            return
        raise RuntimeError("JPG/WEBP/BMP/ICO 等图片转 PNG 需要 Pillow。请先运行：python -m pip install pillow")

    with Image.open(icon) as image:
        image = image.convert("RGBA")
        if size:
            image.thumbnail((size, size), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            x = (size - image.width) // 2
            y = (size - image.height) // 2
            canvas.alpha_composite(image, (x, y))
            image = canvas
        dest.parent.mkdir(parents=True, exist_ok=True)
        image.save(dest, "PNG")


def ensure_icons(staging: Path, icon: Path | None) -> None:
    if icon:
        if not icon.exists():
            raise FileNotFoundError(f"icon file does not exist: {icon}")
        convert_icon(icon, staging / "PACKAGE_ICON.PNG")
        convert_icon(icon, staging / "PACKAGE_ICON_256.PNG", 256)
        for size in ("16", "24", "32", "48", "64", "72", "96", "128", "256"):
            convert_icon(icon, staging / "app" / "images" / f"icon_{size}.png", int(size))

    required = [staging / "PACKAGE_ICON.PNG", staging / "PACKAGE_ICON_256.PNG"]
    required.extend(staging / "app" / "images" / f"icon_{size}.png" for size in ("16", "24", "32", "48", "64", "72", "96", "128", "256"))
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise FileNotFoundError("missing icon files:\n" + "\n".join(missing))


def build_package(package: str, display_name: str, description: str, default_url: str, default_port: str, default_protocol: str, icon: str, output_dir: Path) -> Path:
    pkg = package_id(package)
    display = display_name or package
    desc = description or f"Open {display} from the DSM desktop."
    protocol = "https" if default_protocol.lower() == "https" else "http"
    port = re.sub(r"[^0-9]", "", default_port)
    icon_path = Path(icon).expanduser().resolve() if icon else None
    output_dir.mkdir(parents=True, exist_ok=True)
    build_root = ROOT / "_build"
    build_root.mkdir(exist_ok=True)

    replacements = {
        "__PACKAGE__": pkg,
        "__DISPLAY_NAME__": display,
        "__DESCRIPTION__": desc,
        "__DEFAULT_URL__": default_url,
        "__DEFAULT_PORT__": port,
        "__DEFAULT_PROTOCOL__": protocol,
    }

    with tempfile.TemporaryDirectory(prefix=f"{pkg}_", dir=build_root) as temp_dir:
        staging = Path(temp_dir) / pkg
        staging.mkdir(parents=True, exist_ok=True)
        copy_or_render_tree(staging, replacements)
        ensure_icons(staging, icon_path)

        package_tgz = make_package_tgz(staging)
        output = output_dir / f"{pkg}-1.0.0.spk"
        with tarfile.open(output, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for filename in TOP_FILES:
                add_path(tar, staging / filename, filename, 0o644)
            add_tree(tar, staging, "conf")
            add_tree(tar, staging, "WIZARD_UIFILES")
            add_bytes(tar, package_tgz, "package.tgz")
            add_path(tar, staging / "scripts", "scripts", 0o755)
            for filename in SCRIPT_FILES:
                add_path(tar, staging / "scripts" / filename, f"scripts/{filename}", 0o755)
    return output


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="生成群晖 DSM Docker Link 快捷入口 SPK。")
    parser.add_argument("--package", help="唯一套件 ID，例如 DockerLinkJellyfin。")
    parser.add_argument("--display-name", help="DSM 桌面显示名称。")
    parser.add_argument("--description", default="", help="套件描述。")
    parser.add_argument("--default-url", default="", help="默认完整 URL。留空则使用 DSM 主机名 + 端口。")
    parser.add_argument("--default-port", default="", help="DSM 主机名 + 端口模式下的默认端口。")
    parser.add_argument("--default-protocol", default="http", choices=("http", "https"), help="默认协议。")
    parser.add_argument("--icon", default="", help="可选图标路径，支持 PNG/JPG/WEBP 等常见格式。")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    return parser.parse_args()


def interactive_args(args: argparse.Namespace) -> argparse.Namespace:
    if args.package:
        return args

    print("Docker Link SPK 生成器")
    print("Package ID 必须唯一，建议只用英文和数字，例如 DockerLinkJellyfin。")
    args.package = ask("Package ID", "DockerLinkJellyfin")
    args.display_name = ask("桌面显示名称", "Jellyfin")
    args.default_url = ask("完整 URL，留空则使用当前 DSM 主机 + 端口", "")
    if not args.default_url:
        args.default_port = ask("默认端口", "8096")
        args.default_protocol = ask("协议 http/https", "http").lower()
        if args.default_protocol not in ("http", "https"):
            args.default_protocol = "http"
    args.description = ask("描述", f"Open {args.display_name} from the DSM desktop.")
    args.icon = ask("PNG 图标路径，可留空使用默认图标", "")
    return args


def run_gui() -> None:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title("Docker Link SPK 生成器")
    root.geometry("720x520")
    root.minsize(680, 480)

    values = {
        "package": tk.StringVar(value="DockerLinkJellyfin"),
        "display_name": tk.StringVar(value="Jellyfin"),
        "default_url": tk.StringVar(value=""),
        "default_port": tk.StringVar(value="8096"),
        "default_protocol": tk.StringVar(value="http"),
        "description": tk.StringVar(value="从 DSM 桌面打开 Jellyfin。"),
        "icon": tk.StringVar(value=""),
        "output_dir": tk.StringVar(value=str(DEFAULT_OUTPUT)),
    }

    def choose_icon() -> None:
        filename = filedialog.askopenfilename(
            title="选择图标图片",
            filetypes=[
                ("常见图片", "*.png *.jpg *.jpeg *.webp *.bmp *.ico *.tif *.tiff"),
                ("PNG", "*.png"),
                ("JPEG", "*.jpg *.jpeg"),
                ("WebP", "*.webp"),
                ("所有文件", "*.*"),
            ],
        )
        if filename:
            values["icon"].set(filename)

    def choose_output_dir() -> None:
        dirname = filedialog.askdirectory(title="选择输出文件夹")
        if dirname:
            values["output_dir"].set(dirname)

    def build_from_ui() -> None:
        package = values["package"].get().strip()
        display = values["display_name"].get().strip()
        if not package:
            messagebox.showerror("缺少 Package ID", "Package ID 必须填写，例如 DockerLinkJellyfin。")
            return
        if not display:
            messagebox.showerror("缺少显示名称", "桌面显示名称必须填写。")
            return

        try:
            output = build_package(
                package=package,
                display_name=display,
                description=values["description"].get().strip(),
                default_url=values["default_url"].get().strip(),
                default_port=values["default_port"].get().strip(),
                default_protocol=values["default_protocol"].get().strip(),
                icon=values["icon"].get().strip(),
                output_dir=Path(values["output_dir"].get().strip() or DEFAULT_OUTPUT).resolve(),
            )
        except Exception as exc:
            messagebox.showerror("生成失败", str(exc))
            return

        messagebox.showinfo("生成完成", f"SPK 已生成：\n{output}")

    frame = ttk.Frame(root, padding=18)
    frame.grid(row=0, column=0, sticky="nsew")
    root.columnconfigure(0, weight=1)
    root.rowconfigure(0, weight=1)
    frame.columnconfigure(1, weight=1)

    title = ttk.Label(frame, text="Docker Link SPK 生成器", font=("Microsoft YaHei UI", 15, "bold"))
    title.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 16))

    rows = [
        ("Package ID", "package", "DSM 内部套件 ID，必须唯一，例如 DockerLinkJellyfin"),
        ("桌面显示名称", "display_name", "显示在 DSM 主菜单或桌面里的名字"),
        ("完整目标 URL", "default_url", "可留空；填写后优先打开这个完整地址"),
        ("目标端口", "default_port", "完整 URL 留空时使用当前 DSM 主机名 + 端口"),
        ("描述", "description", "套件描述文字"),
        ("图标图片", "icon", "支持 PNG/JPG/JPEG/WEBP/BMP/ICO/TIFF，会自动转 PNG"),
        ("输出目录", "output_dir", "生成的 .spk 文件保存位置"),
    ]

    for row_index, (label, key, hint) in enumerate(rows, start=1):
        ttk.Label(frame, text=label).grid(row=row_index, column=0, sticky="w", pady=6)
        entry = ttk.Entry(frame, textvariable=values[key])
        entry.grid(row=row_index, column=1, sticky="ew", padx=(12, 8), pady=6)
        if key == "icon":
            ttk.Button(frame, text="选择图片", command=choose_icon).grid(row=row_index, column=2, sticky="ew", pady=6)
        elif key == "output_dir":
            ttk.Button(frame, text="选择目录", command=choose_output_dir).grid(row=row_index, column=2, sticky="ew", pady=6)
        else:
            ttk.Label(frame, text=hint, foreground="#666").grid(row=row_index, column=2, sticky="w", pady=6)

    protocol_row = len(rows) + 1
    ttk.Label(frame, text="协议").grid(row=protocol_row, column=0, sticky="w", pady=6)
    ttk.Combobox(
        frame,
        textvariable=values["default_protocol"],
        values=("http", "https"),
        state="readonly",
        width=12,
    ).grid(row=protocol_row, column=1, sticky="w", padx=(12, 8), pady=6)
    ttk.Label(frame, text="仅在完整目标 URL 留空时使用", foreground="#666").grid(row=protocol_row, column=2, sticky="w", pady=6)

    actions = ttk.Frame(frame)
    actions.grid(row=protocol_row + 1, column=0, columnspan=3, sticky="ew", pady=(22, 0))
    actions.columnconfigure(0, weight=1)
    ttk.Button(actions, text="生成 SPK", command=build_from_ui).grid(row=0, column=1, padx=(0, 8))
    ttk.Button(actions, text="退出", command=root.destroy).grid(row=0, column=2)

    note = ttk.Label(
        frame,
        text="提示：每个 DSM 应用必须使用不同的 Package ID；相同 Package ID 会被 DSM 视为同一个套件。",
        foreground="#444",
    )
    note.grid(row=protocol_row + 2, column=0, columnspan=3, sticky="w", pady=(18, 0))

    root.mainloop()


def main() -> None:
    args = parse_args()
    if len(sys.argv) == 1:
        run_gui()
        return
    args = interactive_args(args)
    output = build_package(
        package=args.package,
        display_name=args.display_name or args.package,
        description=args.description,
        default_url=args.default_url,
        default_port=args.default_port,
        default_protocol=args.default_protocol,
        icon=args.icon,
        output_dir=args.output_dir.resolve(),
    )
    print()
    print(f"生成成功: {output}")
    print("把这个 .spk 上传到 DSM 套件中心手动安装即可。")
    if sys.stdin.isatty() and not os.environ.get("CI"):
        input("按回车退出...")


if __name__ == "__main__":
    main()
