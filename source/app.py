import argparse
import ctypes
import datetime as dt
import gc
import json
import pathlib
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser

import psutil
import pystray
from PIL import Image, ImageDraw, ImageGrab, ImageTk
from providers import RADAR_MODELS, collect, read_json
from token_usage import DailyTokens
from alerts import check_alerts
from yurui_usage import retain_periods
from usage_view import (analytics_partial_today, codex_daily_rows, latest_official_usage,
                        official_range_rows, official_usage_for_date, retain_daily_usage)
from usage_analytics import UsageAnalytics
from usage_costs import monthly_cycle, build_report, enrich_pricing_events
from usage_reconciliation import build_reconciliation
from insights_ui import InsightsWindow, cost_text, money

BASE = pathlib.Path(sys.executable).parent if getattr(sys, 'frozen', False) else pathlib.Path(__file__).resolve().parent.parent
DATA = BASE/'data'
BG = '#F1F3EE'
FG = '#17362C'
MUTED = '#60736A'
LINE = '#D5DFD2'
GREEN = '#238C52'
FONT = 'Microsoft YaHei UI'
MONO = 'Consolas'
LEVELS = ['ultra', 'max', 'xhigh', 'high', 'medium', 'low']
DEFAULT_SCORES = {name: ['']*6 for name in RADAR_MODELS.values()}

def token_text(value):
    if value is None:
        return '—'
    return '<0.001m' if 0 < value < 1000 else f'{value/1_000_000:.3f}m'

def cache_hit_text(data):
    inputs, cached = data.get('input'), data.get('cached')
    if (not data.get('available') or data.get('partial')
            or not isinstance(inputs, int) or not isinstance(cached, int)
            or inputs <= 0 or not 0 <= cached <= inputs):
        return '—'
    return f'{cached / inputs * 100:.1f}%'

def reset_text(timestamp):
    if not isinstance(timestamp, (int, float)):
        return '重置时间未提供'
    seconds = int(timestamp-time.time())
    if seconds <= 0:
        return '等待刷新额度'
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem//60
    remaining = f'{days}天{hours}时' if days else f'{hours}时{minutes}分'
    return f'{remaining}后 · {dt.datetime.fromtimestamp(timestamp):%m/%d %H:%M}'

def tray_image():
    im = Image.new('RGBA', (64,64))
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle((3,3,61,61), radius=16, fill='#EAF3E8', outline='#A3B69D', width=2)
    for x, h in [(16,15),(28,27),(40,38)]:
        draw.rounded_rectangle((x,49-h,x+8,49), radius=3, fill=GREEN)
    return im

class DialogRefresh:
    """Keep periodic callbacks alive only while their dialog exists."""

    def __init__(self, dialog, interval, callback):
        self.dialog = dialog
        self.interval = interval
        self.callback = callback
        self.after_id = None
        dialog.bind('<Destroy>', self.stop, add='+')
        self.run()

    def run(self):
        self.after_id = None
        dialog = self.dialog
        if dialog is None:
            return
        self.callback()
        if self.dialog is dialog:
            self.after_id = dialog.after(self.interval, self.run)

    def stop(self, event):
        dialog = self.dialog
        if dialog is None or event.widget is not dialog:
            return
        self.dialog = None
        if self.after_id is not None:
            dialog.after_cancel(self.after_id)
            self.after_id = None
        # Drop closures containing StringVars now, on Tk's owning thread.
        self.callback = None


class UsagePanel:
    def __init__(self, args):
        self.args = args
        self.root = tk.Tk()
        self.root.tk.call('tk','scaling',1.30)
        self.root.title('Usage Panel · AI 用量')
        self.window_icon=ImageTk.PhotoImage(tray_image())
        self.root.iconphoto(True,self.window_icon)
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        self.root.protocol('WM_DELETE_WINDOW', self.hide)
        self.root.bind('<Escape>', lambda e: self.hide())
        self.root.bind('<Control-r>', lambda e: self.refresh())
        self.messages = queue.Queue()
        self.busy = False
        self.closed = False
        self.layout_after = None
        self.token_reader = DailyTokens()
        self.analytics_reader = UsageAnalytics()
        self.analytics_snapshot = {}
        self.analytics_report = {}
        self.insights_window = None
        self.cost_label = None
        self.cost_note = None
        self.token_busy = False
        self.token_after_id = None
        self.tokens = {}
        self.selected_official_date = None
        self.token_labels = {}
        self.local_token_labels = {}
        self.result = read_json(DATA/'usage-cache.json')
        for data in self.result.values():
            if isinstance(data,dict):
                data['ok']=False
                data['note']='上次缓存 · 正在刷新…'
                if isinstance(data.get('daily_usage'), dict):
                    data['daily_usage']['ok'] = False
        self.settings = read_json(DATA/'settings.json')
        self.scores = self.settings.get('scores', DEFAULT_SCORES.copy())
        self.radar_mode = tk.StringVar(value=self.settings.get('radar_mode','综合智能'))
        self.topmost = tk.BooleanVar(value=self.settings.get('topmost', False))
        self.alerts_enabled = tk.BooleanVar(value=self.settings.get('alerts_enabled', True))
        self.alert_state = read_json(DATA/'alert-state.json')
        self.alert_status = '额度每 5 分钟检查一次'
        self.trend_window = None
        self.root.attributes('-topmost', self.topmost.get())
        self.container = tk.Frame(self.root, bg=BG, padx=22, pady=14)
        self.container.pack(fill='both', expand=True)
        self.body = tk.Frame(self.container, bg=BG)
        self.body.pack(fill='both', expand=True)
        self.score_section = tk.Frame(self.container, bg=BG)
        self.score_section.pack(fill='x')
        self.footer = tk.Frame(self.container, bg=BG)
        self.footer.pack(fill='x')
        messages = self.messages
        self.tray = pystray.Icon('UsagePanel', tray_image(), 'AI 用量 · 正在读取', pystray.Menu(
            pystray.MenuItem('显示面板', lambda *_: messages.put(('show', None)), default=True),
            pystray.MenuItem('刷新用量', lambda *_: messages.put(('refresh', None))),
            pystray.MenuItem('退出', lambda *_: messages.put(('quit', None)))))
        self.tray.run_detached()
        self.draw()
        self.root.update_idletasks()
        width, height = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        self.root.geometry(f'+{max(0, self.root.winfo_screenwidth()-width-32)}+{max(0,self.root.winfo_screenheight()-height-90)}')
        self.root.after(100, self.poll)
        self.root.after(100, self.refresh)
        self.root.after(150, self.refresh_tokens)
        self.root.after(300000, self.auto_refresh)
        self.root.after(30000, self.tick)
        if args.smoke:
            self.root.after(55000, lambda: self.finish_smoke(False))
        if args.hidden:
            self.root.withdraw()

    def label(self, parent, text, size=10, color=FG, bold=False, mono=False, **kwargs):
        return tk.Label(parent, text=text, bg=BG, fg=color,
            font=(MONO if mono else FONT, size, 'bold' if bold else 'normal'), **kwargs)

    def line(self):
        tk.Frame(self.body, bg=LINE, height=1).pack(fill='x', pady=5)

    def button(self, parent, text, command):
        return tk.Button(parent, text=text, command=command, bg=BG, fg=FG, activebackground='#DDE8D9',
            relief='flat', bd=0, cursor='hand2', padx=7, pady=4, font=(FONT,9))

    def draw(self):
        self.token_labels = {}
        self.local_token_labels = {}
        self.cost_label = None
        self.cost_note = None
        for child in self.body.winfo_children():
            child.destroy()
        header = tk.Frame(self.body, bg='#163B2E', padx=12, pady=10)
        header.pack(fill='x', pady=(0,6))
        brand = self.label(header, 'USAGE PANEL', 14, '#FFFFFF', bold=True, mono=True)
        brand.configure(bg='#163B2E')
        brand.pack(side='left')
        live = self.label(header, '●  自动更新', 9, '#A8ECC4')
        live.configure(bg='#163B2E')
        live.pack(side='right')
        self.line()
        tooltip = []
        for key, fallback in [('codex','Codex')]:
            data = self.result.get(key, {})
            cards = data.get('cards') or [{'name':fallback, 'plan':'', 'windows':[]}]
            for card in cards:
                head = tk.Frame(self.body, bg=BG)
                head.pack(fill='x', pady=(0, 5))
                self.label(head, card['name'], 11, bold=True, mono=True).pack(side='left')
                if card.get('plan'):
                    self.label(head, card['plan'].upper(), 8, MUTED, mono=True).pack(side='left', padx=8)
                self.label(head, '剩余额度', 8, MUTED).pack(side='right')
                if card['windows']:
                    for window in card['windows']:
                        row = tk.Frame(self.body, bg=BG)
                        row.pack(fill='x', pady=3)
                        self.label(row, window['label'], 9, MUTED, width=8, anchor='w').pack(side='left')
                        remaining = 100-window['used']
                        expired = isinstance(window.get('reset'), (int,float)) and window['reset'] <= time.time()
                        color = MUTED if expired or not data.get('ok') else GREEN if remaining>25 else '#C89427' if remaining>10 else '#D56658'
                        bar = tk.Canvas(row, width=142, height=10, bg=BG, highlightthickness=0)
                        bar.pack(side='left', padx=(2,10))
                        bar.create_rectangle(0,0,142,10, fill='#D8DFD5', outline='')
                        if not expired:
                            bar.create_rectangle(0,0,142*remaining/100,10, fill=color, outline='')
                        value = '—' if expired else f'{remaining:g}%'
                        self.label(row, value, 10, color, mono=True, width=5, anchor='e').pack(side='left')
                        self.label(row, reset_text(window.get('reset')), 8, MUTED, anchor='w').pack(side='left', padx=(10,0))
                        tooltip.append(f'{card["name"]} {window["label"]} {value}')
                else:
                    self.label(self.body, '—  暂无额度数据', 10, MUTED).pack(anchor='w')
                note = data.get('note', '正在读取本机登录状态…')
                self.label(self.body, note, 8, MUTED,
                    wraplength=480, justify='left').pack(anchor='w', pady=(4,5))
                if not data.get('ok') and data.get('updated'):
                    self.label(self.body, f'上次成功 {dt.datetime.fromtimestamp(data["updated"]):%m/%d %H:%M} · 当前为旧数据', 8, '#B08129').pack(anchor='w')
            credits = data.get('reset_credits') or {}
            count = credits.get('count')
            expiry = credits.get('expires') or []
            text = f'重置卡  {count} 张可用' if count is not None else '重置卡  — 未提供'
            if expiry:
                text += f'  ·  最近到期 {dt.datetime.fromtimestamp(expiry[0]):%m/%d %H:%M}'
            if not data.get('ok'):
                text += '（旧数据）' if count is not None else ''
            self.label(self.body, text, 9, MUTED).pack(anchor='w', pady=(0, 3))
            self.token_row('codex')
            cost_row = tk.Frame(self.body, bg='#E0EDDF', padx=8, pady=3)
            cost_row.pack(fill='x', pady=(5,0))
            self.cost_label = self.label(cost_row, '', 10, GREEN)
            self.cost_label.configure(bg='#E0EDDF')
            self.cost_label.pack(side='left')
            cost_button = self.button(cost_row, '费用 / Agent ↗', self.show_insights)
            cost_button.configure(bg='#E0EDDF')
            cost_button.pack(side='right')
            self.cost_note = self.label(self.body, '', 8, MUTED, wraplength=490, justify='left')
            self.cost_note.pack(anchor='w')
            self.update_cost_labels()
            self.line()
        yurui = self.result.get('yurui', {})
        self.label(self.body, '裕瑞 · TOKEN 用量', 11, bold=True).pack(anchor='w')
        for key, title in [('today', '今日'), ('week', '近 7 天')]:
            period = yurui.get('periods', {}).get(key, {})
            if 'total' in period:
                stale = '旧数据 · ' if not period.get('ok') else ''
                self.label(self.body, f"{title}  {period['total']:,} tokens", 12,
                           GREEN if period.get('ok') else MUTED, bold=True).pack(anchor='w', pady=(4,0))
                self.label(self.body, f"输入 {period['input']:,} · 输出 {period['output']:,} · {period['requests']:,} 次请求", 8, MUTED).pack(anchor='w')
                self.label(self.body, f"{stale}{period.get('start','')} 至 {period.get('end','')} · 更新 {dt.datetime.fromtimestamp(period['updated']):%m/%d %H:%M}", 8, MUTED).pack(anchor='w')
                if not period.get('ok'):
                    self.label(self.body, period.get('note','查询失败'), 8, MUTED).pack(anchor='w')
            else:
                self.label(self.body, title+' — '+period.get('note', yurui.get('note', '正在读取…')), 9, MUTED).pack(anchor='w')
        self.label(self.body, yurui.get('note','读取裕瑞账户用量…'), 8, MUTED, wraplength=480).pack(anchor='w', pady=(3,0))
        self.line()
        deep=self.result.get('deepseek',{})
        head=tk.Frame(self.body,bg=BG)
        head.pack(fill='x')
        self.label(head,'DeepSeek API',11,bold=True,mono=True).pack(side='left')
        self.label(head,'via Claude Code',9,MUTED,mono=True).pack(side='right')
        for balance in deep.get('balances',[]):
            currency=balance.get('currency','')
            symbol={'CNY':'¥','USD':'$'}.get(currency,currency+' ')
            self.label(self.body,f'余额  {symbol}{balance["total_balance"]}',18,GREEN if deep.get('ok') else MUTED,bold=True,mono=True).pack(anchor='w',pady=(7,4))
        if not deep.get('balances'):
            self.label(self.body,'—  正在读取余额' if self.busy else '—  暂无余额数据',10,MUTED).pack(anchor='w',pady=6)
        if deep.get('model'):
            self.label(self.body,deep['model'],9,MUTED,mono=True).pack(anchor='w')
        self.label(self.body,deep.get('note','读取本机 DeepSeek API 配置…'),8,MUTED,wraplength=480,justify='left').pack(anchor='w',pady=(3,0))
        if not deep.get('ok') and deep.get('updated'):
            self.label(self.body,f'旧数据 · {dt.datetime.fromtimestamp(deep["updated"]):%m/%d %H:%M}',8,'#B08129').pack(anchor='w')
        self.token_row('deepseek')
        self.line()
        summary_header = tk.Frame(self.body, bg=BG)
        summary_header.pack(fill='x')
        self.label(summary_header, 'SUMMARY', 10, bold=True, mono=True).pack(side='left')
        self.button(summary_header, '7 天趋势 ↗', self.show_trends).pack(side='right')
        summary = tk.Frame(self.body,bg=BG)
        summary.pack(fill='x', pady=(6,0))
        mem = psutil.virtual_memory()
        self.label(summary, '内存',9,MUTED).pack(side='left')
        self.label(summary, f'{mem.used/2**30:.1f} / {mem.total/2**30:.1f} GB  ({mem.percent:g}%)',10,
            '#BC882B' if mem.percent>70 else FG,mono=True).pack(side='left',padx=14)
        names = []
        for proc in psutil.process_iter(['name']):
            name = (proc.info.get('name') or '').lower()
            if name in ('codex.exe', 'claude.exe'):
                names.append(name)
        self.label(self.body, f'进程  Codex {names.count("codex.exe")}  ·  Claude {names.count("claude.exe")}（不等于活动任务数）',8,MUTED).pack(anchor='w',pady=(5,0))
        self.line()
        self.update_scores()
        if not hasattr(self, 'refresh_button'):
            self.build_footer()
        self.refresh_button.configure(text='刷新中…' if self.busy else '↻ 刷新',
                                      state='disabled' if self.busy else 'normal')
        self.update_refresh_status()
        self.tray.title=('AI 用量 · '+' | '.join(tooltip))[:127] if tooltip else 'AI 用量 · 尚未接入'
        if self.layout_after is None:
            self.layout_after = self.root.after_idle(self.keep_on_screen)

    def keep_on_screen(self):
        self.layout_after = None
        if self.closed:
            return
        if self.root.winfo_y()+self.root.winfo_reqheight()>self.root.winfo_screenheight()-55:
            self.root.geometry(f'+{max(0,self.root.winfo_x())}+{max(0,self.root.winfo_screenheight()-self.root.winfo_reqheight()-65)}')

    def build_scores(self):
        # Keep the native menu alive while Windows finishes dispatching a choice.
        # Account refreshes also leave these widgets in place.
        iqhead=tk.Frame(self.score_section,bg=BG)
        iqhead.pack(fill='x')
        self.label(iqhead,'IQ / 模型评分',10,bold=True,mono=True).pack(side='left')
        mode=self.radar_selector=tk.OptionMenu(iqhead,self.radar_mode,'综合智能','软件工程','视觉空间',command=lambda _:self.change_mode())
        mode.configure(bg=BG,fg=MUTED,highlightthickness=0,relief='flat',font=(FONT,9))
        mode.pack(side='right')
        table=tk.Frame(self.score_section,bg=BG)
        table.pack(fill='x',pady=(4,0))
        for col, text in enumerate(['模型']+LEVELS):
            self.label(table,text,9,MUTED,mono=True,width=15 if col==0 else 7,anchor='w' if col==0 else 'center').grid(row=0,column=col,pady=2)
        self.score_labels = {}
        for row,name in enumerate(DEFAULT_SCORES,1):
            self.label(table,name,10,FG,bold='Astra' in name,mono=True,anchor='w').grid(row=row,column=0,sticky='w',pady=2)
            for col in range(6):
                label = self.label(table,'—',10,MUTED,mono=True)
                label.grid(row=row,column=col+1)
                self.score_labels[name, col] = label
        self.radar_note=self.label(self.score_section,'',8,MUTED)
        self.radar_note.pack(anchor='w',pady=(5,0))
        self.label(self.score_section,'社区基准分，非人的智商；— 表示该档位暂无数据',8,MUTED).pack(anchor='w')
        self.radar_stamp=self.label(self.score_section,'',8,MUTED)

    def update_scores(self):
        if not hasattr(self, 'score_labels'):
            self.build_scores()
        radar=self.result.get('radar',{})
        self.scores=radar.get('tables',{}).get(self.radar_mode.get(),{name:['']*6 for name in DEFAULT_SCORES})
        for name in DEFAULT_SCORES:
            values = self.scores.get(name, [])
            for col in range(6):
                value = values[col] if col<len(values) else ''
                self.score_labels[name, col].configure(text=str(value) if value!='' else '—',
                                                      fg=FG if value!='' else MUTED)
        self.radar_note.configure(text=radar.get('note','正在读取 Codex Radar…'))
        stamp=radar.get('software_updated') if self.radar_mode.get()!='视觉空间' else radar.get('visual_updated')
        if stamp:
            try: stamp=dt.datetime.fromisoformat(stamp.replace('Z','+00:00')).astimezone().strftime('%m/%d %H:%M')
            except ValueError: stamp='未提供'
            if self.radar_mode.get()=='综合智能' and radar.get('visual_updated'):
                try: visual_stamp=dt.datetime.fromisoformat(radar['visual_updated'].replace('Z','+00:00')).astimezone().strftime('%m/%d %H:%M')
                except ValueError: visual_stamp='未提供'
                stamp=f'软工 {stamp} · 视觉 {visual_stamp}'
            self.radar_stamp.configure(text=('旧数据 · ' if not radar.get('ok') else '')+'源更新 '+stamp)
            self.radar_stamp.pack(anchor='w')
        else:
            self.radar_stamp.pack_forget()

    def build_footer(self):
        tk.Frame(self.footer, bg=LINE, height=1).pack(fill='x', pady=5)
        footer=tk.Frame(self.footer,bg=BG)
        footer.pack(fill='x')
        self.refresh_button=self.button(footer,'刷新中…' if self.busy else '↻ 刷新',self.refresh)
        self.refresh_button.pack(side='left')
        self.button(footer,'设置 / 说明',self.help).pack(side='left')
        tk.Checkbutton(footer,text='置顶',variable=self.topmost,command=self.toggle_topmost,bg=BG,fg=MUTED,
            activebackground=BG,font=(FONT,9),selectcolor=BG,bd=0).pack(side='left',padx=8)
        self.button(footer,'隐藏',self.hide).pack(side='right')
        self.button(footer,'退出',self.quit).pack(side='right')
        self.updated_label=self.label(self.footer,'',8,MUTED)
        self.updated_label.pack(anchor='w',pady=(5,0))

    def refresh(self):
        if self.busy or self.closed:
            return
        self.busy=True
        self.refresh_button.configure(text='刷新中…',state='disabled')
        messages = self.messages
        def worker():
            try:
                result=collect()
                messages.put(('result',result))
            except Exception:
                messages.put(('error',None))
        threading.Thread(target=worker,daemon=True).start()

    def poll(self):
        try:
            while True:
                kind,value=self.messages.get_nowait()
                if kind=='result':
                    for key,new in value.items():
                        old=self.result.get(key,{})
                        if key == 'yurui':
                            new = retain_periods(old, new)
                            value[key] = new
                        if key == 'codex':
                            new['daily_usage'] = retain_daily_usage(old.get('daily_usage'),
                                new.get('daily_usage'))
                        field={'codex':'cards','deepseek':'balances','radar':'tables'}.get(key)
                        if not new.get('ok') and field and old.get(field):
                            new={**old,**new,field:old[field]}
                            value[key]=new
                    self.result=value
                    self.busy=False
                    self.save_cache()
                    if getattr(self.args, 'reconcile', False):
                        self.save_reconciliation()
                    if not self.args.smoke:
                        self.process_alerts()
                    self.draw()
                    if self.args.smoke:
                        self.show()
                        self.root.attributes('-topmost',True)
                        self.root.after(2000,lambda:self.finish_smoke(True))
                elif kind=='error':
                    self.busy=False
                    self.draw()
                elif kind=='tokens':
                    self.tokens=value
                    self.update_token_labels()
                elif kind=='analytics':
                    anchor, snapshot, report = value
                    self.token_busy=False
                    if anchor == self.settings.get('billing_anchor'):
                        self.analytics_snapshot = snapshot
                        self.analytics_report = report
                        if getattr(self.args, 'reconcile', False):
                            self.save_reconciliation()
                        self.update_cost_labels()
                        if getattr(self.args, 'insights', False) and not getattr(self, '_insights_opened', False):
                            self._insights_opened = True
                            self.show_insights()
                    if self.token_after_id is not None:
                        self.root.after_cancel(self.token_after_id)
                    self.token_after_id = self.root.after(10000 if anchor == self.settings.get('billing_anchor') else 1, self.refresh_tokens)
                elif kind=='show': self.show()
                elif kind=='refresh': self.refresh()
                elif kind=='quit': self.quit(); return
        except queue.Empty:
            pass
        if not self.closed:
            self.root.after(100,self.poll)

    def save_cache(self):
        try:
            DATA.mkdir(exist_ok=True)
            target=DATA/'usage-cache.tmp'
            target.write_text(json.dumps(self.result,ensure_ascii=False,indent=2),encoding='utf-8')
            target.replace(DATA/'usage-cache.json')
        except OSError:
            pass

    def save_reconciliation(self):
        """Write aggregate-only diagnostics from the already collected snapshot."""
        snapshot = self.analytics_snapshot
        if not snapshot.get('updated'):
            return
        try:
            official = (self.result.get('codex') or {}).get('daily_usage') or {}
            report = build_reconciliation(snapshot, official)
            DATA.mkdir(exist_ok=True)
            target = DATA/'usage-reconciliation.tmp'
            target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
            target.replace(DATA/'usage-reconciliation.json')
        except Exception:
            # Optional diagnostics must never interrupt the panel's polling loop.
            pass

    def token_row(self, kind):
        row = tk.Frame(self.body, bg=BG)
        row.pack(fill='x')
        self.token_labels[kind] = self.label(row, '', 10, mono=True)
        self.token_labels[kind].pack(side='left')
        self.button(row, '明细', self.usage_details).pack(side='right')
        if kind == 'codex':
            self.local_token_labels[kind] = self.label(self.body, '', 8, MUTED)
            self.local_token_labels[kind].pack(anchor='w')
        self.update_token_labels()

    def update_token_labels(self):
        fresh = self.tokens.get('date') == dt.datetime.now().date().isoformat()
        for kind, label in self.token_labels.items():
            data = self.tokens.get(kind, {})
            if not fresh or not data:
                text = '本机今日 — · 正在读取本机记录'
            elif not data.get('available'):
                text = '本机今日 — · 未找到本机记录'
            elif data.get('partial'):
                text = f'本机今日 {token_text(data["total"])} · 缓存命中 — · 不完整'
            else:
                text = f'本机今日 {token_text(data["total"])} · 本机缓存命中 {cache_hit_text(data)}'
            if kind == 'codex':
                local_label = getattr(self, 'local_token_labels', {}).get(kind)
                if local_label is not None:
                    local_label.configure(text=text + ' · 仅本机')
                daily = self.result.get('codex', {}).get('daily_usage') or {}
                selected_date = getattr(self, 'selected_official_date', None)
                official = official_usage_for_date(daily, selected_date)
                if official:
                    text = f'官方 {official["date"]}  {token_text(official["total"])}'
                    text += ' · 官方返回' if official['ok'] else ' · 旧数据'
                else:
                    text = f'官方 {selected_date} — · 未提供' if selected_date else '官方日用量 — · 暂未提供'
            label.configure(text=text)
        self.update_refresh_status()

    def update_refresh_status(self):
        if not hasattr(self, 'updated_label'):
            return
        def stamp(value):
            return dt.datetime.fromtimestamp(value).strftime('%H:%M:%S') if value else '等待读取'
        quota = stamp(self.result.get('codex', {}).get('updated'))
        official = stamp((self.result.get('codex', {}).get('daily_usage') or {}).get('updated'))
        local = stamp(self.tokens.get('updated'))
        self.updated_label.configure(text=f'额度 {quota} · 官方读取 {official} · 本机 {local}')

    def set_official_date(self, date=None):
        """Keep the main panel and official daily table on one calendar label."""
        if date is not None and dt.date.fromisoformat(date).isoformat() != date:
            raise ValueError('Expected an official ISO date')
        if date == getattr(self, 'selected_official_date', None):
            return
        self.selected_official_date = date
        self.update_token_labels()
        insights = getattr(self, 'insights_window', None)
        if insights is not None:
            insights.last_revision = None

    def codex_rows(self):
        return codex_daily_rows(self.result.get('codex', {}).get('daily_usage'), self.tokens,
                                dt.datetime.now().date().isoformat())

    def refresh_tokens(self):
        if self.closed or self.token_busy:
            return
        if self.token_after_id is not None:
            self.root.after_cancel(self.token_after_id)
            self.token_after_id = None
        self.token_busy = True
        reader, messages = self.token_reader, self.messages
        analytics_reader = self.analytics_reader
        anchor = self.settings.get('billing_anchor')
        def worker():
            try:
                result = reader.read()
            except Exception:
                result = {'date': dt.datetime.now().date().isoformat(),
                          'codex': {'available': False}, 'deepseek': {'available': False}}
            try:
                local_now = dt.datetime.now()
                now = local_now.astimezone()
                since, _ = monthly_cycle(anchor, now)
                week = (now-dt.timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
                snapshot = enrich_pricing_events(analytics_reader.read(now=now, since=min(since, week) if since else week))
                report = build_report(snapshot, anchor, now)
                if snapshot.get('available'):
                    today = [e for e in snapshot['events'] if dt.datetime.fromtimestamp(e['timestamp']).date() == now.date()]
                    inputs = sum(e['input'] for e in today)
                    cached = None if any(e.get('cached') is None for e in today) else sum(e['cached'] for e in today)
                    # Keep the system's timezone rules at midnight, including
                    # DST changes; astimezone() alone freezes today's offset.
                    partial = analytics_partial_today(snapshot, local_now)
                    daily = {'input': inputs, 'cached': cached,
                        'output': sum(e['output'] for e in today), 'total': sum(e['total'] for e in today),
                        'available': True, 'partial': partial, 'ok': not partial}
                    result['codex'] = daily
                    if result.get('history'):
                        result['history'][-1]['codex'] = dict(daily)
            except Exception:
                snapshot = {'available': False, 'partial': True, 'events': [], 'sessions': {}, 'updated': time.time()}
                report = {}
                # Legacy counters do not cover modern response records. Never
                # present their zero/partial fallback as a complete local scan.
                result['codex'] = {'available': False, 'partial': True, 'ok': False}
                if result.get('history'):
                    result['history'][-1]['codex'] = dict(result['codex'])
            messages.put(('tokens', result))
            messages.put(('analytics', (anchor, snapshot, report)))
        threading.Thread(target=worker, daemon=True).start()

    def update_cost_labels(self):
        if self.cost_label is None:
            return
        report = self.analytics_report
        if not self.settings.get('billing_anchor'):
            self.cost_label.configure(text='月度费用  —  设置续费日期')
            self.cost_note.configure(text='按订阅续费日统计月度周期 · API 单价折算，非实付账单')
            return
        if not report.get('start') or not self.analytics_snapshot.get('available'):
            self.cost_label.configure(text='月度费用  —  正在读取 / 暂不可用')
            self.cost_note.configure(text='本机 Token 折算 · 不含其他设备及未保留日志')
            return
        forecast = report.get('projected_cost')
        partial = forecast is None and report.get('projected_known_cost') is not None
        if partial:
            forecast = report['projected_known_cost']
        self.cost_label.configure(text=f'本机折算 {cost_text(report)}  ·  预计 {money(forecast)}'+(' + ?' if partial else ''))
        self.cost_note.configure(text=f'{report["start"]} → {report["end"]} · API 折算非实付'+
            (' · ? 为未定价用量' if report.get('unpriced_tokens') else '')+
            (' · 读取不完整' if report.get('partial') else ''))

    def show_insights(self):
        if self.insights_window is not None and self.insights_window.window.winfo_exists():
            self.insights_window.window.lift()
        else:
            self.insights_window = InsightsWindow(self)
        return self.insights_window.window

    def usage_details(self):
        dialog = tk.Toplevel(self.root)
        dialog.title('官方日用量与本机明细')
        dialog.configure(bg=BG, padx=20, pady=16)
        dates = [row['date'] for row in official_range_rows(self.result.get('codex', {}).get('daily_usage'))]
        selection = tk.StringVar(master=dialog, value=getattr(self, 'selected_official_date', None) or '最新官方日')
        choose = tk.Frame(dialog, bg=BG)
        choose.pack(fill='x', pady=(0, 8))
        self.label(choose, '官方日期', 10).pack(side='left')
        tk.OptionMenu(choose, selection, '最新官方日', *reversed(dates),
                      command=lambda value: self.set_official_date(None if value == '最新官方日' else value)).pack(side='left')
        content = tk.StringVar(master=dialog)
        self.label(dialog, '', 10, justify='left', textvariable=content).pack(anchor='w')
        def update():
            account = self.result.get('codex', {})
            daily = account.get('daily_usage') or {}
            selected_date = getattr(self, 'selected_official_date', None)
            selection.set(selected_date or '最新官方日')
            latest = official_usage_for_date(daily, selected_date)
            lines = ['Codex · 官方账户统计']
            if latest:
                lines += [f'官方日期 {latest["date"]} · {token_text(latest["total"])}'+('（旧数据）' if not daily.get('ok') else ''),
                          f'精确总量 {latest["total"]:,} tokens']
            else:
                lines += [f'官方 {selected_date} 未提供，不用本机总量代替。' if selected_date else '官方日统计暂未提供。']
            lines += ['官方仅返回日期和总量；未提供模型、输入、输出、缓存或费用分项。',
                      '下方本机分项不能当作上述官方总量的完整分解。']
            if not any(row['date'] == dt.datetime.now().date().isoformat() and row['source'] == 'official'
                       for row in self.codex_rows()):
                lines += ['今天官方尚未返回；趋势图以本机暂估单独标注。']
            lines += ['', f'本机今日明细 · {dt.datetime.now():%Y-%m-%d} · 本地时区']
            for key, title in [('codex', 'Codex'), ('deepseek', 'DeepSeek / Claude Code')]:
                data = self.tokens.get(key, {})
                lines.append(title)
                if data.get('available') and self.tokens.get('date') == dt.datetime.now().date().isoformat():
                    lines += [f'输入 {token_text(data["input"])}  ·  输出 {token_text(data["output"])}',
                              f'其中缓存命中 {token_text(data["cached"])}（{cache_hit_text(data)}） · 合计 {token_text(data["total"])}',
                              '部分记录读取失败，当前为不完整统计。' if data.get('partial') else '']
                else:
                    lines += ['尚无可用统计。', '']
            credits = account.get('reset_credits') or {}
            count = credits.get('count')
            lines += [f'重置卡 · {count} 张可用' if count is not None else '重置卡 · 未提供']
            if not account.get('ok'):
                lines += ['账户数据尚未更新，以下可能为旧数据。']
            lines += [f'到期 {dt.datetime.fromtimestamp(stamp):%Y-%m-%d %H:%M}' for stamp in credits.get('expires', [])]
            lines += ['', 'm = 百万 token；卡片仅展示，到期明细可能不完整。',
                      '官方日统计每 5 分钟读取；读取时间不是官方统计截至时间，数据可能延迟。',
                      '主面板优先显示官方已报日期与总量；本机明细每 10 秒更新。',
                      '本机计数仅含本机保留日志，不等同于官方总量，不与官方相加。',
                      '本机缓存命中率 = 缓存命中 ÷ 输入（输入已含缓存）。',
                      '无输入或记录不完整显示 —；token 数量不等同于账单费用。']
            if self.tokens.get('updated'):
                lines += [f'本机记录读取于 {dt.datetime.fromtimestamp(self.tokens["updated"]):%H:%M:%S}']
            content.set('\n'.join(lines))
        DialogRefresh(dialog, 1000, update)
        self.button(dialog, '关闭', dialog.destroy).pack(anchor='e', pady=(8,0))
        return dialog

    def show_trends(self):
        if self.trend_window is not None and self.trend_window.winfo_exists():
            self.trend_window.lift()
            return self.trend_window
        dialog = self.trend_window = tk.Toplevel(self.root)
        dialog.title('近 7 天 · Token 趋势')
        dialog.configure(bg=BG, padx=20, pady=16)
        dialog.resizable(False, False)
        self.label(dialog, '近 7 天用量', 14, bold=True).pack(anchor='w')
        self.label(dialog, 'm = 百万 token · 两张图分别缩放 · 日期见横轴', 9, MUTED).pack(anchor='w', pady=(4,12))
        charts = {}
        for key, title in [('codex', 'Codex'), ('deepseek', 'DeepSeek / Claude Code')]:
            title_var = tk.StringVar(master=dialog, value=title)
            self.label(dialog, '', 10, bold=True, textvariable=title_var).pack(anchor='w')
            canvas = tk.Canvas(dialog, width=504, height=160, bg=BG, highlightthickness=0)
            canvas.pack(pady=(4,14))
            charts[key] = (title, title_var, canvas)
        status = tk.StringVar(master=dialog)
        self.label(dialog, '', 8, MUTED, textvariable=status, justify='left').pack(anchor='w')
        self.label(dialog, 'Codex 窗口截至本地今天或较新的官方日期，沿用官方日期和总量。\n≈ / 橙色为今日本机暂估，不计入官方合计；DeepSeek 按本地日期。\n— 为未提供，* 为不完整，旧为缓存。',
                   8, MUTED, justify='left').pack(anchor='w', pady=(6,0))
        self.button(dialog, '关闭', dialog.destroy).pack(anchor='e', pady=(6,0))

        def redraw():
            history = self.tokens.get('history') or []
            if self.tokens.get('date') != dt.datetime.now().date().isoformat():
                history = []
            for key, (title, title_var, canvas) in charts.items():
                canvas.delete('all')
                if not history and key != 'codex':
                    title_var.set(title)
                    canvas.create_text(252, 70, text='正在读取本机 7 天记录…', fill=MUTED, font=(FONT,10))
                    continue
                if key == 'codex':
                    rows = [(v['date'], dict(v, available=v['total'] is not None)) for v in self.codex_rows()]
                else:
                    rows = [(day['date'], day.get(key, {})) for day in history]
                known = [value for _, value in rows if value.get('available')]
                complete = all(v.get('ok') for _, v in rows)
                suffix = '' if complete else '（不完整）'
                if key == 'codex':
                    reported = [v for v in known if v['source'] == 'official']
                    stale = '（旧数据）' if any(not v['ok'] for v in reported) else ''
                    title_var.set(f'Codex · 官方 7 天已返回合计 {token_text(sum(v["total"] for v in reported))}{stale}' if reported else 'Codex · 官方日统计暂未提供')
                else:
                    title_var.set(f'{title} · 本机 7 天 {token_text(sum(v.get("total", 0) for v in known))}{suffix}' if known else title+' · 未找到本机记录')
                maximum = max([v.get('total', 0) for v in known]+[1])
                baseline, plot_height, left, step = 128, 94, 58, 62
                canvas.create_line(26, baseline, 494, baseline, fill=LINE)
                color = GREEN if key == 'codex' else '#2C9B87'
                for i, (date, value) in enumerate(rows):
                    x = left + i*step
                    amount = value.get('total') or 0
                    available = value.get('available')
                    estimated = value.get('source') == 'local'
                    stale = value.get('source') == 'official' and not value.get('ok')
                    height = max(2, amount/maximum*plot_height) if amount > 0 else 0
                    if available and height:
                        canvas.create_rectangle(x-17, baseline-height, x+17, baseline,
                            fill=MUTED if value.get('partial') or stale else '#C89427' if estimated else color, outline='')
                    text = token_text(amount) if available else '—'
                    if estimated:
                        text = '≈' + text
                    if stale:
                        text += '旧'
                    if value.get('partial'):
                        text += '*'
                    canvas.create_text(x, baseline-height-11, text=text, fill=FG if available else MUTED,
                                       font=(MONO,8))
                    canvas.create_text(x, baseline+18, text=date[5:].replace('-', '/'), fill=MUTED, font=(MONO,9))
            stamp = self.tokens.get('updated')
            official_stamp = (self.result.get('codex', {}).get('daily_usage') or {}).get('updated')
            official_time = dt.datetime.fromtimestamp(official_stamp).strftime('%H:%M:%S') if official_stamp else '未提供'
            local_time = dt.datetime.fromtimestamp(stamp).strftime('%H:%M:%S') if stamp else '未读取'
            status.set(f'官方 {official_time} · 每 5 分钟  /  本机 {local_time} · 每 10 秒')
        DialogRefresh(dialog, 10000, redraw)
        return dialog

    def process_alerts(self):
        if not self.alerts_enabled.get():
            return
        notices, state = check_alerts(self.result, self.alert_state)
        if notices:
            try:
                self.tray.notify('\n'.join(n['message'] for n in notices), 'Usage Panel · 低额度提醒')
                self.alert_status = f'最近提醒 {dt.datetime.now():%m/%d %H:%M}'
            except (OSError, NotImplementedError):
                self.alert_status = '系统通知未发送，请检查 Windows 通知设置'
                return
        if state != self.alert_state:
            self.alert_state = state
            try:
                DATA.mkdir(exist_ok=True)
                target = DATA/'alert-state.tmp'
                target.write_text(json.dumps(state), encoding='utf-8')
                target.replace(DATA/'alert-state.json')
            except OSError:
                self.alert_status = '提醒记录未保存，重启后可能再次提醒'

    def toggle_alerts(self):
        try:
            self.save_settings()
        except OSError:
            pass
        self.process_alerts()

    def save_settings(self):
        DATA.mkdir(exist_ok=True)
        target=DATA/'settings.tmp'
        self.settings.update(radar_mode=self.radar_mode.get(), topmost=self.topmost.get(),
                             alerts_enabled=self.alerts_enabled.get())
        target.write_text(json.dumps(self.settings,ensure_ascii=False,indent=2),encoding='utf-8')
        target.replace(DATA/'settings.json')

    def toggle_topmost(self):
        self.root.attributes('-topmost',self.topmost.get())
        try: self.save_settings()
        except OSError: pass

    def change_mode(self):
        try: self.save_settings()
        except OSError: pass
        self.update_scores()

    def help(self):
        dialog=tk.Toplevel(self.root)
        dialog.title('设置 / 连接说明')
        dialog.configure(bg=BG,padx=20,pady=18)
        tk.Checkbutton(dialog,text='低额度提醒',variable=self.alerts_enabled,command=self.toggle_alerts,
            bg=BG,fg=FG,activebackground=BG,font=(FONT,10),selectcolor=BG,bd=0).pack(anchor='w')
        self.label(dialog,'Codex 剩余 ≤10% · DeepSeek 余额 ≤¥10 / $1\n同一轮低状态只提醒一次，恢复后可再次提醒。\n'+self.alert_status,
            9,MUTED,justify='left').pack(anchor='w',pady=(3,12))
        text=('Codex\n自动使用本机 Codex CLI 的登录读取官方额度。\n\n'
              'DeepSeek API / Claude Code\n使用 Claude Code 已配置的 DeepSeek API 密钥读取余额。\n'
              '只访问 DeepSeek 官方余额接口，不发起模型对话。\n'
              'Codex 主行显示官方已报日期与总量，可能延迟。\n'
              '本机实时记录与缓存命中率另列，口径不相加。\n'
              '官方每 5 分钟读取，本机 token 与缓存命中率每 10 秒更新。\n\n'
              '数据说明\n进度条显示剩余比例；未返回的窗口不显示。\n'
              '读取失败时保留旧值并标注，过期值不当作新额度。\n'
              'IQ 来自 Codex Radar，支持综合、软件工程、视觉空间。\n'
              '沿用网站样本门槛、加权和整数显示，并非人的智商。\n'
              '6.1 Sol / 6 Sol / 6 Luna 达标时可仅用软工分，\n'
              '视觉未达标不计零；其他模型须有两项成绩。\n\n'
              '关闭窗口会留在系统托盘；右键托盘图标可以退出。')
        self.label(dialog,text,10,justify='left').pack(anchor='w')
        self.label(dialog,'裕瑞：今日 / 近 7 天 Token，账户全部 API Key，不统计费用。\n查询授权保存在本机 data/yurui.credentials.json；失效时更新授权。',9,MUTED,justify='left').pack(anchor='w',pady=(8,0))
        self.button(dialog,'打开裕瑞后台',lambda:webbrowser.open('https://www.yuruitech.com.cn/consumption')).pack(anchor='w')
        self.button(dialog,'打开 DeepSeek 控制台',lambda:webbrowser.open('https://platform.deepseek.com/')).pack(anchor='w',pady=(12,0))
        self.button(dialog,'打开 Codex Radar',lambda:webbrowser.open('https://codexradar.com/')).pack(anchor='w')
        self.button(dialog,'关闭',dialog.destroy).pack(anchor='e')

    def hide(self): self.root.withdraw()
    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
    def auto_refresh(self):
        self.refresh()
        self.root.after(300000,self.auto_refresh)
    def tick(self):
        if not self.busy and self.root.state()!='withdrawn': self.draw()
        self.root.after(30000,self.tick)
    def quit(self):
        if self.closed: return
        self.closed=True
        # Each dialog cancels callbacks through the widget that registered them.
        for child in self.root.winfo_children():
            if isinstance(child, tk.Toplevel):
                child.destroy()
        for callback in self.root.tk.call('after', 'info'):
            self.root.after_cancel(callback)
        try:
            self.tray.stop()
        finally:
            self.root.destroy()
    def finish_smoke(self,success):
        if self.closed: return
        # Fast provider failures can finish before the first local log scan.
        # Wait for that scan before accepting a successful packaged smoke run;
        # the existing 55-second failure deadline still bounds the wait.
        if success and self.token_busy and not self.analytics_snapshot.get('updated'):
            self.root.after(500, lambda: self.finish_smoke(success))
            return
        if self.args.trend_screenshot and not getattr(self, '_smoke_trend_captured', False):
            if not getattr(self, '_smoke_trend_prepared', False):
                trend = self.show_trends()
                trend.attributes('-topmost', True)
                trend.geometry('+100+80')
                self._smoke_trend_prepared = True
            else:
                trend = self.trend_window
                box = (trend.winfo_rootx(), trend.winfo_rooty(), trend.winfo_rootx()+trend.winfo_width(), trend.winfo_rooty()+trend.winfo_height())
                ImageGrab.grab(bbox=box).save(self.args.trend_screenshot)
                trend.destroy()
                self._smoke_trend_captured = True
            self.root.after(700, lambda: self.finish_smoke(success))
            return
        self.show()
        self.root.update()
        if self.args.screenshot:
            box=(self.root.winfo_rootx(),self.root.winfo_rooty(),self.root.winfo_rootx()+self.root.winfo_width(),self.root.winfo_rooty()+self.root.winfo_height())
            ImageGrab.grab(bbox=box).save(self.args.screenshot)
        if self.args.report:
            insights = self.show_insights()
            insights.update()
            insights_ok = insights.winfo_exists() and bool(self.insights_window.tasks.get_children())
            insights.destroy()
            details = self.usage_details()
            details.update()
            details_ok = details.winfo_exists() and details.winfo_height() > 100
            details.destroy()
            self.hide()
            hidden_ok=self.root.state()=='withdrawn'
            self.show()
            self.root.update()
            shown_ok=self.root.state()=='normal'
            previous=self.radar_mode.get()
            self.radar_mode.set('软件工程')
            self.draw()
            switched_ok=self.scores==self.result.get('radar',{}).get('tables',{}).get('软件工程')
            self.radar_mode.set(previous)
            pathlib.Path(self.args.report).write_text(json.dumps({'completed':success,'codex_ok':self.result.get('codex',{}).get('ok'),
                'deepseek_ok':self.result.get('deepseek',{}).get('ok'),'radar_ok':self.result.get('radar',{}).get('ok'),'tray_visible':self.tray.visible,
                'hide_show_ok':hidden_ok and shown_ok,'score_switch_ok':switched_ok,
                'tokens_loaded': bool(self.tokens.get('updated')), 'reset_credits_loaded': self.result.get('codex', {}).get('reset_credits', {}).get('count') is not None,
                'analytics_loaded': bool(self.analytics_snapshot.get('updated')),
                'analytics_status': self.analytics_report.get('status'),
                'analytics_tasks': len(self.analytics_report.get('tasks', [])),
                'analytics_dialog_ok': bool(insights_ok),
                'details_ok': bool(details_ok),
                'history_days': len(self.tokens.get('history', [])),
                'official_daily_ok': (self.result.get('codex', {}).get('daily_usage') or {}).get('ok'),
                'official_history_days': sum(v['source'] == 'official' for v in self.codex_rows()),
                'local_estimate_days': sum(v['source'] == 'local' for v in self.codex_rows()),
                'cache_rate_visible': all('缓存命中' in label.cget('text') for label in self.token_labels.values()),
                'width':self.root.winfo_width(),'height':self.root.winfo_height()},indent=2),encoding='utf-8')
        self.quit()

def main():
    try: ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception: pass
    parser=argparse.ArgumentParser()
    parser.add_argument('--hidden',action='store_true')
    parser.add_argument('--insights',action='store_true', help='Open the monthly analytics window after reading local records')
    parser.add_argument('--reconcile',action='store_true', help='Write aggregate-only UTC and local daily comparison to data/usage-reconciliation.json')
    parser.add_argument('--smoke',action='store_true')
    parser.add_argument('--screenshot')
    parser.add_argument('--trend-screenshot')
    parser.add_argument('--report')
    args=parser.parse_args()
    # Prevent duplicate tray instances; the OS releases this handle on exit.
    kernel=ctypes.windll.kernel32
    kernel.CreateMutexW.restype=ctypes.c_void_p
    handle=kernel.CreateMutexW(None,False,'Local\\UsagePanel_Desktop_1')
    if kernel.GetLastError()==183:
        ctypes.windll.user32.MessageBoxW(None,'用量面板已经在运行，请点击系统托盘里的绿色图标。','Usage Panel',0)
        return
    panel = None
    try:
        panel = UsagePanel(args)
        panel.root.mainloop()
    finally:
        if panel is not None:
            panel.quit()
            # Release retired callbacks and their Tk objects on the UI thread.
            gc.collect()
            panel = None
            gc.collect()
        kernel.CloseHandle(ctypes.c_void_p(handle))

if __name__=='__main__': main()
