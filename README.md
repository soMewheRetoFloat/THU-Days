# THU-Days · 清华园里的一年

提供本地桌面版（Mac / Windows / Linux）与本地浏览器扩展版（Chrome / Edge / Firefox），基于 [ZaytsevZY/THU-Days](https://github.com/ZaytsevZY/THU-Days) 改编，增加了按年浏览、校园总览、宿舍消费账本、教学日历、运动与借阅记录，沿用 CC BY-NC-SA 4.0。非清华大学官方应用。

## 下载安装

从 [GitHub Releases](https://github.com/soMewheRetoFloat/THU-Days/releases/latest) 下载适合自己设备的版本。桌面版与浏览器扩展版均在本地运行，无需另装 Python，也不依赖任何第三方服务器。

- **浏览器扩展版（Chrome / Edge / Firefox，Manifest V3）**：在浏览器本地运行完整界面与五项校内查询，自动复用浏览器已有登录态，适合不想单独安装桌面客户端的用户。直接下载 [Chrome / Edge 扩展包](https://github.com/soMewheRetoFloat/THU-Days/releases/latest/download/THU-Days-extension-chromium.zip) 或 [Firefox 扩展包](https://github.com/soMewheRetoFloat/THU-Days/releases/latest/download/THU-Days-extension-firefox.zip) 解压使用：
  - Chrome / Edge：打开 `chrome://extensions` 或 `edge://extensions`，启用「开发者模式」，点击「加载已解压的扩展程序」并选择解压后的目录，随后点击工具栏图标即可打开年度手记。
  - Firefox（127 及以上版本）：打开 `about:debugging#/runtime/this-firefox`，点击「临时载入附加组件」并选择解压目录内的 `manifest.json`。
- [Mac 版](https://github.com/soMewheRetoFloat/THU-Days/releases/latest/download/THU-Days.dmg) 适用于 Apple M 系列芯片和 macOS 14 或更高版本。打开磁盘镜像，把应用拖入「应用程序」后打开。
- [Windows 版](https://github.com/soMewheRetoFloat/THU-Days/releases/latest/download/THU-Days.exe) 适用于 x64 电脑。双击 THU-Days.exe，需要 Microsoft Edge WebView2 运行时和 .NET Framework 4.6.2 或更新版本。
- [Linux 版](https://github.com/soMewheRetoFloat/THU-Days/releases/latest/download/THU-Days-linux-x86_64.AppImage) 面向配备 GTK 3 与 WebKit2GTK（4.1 或 4.0，版本 2.40 及以上）的 x86_64 桌面环境，启动前会自动检测系统环境，不满足条件时直接提示缺失依赖。右键点击下载的文件，在「属性」的「权限」中允许作为程序执行，再双击打开。没有 FUSE 时，在下载目录运行 `./THU-Days-linux-x86_64.AppImage --appimage-extract-and-run`。可以参考 [AppImage 说明](https://docs.appimage.org/user-guide/troubleshooting/fuse.html)。

当前 Mac 版仅在本机签名，未经公证，Windows 版未签名。系统可能拦截下载的程序。

## 应用更新

桌面版启动时会向 GitHub 查询一次最新正式版。点击右上角「更新」可关闭自动检查或手动检查。发现新版本后，点击「下载并更新」，等到提示下载完成，再正常退出。下次打开原来的应用就是新版本。请把应用保存在自己有写入权限的文件夹里。

更新请求与学校登录会话隔离，学校账号、登录信息和报告均不会发送到 GitHub。应用核对下载地址、文件大小和 GitHub 发布的 SHA-256，校验失败时保留当前版本。源码启动和开发版不执行自动更新。

## 生成年度报告

在右上角选择年份，默认今年，可选近十年。点击「一键生成年度总结」。桌面版（Mac、Windows 与 Linux）均在主窗口内显示清华统一认证；浏览器扩展版优先复用浏览器已有的校内登录态，需要认证时再打开清华官方认证标签页并在完成后自动关闭。请核对学校域名，只在学校页面输入密码或验证码。是否允许统一登录、是否需要补充验证，以学校页面为准。如果学校询问是否信任这台设备，请自行选择。点击「取消登录」可停止本次查询，已完成的结果会保留。

验证通过后，主窗口自动返回查询进度。应用在每个栏目开始时申请对应系统的授权，通过 HTTPS 查询记录。某个系统授权失败时，可跳过该项继续查询。查询进度显示学校记录数，栏目总览和详情会合并手动添加及导入的记录。

在年度总览中选择月份和日期，可以翻阅当天的记录。若食堂或借阅清单出现跨页重复记录，应用会暂停并提示重试。自习查询返回空列表，或末页已满且无法确认总数时，应用会逐条核对全部预约里的已使用记录。两份清单不一致时会提示重新查询。

| 栏目 | 记录来源 | 统计范围 |
| --- | --- | --- |
| 食堂 / 宿舍 | 校园卡本人账户和流水接口 | 食堂消费按原项目餐饮规则统计；宿舍消费（洗澡淋浴、接水饮水含国铁科林、洗衣烘干、宿舍其他）互斥归类，支持顶部切换与年度总览展示 |
| 自习 | 图书馆座位系统的「已使用」列表 | 按预约开始日期筛选，时长为预约时段。详情页分别显示学校返回的已使用预约总数和所选时段内的条数 |
| 课程 | 网络学堂教学日历、课程日历 ICS 或表格 | 课表、调课和考试分别计数，无法据此判断出勤 |
| 运动 | 体育场馆个人中心、个人运动记录 | 分别统计当年已结束的普通预约和活动预约，排除取消和违约记录。运动天数、次数、时长和距离仅来自手动添加或导入的运动记录 |
| 借阅 | 「我的图书馆」的当前借阅和借阅历史 | 按借出日期归入相应年份。未还本数只统计该年借出、查询时仍在「当前借阅」中的书。图书馆可能要求另行认证 |

课程、运动和借阅可以手动添加、粘贴有表头的表格，或导入 Excel 第一个工作表（.xlsx）、UTF-8 编码的 CSV 或 TSV。首行需要「日期」和「课程名称」「运动项目」「书名」中的对应一列。选填「时间」「时长(分钟)」「距离(公里)」。导入按所选年筛选，同一栏目中内容完全相同的记录只记一次。请只选择本人的课程日历。文件上限为 5 MB。

食堂与自习的全年报告和自选日期报告分别保留最近一次成功查询。总览仅汇总全年查询和手动添加、导入的记录。点击已有报告的栏目可直接查看详情，点击「重新查询」更改日期。重新生成时会清除所选年份上一轮在线记录，保留其他年份、自选日期及手动添加和导入的数据。单项样例不会加入总览。教学日历分时段读取，包含课表、考试和校历调整，记录可见范围取决于校方系统。查询期间请保持主窗口打开。

桌面版仅监听本机地址，Mac、Windows 与 Linux 均使用独立的普通浏览会话登录学校网站。Mac 版使用独立的 WKWebsiteDataStore，Windows 版使用独立的 WebView2 用户配置，Linux 版使用独立的 WebKit2GTK WebsiteDataManager 临时目录。系统可能将登录数据临时写入磁盘。切换账号或正常退出时，桌面版会清理本次登录数据；若程序异常退出，临时数据可能残留。浏览器扩展版直接在当前浏览器本地运行，不经过任何外部中转服务；点击「切换账号」会清除扩展会话状态与当前报告，并保留浏览器原有校内网站登录态（如需更换学号，请在学校页面退出原账号后重新查询）。

同一窗口换年份查询时，可复用仍有效的登录状态。报告仅供当前窗口查看。学校要求补充验证时，请在认证页完成。已有栏目获得授权后，若学校重新要求输入账号，或需要换人使用，请点「切换账号」并确认。应用会清除本次登录数据和各年份报告，包括手动添加和导入的记录。

## 从源码启动

在这份年度版源码目录内，macOS 或 Linux 运行 `sh start.sh`，Windows 双击 `start.cmd`。首次启动时脚本会用 uv 准备 Python 3.12 与依赖。请在程序自动打开的窗口中查询，使用期间保持终端开启。

macOS 和 Windows 从源码启动只需安装 `requirements.txt` 中的依赖。Linux 从源码启动需要系统安装 GTK 3 与 WebKit2GTK（4.1 或 4.0，2.40 及以上）及其开发头文件，`start.sh` 会同时安装 `requirements.txt` 和 `packaging/requirements-linux.txt` 中的依赖。

## 开发版登录

仅在个人电脑上使用。Mac 双击 `THU-Days Dev.command`，Windows 双击 `THU-Days Dev.cmd`，Linux 运行 `sh start.sh --dev`。开发版窗口标题显示「保留学校登录」。开发环境也可以运行 `python run.py --dev` 或 `python verify_annual.py --dev`。

开发版会复用独立的 WebKit 或 WebView2 配置。学校决定哪些登录状态能跨重启保留以及何时需要再次验证。同一电脑账户下的其他人也可能通过开发版直接查询你的数据。点击「切换账号」可清除开发版的学校登录状态，即使刚打开窗口也可以清除。报告仍只在本次窗口内可见。正式版使用独立的临时配置，退出时清理。

测试查询改动时，保留开发版窗口，在总览点击「重新载入查询代码」，再生成年度总结。页面和查询模块会重新载入，已有会话继续使用。修改认证控件或启动代码后需要重启，届时学校可能要求重新登录。

## 构建安装包

- macOS 版使用 Python 3.12 环境 `.thu-days/venv`。安装 `requirements.txt` 中的依赖和 PyInstaller 后，运行 `bash packaging/build-mac.sh` 构建磁盘镜像。
- 构建 Windows x64 版需要 Python 3.12、pip 和 Go。先运行 `python -m pip install packaging` 安装构建时使用的依赖检查工具，再运行 `python packaging/windows/build.py`。
- 在 Ubuntu 22.04 x86_64 上构建 Linux 版需要 Python 3.12。按 [发布流程](.github/workflows/release.yml) 安装系统依赖和 `packaging/linux/requirements.txt`，然后运行 `bash packaging/linux/build.sh`。
- 构建浏览器扩展版（Chrome / Edge 与 Firefox MV3）需要 Node.js（20.19 及以上，CI 使用 22）、Python 3.12（已安装 `requirements.txt` 中的依赖）以及 ImageMagick（或 macOS 自带 `sips`）。在仓库根目录运行 `npm --prefix extension ci` 和 `python -B extension/build.py`，产物输出在 `dist/thu-days-extension-chromium`、`dist/thu-days-extension-firefox` 及对应的 `.zip` 压缩包。

macOS 使用 `packaging/THU-Days.icns` 作为应用图标。Windows 启动器、主窗口和网页标签共用 `static/THU-Days.ico`。更换图标时请同时更新这两个文件并重新构建。

安装包保存在 `dist`。制作本地下载页时，将 `packaging/download.html` 复制为 `dist/index.html`，再将 `static/library-desk.svg` 复制到 `dist`。

## 发布补丁版本

在 macOS 或 Linux 的仓库根目录执行 `./release patch`。命令需要 Git、已登录的 GitHub CLI 和安装了项目依赖的 `.thu-days/venv`。如果已将仓库里的 `release` 加入 PATH，可以直接运行 `release patch`。

发布前先将经过审查的改动提交并推送至 `main`，确认工作区和暂存区干净。运行 `release patch --dry-run` 可预览目标仓库与版本。若需单独审查版本变化，先执行 `release patch --prepare`，核对 `VERSION` 后再运行 `release patch`。

命令核对远端、当前正式版和标签，递增 `VERSION` 的最后一位，运行测试，只提交版本文件，再将提交和标签一起推送。三端桌面安装包与双端浏览器扩展构建及自检通过后，GitHub Actions 发布全部安装包及 `SHA256SUMS`，命令会等到发布完成并检查附件。手动触发工作流只构建和自检。

若本地已有版本提交而网络中断，运行 `release patch --resume`。它会核对远端、父提交、版本号和完整差异，重跑测试后推送同一提交。若标签已推送但构建失败，请在命令打印的 Actions 链接中查看失败步骤，修复环境问题后重跑失败任务。

## 单独查询

使用顶部导航可以单独更新指定栏目。食堂和自习支持自选日期，点击「先看看样例」可以预览单项报告。

## 验证本人年度报告

在 Mac 或 Windows 源码环境运行 `python verify_annual.py`。它会打开应用主窗口并查询今年的真实记录。主窗口显示清华统一认证页面时，请本人完成验证。程序逐项核对年度报告、总览、详情页和食堂与自习的自选月份，检查完成后保留窗口供本人查看。

运行 `python -m unittest test_desktop test_pagination test_seats test_campus_imports test_release_update` 检查桌面接口、分页、记录导入与更新逻辑；先执行 `npm --prefix extension ci` 后，运行 `node --test extension/test/*.test.mjs` 检查浏览器扩展采集器与本地导入解析。运行 `python -m unittest test_campus_ui test_extension_e2e` 检查桌面界面、登录入口与真实 Chromium 扩展端到端流程前，需额外执行 `python -m pip install -r packaging/requirements-browser.txt` 和 `python -m playwright install chromium`（`test_extension_e2e` 会自动调用 `extension/build.py`，同时需要 `npm --prefix extension ci` 以及 ImageMagick 或 macOS `sips`）。这组测试使用独立的浏览器目录，部分测试会访问学校登录页。

![食堂消费账本样例](README.assets/thu-days-dining-report.png)

![图书馆预约年历样例](README.assets/thu-days-library-report.png)

## 致谢与许可

项目灵感来自 [Rose-max111](https://github.com/Rose-max111)，采用 [CC BY-NC-SA 4.0](LICENSE)。桃李园插画改编自 Soramimi 的[照片](https://commons.wikimedia.org/wiki/File:Taoliyuan_Restaurant_of_Tsinghua_University.JPG)，沿用 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)。[D3 Hierarchy 许可](static/d3-license.txt)
