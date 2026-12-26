from email.parser import BytesParser
from email.policy import default
from pathlib import Path
from zipfile import ZipFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RUNTIME = ROOT / ".thu-days" / "win" / "runtime-webview.zip"
WINDOWS = {
    "os_name": "nt", "sys_platform": "win32", "platform_machine": "AMD64",
    "platform_system": "Windows", "platform_python_implementation": "CPython",
    "implementation_name": "cpython", "python_version": "3.12", "python_full_version": "3.12.10",
    "implementation_version": "3.12.10", "extra": "",
}


def check_runtime(path=RUNTIME):
    packages = {}
    requirements = []
    with ZipFile(path) as runtime:
        names = runtime.namelist()
        if len(set(name.casefold() for name in names)) != len(names):
            raise ValueError("Windows 运行包包含同名路径")
        for name in names:
            if name.casefold().startswith(("browsers/", "playwright/", "greenlet/")):
                raise ValueError("运行包仍包含浏览器依赖，请运行 --prepare 重新准备")
            if not name.endswith(".dist-info/METADATA"):
                continue
            metadata = BytesParser(policy=default).parsebytes(runtime.read(name), headersonly=True)
            package = canonicalize_name(metadata["Name"])
            if package in packages:
                raise ValueError(f"Windows 运行包包含多个 {package} 版本")
            packages[package] = metadata["Version"]
            requirements.extend((package, Requirement(item)) for item in metadata.get_all("Requires-Dist", []))
    for file in [ROOT / "requirements.txt", HERE / "constraints.txt", HERE / "webview.txt"]:
        requirements.extend((file.name, Requirement(line)) for line in file.read_text().splitlines()
                            if line.strip() and not line.startswith("#"))
    for package, requirement in requirements:
        if requirement.marker and not requirement.marker.evaluate(WINDOWS):
            continue
        version = packages.get(canonicalize_name(requirement.name))
        if not version or version not in requirement.specifier:
            raise ValueError(f"{package} 需要 {requirement}，运行包中的版本为 {version}")
    print(f"Windows 运行包内的 {len(packages)} 个 Python 包满足依赖要求。")


if __name__ == "__main__":
    check_runtime()
