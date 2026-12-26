import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from release_update import ASSETS, REPOSITORY, Release, format_release_notes, version_numbers


ROOT = Path(__file__).resolve().parent
FILE = ROOT / "VERSION"
ORIGINS = {f"git@github.com:{REPOSITORY}.git", f"https://github.com/{REPOSITORY}.git",
           f"https://github.com/{REPOSITORY}"}


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def output(*args):
    return subprocess.check_output(args, text=True, encoding="utf-8").rstrip("\n")


def git(*args):
    return output("git", *args)


def gh(*args):
    return output("gh", *args)


def patch_version(current):
    major, minor, patch = version_numbers(current)
    result = f"{major}.{minor}.{patch + 1}"
    version_numbers(result)
    return result


def check_origin():
    require(git("branch", "--show-current") == "main", "只能从 main 发布。")
    require(git("remote", "get-url", "--all", "origin") in ORIGINS and
            git("remote", "get-url", "--push", "--all", "origin") in ORIGINS,
            f"请确认 origin 只指向 github.com/{REPOSITORY}。")


def check_remote(base, current, tag):
    check_origin()
    refs = git("ls-remote", "--refs", "origin", "refs/heads/main", f"refs/tags/{tag}")
    require(refs == f"{base}\trefs/heads/main", f"远程 main 与本地基准不一致，或 {tag} 已存在。")
    require(not git("tag", "--list", tag), f"本地已有 {tag}，请核对上一次发布。")
    latest = gh("api", f"repos/{REPOSITORY}/releases/latest", "--jq", ".tag_name")
    require(latest == f"v{current}", f"GitHub 最新正式版为 {latest}，与本地版本 v{current} 不一致。")


def check_workspace(base, content):
    require(git("rev-parse", "HEAD") == base, "准备发布期间 HEAD 已改变。")
    status = git("status", "--short", "--untracked-files=all")
    require(not git("diff", "--cached", "--name-only"), "暂存区有改动，请先处理。")
    require(status in ("", " M VERSION"), "有尚未提交的改动，请先处理工作区。")
    require(FILE.is_file() and not FILE.is_symlink(), "VERSION 必须是普通文件。")
    if status:
        require(FILE.read_bytes() == content and not os.access(FILE, os.X_OK),
                "已有 VERSION 改动与本次发布不符。")
    return bool(status)


def write_version(content):
    # 仅更新纯文本版本号，保留源码和其他工作区内容。
    with tempfile.NamedTemporaryFile(dir=ROOT / ".thu-days" / "work", delete_on_close=False) as temp:
        temp.write(content)
        temp.flush()
        os.chmod(temp.name, 0o644)
        os.fsync(temp.fileno())
        temp.close()
        os.replace(temp.name, FILE)


def check_commit(base, commit, tag, content):
    require(git("rev-list", "--parents", "-n", "1", commit) == f"{commit} {base}" and
            git("log", "-1", "--format=%s", commit) == f"发布 THU-Days {tag}" and
            git("diff", "--name-only", base, commit) == "VERSION" and
            git("ls-tree", commit, "VERSION").startswith("100644 blob ") and
            subprocess.check_output(["git", "show", f"{commit}:VERSION"]) == content and
            git("rev-parse", "HEAD") == commit and not git("status", "--short"),
            "当前提交必须是仅修改 VERSION 的补丁版本提交，且工作区干净。")


def commit_version(base, tag, content, tests):
    require(check_workspace(base, content), "VERSION 在验证期间已改变。")
    print(git("diff"), git("diff", "--cached"), flush=True)
    git("add", "--", "VERSION")
    print(git("diff", "--cached"), flush=True)
    require(git("diff", "--cached", "--name-only") == "VERSION" and
            subprocess.check_output(["git", "show", ":VERSION"]) == content and
            git("ls-files", "--stage", "VERSION").startswith("100644 "),
            "暂存内容已改变，请检查 VERSION 和暂存区。")
    git("diff", "--cached", "--check")
    tree = git("write-tree")
    require(git("rev-parse", "HEAD") == base and git("status", "--short") == "M  VERSION",
            "发布期间工作区或提交基准已改变。")
    notes = (f"Testing\npython -m unittest {' '.join(tests)} 退出 0，测试通过。\n"
             "版本提交仅更新独立审查范围内的 VERSION，发布前已核对目标文件树。\n\n"
             "Risk\n高风险，标签会触发三个平台的构建和正式发布。\n\n"
             "How to undo\n如需停止分发，撤下问题版本并将上一版设为最新，修正后发布更高版本。")
    print(git("commit", "--only", "-m", f"发布 THU-Days {tag}", "-m", notes, "--", "VERSION"), flush=True)
    commit = git("rev-parse", "HEAD")
    require(git("rev-parse", f"{commit}^{{tree}}") == tree, "提交与已检查的版本不同，未推送。")
    return commit


def wait_for_release(commit, tag):
    deadline = time.monotonic() + 120
    while True:
        runs = json.loads(gh("run", "list", "--repo", REPOSITORY, "--workflow", "release.yml",
                             "--event", "push", "--commit", commit, "--json", "databaseId,headBranch,url"))
        matches = [run for run in runs if run["headBranch"] == tag]
        if matches:
            break
        require(time.monotonic() < deadline, f"已推送 {tag}，尚未看到发布任务。请在 GitHub Actions 核对。")
        time.sleep(5)
    print(matches[0]["url"], flush=True)
    subprocess.run(["gh", "run", "watch", str(matches[0]["databaseId"]), "--repo", REPOSITORY,
                    "--exit-status", "--interval", "15", "--compact"], check=True)
    result = json.loads(gh("api", f"repos/{REPOSITORY}/releases/latest"))
    require(result["tag_name"] == tag, f"最新正式版尚未指向 {tag}。")
    for name in ASSETS.values():
        Release.parse(result, name)
    require(any(item["name"] == "SHA256SUMS" and item["state"] == "uploaded" for item in result["assets"]),
            "缺少 SHA256SUMS。")
    print("已发布", result["html_url"])


def main():
    parser = argparse.ArgumentParser(prog="release", description="发布 THU-Days 补丁版本")
    parser.add_argument("action", choices=["patch", "notes"])
    parser.add_argument("target", nargs="?", help="notes 子命令对应的版本号或标签")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="核对发布目标和版本，不修改文件或推送")
    mode.add_argument("--prepare", action="store_true", help="仅准备 VERSION 供审查，再运行 release patch 发布")
    mode.add_argument("--resume", action="store_true", help="继续推送已提交但尚未推送的补丁版本")
    args = parser.parse_args()
    if args.action == "notes":
        require(args.target, "请提供版本号或标签，例如 v1.0.3。")
        sys.stdout.write(format_release_notes(args.target.removeprefix("v")))
        return
    require(args.target is None, "patch 命令不接受额外位置参数。")
    require(Path.cwd().resolve() == ROOT and Path(git("rev-parse", "--show-toplevel")).resolve() == ROOT,
            "请在 THU-Days 发布仓库根目录运行。")
    head = git("rev-parse", "HEAD")
    base = git("rev-parse", "HEAD^") if args.resume else head
    require(git("ls-tree", base, "VERSION").startswith("100644 blob "),
            "基准提交没有 VERSION，无法从这个提交发布补丁。")
    current = git("show", f"{base}:VERSION")
    version = patch_version(current)
    format_release_notes(version)
    content = (version + "\n").encode("ascii")
    tag = "v" + version
    prepared = False
    if args.resume:
        check_commit(base, head, tag, content)
    else:
        prepared = check_workspace(base, content)
    check_remote(base, current, tag)
    print(f"{REPOSITORY}  main@{base[:10]}  v{current} → {tag}", flush=True)
    if args.dry_run:
        return
    scratch = ROOT / ".thu-days" / "work"
    scratch.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(scratch)
    if not args.resume and not prepared:
        require(not check_workspace(base, content), "VERSION 在检查期间已改变。")
        write_version(content)
    if args.prepare:
        print(git("diff", "--", "VERSION"))
        return
    tests = ["test_desktop", "test_pagination", "test_seats", "test_campus_imports", "test_release_update"]
    subprocess.run([sys.executable, "-B", "-m", "unittest", *tests], check=True)
    commit = head if args.resume else commit_version(base, tag, content, tests)
    check_remote(base, current, tag)
    check_commit(base, commit, tag, content)
    print(git("log", "--oneline", f"{base}..{commit}"), git("diff", base, commit), flush=True)
    # 主分支和标签一并推送，任一引用发生冲突时远端均保持原状。
    subprocess.run(["git", "push", "--atomic", "--no-follow-tags", "origin",
                    f"{commit}:refs/heads/main", f"{commit}:refs/tags/{tag}"], check=True)
    git("fetch", "--no-tags", "origin", f"refs/tags/{tag}:refs/tags/{tag}")
    require(git("rev-parse", f"refs/tags/{tag}") == commit, "远端标签与发布提交不一致。")
    wait_for_release(commit, tag)


if __name__ == "__main__":
    main()
