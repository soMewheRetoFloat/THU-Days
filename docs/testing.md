# 测试分类与验证矩阵

本文档定义 `THU-Days` 的五级测试分类（L1–L5）、运行前提、环境变量说明，以及按改动范围决定必须执行的检查清单。汇报验证结果时，只列出已经执行的检查，未执行的层级明确注明原因。

---

## 一、五级测试分类总览

| 层级 | 定位 | 网络与账号依赖 | 典型耗时 | 入口命令 / 文件 |
| --- | --- | --- | --- | --- |
| **L1 离线快速单测与静态检查** | 核心逻辑、安全边界、解析与状态机回归 | 零外网、零浏览器、零账号 | ~4 秒 | `unittest` 五套件 + AST / JS / Bash / Go vet |
| **L2 浏览器界面与登录入口测试** | 页面交互、导入、响应式布局与学校认证页跳转 | 需 Playwright Chromium + 校园网/公网（不登录账号） | 1–2 分钟 | `test_campus_ui.py` |
| **L3 打包产物构建与离线自检** | 三端成品打包、依赖白名单/黑名单、图标一致性与 `--check` | 需对应目标平台构建环境 | 3–10 分钟 | `build-mac.sh` / `build.py` / `build.sh` |
| **L4 个人账号端到端验证** | 本人今年五栏目年度报告、总览与自选月份核对 | 需本人在窗口完成清华统一认证 | 3–5 分钟 | `verify_annual.py` / `verify_annual.py --dev` |
| **L5 跨版本正式包升级测试** | 从已发布旧版自动下载、校验并替换为最新版 | 需 GitHub Actions 托管独立桌面与已发布的最新正式版 | 5–15 分钟 | `.github/workflows/upgrade.yml` + `packaging/check_upgrade.py` |

---

## 二、各层级覆盖范围与运行方式

### L1：离线快速单测与静态检查（每次改动必跑）

覆盖五个离线单元测试文件及语法检查：

| 测试文件 | 覆盖内容 |
| --- | --- |
| [test_desktop.py](../test_desktop.py) | 桌面接口来源与日期校验、`NativeServer.desktop()` 布尔拦截与关窗防阻塞、`service_cookies` 同主机带前导点号与子域隔离、`service_client` 响应钩子、校园卡 HTTP 200 HTML 失效驱逐、异常清理闭环、关闭幂等性、`/api/analyze` 口径、纯 Python 模块无浏览器依赖 |
| [test_pagination.py](../test_pagination.py) | 校园卡流水跨页重叠、乱序重复拒绝与异常回滚不污染 `seen` |
| [test_seats.py](../test_seats.py) | 图书馆座位空表核对、满页无总数核对、残缺分页拒绝、全量核对分页大小保留 |
| [test_campus_imports.py](../test_campus_imports.py) | ICS 时区/例外日/RDATE/重复规则资源上限防护、XLSX 日期时间/纯数字名称/布尔拒绝/非标准压缩与解压上限拦截、CSV/TSV 导入 |
| [test_release_update.py](../test_release_update.py) | 版本号与补丁递增、`Release.parse` 校验、下载重定向白名单与流式大小上限、`UpdateManager` 代理异常恢复与幂等关闭、Linux 路径与 `APPIMAGE` 缺失保护、`write_version` 权限与清理 |
| [extension/test/extension.test.mjs](../extension/test/extension.test.mjs) | 浏览器扩展 URL/WebVPN 安全边界、校园卡 AES-128-ECB 与 Python `dining_report` 逐字节一致性、五项校内解析器、CSV/TSV/XLSX/ICS 浏览器本地导入与资源防护 |

执行命令：

```bash
.thu-days/venv/bin/python -B -m unittest -v test_desktop test_pagination test_seats test_campus_imports test_release_update
node --test extension/test/*.test.mjs
.thu-days/venv/bin/python -B -c "import ast, pathlib; [ast.parse(p.read_text(encoding='utf-8'), filename=str(p)) for p in pathlib.Path('.').rglob('*.py') if '.thu-days' not in p.parts and 'dist' not in p.parts]"
for f in static/*.js; do node --check "$f" || exit 1; done
bash -n packaging/build-mac.sh && bash -n packaging/linux/build.sh
```

### L2：浏览器界面与认证入口测试

- 文件：[test_campus_ui.py](../test_campus_ui.py)、[test_extension_e2e.py](../test_extension_e2e.py)
- 覆盖范围：导航与 375px 窄屏无横向溢出、自定义日期切换、登录页阻断明文 HTTP、ICS 导入与总览联动、无桌面桥接静态页降级、过期年份拦截、清华统一登录页勾选与取消、`bound=True` 阻断二次账号登录、`report_scope` 切换清空与资料目录复用，以及真实 Chromium 加载 MV3 浏览器扩展的页面渲染、样例切换、本地 ICS/XLSX 导入、参数校验与重置。
- 运行前置：已安装 `packaging/requirements-browser.txt` 与 Playwright Chromium（扩展端到端测试另需在 `extension/` 安装 npm 依赖）。
- 执行命令：

```bash
.thu-days/venv/bin/python -B -m unittest -v test_campus_ui test_extension_e2e
```

### L3：打包产物构建与离线自检

- **macOS arm64**：运行 `bash packaging/build-mac.sh`，自动检查 `pyi-archive_viewer` 必含/禁用模块、图标字节一致、`codesign --verify --deep --strict`、成品启动 `--check` 与 `hdiutil verify`。
- **Windows x64**：运行 `python packaging/windows/build.py`（仅更新源码可加 `--offline --assemble`），自动校验依赖集合（[check_runtime.py](../packaging/windows/check_runtime.py)）、交叉编译 Go 启动器、执行 `go test` 运行 [bundle_test.go](../packaging/windows/bundle_test.go)（含 PE 架构、GUI 子系统、图标一致、内嵌包解压、旧缓存清理与禁用标记保留），在 Windows 主机上额外运行 `THU-Days.exe --check`。
- **Linux x86_64**：在 Ubuntu 22.04 x86_64 运行 `bash packaging/linux/build.sh`，自动剥离宿主系统库（[prune_system_libs.py](../packaging/linux/prune_system_libs.py)）、校验模块、图标与 `ldd` 动态链接（[check_bundle.py](../packaging/linux/check_bundle.py)）、`.desktop` 校验、256×256 图标校验，并在空白 `HOME` 中验证无图形会话时的环境扫描拒绝路径，以及 `xvfb-run` 下的 `--appimage-extract-and-run --check` 与 FUSE `--check`。
- **CI 触发**：GitHub Actions [release.yml](../.github/workflows/release.yml) 支持 `workflow_dispatch` 手动触发三端构建与自检（不创建 Release）。

### L4：个人账号端到端验证

- 文件：[verify_annual.py](../verify_annual.py)
- 覆盖范围：在 macOS 或 Windows 源码环境拉起主窗口，由本人在内嵌清华认证页完成验证后，自动核对五栏目年度报告、总览卡片与详情页、以及食堂和自选月份查询；核对完成后保留窗口供人工查看。
- 执行命令：`.thu-days/venv/bin/python -B verify_annual.py --dev`（或正式临时会话不加 `--dev`）。

### L5：跨版本正式包真机升级测试

- 文件：[.github/workflows/upgrade.yml](../.github/workflows/upgrade.yml)、[packaging/check_upgrade.py](../packaging/check_upgrade.py)
- 覆盖范围：仅在 GitHub 托管的独立测试桌面（`windows-2022` / `ubuntu-22.04`）运行，从 GitHub Releases 下载已发布的旧正式包并校验 SHA-256，驱动界面打开「更新」面板、下载并校验新包、正常关闭触发替换、重启核对版本号与「已是最新版本」。
- 触发时机：发布新补丁版本并确认旧/新版本 SHA-256 更新到 `check_upgrade.py` 后，通过 `workflow_dispatch` 手动验证。

---

## 三、改动范围 → 必跑测试矩阵

| 改动区域 | 必跑层级 | 特别注意事项 |
| --- | --- | --- |
| 桌面宿主与认证（`desktop.py`, `native_window.py`, `campus_session.py`, `campus_http.py`, `embedded_*.py`, `school_auth.py`） | L1 + 涉及界面/Playwright 时补跑 L2 + 变更平台控件时补跑对应平台 L3/L4 | 必须验证异常路径清理、关窗无阻塞与三端 HTTP 拦截一致 |
| 校内业务查询（`card_transport.py`, `library_seats.py`, `campus_calendar.py`, `campus_sports.py`, `campus_history.py`, `app.py`） | L1 + 改动校方接口适配时补跑 L4 | 必须覆盖分页漂移、跨页重复与 HTTP 200 HTML 失效驱逐 |
| 本地导入解析（`campus_imports.py`） | L1（`test_campus_imports`）+ 涉及前端导入流程时补跑 L2 | 必须覆盖 5 MB / 32 MB / 非标准压缩 / ICS 规则边界 |
| 前端模板与脚本（`templates/*`, `static/*`） | L1（含 `node --check`）+ L2 | 确认无 `innerHTML`，验证跨年自选时段、写满存储与合并顺序 |
| 自动更新与发布工具（`release_update.py`, `release_cli.py`, `linux_main.py`） | L1（`test_release_update`）+ L3 + 发版后按需补跑 L5 | 必须覆盖代理异常、幂等关闭与 Linux 环境变量边界 |
| 打包脚本与 CI（`packaging/*`, `.github/workflows/*`, `start.*`, `requirements.txt`） | L1 + L3（本地可用平台 + CI `workflow_dispatch`） | 核对新增/删除依赖在三端清单与 `bundle_test.go` 中同步 |

---

## 四、环境变量清单

| 变量名 | 读取位置 | 作用 | 默认值 |
| --- | --- | --- | --- |
| `THU_DAYS_LAUNCHER` | [launch_windows.go](../packaging/windows/launch_windows.go)、[native_window.py](../native_window.py)、[release_update.py](../release_update.py) | Windows 启动器传入自身 `.exe` 绝对路径，用于标识打包态与更新替换目标 | 未设置（源码运行） |
| `APPIMAGE` | [linux_main.py](../linux_main.py)、[release_update.py](../release_update.py) | AppImage 运行时传入当前包绝对路径；缺失或非绝对路径时禁用自动更新 | 未设置 |
| `THU_DAYS_CHECK_APPIMAGE` | [packaging/linux/build.sh](../packaging/linux/build.sh)、[linux_main.py](../linux_main.py) | Linux 打包自检时校验 `APPIMAGE` 与待测文件指向同一文件 | 未设置 |
| `XDG_CONFIG_HOME` | [release_update.py](../release_update.py) | Linux 下存放 `THU-Days/disable-auto-update` 的基准目录（空或相对路径回退 `~/.config`） | `~/.config` |
| `LOCALAPPDATA` | [release_update.py](../release_update.py)、[launch_windows.go](../packaging/windows/launch_windows.go) | Windows 缓存目录与自动更新开关存放目录 | 系统默认 |
| `XDG_CACHE_HOME` | [embedded_linux.py](../embedded_linux.py)、[native_window.py](../native_window.py) | Linux 主窗口与认证控件临时会话目录的基准路径（空或相对路径回退 `~/.cache`） | `~/.cache` |
| `PLAYWRIGHT_BROWSERS_PATH` | [run.py](../run.py)、[school_auth.py](../school_auth.py) | 浏览器界面测试（L2）指定 Chromium 位置；未设置时使用系统 Chrome | 未设置 |
| `THU_TEST_RUNNER` | [.github/workflows/upgrade.yml](../.github/workflows/upgrade.yml)、[packaging/check_upgrade.py](../packaging/check_upgrade.py) | 限定升级验证脚本仅在 `github-hosted` 托管环境中执行 | 未设置 |
| `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` | [packaging/check_upgrade.py](../packaging/check_upgrade.py) | Windows 升级测试为被测 WebView2 临时开启回环调试端口 | 未设置 |
| `TMPDIR` / `PYINSTALLER_CONFIG_DIR` | [release_cli.py](../release_cli.py)、`packaging/*` | 将临时与构建缓存隔离在 `.thu-days/` 下，避免污染系统临时目录 | 系统默认 |
