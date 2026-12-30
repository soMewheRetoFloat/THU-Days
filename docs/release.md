# 打包、自动更新与发布指南

本文档说明 `THU-Days` 的三端打包构建、自动更新安全与替换机制、`./release patch` 发布流程以及发版前后的验收清单。

---

## 一、三端构建产物与打包校验

| 平台 | 构建脚本 | 产物与要求 | 构建内置自检 |
| --- | --- | --- | --- |
| macOS arm64 | [packaging/build-mac.sh](../packaging/build-mac.sh) | `dist/THU-Days.dmg`（内含 `THU-Days.app`），macOS 14+ | 检查 `Info.plist` 版本与图标、校验 `pyi-archive_viewer` 必含/禁用模块、本机签名与 `codesign --verify --deep --strict`、成品 `--check`、`hdiutil verify` |
| Windows x64 | [packaging/windows/build.py](../packaging/windows/build.py) | `dist/THU-Days.exe`（Go 单文件启动器内嵌 `bundle.zip`） | `check_runtime.py` 核对 41 个依赖包与路径冲突、`go test` 运行 `TestWindowsBundle`（PE 架构/GUI/图标/解压/旧缓存清理）、Windows 上执行 `THU-Days.exe --check` |
| Linux x86_64 | [packaging/linux/build.sh](../packaging/linux/build.sh) | `dist/THU-Days-linux-x86_64.AppImage`（复用系统 GTK 3 + WebKit2GTK 2.40+） | `prune_system_libs.py` 剥离宿主库、`check_bundle.py` 校验模块与 `ldd`、`desktop-file-validate`、256×256 图标校验、空白 `HOME` 下验证无显示环境扫描拦截及 `xvfb-run` `--appimage-extract-and-run --check` 与 FUSE `--check` |

打包改动注意：
- 三端临时构建目录均放在 `.thu-days/` 下，macOS 与 Linux 脚本退出时通过 `trap` 自动清理 `$release`。
- Windows 启动器（[packaging/windows/archive.go](../packaging/windows/archive.go)）首次解压或复用当前 `bundleID` 时，会清理 `%LOCALAPPDATA%\THU-Days\` 下的历史 20 位十六进制版本目录与残留 `setup-*` 目录，同时保留 `disable-auto-update` 文件与其他无关条目。
- 依赖版本需统一锁定：[requirements.txt](../requirements.txt)、[packaging/windows/constraints.txt](../packaging/windows/constraints.txt)、[packaging/requirements-mac.txt](../packaging/requirements-mac.txt)、[packaging/linux/requirements.txt](../packaging/linux/requirements.txt) 与 [.github/workflows/release.yml](../.github/workflows/release.yml) 的构建工具版本保持精确一致。

---

## 二、自动更新机制（[release_update.py](../release_update.py)）

```mermaid
flowchart LR
    Launch["桌面正式包启动"] -->|"UpdateManager.create()"| Check["独立 httpx 请求 GitHub latest API"]
    Check -->|"解析正式版与资产摘要"| Avail["状态 available"]
    Avail -->|"用户点击下载并更新"| Down["手动追踪最多 5 跳 HTTPS 重定向 + HOSTS 白名单"]
    Down -->|"流式大小上限 + fsync + SHA-256"| Stage["macOS 挂载复制验签 / Linux chmod 755 / Windows 暂存同目录"]
    Stage --> Ready["状态 ready，等待正常退出"]
    Ready -->|"UpdateManager.close()（幂等）"| Apply["macOS RENAME_SWAP / Windows 交接子进程重试替换 / Linux os.replace"]
```

关键安全与故障恢复约束：
- **状态机防卡住**：`UpdateManager.run()` 显式捕获代理异常（无 `socksio` 的 `ImportError`、畸形 URL 的 `httpx.InvalidURL`）、网络错误、解析错误与文件错误，并在 `finally` 中保证非取消的未完成操作一律进入 `error` 状态，永不滞留在 `checking`/`downloading`。
- **macOS 卷卸载与清理**：`detach_mac()` 先短暂重试两次，仍忙时使用 `hdiutil detach -force`；`cleanup()` 在目录仍含挂载卷时禁止执行 `shutil.rmtree`，防止删除只读挂载点引发异常逃逸。
- **Windows 替换与错误反馈**：`handoff_windows()` 仅传递父进程等待句柄给隔离的 `-I -B` 子进程；`replace_windows()` 在父进程退出后最多重试 5 次（每次重新校验 SHA-256 与目标 `file_id`），替换失败清理可信临时目录并弹窗提示，替换成功后临时空目录删除失败仅记日志不误报失败。
- **Linux 路径兼容**：仅当 `APPIMAGE` 为非空绝对路径时由 `UpdateManager.create()` 启用更新；直接运行 `--appimage-extract` 解压产物时自动跳过更新功能正常启动。`XDG_CONFIG_HOME` 为空或相对路径时回退 `~/.config`。

---

## 三、补丁发布流程

发布前必须满足：全部改动已通过 L1 测试、独立代码审查 `Important` 归零、并已提交推送至 `origin/main`，工作区与暂存区干净。

```bash
# 1. 预览目标仓库、基准提交与版本号递增（只读）
./release patch --dry-run

# 2. 可选：仅生成 VERSION 改动供复核
./release patch --prepare

# 3. 正式发布：递增 VERSION、跑 L1 测试、仅提交 VERSION、原子推送 main 与 vX.Y.Z 标签、等待三端构建与 Release 附件校验完成
./release patch

# 4. 如本地已生成版本提交但网络中断，核对后继续推送同一提交
./release patch --resume
```

GitHub Actions 工作流说明：
- [.github/workflows/release.yml](../.github/workflows/release.yml)：推送 `v*.*.*` 标签后并行构建 macOS / Windows / Linux 成品，全部通过后在独立的 `publish` 任务（仅此任务拥有 `contents: write` 权限）校验标签提交、版本号严格递增、生成 `SHA256SUMS` 并发布正式 Release。手动触发 `workflow_dispatch` 仅执行构建与自检，不发布。
- [.github/workflows/upgrade.yml](../.github/workflows/upgrade.yml)：手动触发，在全新托管桌面环境运行 [packaging/check_upgrade.py](../packaging/check_upgrade.py) 验证旧版正式包自动升级到最新正式包。

### 撤回与恢复
- 发现已发布版本存在严重缺陷时，先将问题 Release 撤下或改为草稿，并将上一稳定版本重新设为 Latest，修复并验证后发布更高版本号（已升级用户通过递增版本号获取修复）。

---

## 四、发版前后人工验证清单

每项按 **做 / 应看到 / 不对时看** 执行：

1. **GitHub Release 附件完整**
   - **做**：打开最新 Release 页面，核对 `THU-Days.dmg`、`THU-Days.exe`、`THU-Days-linux-x86_64.AppImage` 与 `SHA256SUMS`。
   - **应看到**：四个文件齐全，版本号与 [VERSION](../VERSION) 一致，且被标记为 Latest。
   - **不对时看**：[.github/workflows/release.yml](../.github/workflows/release.yml) 对应平台构建日志。

2. **旧版自动更新到新版**
   - **做**：启动上一正式版，点击右上角「更新」→「下载并更新」，待提示完成后正常退出再重新打开原路径程序（或更新 `check_upgrade.py` 摘要后手动触发 `upgrade.yml`）。
   - **应看到**：自动发现新版本、下载校验通过、退出后原应用替换为新版本，重新打开后显示新版本号及「已是最新版本」，且应用所在目录无残留 `.thu-update-*`。
   - **不对时看**：检查目标目录写入权限、网络代理设置及对应平台日志。

3. **个人账号五栏目冒烟（改动校内解析或认证时必做）**
   - **做**：运行 `.thu-days/venv/bin/python -B verify_annual.py`，本人在主窗口完成统一认证。
   - **应看到**：五个栏目依次完成、总览卡片与详情页一致、食堂与自习自选月份正常，且点击「切换账号」后报告与会话彻底清除。
   - **不对时看**：查看 [campus-protocols.md](campus-protocols.md) 核对校方接口是否改版。
