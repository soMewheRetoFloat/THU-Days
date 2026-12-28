# THU-Days 架构说明

本文档面向开发者与代码代理，说明 `THU-Days` 的模块分工、三端运行形态、认证与数据流转、前端状态存储以及跨文件改动联动要求。

---

## 一、模块地图

| 路径 | 职责 | 关键约束 |
| --- | --- | --- |
| [run.py](../run.py) | 源码启动入口（`--open` / `--dev`）与测试用 `BrowserServer` | macOS、Windows、Linux 桌面启动均转入 `native_window.py` |
| [desktop_main.py](../desktop_main.py) | macOS 与 Windows 打包入口（支持 `--check` / `--check-auth`） | 启动随机回环端口并禁用 WebSocket（`ws="none"`） |
| [linux_main.py](../linux_main.py) | Linux AppImage 打包入口（支持 `--check` / `--check-auth`） | 启动前调用 `linux_env.ensure_linux_environment()` 扫描系统环境；自检模式校验 `APPIMAGE` |
| [linux_env.py](../linux_env.py) | Linux GTK3 / WebKit2GTK 运行环境扫描与冻结环境变量清洗 | 不满足系统要求时清晰列出缺失项并直接退出 |
| [app.py](../app.py) | FastAPI 页面路由、`/api/import/*`、`/api/analyze` 与 `dining_report` | 校验 `local_request()`；包含校园卡分页去重与 AES-ECB 解密 |
| [desktop.py](../desktop.py) | `DesktopTab`：统一管理查询互斥、取消、重置、`report_scope` 与更新器 | 维护单一活跃查询任务 `active` 与 `resetting`，异常路径确保全量清理 |
| [native_window.py](../native_window.py) | `NativeServer` 与 `pywebview` 宿主、窗口事件与开发版热重载 | 互斥锁保护 `close_window` 与 `main_loop` 清理；GTK/Cocoa 通过 `on_closing` 等待 WebKit 清理后关闭 |
| [campus_session.py](../campus_session.py) | `CampusSession`：复用统一认证、按栏目管理独立 `httpx.AsyncClient` | 捕获 `LoginRequired` 时驱逐失效客户端并记录被拒令牌摘要 |
| [campus_http.py](../campus_http.py) | `ORIGINS` 白名单、校外 WebVPN 探测（`needs_webvpn` / `resolve_lbredirect_prefix`）、`service_cookies()`、`service_client()`、`check_login_page()` | 禁止跨域名请求与自动重定向；兼容带前导点号的同主机 Cookie；对 `courses` 限定动态教务 WebVPN 前缀 |
| [embedded_auth.py](../embedded_auth.py) | 三端内嵌认证状态机 `EmbeddedLogin` 与只读 `NavigationPolicy` | 控制认证页显隐、仅在校外 `info` 阶段放行 WebVPN 门户与 OAuth 回调、过期按域清理 WebVPN Cookie、阻断已绑定窗口切换新账号 |
| [embedded_macos.py](../embedded_macos.py) | macOS `WKWebView` 认证控件（独立 `WKWebsiteDataStore`） | 仅在主线程调用 AppKit/WebKit；清理时轮询弱引用释放后删存储 |
| [embedded_windows.py](../embedded_windows.py) | Windows `WebView2` 认证控件（独立非无痕 `ProfileName`） | 禁用宿主对象、开发者工具与自动填充；`FormClosing` 等待清理完成 |
| [embedded_linux.py](../embedded_linux.py) | Linux `WebKit2GTK` 认证控件（独立 `WebsiteDataManager`） | 通过 `Gtk.Overlay` 叠加于主窗口下方；使用 `UserContentFilterStore` 阻断明文 HTTP 子资源并在退出时清除临时目录 |
| [school_auth.py](../school_auth.py) | 浏览器测试认证流程与三端共用的 JS 检测脚本常量 | 提供 `SELECT_LOGIN`、`ACCOUNT_FORM`、`INTERACTION`、`seat_callback()` 与 `external_auth_url()` |
| [campus_api.py](../campus_api.py) | 业务分发路由（`dining`/`library`/`courses`/`sports`/`books`） | 保持纯 Python 无浏览器依赖（`test_query_modules_import_without_browser` 强制校验） |
| [card_transport.py](../card_transport.py) | 校园卡账户查询与分页拉取 | HTTP 200 非 JSON 响应交由 `check_login_page()` 判定失效 |
| [library_seats.py](../library_seats.py) | 图书馆座位 HTML 列表解析、分页校验与全量交叉核对 | 空表或无总数满页自动触发全量预约核对 |
| [campus_calendar.py](../campus_calendar.py) | 网络学堂与教务系统 29 天分段教学日历读取 | 仅解析指定 JSONP 回调内的 JSON，不执行脚本 |
| [campus_sports.py](../campus_sports.py) | 体育场馆普通预约与活动预约拉取与位标志过滤 | 排除未生效、生效中、已取消与违约记录 |
| [campus_history.py](../campus_history.py) | 「我的图书馆」当前借阅与历史借阅拉取与按册合并 | 跨页按 `loanid`/`barcode` 去重，合并无归还时间的历史记录 |
| [campus_imports.py](../campus_imports.py) | 本地 `.xlsx` / `.csv` / `.tsv` / `.ics` 解析与资源限制防护 | 校验 5 MB、ZIP 压缩白名单与 32 MB 流式解压、ICS 规则白名单与展开上限 |
| [release_update.py](../release_update.py) | GitHub Releases 查询、下载校验与三端原子更新 `UpdateManager` | 独立网络客户端；支持 `UpdateManager.create()` 与幂等 `close()` |
| [release_cli.py](../release_cli.py) & [release](../release) | 补丁版本发布 CLI（`--dry-run` / `--prepare` / `--resume`） | 校验远端、运行 L1 测试、仅提交 `VERSION` 并原子推送分支与标签 |
| `templates/` & `static/` | Jinja2 模板与原生 JS 页面逻辑 | 零 `innerHTML`；所有报告存储在当前窗口 `sessionStorage`；同时被桌面端与浏览器扩展共用 |
| `extension/` | Chrome / Edge / Firefox MV3 浏览器扩展源码与构建脚本（[extension/build.py](../extension/build.py)） | 直接由 `templates/` 与 `static/` 渲染静态页；后台 Service Worker 使用 `redirect: "manual"` + `webRequest` 只读捕获与 `declarativeNetRequest` 会话规则，零服务器托管 |
| `packaging/` | macOS/Windows/Linux 构建脚本、Go 启动器、下载页与升级验证脚本 | 产物互不混入其他平台依赖，均含打包后 `--check` 自检 |

---

## 二、三端运行形态对照

| 维度 | macOS (arm64, macOS 14+) | Windows (x64) | Linux (x86_64, GTK3 + WebKit2GTK 2.40+) |
| --- | --- | --- | --- |
| 桌面宿主 | `pywebview` (`cocoa`) | `pywebview` (`edgechromium`) | `pywebview` (`gtk`) |
| 认证载体 | 叠加在主窗口的独立 `WKWebView` | 叠加在主窗口的独立 `WebView2` | 叠加在主窗口 `Gtk.Overlay` 的独立 `WebKit2GTK` |
| 会话隔离 | `WKWebsiteDataStore.dataStoreForIdentifier_` | 独立非无痕 `ProfileName` | 独立 `WebsiteDataManager` 临时目录（退出即清理） |
| JS 桥接注入 | [static/native.js](../static/native.js) 包装 `pywebview.api.desktop` | 同 macOS | 同 macOS |
| 打包形态 | PyInstaller `.app` + `.dmg` | Go 单文件启动器内嵌 `bundle.zip` | PyInstaller 轻量 `AppImage`（复用系统 WebKit2GTK） |
| 自动更新替换 | `renamex_np(..., RENAME_SWAP)` 原子交换 `.app` | 继承父句柄子进程等待启动器退出后重试 `os.replace` | 直接 `os.replace` 替换 `AppImage` |

---

## 三、认证与数据查询流转

```mermaid
flowchart TD
    UI["前端页面 (annual.js / login.js)"] -->|"window.thuDaysRead(service, start, end)"| Bridge["NativeServer.desktop / Playwright binding"]
    Bridge -->|"来源与日期边界校验"| Tab["DesktopTab.read"]
    Tab --> Session["CampusSession.read"]
    Session -->|"命中已授权客户端?"| Query["campus_api.query (httpx + ORIGINS 白名单)"]
    Session -->|"未授权"| Auth["EmbeddedLogin / authorize_browser"]
    Auth -->|"需本人交互"| Prompt["显示清华统一认证页 (id/idp.tsinghua.edu.cn)"]
    Prompt -->|"通过并隐藏"| Grant["提取隔离 Cookie / localStorage Token"]
    Grant --> Client["构建 service_client 并标记 bound=True"]
    Client --> Query
    Query -->|"LoginRequired"| Evict["驱逐失效客户端 + 记录被拒令牌摘要"]
    Query -->|"成功"| Store["前端 sessionStorage (按 report_scope 与年份保存)"]
```

---

## 四、前端存储与合并设计

所有报告数据只存在当前窗口的 `sessionStorage`，键名均以 `thu-` 开头（切换账号时由 `reportSession.reset()` 整批清除）：

| 键名模式 | 含义 | 说明 |
| --- | --- | --- |
| `thu-year` | 当前全局年份 | 仅在总览/栏目年份切换或食堂/自习选中完整年份时更新 |
| `thu-report-scope` | 后端会话作用域 UUID | 切换账号或新会话变更后，前端自动清空旧报告防止跨账号混用 |
| `thu-report:<year>:<module>` | 某年某栏目的全年报告 | 总览仅读取此键；课程/运动/借阅合并在线记录（`auto: true`）与手动/导入记录 |
| `thu-report:<year>:<module>:custom` | 食堂/自习的自选时段报告 | 独立保留，不计入年度总览 |
| `thu-annual:<year>` | 一键生成年度总结的进度与失败记录 | 支持断点重试、跳过与刷新恢复 |
| `thu-query-start_date` / `end_date` | 食堂与自习查询框的日期记忆 | 切换年份时同步为完整年份 |

合并规则（[static/report-session.js](../static/report-session.js) 与 [static/journal.js](../static/journal.js)）：
- 在线拉取记录带 `auto: true`；重新生成年度总结时仅清除当年在线记录，保留手动与导入记录。
- 先导入再查询时，`replaceOnline()` 保留已有手动/导入记录（图书栏目同步更新 `kind` 状态）。
- 先查询再导入时，`journal.js` 的 `add()` 将命中已有 `auto: true` 键的记录升级合并为保留记录（保留导入的 `minutes` 等字段并移除 `auto`），保证操作先后顺序结果一致。

---

## 五、改动联动矩阵

改动左侧模块时，必须同步核对右侧联动位置：

| 改动内容 | 必须同步核对的位置 |
| --- | --- |
| 新增或重命名运行时 `.py` 模块 | [packaging/build-mac.sh](../packaging/build-mac.sh)、[packaging/windows/build.py](../packaging/windows/build.py) (`FILES`)、[packaging/windows/bundle_test.go](../packaging/windows/bundle_test.go)、[packaging/linux/build.sh](../packaging/linux/build.sh)、[native_window.py](../native_window.py) (`ReloadQueries`) |
| 修改桌面桥接动作名或返回值格式 | [desktop.py](../desktop.py)、[native_window.py](../native_window.py)、[static/native.js](../static/native.js)、[static/annual.js](../static/annual.js)、[static/updates.js](../static/updates.js) |
| 修改学校认证域名、回调规则或 `READY` 表达式 | [campus_http.py](../campus_http.py)、[school_auth.py](../school_auth.py)、[embedded_auth.py](../embedded_auth.py)、[embedded_macos.py](../embedded_macos.py)、[embedded_windows.py](../embedded_windows.py)、[embedded_linux.py](../embedded_linux.py) |
| 修改第三方 Python 依赖 | [requirements.txt](../requirements.txt)、[packaging/requirements-mac.txt](../packaging/requirements-mac.txt)、[packaging/requirements-linux.txt](../packaging/requirements-linux.txt)、[packaging/linux/requirements.txt](../packaging/linux/requirements.txt)、[packaging/windows/constraints.txt](../packaging/windows/constraints.txt)、[packaging/windows/webview.txt](../packaging/windows/webview.txt) |
| 修改更新面板文案或 DOM ID | [templates/navigation.html](../templates/navigation.html)、[static/updates.js](../static/updates.js)、[run.py](../run.py) (`BrowserServer.main_loop`)、[native_window.py](../native_window.py) (`check_window`)、[packaging/check_upgrade.py](../packaging/check_upgrade.py) |
| 修改首页或栏目关键元素 ID | [native_window.py](../native_window.py) (`check_window`)、[run.py](../run.py)、[verify_annual.py](../verify_annual.py)、[test_campus_ui.py](../test_campus_ui.py) |
