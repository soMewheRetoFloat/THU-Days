# Working on THU-Days

THU-Days 是面向清华校内系统的纯本地桌面年度总结应用，基于 `ZaytsevZY/THU-Days` 改编，采用 CC BY-NC-SA 4.0 许可，属于非清华大学官方应用。后端基于 FastAPI + Uvicorn 监听本机回环地址；macOS、Windows 与 Linux 均使用 `pywebview` 搭配独立内嵌认证视图（`WKWebView` / `WebView2` / `WebKit2GTK`）；前端以 Jinja2 模板和原生 JavaScript 渲染并将报告保存在当前窗口的 `sessionStorage`。

开发前先阅读本文件与文档组：

| 文档 | 内容 | 何时必读 |
| --- | --- | --- |
| [docs/architecture.md](docs/architecture.md) | 模块地图、三端架构、状态流转与改动联动矩阵 | 修改窗口生命周期、会话清理、前后端存储或跨模块接口时 |
| [docs/testing.md](docs/testing.md) | 五级测试分类（L1–L5）、环境变量表与改动必跑测试矩阵 | 每次提交前确认测试层级、补充回归用例或排查平台自检时 |
| [docs/campus-protocols.md](docs/campus-protocols.md) | 五大校内系统接口、统一认证边界与分页去重约束 | 修改任意栏目查询、认证跳转或本地文件导入解析时 |
| [docs/release.md](docs/release.md) | 三端构建打包、自动更新机制、发布命令与真机验收清单 | 修改 `release_update.py`、`packaging/`、启动脚本或工作流时 |
| [REVIEW.md](REVIEW.md) | 代码审查分级标准、专项必查清单与跳过路径 | 提交前独立审查与问题收敛时 |

---

## 核心不变量与改动注意

### 1. 认证隔离与隐私安全
- **仅监听本机回环地址**：服务端只绑定 `127.0.0.1`。所有本地 POST 接口必须经过 [app.py](app.py) 的 `local_request()` 校验（回环客户端、回环主机名与严格匹配 `Origin`）；桌面桥接调用必须经过 [desktop.py](desktop.py) 的 `DesktopTab.local()` 校验，在原生窗口中来源 URL 只能取自系统窗口句柄，禁止信任页面传入参数。
- **绝不读取或记录用户凭据**：登录表单、密码与二次验证只由用户在内嵌/独立学校页面完成。前端与后端报错文本严禁包含学号、姓名、Cookie、Token、HTML 片段或完整响应体（校园卡错误码仅放行固定格式 `CORE[0-9]{5}`）。
- **服务域名严格隔离**：业务请求客户端由 [campus_http.py](campus_http.py) 的 `service_client()` 构建，按 `ORIGINS` 白名单限制请求目标并禁止自动重定向（`follow_redirects=False`）。Cookie 过滤必须同时兼容精确主机、带前导点号的同主机 Domain Cookie（如 `.card.tsinghua.edu.cn`）与父域共享 Cookie（如 `.tsinghua.edu.cn`），严格拒绝兄弟子域。
- **三端明文 HTTP 防护一致**：仅对图书馆座位回调路径 `seat_callback()` 执行定向 HTTPS 升级，其余全部 `http://` 导航与子资源请求在 macOS（`embedded_macos.py`）、Windows（`embedded_windows.py`）、Linux（`embedded_linux.py`）与浏览器测试（`school_auth.py`）均须拦截。
- **更新请求与学校会话完全隔离**：[release_update.py](release_update.py) 使用独立 `httpx.AsyncClient` 访问 GitHub Releases，禁止复用学校 Cookie 或发送任何报告数据。

### 2. 生命周期与跨账号清理
- **异常路径必保清理**：`EmbeddedLogin.close()`、`CampusSession.close()`、`DesktopTab._forget()` 与 `DesktopTab.close()` 必须使用 `try...finally` 保证任一清理环节报错时，仍释放全部 `httpx.AsyncClient`、清空内存凭据与 `bound` 标记、刷新 `report_scope` 并完成 `UpdateManager.close()`。
- **返回值类型保持一致**：`DesktopTab.reset()` / `cancel()` / `finish()` 返回布尔值，[native_window.py](native_window.py) 的 `NativeServer.desktop()` 在拒绝这些动作时同样必须返回 `False`（避免前端对真值对象误判清理成功）。
- **关闭窗口不可竞态或阻塞**：`NativeServer.desktop()` 必须先检查 `self.stopping.is_set()` 再调用 `window.get_current_url()`；`NativeServer.close_window()` 与 `main_loop()` 共用互斥锁保证 `tab.close()` 只调度一次；`UpdateManager.close()` 必须具备幂等性。
- **正式版与开发版严格区隔**：正式版退出必须销毁临时 WebKit/WebView2 配置；开发版（`--dev`）才复用持久化配置并开放 `ReloadQueries` 热重载，且在未启动过认证视图时点击「切换账号」也必须能够清除持久化登录态。

### 3. 数据完整性与导入边界
- **禁止静默接受残缺或重复分页**：校园卡流水、图书馆座位、体育场馆预约与图书借阅在总数变化、单页数量不符、跨页重复或筛选状态异常时必须中止统计并报错。
- **会话失效必须驱逐旧客户端**：各业务解析器遇到 HTTP 200 返回 HTML 登录页、401/403 或跳转到统一认证域名时，必须抛出 `LoginRequired`，确保 `CampusSession.read()` 弹出失效客户端并清理对应失效令牌，避免用户点击重试持续卡住。
- **本地导入双层资源防护**：[campus_imports.py](campus_imports.py) 限制 5 MB 上传上限、32 MB 解压上限（拒绝非 `ZIP_STORED`/`ZIP_DEFLATED` 压缩格式并流式校验真实解压字节数）与 `MAX_ROWS = 20_000`；ICS 重复规则必须校验字段白名单、起始年份跨度、有效月日/星期组合并截断无上限 `UNTIL`。
- **DOM 渲染零 HTML 注入**：所有模板与前端脚本使用 `createElement` + `textContent`，禁止引入 `innerHTML`、`insertAdjacentHTML`、`eval`、`new Function` 或未转义 Jinja2 `|safe`。
- **年度与自选时段边界**：在 [static/login.js](static/login.js) 中，仅当用户选择完整年份时更新全局 `thu-year`；跨年或往年自选时段不得改写全局年份。

### 4. 代码与工程规范
- Python 文件顶部不添加模块 docstring 与 shebang；禁止使用 `try-except` 进行 `import`；注释使用中文并保留英文术语；所有代码标识符保持英文原名。
- 禁止读写 `/tmp` 目录，测试与构建产生的临时目录统一放在被 `.gitignore` 覆盖的 `.thu-days/work`。
- 同步更新跨平台打包列表：新增运行时 Python 模块时，必须同时检查 [packaging/build-mac.sh](packaging/build-mac.sh)（含 `pyi-archive_viewer` 白名单/黑名单）、[packaging/windows/build.py](packaging/windows/build.py)（`FILES` 元组）、[packaging/windows/bundle_test.go](packaging/windows/bundle_test.go) 与 [packaging/linux/build.sh](packaging/linux/build.sh)。
- 更换应用图标时必须同时更新 [packaging/THU-Days.icns](packaging/THU-Days.icns) 与 [static/THU-Days.ico](static/THU-Days.ico)。

---

## 质量与测试规则

1. **修复必须附带回归测试**：修复逻辑缺陷、解析边界或安全问题时，必须补充在撤销修复后会稳定失败的测试，并归入能证明该问题的最轻量级测试层（优先 L1 单元测试）。
2. **禁止伪造替代测试**：测试代码须直接调用被测函数、直接解析文件或使用回环本地服务 / `httpx.MockTransport` 验证请求与状态流转，不得绕过核心实现。
3. **测试隔离系统代理与环境**：涉及 `httpx.AsyncClient` 模拟响应的测试必须清理环境变量代理挂载（`trust_env=False` 或关闭并清空 `_mounts`），避免请求发往本机代理或外网。
4. **提交与发布纪律**：工程配置与功能逻辑分开提交；每次暂存前核对 `git status --short` 与 `git diff`，明确指定文件路径；发版仅通过 [release](release)（`./release patch`）推进 `VERSION`，严禁手动打标签跳过检查。具体检查项见 [REVIEW.md](REVIEW.md) 与 [docs/release.md](docs/release.md)。

---

## 常用命令速查

在仓库根目录执行（默认使用 `.thu-days/venv`）：

```bash
# L1：离线快速全套单元测试（每次改动必跑）
.thu-days/venv/bin/python -B -m unittest -v test_desktop test_pagination test_seats test_campus_imports test_release_update

# L1：全仓库 Python 语法、JS 语法、Shell 语法与 Go 静态检查
.thu-days/venv/bin/python -B -c "import ast, pathlib; [ast.parse(p.read_text(encoding='utf-8'), filename=str(p)) for p in pathlib.Path('.').rglob('*.py') if '.thu-days' not in p.parts and 'dist' not in p.parts]"
for f in static/*.js; do node --check "$f" || exit 1; done
bash -n packaging/build-mac.sh && bash -n packaging/linux/build.sh

# L2：Playwright 界面与学校认证入口测试（需浏览器依赖与网络）
.thu-days/venv/bin/python -B -m unittest -v test_campus_ui

# L3：三端安装包构建与自检
bash packaging/build-mac.sh                    # macOS arm64 (.app + .dmg + --check)
python packaging/windows/build.py              # Windows x64 单文件启动器 + TestWindowsBundle
bash packaging/linux/build.sh                  # Ubuntu x86_64 AppImage + xvfb-run --check

# L4：本人真实账号年度报告端到端核对（需人工在主窗口完成统一认证）
.thu-days/venv/bin/python -B verify_annual.py --dev

# 发布：预览 / 仅准备 VERSION / 正式发布补丁 / 中断续发
./release patch --dry-run
./release patch --prepare
./release patch
./release patch --resume
```
