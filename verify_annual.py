import argparse
import json
import socket
import sys
import time
import traceback
from datetime import date

import uvicorn

from app import app
from native_window import run_native
from run import HOST


MODULES = ("dining", "library", "courses", "sports", "books")
LABELS = ("食堂", "自习", "课程", "场馆预约", "借阅")
STEPS = ("统一登录", *LABELS)
PATHS = ("/report", "/library", "/?module=courses", "/?module=sports", "/?module=books")


class VerificationError(RuntimeError):
    pass


class ReportCheck:
    def __init__(self, window, stopping):
        self.window = window
        self.stopping = stopping
        self.year = date.today().year

    def evaluate(self, script, *args):
        # 只操作应用总览和报告页。学校认证由本人在内嵌页面完成。
        if self.stopping.is_set():
            raise VerificationError("应用窗口已经关闭。")
        origin = json.dumps(self.window.original_url.rstrip("/"))
        # 统一转为纯 ASCII 转义，兼容 pywebview GTK 对 evaluate_javascript 字节长度的传递方式。
        ascii_script = "".join(ch if ord(ch) < 128 else f"\\u{ord(ch):04x}" for ch in script)
        return self.window.evaluate_js(f"""((...args) => {{
            if (location.origin !== {origin}) return null;
            const find = selector => document.querySelector(selector);
            const visible = selector => Boolean(find(selector)?.getClientRects().length);
            {ascii_script}
        }})(...{json.dumps(args)})""")

    def wait(self, condition, stage, *args, seconds=20):
        deadline = time.monotonic() + seconds
        previous = None
        while time.monotonic() < deadline:
            state = self.evaluate(condition, *args)
            if state is True:
                return
            if state in ("failed", "paused"):
                reason = "查询失败" if state == "failed" else "查询已暂停"
                detail = self.evaluate("""
                    const box = find('#failures');
                    const status = find('#status');
                    const parts = [];
                    if (box && !box.hidden && box.innerText.trim()) parts.push(box.innerText.trim());
                    if (status && status.innerText.trim()) parts.push(status.innerText.trim());
                    return parts.join(' | ');
                """) or ""
                suffix = f"：{detail}" if detail else "，请查看应用内的提示。"
                raise VerificationError(f"{stage}{reason}{suffix}")
            if state and state != previous:
                if state == "auth":
                    print("等待本人在应用内的清华认证页面完成验证。", flush=True)
                elif isinstance(state, int) and 1 <= state <= len(STEPS):
                    print(f"正在核对{STEPS[state - 1]}。", flush=True)
            previous = state
            if self.stopping.wait(0.3):
                raise VerificationError("应用窗口已经关闭。")
        raise VerificationError(f"{stage}等待超时。")

    def overview(self, generate=False):
        if not generate:
            self.evaluate("find('.campus-brand').click();")
        self.wait("""return visible('#trust') && visible('#generate') &&
            document.readyState === 'complete';""", "总览")
        if generate:
            self.evaluate("find('#generate').click();")
        self.wait("""
            const steps = [...document.querySelectorAll('#steps li')];
            if (visible('#failures')) return 'failed';
            if (visible('#retry') || find('#annualTitle')?.textContent.includes('已暂停')) return 'paused';
            if (steps.length !== 6) return false;
            if (find('#generate').disabled) {
                const index = steps.findIndex(el => el.dataset.state === 'active');
                if (steps[index]?.querySelector('span').textContent.includes('等待验证')) return 'auth';
                return index + 1;
            }
            return steps.every(el => el.dataset.state === 'ready') && find('#annualMeter').value === 5
                && find('#failures').hidden && document.querySelectorAll('#chapters a').length === 5;
        """, "年度报告", seconds=1200 if generate else 20)

    def detail(self, index):
        if not self.evaluate("""
            const link = document.querySelectorAll('#chapters a')[args[0]];
            if (link.getAttribute('href') !== args[1]) return false;
            link.click();
            return true;
        """, index, PATHS[index]):
            raise VerificationError(f"{LABELS[index]}详情入口没有指向年度报告。")
        self.wait("""
            const [path, year, module] = args;
            if (location.pathname + location.search !== path || document.readyState !== 'complete')
                return false;
            if (module === 'dining' || module === 'library') {
                const period = find('#period')?.textContent;
                return visible('#period') && visible('.back') && period.includes(year + '-01-01')
                    && period.includes(year + '-12-31');
            }
            return document.body.dataset.module === module && visible('#stats')
                && find('#stats').textContent.length > 0;
        """, LABELS[index] + "全年详情", PATHS[index], self.year, MODULES[index])

    def verify_annual(self):
        bookings = self.evaluate("""
            const rows = reportSession.read("sports")?.rows;
            if (!rows) return null;
            const ordinary = rows.filter(r => r.kind === "场馆预约").length;
            const activities = rows.filter(r => r.kind === "活动预约").length;
            const card = find('#chapters a[href="/?module=sports"]');
            const summary = '普通 ' + ordinary + ' 条 · 活动 ' + activities + ' 条';
            if (rows.some(r => r.auto && !["场馆预约", "活动预约"].includes(r.kind))
                || !card?.textContent.includes(summary)) return null;
            return {ordinary, activities, summary};
        """)
        if bookings is None:
            raise VerificationError("总览未正确展示普通预约和活动预约。")
        counts = self.evaluate("""
            const [year, modules] = args;
            const progress = document.querySelectorAll('#steps li span');
            const chapters = document.querySelectorAll('#chapters strong');
            return modules.map((module, i) => {
                const data = reportSession.read(module);
                if (reportSession.year !== year || data?.start !== year + '-01-01'
                    || data.end !== year + '-12-31') return -1;
                const count = module === 'sports' ? args[2] : data.rows?.length ?? data.count;
                if (!Number.isSafeInteger(count) || !Number.isSafeInteger(data.onlineCount)
                    || Number.parseInt(progress[i+1].textContent) !== data.onlineCount
                    || (!data.rows?.some(row => !Array.isArray(row) && !row.auto) && data.onlineCount !== count)
                    || (module === 'sports'
                        ? !chapters[i].parentElement.textContent.includes(count + ' 条已结束预约')
                        : Number.parseInt(chapters[i].dataset.count ?? chapters[i].textContent) !== count)) return -1;
                const valid = module === 'dining'
                    ? Boolean(data.dorm)
                        && data.dorm.start === data.start && data.dorm.end === data.end
                        && data.dorm.groups.reduce((sum, g) => sum + g.count, 0) === data.dorm.count
                        && data.dorm.groups.reduce((sum, g) => sum + g.amount, 0) === data.dorm.total
                        && data.dorm.groups.every(g => Object.keys(g.time_slots).every(d => d.startsWith(year + '-')))
                        && data.groups.reduce((sum,h) => sum + h.count, 0) === count
                        && data.groups.reduce((sum,h) => sum + h.amount, 0) === data.total
                        && data.groups.every(h => Object.keys(h.time_slots).every(d => d.startsWith(year + '-')))
                    : data.rows.every(r => (r.day ?? r[0]).startsWith(year + '-'));
                return valid ? count : -1;
            });
        """, self.year, MODULES, bookings["ordinary"] + bookings["activities"])
        for index, count in enumerate(counts):
            if count < 0:
                raise VerificationError(f"{LABELS[index]}日期、数量或总额核对失败。")
            print(f"{LABELS[index]}共 {count} 条。", flush=True)
            self.detail(index)
            if MODULES[index] == "library":
                if not self.evaluate("""
                    const report = reportSession.read("library");
                    const {pages, used} = report.summary;
                    const label = find('#sourceCount').textContent;
                    return pages >= 1 && used >= report.rows.length &&
                        label.includes(used + ' 条已使用预约') && label.includes(pages + ' 页') &&
                        label.includes('所选时段内 ' + report.rows.length + ' 条');
                """):
                    raise VerificationError("自习详情中的学校总数或所选日期内的条数不一致。")
                summary = self.evaluate("return reportSession.read('library').summary;")
                print(f"座位系统共 {summary['used']} 条已使用预约，分 {summary['pages']} 页。", flush=True)
            if MODULES[index] == "sports":
                if not self.evaluate("return find('#stats').textContent.includes(args[0]);", bookings["summary"]):
                    raise VerificationError("运动详情与总览的预约分类数量不一致。")
                print(bookings["summary"], flush=True)
            if MODULES[index] == "books":
                if not self.evaluate("""
                    const rows = reportSession.read('books').rows;
                    const current = rows.filter(r => r.kind === '借阅中').length;
                    return rows.every(r => !r.auto || ['借阅中','借阅历史'].includes(r.kind)) &&
                        find('#stats').textContent.includes('目前未还 ' + current + ' 本');
                """):
                    raise VerificationError("借阅详情中的未还本数不一致。")
            self.overview()
        return counts

    def verify_custom_ranges(self):
        for index in range(2):
            self.detail(index)
            self.evaluate("find('.back').click();")
            stage = LABELS[index] + "一月报告"
            self.wait("""return document.readyState === 'complete' && visible('#query button')
                && document.body.dataset.module === args[0] && find('[name=start_date]').value !== '';
            """, stage, MODULES[index])
            print(f"正在核对{stage}。", flush=True)
            self.evaluate("""
                const form = find('#query');
                form.elements.start_date.value = args[0] + '-01-01';
                form.elements.end_date.value = args[0] + '-01-31';
                form.elements.end_date.dispatchEvent(new Event('input', {bubbles: true}));
                form.querySelector('button').click();
            """, self.year)
            self.wait("""
                if (find('#status')?.textContent.trim()) return 'failed';
                if (find('#singleProgress')?.dataset.waiting === 'true') return 'auth';
                return location.pathname + location.search === args[0] + '?range=custom'
                    && document.readyState === 'complete' && visible('#period');
            """, stage, PATHS[index], seconds=240)
            if not self.evaluate("""
                const [module, year] = args;
                const annual = reportSession.read(module), custom = reportSession.read(module, true);
                if (module === 'library') {
                    const january = annual.rows.filter(([day]) => day.startsWith(year + '-01-'));
                    if (annual.summary.used !== custom.summary.used ||
                        JSON.stringify(january) !== JSON.stringify(custom.rows)) return false;
                }
                return annual?.start === year + '-01-01' && annual.end === year + '-12-31'
                    && custom?.start === annual.start && custom.end === year + '-01-31'
                    && find('#period').textContent.includes(custom.end);
            """, MODULES[index], self.year):
                raise VerificationError(f"{stage}与全年报告未正确分开。")
            self.overview()


def verify(window, server):
    try:
        if not window.events.loaded.wait(20):
            raise VerificationError("应用主窗口加载超时。")
        check = ReportCheck(window, server.stopping)
        check.overview(generate=True)
        counts = check.verify_annual()
        check.verify_custom_ranges()
        if check.verify_annual() != counts:
            raise VerificationError("自选时段查询改变了年度报告的记录数量。")
        print("五项年度报告、详情页、自选时段和返回总览检查通过。", flush=True)
    except Exception as error:
        if not isinstance(error, VerificationError):
            traceback.print_exc(file=sys.stderr)
        reason = str(error) if isinstance(error, VerificationError) else f"{type(error).__name__}: {error}"
        print(f"核对已停止。{reason}", flush=True)
        raise VerificationError(reason) from None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", action="store_true", help="使用 THU-Days Dev 的独立学校登录配置")
    args = parser.parse_args()
    with socket.create_server((HOST, 0)) as listener:
        config = uvicorn.Config(app, host=HOST, port=listener.getsockname()[1],
                                log_config=None, access_log=False, ws="none")
        run_native(config, listener, verify=verify, development=args.dev)


if __name__ == "__main__":
    try:
        main()
    except VerificationError:
        raise SystemExit(1) from None
