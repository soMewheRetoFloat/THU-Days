# 校内系统协议与解析注意

本文档记录 `THU-Days` 接入的统一认证与五大校内业务系统接口协议、数据筛选口径、分页防重机制及改动解析器时的已知边界。

---

## 一、统一认证与域名白名单

- **认证域名**（`school_auth.AUTH`）：`https://id.tsinghua.edu.cn`、`https://idp.tsinghua.edu.cn`。
- **首登入口**（`school_auth.INFO`）：`https://info.tsinghua.edu.cn/f/info/gxfw_fg/common/index`。
- **校外动态 WebVPN 机制**：校外访问 `info.tsinghua.edu.cn` 与 `zhjw.cic.tsinghua.edu.cn` 时，校方负载均衡会通过 `https://oauth.tsinghua.edu.cn/lb-auth/lbredirect?scheme=https&host=<校内主机>&port=443&...` 动态返回当前 `https://webvpn.tsinghua.edu.cn/https/<hex>/...` 代理路径。应用不固定写入密文前缀：
  - 首登（`info` 阶段）由 [campus_http.py](../campus_http.py) 的 `needs_webvpn()` 探测是否处于校外网络；处于校外时，三端直接通过 `https://webvpn.tsinghua.edu.cn/` 完成一次清华统一认证，同时取得 `id.tsinghua.edu.cn` 与 `webvpn.tsinghua.edu.cn` 会话，由只读 `NavigationPolicy`（[embedded_auth.py](../embedded_auth.py)）与 `interactive_login()`（[school_auth.py](../school_auth.py)）仅在该阶段放行 WebVPN 门户与 OAuth 回调。
  - 教务日历查询（`courses` 阶段）在 `zhjw.cic.tsinghua.edu.cn` 返回 `lbredirect` 时，由 `resolve_lbredirect_prefix()`（[campus_http.py](../campus_http.py)）向校方实时探测当次教务代理前缀并登记至当前客户端白名单后完成查询（[campus_calendar.py](../campus_calendar.py)）。
- **业务域名白名单**（`campus_http.ORIGINS`）：

| 栏目键 | 业务系统 | 允许域名（`ORIGINS`） | 凭证类型 |
| --- | --- | --- | --- |
| `dining` | 校园卡 | `https://card.tsinghua.edu.cn` | `servicehall` Cookie |
| `library` | 图书馆座位 | `https://seat.lib.tsinghua.edu.cn` | 会话 Cookie |
| `courses` | 网络学堂 + 教务（含校外动态 WebVPN） | `https://learn.tsinghua.edu.cn`、`https://zhjw.cic.tsinghua.edu.cn`、`https://oauth.tsinghua.edu.cn`（仅限 `zhjw` 的 `lbredirect`）、`https://webvpn.tsinghua.edu.cn`（仅限动态登记的教务前缀） | 会话 Cookie + 动态 `_csrf` 换取教务 `ticket` + 校外 WebVPN 会话 Cookie |
| `sports` | 体育场馆 | `https://www.sports.tsinghua.edu.cn` | `localStorage['token']`（JSON 字符串，放入请求头 `token`） |
| `books` | 我的图书馆 | `https://discover.lib.tsinghua.edu.cn` | `localStorage['primoExploreJwt']`（请求头 `PrimoAuthorization: Bearer ...`）+ `userInfo.accountid` |

### 认证改动注意
1. **单窗口账号绑定（`bound`）**：任一业务栏目授权成功后 `CampusSession.bound` 置为 `True`。此后若学校再次弹出账号密码或扫码登录表单（`ACCOUNT_FORM`），禁止在当前窗口静默切人登录，必须中止并提示点击「切换账号」清空原账号报告。
2. **禁止读取敏感输入**：`ACCOUNT_FORM` 与 `INTERACTION` 脚本只检测控件可见性与提示文案，绝不读取输入框的 `value`。
3. **被拒令牌清理**：`sports` 与 `books` 依赖 `localStorage` 令牌。接口返回登录失效时，`CampusSession.read()` 记录失效令牌的 SHA-256 摘要，下一次授权若页面仍返回相同旧令牌，内嵌视图（`embedded_auth.py`）与浏览器模式（`school_auth.py`）均先删除对应 `localStorage` 键再重新走认证入口。
4. **座位回调 HTTP 定向升级**：座位系统 CAS 回调为明文 `http://seat.lib.tsinghua.edu.cn/api/id_tsinghua_callback?...`。三端仅放行并改写该精确路径的 `GET` 请求为 `https://`，阻断其余一切 `http://` 请求。

---

## 二、五大栏目接口与解析边界

### 1. 食堂消费（[card_transport.py](../card_transport.py)、[app.py](../app.py)）
- **接口**：
  - `POST /login/getUserInfoFromToken`：确认 `success === True`、`logintype == "1"` 及合法学工号 `loginuser`。
  - `POST /business/querySelfTradeList`：按 `pageSize = 100`、`pageNumber` 从 `0` 递增、`currPage = pageNumber + 1`、`tradetype = -1` 翻页；响应 `data` 字段前 16 字符为 AES-128-ECB 密钥，后续为 Base64 密文。
- **统计口径**：保留 `txname in (None, "", "持卡人消费")`、商户非空且不属于 `{"未知档口", "未知商户", "位置商户"}`、正整数分金额；在一次拉取的校园卡流水中互斥归类为食堂消费与宿舍消费（`report["dorm"]`）：
  - **宿舍消费**：按 `洗澡淋浴`（`淋浴`/`洗浴`/`浴室`/`洗澡`）、`接水饮水`（`国铁科林` BOT 饮水、`直饮水`/`开水`/`饮水机`/`打水`/`水控`/`水房`/`饮水`，排除 `冷饮`、`开水白菜` 等餐饮名）、`洗衣烘干`（`洗衣`/`烘干`/`洗烘`/`脱水`/`吹风`）、`宿舍其他`（学生公寓/宿舍楼内非餐饮零售设施）归组，保留时间分布与月度统计。
  - **食堂消费**：排除上述宿舍消费后的其余校园卡消费，商户名按第一个 `_` 分为食堂与档口。
- **分页与失效校验**：
  - HTTP 200 返回 HTML 登录页时由 `_json()` 转入 `check_login_page()` 抛出 `LoginRequired`，保证驱逐失效客户端。
  - 逐页核对 `total` 非负且翻页期间不变、本页条数等于 `min(100, expected - len(all_records))`。
  - 去重键优先取 `id` / `journo`；无编号流水移除第二页起附加的 `rownum_` 后按整行 JSON 比对，单页内允许相同无编号行，跨页重复直接报错停止。

### 2. 图书馆座位（[library_seats.py](../library_seats.py)）
- **接口**：`GET /user/index/book?status=4&r=5`（已使用筛选，每页 5 条）及核对用的 `GET /user/index/book?r=20`（全部状态，每页 20 条）。
- **分页与防截断校验**：
  - 解析 HTML 表格必须唯一且表头完整包含 `("预约号", "预约空间", "开始时间", "结束时间", "当前状态")`，验证 `select[name=status]` 选中状态与请求一致。
  - 链接规范化仅允许本站 HTTPS 路径匹配 `BOOKING_PATH`，强制校验页码连续递增、每页条数 `r` 与状态筛选 `status` 不丢失。
  - **空表/满页双重核对**：当已使用筛选返回 0 条，或末页刚好满页且缺少总条数和总页数时，自动拉取全部状态预约列表并筛选 `当前状态 == "已使用"`，与首轮结果逐条比对集合，不一致立即报错。
- **跨午夜与年份口径**：按预约开始日期归入查询时段；结束时间早于开始时间报错；前端 [static/library.js](../static/library.js) 统计跨日预约时长与覆盖曲线时按自然日切分。

### 3. 课程安排（[campus_calendar.py](../campus_calendar.py)）
- **接口**：
  1. `GET https://learn.tsinghua.edu.cn/f/wlxt/index/course/student/` 提取内联脚本中的 `XSLB`（`本科生` → `bks_jxrl_all`，`研究生` → `yjs_jxrl_all`）与 `_csrf`。
  2. `POST /b/wlxt/common/auth/gnt`（`appId=ALL_ZHJW`）换取教务登录 `ticket`，访问 `https://zhjw.cic.tsinghua.edu.cn/j_acegi_login.do` 建立教务会话；若校外返回 `307` 跳转至 `oauth.tsinghua.edu.cn/lb-auth/lbredirect`，跟随取得当次教务 WebVPN 代理前缀并登记到客户端白名单后完成教务登录。
  3. 以 29 天（含起止两日）为窗口分段请求 `<registrar_base>/jxmh_out.do`，每段分别查询常规日程与校历调课（`sjtzb=true`）。
- **解析约束**：严禁执行 JSONP 脚本，仅用正则精确剥离 `thuDaysCalendar(...)` 后 `json.loads`；跳过 `fl == "个人日历"`；常规日程强制校验日期位于当前请求区间内，调课按目标年份筛选并全局去重。

### 4. 体育场馆预约（[campus_sports.py](../campus_sports.py)）
- **接口**：`POST /venue/site/api/reserve/reserveRecord`（普通预约，设置 `containsActivity: false`）与 `POST /venue/site/api/reserve/activityRecord`（活动预约），每页 10 条。
- **状态与过滤**：
  - `resvExtendStatus & 2` 判定已取消、`& 4` 判定违约；个人预约（`sceneUseType == "SPORT_PERSON"`）额外检查 `resvMemberVos[0].status` 的 `64`（已取消）与 `128`（违约）位标志。
  - 仅计入状态为 `RESV_END`（已结束）的预约；同一 `resvUuid` 同时出现在两个栏目时保留活动分类且只计一次。
  - 预约记录不计入前端「运动次数/时长/距离」，这些指标仅统计手动添加或导入的运动记录。

### 5. 图书借阅（[campus_history.py](../campus_history.py)）
- **接口**：
  - `POST /tsinghuasearch/primo/loans`（当前借阅，`offset` 从 1 起每次递增 `bulk = 10`，由 `showmore` 判定是否有下一页，按 `loanid` 去重）。
  - `POST /tsinghuasearch/primo/listUserLoanhistory`（借阅历史，`pageNo` 从 1 起，`pageSize = 20`，核对 `total` 稳定且按 `loanid` / `(barcode, loandate, returntime)` / 整行去重）。
- **合并口径**：按借出日期归入所选年份；历史列表若某条记录尚未填充 `returntime` 且与当前借阅的 `(day, name)` 匹配，按册抵扣一次避免重复计数，同时保留明确已归还的同名再借记录。

---

## 三、本地文件导入边界（[campus_imports.py](../campus_imports.py)）

- **统一限制**：文件最大 5 MB、最多 20,000 行/条、表格最多 128 列、名称最长 512 字符、按目标年份过滤。
- **表格导入（`.xlsx` / `.csv` / `.tsv`）**：
  - Excel 仅读取第一个工作表且调用 `sheet.reset_dimensions()` 忽略空白区域；通过 `defusedxml` 防范 XXE。
  - Excel 压缩包预检：条目数不超过 1000、拒绝加密、仅允许 `ZIP_STORED` 与 `ZIP_DEFLATED`，并流式校验总解压字节数不超过 32 MB。
  - 单元格纯数字名称（如《`1984`》）自动转为字符串，拒绝布尔值与非有限浮点数；该放宽仅作用于表格解析，不放宽校方 API 解析调用的 `_name()` 类型校验。
- **课程日历导入（`.ics`）**：
  - 仅允许白名单重复规则键（`FREQ`, `INTERVAL`, `COUNT`, `UNTIL`, `BYDAY`, `BYMONTH`, `BYMONTHDAY`, `BYHOUR`, `BYMINUTE`, `BYSECOND`, `WKST`）。
  - 校验起始年份跨度（`DAILY <= 10 年`、`WEEKLY <= 30 年`、`MONTHLY/YEARLY <= 100 年`）、有效月日与星期序号，对无 `COUNT` 规则截断过远 `UNTIL` 至目标年份次年 1 月 3 日，防止高耗 CPU 展开。
  - 所有带时区时间戳统一转换至 `Asia/Shanghai` 后判定归属年份与日期。
