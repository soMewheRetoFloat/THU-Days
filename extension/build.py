import json
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parent.parent
EXT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
WORK = ROOT / ".thu-days" / "work" / "extension-build"

sys.path.insert(0, str(ROOT))
from app import JOURNALS, dining_report
from library_seats import sample_report
from release_update import VERSION

HOST_PERMISSIONS = [
    "https://id.tsinghua.edu.cn/*",
    "https://idp.tsinghua.edu.cn/*",
    "https://info.tsinghua.edu.cn/*",
    "https://oauth.tsinghua.edu.cn/*",
    "https://webvpn.tsinghua.edu.cn/*",
    "https://card.tsinghua.edu.cn/*",
    "https://seat.lib.tsinghua.edu.cn/*",
    "http://seat.lib.tsinghua.edu.cn/api/id_tsinghua_callback*",
    "https://learn.tsinghua.edu.cn/*",
    "https://zhjw.cic.tsinghua.edu.cn/*",
    "https://www.sports.tsinghua.edu.cn/*",
    "https://discover.lib.tsinghua.edu.cn/*",
]

ROUTE_MAP = {
    "/": "/overview.html",
    "/?module=overview": "/overview.html",
    "/?module=dining": "/dining.html",
    "/?module=library": "/library-query.html",
    "/?module=courses": "/courses.html",
    "/?module=sports": "/sports.html",
    "/?module=books": "/books.html",
    "/report": "/report.html",
    "/report?range=custom": "/report.html?range=custom",
    "/report/example": "/report-example.html",
    "/library": "/library.html",
    "/library?range=custom": "/library.html?range=custom",
    "/library/example": "/library-example.html",
}


def build_manifest(target):
    manifest = {
        "manifest_version": 3,
        "name": "THU-Days · 清华园里的一年",
        "short_name": "THU-Days",
        "version": VERSION,
        "description": "在浏览器本地生成清华校园年度总结（食堂、自习、课程、运动、借阅），零服务器托管。",
        "icons": {
            "16": "icons/icon-16.png",
            "32": "icons/icon-32.png",
            "48": "icons/icon-48.png",
            "128": "icons/icon-128.png",
        },
        "action": {
            "default_title": "打开 THU-Days 清华园里的一年",
            "default_icon": {
                "16": "icons/icon-16.png",
                "32": "icons/icon-32.png",
                "48": "icons/icon-48.png",
                "128": "icons/icon-128.png",
            },
        },
        "permissions": [
            "cookies",
            "tabs",
            "scripting",
            "storage",
            "webRequest",
            "declarativeNetRequestWithHostAccess",
        ],
        "host_permissions": HOST_PERMISSIONS,
        "declarative_net_request": {
            "rule_resources": [
                {
                    "id": "seat_callback",
                    "enabled": True,
                    "path": "rules/seat_callback.json",
                }
            ]
        },
        "content_security_policy": {
            "extension_pages": "script-src 'self'; object-src 'self';",
        },
    }
    if target == "firefox":
        manifest["background"] = {"scripts": ["ext/background.js"], "type": "module"}
        manifest["browser_specific_settings"] = {
            "gecko": {
                "id": "thu-days@somewheretofloat.github.io",
                "strict_min_version": "127.0",
            }
        }
    else:
        manifest["background"] = {"service_worker": "ext/background.js", "type": "module"}
    return manifest


def pick_largest_ico_frame(ico, magick):
    cmd = [magick, "identify", "-format", "%p %w %h\n", str(ico)]
    if Path(magick).name == "convert":
        identify = shutil.which("identify")
        if not identify:
            return -1
        cmd = [identify, "-format", "%p %w %h\n", str(ico)]
    output = subprocess.check_output(cmd, text=True)
    best_index = 0
    best_area = -1
    for line in output.splitlines():
        parts = line.split()
        if len(parts) != 3:
            continue
        idx, width, height = int(parts[0]), int(parts[1]), int(parts[2])
        if width * height > best_area:
            best_area = width * height
            best_index = idx
    return best_index


def generate_icons(icons_dir):
    icons_dir.mkdir(parents=True, exist_ok=True)
    ico = ROOT / "static" / "THU-Days.ico"
    sizes = (16, 32, 48, 128)
    sips = shutil.which("sips")
    magick = shutil.which("magick") or shutil.which("convert")
    if magick:
        base_png = WORK / "icon-256.png"
        base_png.parent.mkdir(parents=True, exist_ok=True)
        frame = pick_largest_ico_frame(ico, magick)
        subprocess.run([magick, f"{ico}[{frame}]", "-resize", "256x256", str(base_png)], check=True)
        for size in sizes:
            subprocess.run([magick, str(base_png), "-resize", f"{size}x{size}", str(icons_dir / f"icon-{size}.png")], check=True)
        return
    if sips:
        for size in sizes:
            subprocess.run(
                [sips, "-s", "format", "png", "-z", str(size), str(size), str(ico),
                 "--out", str(icons_dir / f"icon-{size}.png")],
                check=True,
                stdout=subprocess.DEVNULL,
            )
        return
    raise RuntimeError("生成扩展图标需要 ImageMagick（magick/convert）或 macOS sips。")


def bundle_scripts(ext_dir):
    ext_dir.mkdir(parents=True, exist_ok=True)
    esbuild = EXT / "node_modules" / ".bin" / ("esbuild.cmd" if sys.platform == "win32" else "esbuild")
    if not esbuild.is_file():
        raise RuntimeError("请先在 extension 目录运行 npm install 安装依赖。")
    subprocess.run(
        [
            str(esbuild),
            str(EXT / "src" / "background.js"),
            "--bundle",
            "--format=esm",
            "--platform=browser",
            "--target=chrome114,firefox127",
            "--define:process.env.NODE_ENV=\"production\"",
            f"--outfile={ext_dir / 'background.js'}",
        ],
        check=True,
    )
    subprocess.run(
        [
            str(esbuild),
            str(EXT / "src" / "bridge.js"),
            "--bundle",
            "--format=iife",
            "--platform=browser",
            "--target=chrome114,firefox127",
            "--define:process.env.NODE_ENV=\"production\"",
            f"--outfile={ext_dir / 'bridge.js'}",
        ],
        check=True,
    )


def rewrite_html_for_extension(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    for link in soup.find_all("a", href=True):
        href = link["href"]
        if href in ROUTE_MAP:
            link["href"] = ROUTE_MAP[href]
    native_script = soup.find("script", src="/static/native.js")
    if native_script is not None:
        bridge = soup.new_tag("script", src="/ext/bridge.js")
        native_script.insert_after(bridge)
    return str(soup)


def render_pages(out_dir):
    env = Environment(loader=FileSystemLoader(str(ROOT / "templates")), autoescape=True)
    env.globals["app_version"] = VERSION

    sample_dining_rows = json.loads((ROOT / "sample_dining.json").read_text(encoding="utf-8"))
    dates = sorted(str(row["txdate"])[:10] for row in sample_dining_rows)
    dining_example = dining_report(sample_dining_rows, dates[0], dates[-1])
    library_example = sample_report()

    pages = [
        ("overview.html", "campus.html", {"section": "overview", "label": "总览"}),
        ("dining.html", "index.html", {"library": False, "section": "dining"}),
        ("library-query.html", "index.html", {"library": True, "section": "library"}),
        ("courses.html", "campus.html", {"section": "courses", "label": JOURNALS["courses"]}),
        ("sports.html", "campus.html", {"section": "sports", "label": JOURNALS["sports"]}),
        ("books.html", "campus.html", {"section": "books", "label": JOURNALS["books"]}),
        ("report.html", "report.html", {"example": None}),
        ("report-example.html", "report.html", {"example": dining_example}),
        ("library.html", "library.html", {"example": None}),
        ("library-example.html", "library.html", {"example": library_example}),
    ]
    for filename, template_name, context in pages:
        rendered = env.get_template(template_name).render(**context)
        (out_dir / filename).write_text(rewrite_html_for_extension(rendered), encoding="utf-8")


def package_zip(source_dir, zip_path):
    if zip_path.exists():
        zip_path.unlink()
    with ZipFile(zip_path, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for file_path in sorted(source_dir.rglob("*")):
            if file_path.is_file():
                archive.write(file_path, file_path.relative_to(source_dir).as_posix())


def build_all():
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)

    staging = WORK / "common"
    staging.mkdir(parents=True, exist_ok=True)
    generate_icons(staging / "icons")
    bundle_scripts(staging / "ext")
    render_pages(staging)
    shutil.copytree(ROOT / "static", staging / "static")
    rules_dir = staging / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(EXT / "rules" / "seat_callback.json", rules_dir / "seat_callback.json")
    shutil.copy2(ROOT / "LICENSE", staging / "LICENSE")

    outputs = []
    for target in ("chromium", "firefox"):
        target_dir = DIST / f"thu-days-extension-{target}"
        if target_dir.exists():
            shutil.rmtree(target_dir)
        shutil.copytree(staging, target_dir)
        manifest = build_manifest(target)
        (target_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        zip_path = DIST / f"THU-Days-extension-{target}.zip"
        package_zip(target_dir, zip_path)
        outputs.append((target, target_dir, zip_path))
    shutil.rmtree(WORK)
    for target, target_dir, zip_path in outputs:
        print(f"[{target}] {target_dir} -> {zip_path} ({zip_path.stat().st_size} bytes)")


if __name__ == "__main__":
    build_all()
