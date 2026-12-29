import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from urllib.error import HTTPError

import arena
import native_replay
import observer_view
import replay_toolbar
import self_update
import theme
from build_order import load_build_order
from diagnostics import create_report, create_report_zip, game_identity, log_error, record_game_identity
from engine import (ADAPTER, X64_MACHINE, archive_engine_log, collect_completed, launch_engine, process_alive,
                    replay_time)
from match_policy import inspect_replay
from replay_store import Store
from steam_launch import launch_steam_game
from updater import VERSION, download_latest

DEFAULT_GAME = Path(r'C:\Program Files (x86)\Steam\steamapps\common\Kingdom Under Fire War of Heroes\KingdomUnderFire.exe')
FILTERS = ('전체', '멀티플레이', '영구저장', '전송 대기', '공식 리플레이')
COLUMNS = [('date', '경기 시각', 150, False), ('map', '지도', 170, True), ('players', '플레이어', 240, True),
           ('duration', '길이', 65, False), ('pin', '영구저장', 70, False), ('upload', 'RTS Arena', 110, False),
           ('compat', '재생', 160, False)]
VIEW_NAMES = {observer_view.RECORDED: '전체 맵', observer_view.SPECTATED: '전체 맵',
              observer_view.ADDED: '전체 맵', '': '기록된 시점'}
WHOLE_MAP = (observer_view.SPECTATED, observer_view.ADDED)  # Shown from a converted copy
EARLY_STOP = 100        # Game ticks. A stop this early means that the converted copy does not work.
FOLLOW_TIME = 4 * 3600
REPLAY_PAUSE = 3000     # Steam ignores a start request until it has noticed that the game is closed.
NATIVE_SHORTCUTS = [
    ('Space', '일시정지 / 다시 재생'),
    ('< / >', '10초 뒤로 / 10초 앞으로'),
    ('[ / ]  또는  - / +', '재생 속도 낮춤 / 높임 (0.5배속 ~ 8배속)'),
    ('H', '시간·진행 표시 숨김 / 보임'),
    ('Esc', '재생 끝내기 (재생 중에는 3초 안에 두 번)'),
]
LEGACY_SHORTCUTS = [
    ('1 / 2 / 4', '재생 속도: 1배속 / 2배속 / 4배속'),
    ('I', '자원현황판 표시 / 숨기기'),
    ('U', '오른쪽 HUD·영웅 현황·업그레이드 알림 표시 / 숨기기'),
    ('H', '영웅 초상화·체력·마나 현황 표시 / 숨기기'),
    ('T', '배속·경과시간·전체시간 표시 / 숨기기'),
    ('Ctrl + C', '선택한 유닛 추적 / 추적 해제'),
    ('Esc', '리플레이 종료 확인'),
]


class Launcher:
    def __init__(self, root):
        self.root = root
        self.store = Store()
        # Read by the upload thread, so it uses the settings instead of Tk variables.
        self.uploader = arena.ReplayUploader(self.store, native=lambda: [path for path, _ in native_replay.listing(
            self.store.config.get('game_path', str(DEFAULT_GAME)), self.store.config.get('native_folder'))])
        if 'native_since' not in self.store.config:
            self.store.config['native_since'] = time.time()  # Replays made earlier are never moved.
            self.store.save()
        self.native_seen = None
        self.events = queue.Queue()
        self.busy = False
        self.pending = []
        self.work_key = None
        self.items = []           # Everything on this PC, before search and filter
        self.rows = {}            # Tree row -> item
        self.report_window = None
        self.upload_revision = -1
        self.game_path = tk.StringVar(value=self.store.config.get('game_path', str(DEFAULT_GAME)))
        root.title(f'킹덤언더파이어 리플레이 런처 {VERSION}')
        self.px = theme.apply(root)
        root.geometry(f'{self.px(1240)}x{self.px(740)}')
        root.minsize(self.px(1000), self.px(620))
        theme.dark_title_bar(root)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)
        self.status = tk.StringVar(value='')
        self.pages, self.nav = {}, {}
        self.build_sidebar()
        self.content = ttk.Frame(root, padding=(self.px(26), self.px(22), self.px(26), self.px(12)))
        self.content.grid(row=0, column=1, sticky='nsew')
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)
        for name, build in (('replays', self.build_replays), ('arena', self.build_arena),
                            ('settings', self.build_settings), ('help', self.build_help)):
            page = ttk.Frame(self.content)
            page.grid(row=0, column=0, sticky='nsew')
            page.columnconfigure(0, weight=1)
            self.pages[name] = page
            build(page)
        ttk.Label(self.content, textvariable=self.status, style='Muted.TLabel').grid(
            row=1, column=0, sticky='ew', pady=(self.px(10), 0))
        self.show_page('replays')
        self.check_game()
        self.uploader.start()
        root.after(100, self.poll)
        root.after(2000, self.collect)
        root.after(500, self.watch_uploads)
        root.after(3000, self.watch_native)
        self.toolbar_thread = self.follow = None
        self.update_file = None  # Verified download that waits for an idle moment
        self.start_update_check()

    # ── Layout ─────────────────────────────────────────────────

    def build_sidebar(self):
        px = self.px
        side = ttk.Frame(self.root, style='Side.TFrame', padding=(px(12), px(22), px(12), px(16)), width=px(216))
        side.grid(row=0, column=0, sticky='nsew')
        side.pack_propagate(False)
        ttk.Label(side, text='킹덤언더파이어', style='Brand.TLabel').pack(anchor='w', padx=px(8))
        ttk.Label(side, text='리플레이 런처', style='SideMuted.TLabel').pack(anchor='w', padx=px(8), pady=(px(2), px(20)))
        self.game_button = ttk.Button(side, text='게임 실행', style='Play.TButton', command=self.start_game)
        self.game_button.pack(fill='x')
        ttk.Button(side, text='에러 리포트', command=self.open_report).pack(fill='x', pady=(px(8), 0))
        self.native_on = tk.BooleanVar(value=self.store.config.get('native_record', True))
        self.native_switch = ttk.Checkbutton(side, text='리플레이 기록', variable=self.native_on,
                                             style='Side.TCheckbutton', command=self.toggle_record)
        self.native_switch.pack(anchor='w', padx=px(8), pady=(px(10), px(18)))
        self.native_switch.state(['disabled'])  # Until the game is known to be the 64-bit one.
        for name, title in (('replays', '리플레이'), ('arena', 'RTS Arena'), ('settings', '설정'), ('help', '도움말')):
            button = ttk.Button(side, text=title, style='Nav.TButton', command=lambda n=name: self.show_page(n))
            button.pack(fill='x', pady=px(1))
            self.nav[name] = button
        ttk.Label(side, text=f'버전 {VERSION}', style='SideMuted.TLabel').pack(side='bottom', anchor='w', padx=px(8))

    def show_page(self, name):
        self.pages[name].tkraise()
        for key, button in self.nav.items():
            button.configure(style='NavOn.TButton' if key == name else 'Nav.TButton')

    def heading(self, page, title, subtitle):
        box = ttk.Frame(page)
        box.grid(row=0, column=0, sticky='ew', pady=(0, self.px(16)))
        ttk.Label(box, text=title, style='Title.TLabel').pack(anchor='w')
        label = ttk.Label(box, text=subtitle, style='Muted.TLabel')
        label.pack(anchor='w', pady=(self.px(3), 0))
        return label

    def panel(self, page, row, title, text='', wrap=880):
        px = self.px
        box = ttk.Frame(page, style='Panel.TFrame', padding=(px(20), px(16)))
        box.grid(row=row, column=0, sticky='nsew', pady=(0, px(12)))
        box.columnconfigure(0, weight=1)
        ttk.Label(box, text=title, style='PanelTitle.TLabel').grid(row=0, column=0, sticky='w')
        if text:
            ttk.Label(box, text=text, style='PanelMuted.TLabel', wraplength=px(wrap), justify='left').grid(
                row=1, column=0, sticky='w', pady=(px(4), 0))
        body = ttk.Frame(box, style='Panel.TFrame')
        body.grid(row=2, column=0, sticky='ew', pady=(px(12), 0))
        return body

    def buttons(self, parent, *entries):
        for index, (title, command) in enumerate(entries):
            ttk.Button(parent, text=title, command=command).pack(side='left', padx=(0 if index == 0 else self.px(8), 0))

    def build_replays(self, page):
        px = self.px
        self.count = self.heading(page, '리플레이', ' ')
        page.rowconfigure(2, weight=1)
        bar = ttk.Frame(page)
        bar.grid(row=1, column=0, sticky='ew', pady=(0, px(12)))
        ttk.Label(bar, text='검색').pack(side='left', padx=(0, px(8)))
        self.search = tk.StringVar()
        self.search.trace_add('write', lambda *_: self.redraw())
        ttk.Entry(bar, textvariable=self.search, width=30).pack(side='left')
        self.filter = tk.StringVar(value=FILTERS[0])
        choice = ttk.Combobox(bar, textvariable=self.filter, values=FILTERS, state='readonly', width=14)
        choice.pack(side='left', padx=px(8))
        choice.bind('<<ComboboxSelected>>', lambda _: self.redraw())
        ttk.Button(bar, text='폴더 열기', command=self.open_folder).pack(side='right')
        ttk.Button(bar, text='새로고침', command=self.refresh).pack(side='right', padx=px(8))

        frame = ttk.Frame(page, style='Panel.TFrame')
        frame.grid(row=2, column=0, sticky='nsew')
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(frame, columns=[c[0] for c in COLUMNS], show='headings', selectmode='browse')
        for name, title, width, stretch in COLUMNS:
            anchor = 'center' if name in ('duration', 'pin', 'upload') else 'w'
            self.tree.heading(name, text=title, anchor=anchor)
            self.tree.column(name, width=px(width), minwidth=px(50), stretch=stretch, anchor=anchor)
        self.tree.grid(row=0, column=0, sticky='nsew')
        self.tree.tag_configure('blocked', foreground=theme.MUTED)
        scroll = ttk.Scrollbar(frame, orient='vertical', command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky='ns')
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind('<Double-1>', lambda event: self.play() if self.tree.identify_row(event.y) else None)
        self.tree.bind('<Return>', lambda _: self.play())
        self.tree.bind('<<TreeviewSelect>>', lambda _: self.update_actions())
        self.tree.bind('<Button-3>', self.context_menu)
        self.empty = ttk.Label(frame, style='PanelMuted.TLabel', justify='center')

        actions = ttk.Frame(page)
        actions.grid(row=3, column=0, sticky='ew', pady=(px(12), 0))
        self.actions = {}
        self.menu = tk.Menu(self.root, tearoff=False, bg=theme.FIELD, fg=theme.TEXT, activebackground=theme.SELECT,
                            activeforeground=theme.TEXT, disabledforeground='#737a89', relief='flat', borderwidth=1)
        for index, (key, title, command) in enumerate((
                ('play', '재생', self.play), ('recorded', '기록된 시점으로 재생', self.play_recorded), ('build', '빌드오더', self.show_build_order),
                ('pin', '영구저장', self.toggle_pin), ('send', 'RTS Arena로 보내기', self.send_selected),
                ('link', '사이트에서 보기', self.open_match))):
            button = ttk.Button(actions, text=title, command=command,
                                style='Accent.TButton' if key == 'play' else 'TButton')
            button.pack(side='left', padx=(0, px(8)))
            self.actions[key] = (button, index)
            self.menu.add_command(label=title, command=command)
        self.update_actions()

    def build_arena(self, page):
        px = self.px
        self.heading(page, 'RTS Arena', '멀티플레이 전적과 에러 리포트를 보내는 사이트')
        body = self.panel(page, 1, '멀티플레이 리플레이 자동 전송',
                          '사람끼리 한 멀티플레이 경기만 보냅니다. 컴퓨터가 있는 경기, 싱글플레이, 다른 사람에게서 가져온 '
                          '파일은 보내지 않습니다. 보낸 리플레이의 플레이어 이름과 경기 내용은 사이트에 공개됩니다.')
        self.upload_on = tk.BooleanVar(value=self.uploader.enabled)
        ttk.Checkbutton(body, text='경기가 끝나면 자동으로 보내기', variable=self.upload_on,
                        style='Panel.TCheckbutton', command=self.toggle_upload).pack(anchor='w')
        self.upload_status = ttk.Label(body, style='PanelMuted.TLabel', wraplength=px(880), justify='left')
        self.upload_status.pack(anchor='w', pady=(px(8), px(12)))
        row = ttk.Frame(body, style='Panel.TFrame')
        row.pack(anchor='w')
        self.buttons(row, ('지금 확인', self.upload_now), ('RTS Arena 열기', self.open_site))
        body = self.panel(page, 2, '에러 리포트',
                          '게임이나 런처에 문제가 생기면 왼쪽 게임 실행 아래의 에러 리포트를 눌러 보내 주세요. 보내기 전에 내용을 볼 수 있습니다.')
        self.buttons(body, ('ZIP으로 저장', self.export_report_zip),
                     ('로그 폴더 열기', self.open_errors))

    def build_settings(self, page):
        px = self.px
        self.heading(page, '설정', '저장 위치와 기록 방법')
        body = self.panel(page, 1, '게임', 'Steam에 설치된 KingdomUnderFire.exe의 위치입니다.')
        body.columnconfigure(0, weight=1)
        ttk.Entry(body, textvariable=self.game_path, state='readonly').grid(row=0, column=0, sticky='ew')
        ttk.Button(body, text='찾아보기', command=self.pick_game).grid(row=0, column=1, padx=(px(8), 0))
        self.game_state = ttk.Label(body, style='PanelMuted.TLabel', text='게임 버전을 확인하는 중입니다.')
        self.game_state.grid(row=1, column=0, columnspan=2, sticky='w', pady=(px(8), 0))
        self.skip_on = tk.BooleanVar(value=self.store.config.get('native_skip', True))
        ttk.Checkbutton(body, text='컴퓨터가 있는 새 경기는 게임의 리플레이 목록에서 빼기 (최근 20개는 Skipped 폴더에 보관)',
                        variable=self.skip_on, style='Panel.TCheckbutton', command=self.toggle_skip).grid(
            row=2, column=0, columnspan=2, sticky='w', pady=(px(12), 0))
        self.toolbar_on = tk.BooleanVar(value=self.store.config.get('hide_toolbar', True))
        ttk.Checkbutton(body, text='공식 리플레이를 재생할 때 시간·진행 표시 숨기기 (게임에서 H 키로 다시 표시)',
                        variable=self.toolbar_on, style='Panel.TCheckbutton', command=self.toggle_toolbar).grid(
            row=3, column=0, columnspan=2, sticky='w', pady=(px(6), 0))
        body = self.panel(page, 2, '보관', '최근 경기만 남기고 오래된 .kufreplay 파일은 자동으로 지웁니다. '
                                        '영구저장한 경기와 게임의 공식 리플레이는 지우지 않습니다.')
        ttk.Label(body, text='최근 경기 보관 개수', style='Panel.TLabel').pack(side='left')
        self.keep = tk.StringVar(value=str(self.store.config['keep']))
        ttk.Spinbox(body, from_=1, to=10000, width=7, textvariable=self.keep).pack(side='left', padx=px(10))
        ttk.Button(body, text='저장', command=self.save_settings).pack(side='left')
        pair = ttk.Frame(page)
        pair.grid(row=3, column=0, sticky='ew')
        pair.columnconfigure((0, 2), weight=1, uniform='pair')
        pair.columnconfigure(1, minsize=px(12))
        left, right = ttk.Frame(pair), ttk.Frame(pair)
        for column, side in ((0, left), (2, right)):
            side.grid(row=0, column=column, sticky='nsew')
            side.columnconfigure(0, weight=1)
            side.rowconfigure(0, weight=1)
        body = self.panel(left, 0, '파일 가져오기', '원본은 그대로 두고 복사합니다. 가져온 파일은 영구저장되고 RTS Arena로 보내지 않습니다.', 330)
        self.buttons(body, ('파일 가져오기', self.import_replay), ('이전 폴더 가져오기', self.migrate))
        body = self.panel(right, 0, '런처 업데이트', f'현재 버전은 {VERSION}입니다. 게임 중이거나 리플레이를 보내는 중에는 끝날 때까지 기다립니다.', 330)
        self.update_on = tk.BooleanVar(value=self.store.config.get('auto_update', True))
        ttk.Checkbutton(body, text='런처를 켤 때 자동으로 업데이트', variable=self.update_on, style='Panel.TCheckbutton',
                        command=self.toggle_update).pack(side='right')
        self.buttons(body, ('업데이트 확인', self.update))

    def build_help(self, page):
        px = self.px
        self.heading(page, '도움말', '게임 창을 누른 상태에서 사용하는 재생 단축키')
        for row, (title, shortcuts) in enumerate((('공식 리플레이 (64비트 게임)', NATIVE_SHORTCUTS),
                                                  ('예전 리플레이 (32비트 게임)', LEGACY_SHORTCUTS)), 1):
            body = self.panel(page, row, title)
            for line, (key, text) in enumerate(shortcuts):
                ttk.Label(body, text=key, style='Key.TLabel', width=20).grid(row=line, column=0, sticky='w', pady=px(3))
                ttk.Label(body, text=text, style='Panel.TLabel').grid(row=line, column=1, sticky='w', pady=px(3))

    # ── Background work ────────────────────────────────────────

    def work(self, fn, done, key=None, background=False):
        if self.busy:
            if background:
                return
            if key and (key == self.work_key or any(job[2] == key for job in self.pending)):
                return
            self.pending.append((fn, done, key))
            self.status.set('앞의 작업이 끝나면 이어서 처리합니다.')
            return
        self.busy = True
        self.work_key = key
        if not background:
            self.status.set('작업 중입니다.')

        def worker():
            try:
                self.events.put((done, fn(), None))
            except Exception as e:
                self.events.put((done, None, e))
        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        try:
            done, result, error = self.events.get_nowait()
            self.busy = False
            self.work_key = None
            self.status.set('')
            if error:
                self.show_error(error)
            else:
                done(result)
            if self.pending and not self.busy:
                fn, callback, key = self.pending.pop(0)
                self.work(fn, callback, key=key)
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def show_error(self, error):
        log_error(self.store.root, 'launcher-task', error)
        self.status.set('작업을 끝내지 못했습니다.')
        if messagebox.askyesno('작업 실패', f'{error}\n\nRTS Arena로 에러 리포트를 보낼까요? 보내기 전에 내용을 볼 수 있습니다.'):
            self.open_report({'title': '작업 실패', 'message': str(error),
                              'traceback': ''.join(traceback.format_exception(error))})

    def collect(self):
        inbox = self.store.root / 'CaptureInbox'
        needs_collection = any(inbox.glob('*.partial.complete'))
        if not needs_collection and not self.busy:
            for capture in inbox.glob('*.partial'):
                pid = capture.name.split('_', 1)[0]
                if pid.isdecimal() and not process_alive(int(pid)):
                    needs_collection = True
                    break
        if not self.busy and not self.pending and needs_collection:
            game = self.game_path.get()

            def run():
                completed, errors = collect_completed(game, self.store)
                return self.load_items(game), completed, errors

            def done(result):
                items, completed, errors = result
                for error in errors:
                    log_error(self.store.root, 'capture-validation', error)
                self.render(items)
                if errors:
                    self.status.set('저장하지 못한 경기가 있습니다: ' + '; '.join(errors))
                elif completed:
                    self.status.set(f'경기 {len(completed)}개를 저장했습니다.')
                self.uploader.wake.set()
            self.work(run, done, key='collect', background=True)
        self.root.after(2000, self.collect)

    def watch_native(self):
        """Pick up matches that the 64-bit game has just saved."""
        game, extra = self.game_path.get(), self.store.config.get('native_folder')
        skip, since = self.skip_on.get(), self.store.config['native_since']

        def run():
            moved = native_replay.set_aside(game, self.store.root, since, extra) if skip else 0
            seen = [(str(path), info['size']) for path, info in native_replay.listing(game, extra, self.store.replays)]
            seen += sorted(path.name for path in self.store.replays.glob('*.kufreplay'))
            return moved, seen, self.load_items(game) if seen != self.native_seen else None

        def done(result):
            moved, seen, items = result
            changed, self.native_seen = self.native_seen is not None, seen
            if items is not None:
                self.render(items)
                if changed:
                    self.uploader.wake.set()
            if moved:
                self.status.set(f'컴퓨터가 있는 경기 {moved}개를 리플레이 목록에서 뺐습니다.')
        if not self.busy and not self.pending:
            self.work(run, done, key='native', background=True)
        self.root.after(5000, self.watch_native)

    # ── Replay list ────────────────────────────────────────────

    def load_items(self, game):
        """Runs on a worker thread."""
        items = []
        for path, info, pinned in self.store.listing():
            match = inspect_replay(path)
            try:
                self.uploader.verdict(path)
            except OSError:
                continue
            if info['adapter_id'] != ADAPTER:
                compat = '재생 불가'
            elif self.is_x64:
                compat = '32비트 게임 전용'
            elif info.get('recording_mode') == 'multiplayer' and not info.get('multiplayer_supported'):
                compat = '초기화 정보 없음'
            else:
                compat = '가능 (실험용)'
            if info.get('recovery'):
                compat += ' · 복구됨'
            items.append({'path': path, 'native': False, 'pinned': pinned, 'compat': compat, 'map': Path(info['map_id']).stem,
                          'when': datetime.fromisoformat(info['recorded_at']).astimezone().replace(tzinfo=None),
                          'players': info.get('_player_names_display', '이름 정보 없음'), 'duration': replay_time(info),
                          'multiplayer': info.get('recording_mode') == 'multiplayer', 'computer': match.excluded})
        for path, info in native_replay.listing(
                game, self.store.config.get('native_folder'), self.store.replays):
            try:
                replay, view = native_replay.inspect(path), observer_view.available(path)
                if observer_view.blocked(path, self.store.root):
                    view = ''
                self.uploader.verdict(path)
            except OSError:
                continue
            match, seconds = replay.match, replay.ticks * replay.interval // 1000
            names = ', '.join(match.names) or '이름 정보 없음'
            items.append({'path': path, 'native': True, 'pinned': False, 'compat': VIEW_NAMES[view], 'view': view,
                          'map': Path(replay.map_name).stem or '지도 정보 없음', 'when': info['when'],
                          'players': names + (f' + 컴퓨터 {match.computers}' if match.computers else ''),
                          'duration': f'{seconds // 60}:{seconds % 60:02d}' if seconds else '-',
                          'multiplayer': info['multiplayer'], 'computer': match.excluded})
        return sorted(items, key=lambda item: item['when'], reverse=True)

    is_x64 = False

    def render(self, items):
        self.items = items
        self.redraw()

    def upload_state(self, item):
        return self.uploader.status(item['path'])

    def visible(self, item, state):
        wanted, words = self.filter.get(), self.search.get().casefold().split()
        text = f"{item['map']} {item['players']} {item['when']:%Y-%m-%d %H:%M}".casefold()
        return (all(word in text for word in words) and
                (wanted == FILTERS[0] or wanted == FILTERS[1] and item['multiplayer'] or
                 wanted == FILTERS[2] and item['pinned'] or wanted == FILTERS[3] and state[0] == 'waiting' or
                 wanted == FILTERS[4] and item['native']))

    def redraw(self):
        chosen = self.current()
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        for item in self.items:
            state = self.upload_state(item)
            if not self.visible(item, state):
                continue
            row = self.tree.insert('', 'end', tags=('blocked',) if item['compat'].startswith('32비트') else (), values=(
                item['when'].strftime('%Y-%m-%d %H:%M'), item['map'], item['players'], item['duration'],
                '★' if item['pinned'] else '', state[1], item['compat']))
            self.rows[row] = item
            if chosen and item['path'] == chosen['path']:
                self.tree.selection_set(row)
        total, shown = len(self.items), len(self.rows)
        self.count.configure(text=f'전체 {total}개' + (f' · {shown}개 표시' if shown != total else ''))
        if self.rows:
            self.empty.place_forget()
        else:
            self.empty.configure(text='조건에 맞는 리플레이가 없습니다.' if self.items else
                                 '아직 리플레이가 없습니다.\n왼쪽의 게임 실행으로 시작해 멀티플레이 경기를 하면 여기에 나타납니다.')
            self.empty.place(relx=.5, rely=.5, anchor='center')
        self.update_actions()

    def current(self):
        chosen = self.tree.selection()
        return self.rows.get(chosen[0]) if chosen else None

    def update_actions(self):
        item = self.current()
        state = self.upload_state(item) if item else ('', '', '')
        allowed = {'play': bool(item) and not item['compat'].startswith(('32비트', '재생 불가', '초기화')),
                   'recorded': bool(item) and item.get('view') in WHOLE_MAP,
                   'build': bool(item), 'pin': bool(item) and not item['native'],
                   'send': state[0] in ('waiting', 'old', 'off'), 'link': bool(state[2])}
        for key, (button, index) in self.actions.items():
            value = 'normal' if allowed[key] else 'disabled'
            button.configure(state=value)
            self.menu.entryconfigure(index, state=value)
        title = '영구저장 해제' if item and item['pinned'] else '영구저장'
        self.actions['pin'][0].configure(text=title)
        self.menu.entryconfigure(self.actions['pin'][1], label=title)

    def context_menu(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        self.tree.focus(row)
        self.update_actions()
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def refresh(self):
        game = self.game_path.get()
        self.work(lambda: self.load_items(game), self.render, key='refresh')

    def play(self):
        item = self.current()
        if not item or str(self.actions['play'][0]['state']) == 'disabled':
            return
        path, game = item['path'], self.game_path.get()
        if item['native']:  # The whole map whenever the match allows it.
            self.play_native(path, game, whole=item['view'] if item['view'] in WHOLE_MAP else '')
        else:
            self.work(lambda: launch_engine(game, self.store, mode='steam-play', replay=path),
                      lambda pid: self.status.set(f'리플레이를 불러오는 중입니다. (PID {pid})'), key='launch')

    def play_recorded(self):
        item = self.current()
        if item and item.get('view') in WHOLE_MAP:
            self.play_native(item['path'], self.game_path.get())

    def play_native(self, path, game, whole=''):
        hide = self.store.config.get('hide_toolbar', True)
        turn = self.follow = object()  # Only the latest playback is followed.

        def run():
            offset, since = replay_toolbar.log_size(game), time.time()
            native_replay.play(observer_view.prepare(path, self.store.root) if whole else path)
            if hide:
                self.toolbar_thread = threading.Thread(target=self.hide_toolbar, args=(turn, game, offset), daemon=True)
                self.toolbar_thread.start()
            return offset, since

        def done(result):
            self.status.set('리플레이를 불러오는 중입니다. 게임에서 [ 와 ] 키는 배속, Space는 일시정지, '
                            '< 와 > 는 10초 이동, H는 진행 표시입니다.')
            offset, since = result
            self.follow_playback(turn, path, game, whole, offset, since, since + replay_toolbar.LOAD_TIMEOUT)
        self.work(run, done, key='launch')

    def follow_playback(self, turn, path, game, whole, offset, since, deadline):
        """Watch the game's log. The whole map falls back to the recorded view when the game refuses it."""
        if turn is not self.follow:
            return
        log = replay_toolbar.log_since(game, offset).decode('cp949', 'replace')
        if '\n' in log.partition('Playback stopped')[2]:  # The whole line has been written.
            self.playback_stopped(turn, path, game, whole, log, since)
        elif 'Playback finished' not in log and 'Playback ended' not in log and time.time() < deadline:
            if 'Playback started' in log:
                deadline = since + FOLLOW_TIME
            wait = 1000 if time.time() - since < replay_toolbar.LOAD_TIMEOUT else 5000
            self.root.after(wait, lambda: self.follow_playback(turn, path, game, whole, offset, since, deadline))

    def playback_stopped(self, turn, path, game, whole, log, since):
        root, tick = self.store.root, observer_view.stopped_at(log)
        line = next(line for line in log.splitlines() if 'Playback stopped' in line)
        log_error(root, 'playback-stopped', f'{path.name} [{whole or "original"}] {line}')
        converted = whole in (observer_view.SPECTATED, observer_view.ADDED)
        if not converted:
            self.status.set('게임이 이 리플레이의 재생을 멈췄습니다. 에러 리포트를 보내 주시면 확인하겠습니다.')
            return
        if (whole == observer_view.ADDED and observer_view.known_shift(path, root) is None and
                observer_view.learn(path, root, log)):
            message = '전체 맵 재생에 맞게 고쳤습니다.'
        elif tick is not None and tick <= EARLY_STOP:
            observer_view.block(path, root)
            message, whole = '이 경기는 전체 맵으로 볼 수 없어 기록된 시점으로 바꿉니다.', ''
            self.refresh()
        else:
            self.status.set('게임이 재생을 멈췄습니다. 이어서 보려면 게임을 닫고 기록된 시점으로 재생을 눌러 주세요.')
            return
        # The game shows only a black screen now, and it was started by this playback.
        closed = self_update.close_playback(since)
        self.status.set(message + (' 게임을 다시 시작합니다.' if closed else ' 게임 창을 닫으면 자동으로 다시 재생합니다.'))
        self.root.after(REPLAY_PAUSE, lambda: self.replay_when_closed(turn, path, game, whole, time.time() + 600))

    def replay_when_closed(self, turn, path, game, whole, deadline):
        if turn is not self.follow or time.time() > deadline:
            return
        if self_update.game_running():
            self.root.after(1000, lambda: self.replay_when_closed(turn, path, game, whole, deadline))
        else:
            self.play_native(path, game, whole=whole)

    def hide_toolbar(self, turn, game, offset):
        try:
            replay_toolbar.hide(game, offset, lambda: turn is self.follow)
        except Exception as error:  # Only a convenience: H still works by hand.
            log_error(self.store.root, 'replay-toolbar', error)

    def toggle_toolbar(self):
        self.store.config['hide_toolbar'] = self.toolbar_on.get()
        self.work(self.store.save, lambda _: self.status.set('설정을 저장했습니다.'))

    def toggle_pin(self):
        item = self.current()
        if item and not item['native']:
            game = self.game_path.get()

            def run():
                self.store.pin(item['path'].name, not item['pinned'])
                return self.load_items(game)
            self.work(run, self.render)

    def show_build_order(self):
        item = self.current()
        if item:
            path = item['path']
            self.work(lambda: load_build_order(path),
                      lambda report: self.build_order_window(path, report), key='build-order:' + str(path))

    def build_order_window(self, path, report):
        from build_order_view import show_window
        return show_window(self.root, path, report, Path(self.game_path.get()))

    def open_folder(self):
        item = self.current()
        os.startfile(item['path'].parent if item else self.store.replays)

    # ── Game ───────────────────────────────────────────────────

    def check_game(self):
        game, record = self.game_path.get(), self.store.config.get('native_record', True)

        def run():
            identity, problem = game_identity(game), None
            recording = False
            if identity.get('machine') == X64_MACHINE:
                try:
                    if record:
                        native_replay.set_enabled(game, True, self.store.root / 'Backup')
                except (OSError, ValueError) as error:
                    problem = f'리플레이 기록을 켜지 못했습니다. {error}'
                recording = native_replay.enabled(game)
            return identity, recording, problem

        def done(result):
            identity, recording, problem = result
            self.is_x64 = identity.get('machine') == X64_MACHINE
            if 'sha256' not in identity:
                text = '게임 파일을 찾지 못했습니다. 찾아보기로 위치를 골라 주세요.'
            elif self.is_x64:
                text = '64비트 게임입니다. 경기는 게임의 공식 리플레이로 기록합니다.'
            else:
                text = '32비트 게임입니다. 경기는 런처의 기록 엔진으로 기록합니다.'
            self.game_state.configure(text=problem or text)
            self.show_recording(recording)
            self.refresh()
        self.work(run, done, key='check-game')

    def show_recording(self, recording):
        """Show what the game's own settings file says, not what was asked for."""
        if self.is_x64:
            self.native_on.set(recording)
            self.native_switch.configure(text='리플레이 기록 켜짐' if recording else '리플레이 기록 꺼짐')
        else:  # The launcher's engine always records the 32-bit game.
            self.native_switch.configure(text='리플레이 기록')
        self.native_switch.state(['!disabled' if self.is_x64 else 'disabled'])

    def toggle_record(self):
        game, wanted = self.game_path.get(), self.native_on.get()

        def run():
            problem = None
            try:
                native_replay.set_enabled(game, wanted, self.store.root / 'Backup')
                self.store.config['native_record'] = wanted
                self.store.save()
            except (OSError, ValueError) as error:
                problem = f'리플레이 기록 설정을 바꾸지 못했습니다. {error}'
            return native_replay.enabled(game), problem

        def done(result):
            recording, problem = result
            self.show_recording(recording)
            self.status.set(problem or (f"리플레이 기록을 {'켰' if recording else '껐'}습니다. "
                                        '게임이 켜져 있으면 다음 실행부터 적용됩니다.'))
        self.work(run, done, key='record')

    def start_game(self):
        game, record = Path(self.game_path.get()), self.store.config.get('native_record', True)

        def run():
            identity = game_identity(game)
            if identity.get('machine') != X64_MACHINE:
                pid = launch_engine(game, self.store, mode='steam-record')
                return f'게임과 기록 엔진을 연결했습니다. (PID {pid})'
            archive_engine_log(self.store.root)
            record_game_identity(self.store.root, identity)
            if record:
                native_replay.set_enabled(game, True, self.store.root / 'Backup')
            launch_steam_game()
            return 'Steam에 게임 실행을 요청했습니다.' + ('' if record else ' 리플레이 기록은 꺼져 있습니다.')
        self.work(run, self.status.set, key='launch')

    def toggle_skip(self):
        self.store.config['native_skip'] = self.skip_on.get()
        self.work(self.store.save, lambda _: self.status.set('설정을 저장했습니다.'))

    def pick_game(self):
        path = filedialog.askopenfilename(filetypes=[('게임 실행 파일', '*.exe')])
        if path:
            self.game_path.set(path)
            self.store.config['game_path'] = path
            self.work(self.store.save, lambda _: self.check_game(), key='game-path')

    # ── RTS Arena ──────────────────────────────────────────────

    def watch_uploads(self):
        if self.uploader.revision != self.upload_revision:
            self.upload_revision = self.uploader.revision
            self.redraw()
            self.show_upload_status()
        self.root.after(1000, self.watch_uploads)

    def show_upload_status(self):
        parts = [f'지금까지 {self.uploader.counts()}개를 보냈습니다.']
        if self.uploader.blocked or self.uploader.message:
            parts.append(self.uploader.blocked or self.uploader.message)
        self.upload_status.configure(text=' '.join(parts))

    def toggle_upload(self):
        self.store.config['arena_upload'] = self.upload_on.get()

        def done(_):
            self.redraw()
            self.uploader.wake.set()
        self.work(self.store.save, done)

    def upload_now(self):
        self.uploader.blocked = ''
        self.uploader.wake.set()
        self.status.set('보낼 경기를 확인합니다.' if self.uploader.enabled else '자동 전송이 꺼져 있습니다.')

    def send_selected(self):
        item = self.current()
        if not item:
            return
        name = item['path'].name

        def done(results):
            self.show_upload_status()
            self.redraw()
            if not results:
                self.status.set(self.uploader.blocked or self.uploader.message or '보낼 수 없는 경기입니다.')
            else:
                self.status.set(results[0][1]['message'] or 'RTS Arena로 보냈습니다.')
        self.work(lambda: self.uploader.run_once({name}), done, key='upload:' + name)

    def open_match(self):
        item = self.current()
        link = self.upload_state(item)[2] if item else ''
        if link:
            webbrowser.open(link)

    def open_site(self):
        try:
            webbrowser.open(arena.site_url(self.store.config.get('arena_site')))
        except ValueError as error:
            messagebox.showerror('RTS Arena', str(error))

    def open_report(self, error=None):
        if self.report_window is not None and self.report_window.winfo_exists():
            self.report_window.lift()
            self.report_window.focus_set()
            return
        self.report_window = ReportWindow(self, error).window

    def open_errors(self):
        game = self.game_path.get()
        self.work(lambda: create_report(self.store.root, game), os.startfile, key='diagnostics')

    def export_report_zip(self):
        item, game = self.current(), self.game_path.get()
        replay = item['path'] if item and not item['native'] else None

        def done(path):
            self.status.set(f'저장했습니다: {path}')
            os.startfile(path.parent)
        self.work(lambda: create_report_zip(self.store.root, game, replay, logs_only=replay is None), done,
                  key='diagnostics-zip')

    # ── Settings ───────────────────────────────────────────────

    def import_replay(self):
        path = filedialog.askopenfilename(filetypes=[('KUF 리플레이', '*.kufrpl *.kufreplay')])
        if path:
            native = path.lower().endswith(native_replay.EXTENSION)
            self.import_with(lambda: native_replay.import_file(path, self.store.replays) if native else
                             self.store.import_file(path))

    def migrate(self):
        path = filedialog.askdirectory(title='이전 리플레이 폴더 선택 (원본은 그대로 둡니다)')
        if path:
            self.import_with(lambda: self.store.migrate(path))

    def import_with(self, action):
        game = self.game_path.get()

        def run():
            action()
            return self.load_items(game)

        def done(items):
            self.render(items)
            self.status.set('가져왔습니다.')
        self.work(run, done)

    def save_settings(self):
        keep = self.keep.get()
        self.work(lambda: self.store.set_keep(keep),
                  lambda _: self.status.set('저장했습니다. 다음 경기를 기록할 때부터 적용됩니다.'), key='settings')

    # ── Launcher update ────────────────────────────────────────

    def toggle_update(self):
        self.store.config['auto_update'] = self.update_on.get()
        self.work(self.store.save, lambda _: self.status.set('설정을 저장했습니다.'))

    def start_update_check(self):
        """At startup, on its own thread: a slow download never blocks the launcher."""
        executable = self_update.installed()
        if executable is None:
            return
        self.root.after(15000, lambda: self.clean_previous(executable))
        if not self.store.config.get('auto_update', True):
            return

        def check():
            try:
                self.update_file = download_latest(self.store.root, skip=self.store.config.get('update_failed'))
            except Exception as error:  # Offline or no release: keep using this version quietly.
                log_error(self.store.root, 'auto-update', error)
        threading.Thread(target=check, name='update-check', daemon=True).start()
        self.root.after(1000, self.watch_update)

    def clean_previous(self, executable, attempts=10):
        if not self_update.remove_previous(executable) and attempts:
            self.root.after(15000, lambda: self.clean_previous(executable, attempts - 1))

    def watch_update(self):
        if self.update_file is not None and not self.busy and not self.pending and not (
                self.toolbar_thread and self.toolbar_thread.is_alive()) and not (
                self.report_window is not None and self.report_window.winfo_exists()):
            if self_update.game_running():
                self.status.set(f'새 버전 {self.update_file.parent.name}을 받았습니다. 게임을 끄면 업데이트합니다.')
            else:
                path, self.update_file = self.update_file, None
                self.install_update(path)
        self.root.after(3000, self.watch_update)

    def install_update(self, path, asked=False):
        version, executable = path.parent.name, self_update.installed()

        def run():
            if self_update.game_running() or not self.uploader.scan_lock.acquire(blocking=False):
                return False
            try:
                self_update.apply(executable, path, version, self.store.root)
            except self_update.UpdateFailed as error:
                self.uploader.scan_lock.release()
                log_error(self.store.root, 'auto-update', error)
                self.store.config['update_failed'] = version  # Not tried again without a click.
                self.store.save()
                return error
            return True

        def done(result):
            self.game_button.configure(state='normal')
            if result is True:
                self.pending.clear()
                self.root.after(10, self.root.destroy)
            elif result is False:
                self.update_file = path
                self.status.set(f'새 버전 {version}을 받았습니다. 게임이나 전송이 끝나면 업데이트합니다.')
                if asked and not self.store.config.get('auto_update', True):
                    self.root.after(3000, self.watch_update)
            else:
                self.status.set(f'새 버전 {version}으로 바꾸지 못해 지금 버전을 계속 사용합니다. {result}')
        self.game_button.configure(state='disabled')
        self.work(run, done, key='update')
        self.status.set(f'새 버전 {version}으로 업데이트합니다. 런처가 곧 다시 시작됩니다.')

    def update(self):
        def run():
            try:
                return download_latest(self.store.root)
            except HTTPError as e:
                if e.code == 404:
                    raise ValueError('아직 공개된 런처 릴리스가 없습니다.') from e
                raise

        def done(path):
            if path is None:
                messagebox.showinfo('업데이트', '최신 버전을 쓰고 있습니다.')
            elif self_update.installed() is None:
                messagebox.showinfo('다운로드 완료', f'새 런처를 받았습니다.\n{path}')
            else:
                self.update_file = None
                self.install_update(path, asked=True)
        self.work(run, done, key='update-check')


class ReportWindow:
    """Write, preview and send one error report."""

    def __init__(self, launcher, error=None):
        self.launcher, self.error = launcher, error
        px = launcher.px
        self.item = launcher.current()
        window = self.window = tk.Toplevel(launcher.root, bg=theme.BG)
        window.title('에러 리포트 보내기')
        window.geometry(f'{px(720)}x{px(660)}')
        window.minsize(px(560), px(520))
        window.transient(launcher.root)
        theme.dark_title_bar(window)
        body = ttk.Frame(window, padding=px(22))
        body.pack(fill='both', expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(5, weight=1)
        ttk.Label(body, text='어떤 문제였나요?').grid(row=0, column=0, sticky='w')
        self.kind = tk.StringVar(value=next(iter(arena.KINDS.values())))
        ttk.Combobox(body, textvariable=self.kind, values=list(arena.KINDS.values()), state='readonly').grid(
            row=1, column=0, sticky='ew', pady=(px(6), px(12)))
        ttk.Label(body, text='언제, 무엇을 하다가 생겼는지 적어 주세요').grid(row=2, column=0, sticky='w')
        self.text = self.box(body, 5)
        self.text.grid(row=3, column=0, sticky='ew', pady=(px(6), px(12)))
        self.attach = tk.BooleanVar(value=False)
        self.replay = self.item['path'] if self.item and not self.item['computer'] else None
        label = f'선택한 리플레이 첨부 ({self.replay.name})' if self.replay else '리플레이 첨부 (목록에서 멀티플레이 경기를 고르면 켤 수 있습니다)'
        row = ttk.Frame(body, style='Panel.TFrame', padding=(px(12), px(9)))
        row.grid(row=4, column=0, sticky='ew', pady=(0, px(12)))
        ttk.Checkbutton(row, text=label, variable=self.attach, style='Panel.TCheckbutton',
                        state='normal' if self.replay else 'disabled').pack(anchor='w')
        self.preview = self.box(body, 8)
        self.preview.grid(row=5, column=0, sticky='nsew')
        self.show('보낼 내용: 런처·게임 버전, Windows 버전, 최근 로그, 기록 파일 목록\n'
                  'Windows 사용자 이름은 가리고 보냅니다. 로그에는 플레이어 이름이 있을 수 있습니다.\n\n'
                  '‘내용 미리 보기’를 누르면 여기에 전부 나타납니다.')
        actions = ttk.Frame(body)
        actions.grid(row=6, column=0, sticky='ew', pady=(px(14), 0))
        self.send_button = ttk.Button(actions, text='보내기', style='Accent.TButton', command=self.send)
        self.send_button.pack(side='right')
        ttk.Button(actions, text='닫기', command=window.destroy).pack(side='right', padx=px(8))
        ttk.Button(actions, text='내용 미리 보기', command=self.show_preview).pack(side='left')
        window.bind('<Escape>', lambda _: window.destroy())
        self.text.focus_set()

    def box(self, parent, height):
        box = ScrolledText(parent, height=height, wrap='word', bg=theme.FIELD, fg=theme.TEXT, relief='flat',
                           insertbackground=theme.TEXT, selectbackground=theme.SELECT, font=(theme.FONT, 10),
                           padx=self.launcher.px(10), pady=self.launcher.px(8), highlightthickness=1,
                           highlightbackground=theme.LINE, highlightcolor=theme.GOLD)
        box.vbar.configure(bg=theme.LINE, troughcolor=theme.FIELD, activebackground=theme.HOVER, relief='flat',
                           borderwidth=0, highlightthickness=0)
        return box

    def show(self, text):
        self.preview.configure(state='normal')
        self.preview.delete('1.0', 'end')
        self.preview.insert('1.0', text)
        self.preview.configure(state='disabled')

    def builder(self):
        launcher = self.launcher
        kind = next(key for key, title in arena.KINDS.items() if title == self.kind.get())
        options = dict(game=launcher.game_path.get(), kind=kind, description=self.text.get('1.0', 'end'),
                       error=self.error, replay=self.replay if self.attach.get() else None)
        return lambda: arena.build_report(launcher.store.root, **options)

    def show_preview(self):
        build = self.builder()

        def done(text):
            if self.window.winfo_exists():
                self.show(text)
        self.launcher.work(lambda: arena.preview_text(build()), done, key='report-preview')

    def send(self):
        build, launcher = self.builder(), self.launcher
        self.send_button.configure(state='disabled', text='보내는 중')

        def run():
            report = build()
            try:
                return arena.send_report(report, launcher.store.config.get('arena_site')), None, None
            except (arena.ArenaError, ValueError) as error:
                log_error(launcher.store.root, 'arena-report', error)
                return None, error, arena.save_report(report, launcher.store.root)

        def done(result):
            sent, error, saved = result
            launcher.status.set(f"에러 리포트를 보냈습니다. 번호 {sent['id']}" if sent else '에러 리포트를 보내지 못했습니다.')
            if not self.window.winfo_exists():
                return
            if sent:
                self.show(f"보냈습니다. 고맙습니다.\n\n리포트 번호: {sent['id']}" +
                          (f"\n확인 링크(3일 동안 열림): {sent['share']}" if sent['share'] else ''))
                self.send_button.configure(text='보냈습니다')
            else:
                self.show(f'{error}\n\n리포트를 파일로 저장했습니다:\n{saved}')
                self.send_button.configure(state='normal', text='다시 보내기')
        launcher.work(run, done, key='report-send')


def main():
    theme.enable_dpi_awareness()
    root = tk.Tk()
    launcher = Launcher(root)
    root.update()
    if self_update.report_ready(launcher.store.root, sys.argv[1:]):
        launcher.status.set(f'런처를 {VERSION} 버전으로 업데이트했습니다.')
    root.mainloop()


if __name__ == '__main__':
    main()
