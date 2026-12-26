# Code Review Guide

本文件定义 `THU-Days` 仓库的代码审查规则、严重程度判定标准与必查安全清单。审查代理应从目标基准分支（默认 `main`）读取本文件，不依赖待审分支自身未合并的审查规则修改。

---

## 一、严重程度定义

- **`Important`**：满足以下任一条件的问题必须定级为 `Important`，提交或发布前必须全部清零：
  - **功能与数据错误**：账单金额/时长/条数统计错误、分页静默截断或漏去重、跨年或自选时段覆盖全局年份、状态机卡住无法恢复、应用启动崩溃。
  - **安全与隐私漏洞**：绕过 `local_request` / `DesktopTab.local` / `ORIGINS` 隔离、Cookie 泄漏或被错误丢弃、明文 HTTP 绕过拦截、DOM XSS、本地导入资源限制绕过（ZIP 炸弹或 ICS 重复展开耗尽）、报错或日志泄露学号/姓名/Cookie/Token、自动更新绕过主机白名单或 SHA-256 校验、命令注入或路径穿越。
  - **跨账号与清理故障**：切换账号或异常退出时残留旧账号 `httpx.AsyncClient`、内存凭据、WebKit/WebView2/Chromium 存储或导致跨账号数据串扰。
  - **生命周期与平台回归**：跨线程竞态、macOS/Windows 关窗信号量阻塞、打包产物缺少模块或包含禁用模块、破坏 `--check` 或自动更新替换恢复。
- **`Nit`**：不影响功能正确性、安全边界与故障恢复的次要改进建议（例如旧缓存清理、次要构建脚本优化、测试补充建议、命名或局部精简）。单次审查最多报告 **5 条 `Nit`**；纯风格或命名建议最高定级为 `Nit`。
- **`Pre-existing`**：变更之前基准分支中已经存在的历史问题，须与本次变更引入的问题明确区分。

---

## 二、跳过审查的路径与类别

- **跳过路径**：
  - 自动生成或第三方静态依赖文件：[static/d3-hierarchy.min.js](static/d3-hierarchy.min.js)、[static/d3-license.txt](static/d3-license.txt)、[packaging/windows/go.sum](packaging/windows/go.sum)。
  - 二进制图片与图标资源：[README.assets/](README.assets/)、[packaging/THU-Days.icns](packaging/THU-Days.icns)、[static/THU-Days.ico](static/THU-Days.ico)、`static/*.svg`。
  - 本地临时目录与构建产物：`/.thu-days/`、`dist/`、`__pycache__/`。
- **跳过类别**：
  - 纯主观代码风格习惯或可由语法/格式化检查自动发现的问题。
  - 无源码证据支撑的假设性担忧。

---

## 三、仓库专项必查清单

每条保留的问题必须给出精确的 `file:line` 源码证据、完整触发路径与明确影响，禁止仅凭文件名或函数名推断：

1. **来源与域名边界**：核对 `local_request()`、`DesktopTab.local()`、`NativeServer.desktop()`、`service_client()` 与 `service_cookies()` 的域名、协议与返回值类型一致性。
2. **认证与清理闭环**：核对 `EmbeddedLogin`、`CampusSession`、`DesktopTab` 与 `NativeServer` 在取消、超时、底层清理报错和并发关闭下的 `try...finally` 完整度与幂等性。
3. **校内接口防呆**：核对五个业务解析器遇到 HTTP 200 HTML 登录页、重定向、总数漂移、跨页重复与空表时是否正确抛出 `LoginRequired` / `ServiceError` / `CardQueryRejected`。
4. **前端安全与状态一致**：核对全部模板与 `static/*.js` 是否保持零 `innerHTML`/`eval`，以及 `sessionStorage` 写满、年份切换、在线与手动记录合并顺序边界。
5. **自动更新与三端打包**：核对 `release_update.py` 的 URL 白名单、重定向追踪、大小与 SHA-256 校验、macOS DMG 卸载回退、Windows 替换重试与清理、Linux 无 `APPIMAGE` 兼容；核对 `packaging/` 与 `.github/workflows/` 的依赖锁定、SHA 固定、最小权限与打包文件清单同步。
6. **回归测试对应**：核对每项 `Important` 修复是否带有可复现并能证明修复有效的真实测试。

---

## 四、审查摘要输出规范

- 摘要第一行以问题数量开头，明确列出 `Important`、`Nit`、`Pre-existing` 数量。
- 若未发现问题，直接写明“0 条 Important，0 条 Nit，无需修改”，不编造建议。
- 多轮复审采用增量差异审查：首轮全量审查修复后，后续轮次仅复审新增增量 `diff`，不重复提出已修复或已记录设计理由关闭的问题。
