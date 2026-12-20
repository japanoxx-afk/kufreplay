import os
import queue
import threading
from datetime import datetime
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path
from urllib.error import HTTPError
from replay_store import Store
from updater import VERSION, download_latest
from engine import ADAPTER, launch_engine, collect_completed, process_alive, replay_time
from diagnostics import create_report, create_report_zip, log_error
from build_order import load_build_order

DEFAULT_GAME = Path(r'C:\Program Files (x86)\Steam\steamapps\common\Kingdom Under Fire War of Heroes\KingdomUnderFire.exe')

class Launcher:
    def __init__(self, root):
        self.root = root
        self.store = Store()
        self.events = queue.Queue()
        self.busy = False
        self.pending = []
        self.work_key = None
        self.rows = {}
        self.shortcut_window = None
        root.title(f'KUF 리플레이 런처 {VERSION}')
        root.geometry('1120x620')
        root.minsize(840, 560)
        outer = ttk.Frame(root, padding=18)
        outer.pack(fill='both', expand=True)
        ttk.Label(outer, text='KINGDOM UNDER FIRE · REPLAY', font=('Segoe UI', 18, 'bold')).pack(anchor='w')
        ttk.Label(outer, text='싱글·멀티 자동 기록 · 관전자 자동 재생(실험용) · 멀티 실전 검증 중', foreground='#b45309').pack(anchor='w', pady=(6, 14))
        game = ttk.Frame(outer)
        game.pack(fill='x')
        self.game_path = tk.StringVar(value=self.store.config.get('game_path', str(DEFAULT_GAME)))
        ttk.Entry(game, textvariable=self.game_path).pack(side='left', fill='x', expand=True)
        ttk.Button(game, text='게임 경로', command=self.pick_game).pack(side='left', padx=5)
        ttk.Label(outer, text='Steam 실행 + 싱글·멀티 자동 기록 · 실행 중인 게임은 먼저 닫으세요 · 계정 안내창은 ‘아니요’').pack(anchor='w', pady=(8,0))
        controls = ttk.Frame(outer)
        controls.pack(fill='x', pady=14)
        for title, fn in [('폴더 열기', self.open_folder), ('리플레이 가져오기', self.import_replay), ('기존 폴더 이전', self.migrate), ('새로고침', self.refresh), ('런처 업데이트', self.update)]:
            ttk.Button(controls, text=title, command=fn).pack(side='left', padx=(0, 6))
        reports = ttk.Frame(outer)
        reports.pack(fill='x', pady=(0, 10))
        ttk.Button(reports, text='에러리포트 저장 (ZIP)', command=self.export_report_zip).pack(side='left')
        ttk.Button(reports, text='에러코드 폴더 열기', command=self.open_errors).pack(side='left', padx=6)
        ttk.Label(reports, text='선택 리플레이와 최근 원본 기록·진단 로그를 ZIP으로 저장').pack(side='left', padx=6)
        settings = ttk.Frame(outer)
        settings.pack(fill='x', pady=(0, 10))
        ttk.Label(settings, text='최근 자동 기록 보관 개수').pack(side='left')
        self.keep = tk.StringVar(value=str(self.store.config['keep']))
        ttk.Spinbox(settings, from_=1, to=10000, width=6, textvariable=self.keep).pack(side='left', padx=8)
        ttk.Button(settings, text='설정 저장', command=self.save_settings).pack(side='left')
        ttk.Label(settings, text='영구저장 경기는 자동 삭제에서 제외').pack(side='left', padx=16)
        frame = ttk.Frame(outer)
        frame.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(frame, columns=('date', 'map', 'players', 'duration', 'pin', 'compat'), show='headings', selectmode='browse')
        for col, label, width in [('date','기록 시각',165), ('map','지도',190), ('players','플레이어',245), ('duration','길이',65), ('pin','영구저장',65), ('compat','재생 상태',270)]:
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width)
        self.tree.pack(side='left', fill='both', expand=True)
        scroll = ttk.Scrollbar(frame, orient='vertical', command=self.tree.yview)
        scroll.pack(side='right', fill='y')
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind('<Double-1>', lambda _: self.play())
        self.build_menu = tk.Menu(root, tearoff=False)
        self.build_menu.add_command(label='빌드오더 보기', command=self.show_build_order)
        self.tree.bind('<Button-3>', self.build_context_menu)
        actions = ttk.Frame(outer)
        actions.pack(fill='x', pady=10)
        ttk.Button(actions, text='선택 리플레이 재생', command=self.play).pack(side='left')
        ttk.Button(actions, text='빌드오더 보기', command=self.show_build_order).pack(side='left', padx=(8, 0))
        ttk.Button(actions, text='영구저장 / 해제', command=self.toggle_pin).pack(side='left', padx=8)
        ttk.Button(actions, text='단축키 매뉴얼', command=self.show_shortcuts).pack(side='left', padx=(0, 8))
        self.game_button = ttk.Button(actions, text='게임 실행 (Steam)', command=self.start_game)
        self.game_button.pack(side='right')
        self.status = tk.StringVar(value=f'저장 폴더: {self.store.replays}')
        ttk.Label(outer, textvariable=self.status, wraplength=930).pack(anchor='w')
        self.work(self.store.listing, self.render)
        root.after(100, self.poll)
        root.after(2000, self.collect)

    def build_context_menu(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        self.tree.focus(row)
        try:
            self.build_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.build_menu.grab_release()

    def show_build_order(self):
        item = self.selected()
        if not item:
            return
        path = item[0]
        self.work(lambda: load_build_order(path),
                  lambda report: self.build_order_window(path, report), key='build-order:'+str(path))

    def build_order_window(self, path, report):
        from build_order_view import show_window
        return show_window(self.root, path, report, Path(self.game_path.get()) if hasattr(self, "game_path") else DEFAULT_GAME)

    def show_shortcuts(self):
        if self.shortcut_window is not None and self.shortcut_window.winfo_exists():
            self.shortcut_window.deiconify()
            self.shortcut_window.lift()
            self.shortcut_window.focus_set()
            return
        window = tk.Toplevel(self.root)
        self.shortcut_window = window
        window.title('리플레이 단축키 매뉴얼')
        window.transient(self.root)
        window.resizable(False, False)
        body = ttk.Frame(window, padding=20)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='리플레이 단축키', font=('Segoe UI', 15, 'bold')).grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 12))
        shortcuts = [
            ('1 / 2 / 4', '재생 속도: 1배속 / 2배속 / 4배속'),
            ('I', '자원현황판 표시 / 숨기기'),
            ('U', '오른쪽 HUD·영웅 현황·업그레이드 알림 표시 / 숨기기'),
            ('H', '영웅 초상화·체력·마나 현황 표시 / 숨기기'),
            ('T', '배속·경과시간·전체시간 표시 / 숨기기'),
            ('Ctrl + C', '선택한 유닛을 화면 중앙으로 추적 / 추적 해제'),
            ('Esc', '리플레이 종료 확인: 예 = 종료, 아니요 = 계속 재생'),
            ('마우스 클릭', '유닛·건물 선택 및 정보 확인'),
            ('미니맵 클릭', '해당 지도 위치로 카메라 이동'),
        ]
        for row, (key, description) in enumerate(shortcuts, start=1):
            ttk.Label(body, text=key, font=('Segoe UI', 10, 'bold')).grid(row=row, column=0, sticky='w', padx=(0, 22), pady=6)
            ttk.Label(body, text=description).grid(row=row, column=1, sticky='w', pady=6)
        ttk.Separator(body).grid(row=10, column=0, columnspan=2, sticky='ew', pady=12)
        ttk.Label(body, text='게임 창에 포커스를 둔 상태에서 사용하세요.\nCtrl+C는 유닛 선택 후 사용하며, 지도 끝에서는 카메라 이동 범위가 제한됩니다.\nU로 HUD를 숨기면 시간·영웅·업그레이드 알림도 숨겨집니다. O키는 리플레이에서 비활성화됩니다.', wraplength=570).grid(row=11, column=0, columnspan=2, sticky='w')
        ttk.Button(body, text='닫기', command=window.destroy).grid(row=12, column=0, columnspan=2, sticky='e', pady=(16, 0))
        window.bind('<Escape>', lambda event: window.destroy())

    def collect(self):
        inbox = self.store.root/'CaptureInbox'
        needs_collection = any(inbox.glob('*.partial.complete'))
        if not needs_collection and not self.busy:
            for capture in inbox.glob('*.partial'):
                pid = capture.name.split('_', 1)[0]
                if pid.isdecimal() and not process_alive(int(pid)):
                    needs_collection = True
                    break
        if not self.busy and not self.pending and needs_collection:
            game_path = self.game_path.get()
            def run():
                completed, errors=collect_completed(game_path,self.store)
                return self.store.listing(), completed, errors
            def done(result):
                items, completed, errors=result
                for error in errors: log_error(self.store.root,'capture-validation',error)
                self.render(items)
                self.status.set(f'{len(completed)}개 자동 저장' if not errors else '기록 검증 실패: '+ '; '.join(errors))
            self.work(run,done,key='collect',background=True)
        self.root.after(2000,self.collect)

    def work(self, fn, done, key=None, background=False):
        if self.busy:
            if background:
                return
            if key and (key == self.work_key or any(job[2] == key for job in self.pending)):
                return
            self.pending.append((fn, done, key))
            self.status.set('요청을 대기열에 넣었습니다. 현재 작업이 끝나면 자동으로 처리합니다.')
            return
        self.busy = True
        self.work_key = key
        self.status.set('작업 중… 검증 / 디스크 작업을 별도 스레드에서 처리합니다.')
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
            self.status.set(f'저장 폴더: {self.store.replays}')
            if error:
                log_error(self.store.root,'launcher-task',error)
                if str(error).startswith('GB01:'):
                    game=self.game_path.get()
                    if messagebox.askyesno('GB01 · 게임 버전 확인', str(error) +
                            '\n\n에러리포트 ZIP을 저장할까요? 게임 버전과 로그가 포함되며 자동 전송되지 않습니다.'):
                        self.work(lambda: create_report_zip(self.store.root, game, logs_only=True),
                                  self.report_saved, key='diagnostics-zip')
                else:
                    messagebox.showerror('작업 실패', str(error))
            else:
                done(result)
            if self.pending:
                fn, callback, key = self.pending.pop(0)
                self.work(fn, callback, key=key)
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def render(self, items):
        chosen = self.tree.selection()
        selected_path = self.rows.get(chosen[0], (None,))[0] if chosen else None
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        for p, m, pin in items:
            time_text = replay_time(m)
            compat='싱글 자동 재생 · 실험용' if m['adapter_id']==ADAPTER else '호환 어댑터 없음'
            if m['adapter_id']==ADAPTER and m.get('recording_mode')=='multiplayer':
                compat='멀티 자동 재생 · 실험용' if m.get('multiplayer_supported') else '멀티 기록 · 초기화 데이터 없음'
            if m.get('recovery'): compat='종료 누락 복구 · 마지막 배치 제외 · '+compat
            date_text=datetime.fromisoformat(m['recorded_at']).astimezone().strftime('%Y-%m-%d %H:%M:%S')
            row = self.tree.insert('', 'end', values=(date_text, m['map_id'], m.get('_player_names_display','이름 정보 없음'), time_text, '★' if pin else '', compat))
            self.rows[row] = (p, m, pin)
            if p == selected_path:
                self.tree.selection_set(row)
        self.status.set(f'{len(items)}개 · {self.store.replays}')

    def refresh(self):
        self.work(self.store.listing, self.render, key='refresh')

    def selected(self):
        chosen = self.tree.selection()
        if not chosen:
            messagebox.showinfo('리플레이 선택', '리플레이를 선택하세요.')
            return None
        return self.rows.get(chosen[0])

    def play(self):
        item = self.selected()
        if item:
            p,m,_=item
            game=self.game_path.get()
            def run():
                return launch_engine(game,self.store,mode='steam-play',replay=p)
            def done(pid):
                self.status.set(f"자동 경기 로딩 · PID {pid} · {m['map_id']} · 메뉴/지도 선택 없이 시작합니다.")
            self.work(run,done,key='launch')

    def toggle_pin(self):
        item = self.selected()
        if item:
            p, _, pin = item
            def run():
                self.store.pin(p.name, not pin)
                return self.store.listing()
            self.work(run, self.render)

    def open_folder(self):
        os.startfile(self.store.replays)

    def open_errors(self):
        def done(folder):
            os.startfile(folder)
            self.status.set(f'제보용 로그 폴더: {folder}')
        game=self.game_path.get()
        self.work(lambda:create_report(self.store.root,game),done,key='diagnostics')

    def export_report_zip(self):
        chosen=self.tree.selection()
        item=self.rows.get(chosen[0]) if chosen else None
        replay=item[0] if item else None
        game=self.game_path.get()
        self.work(lambda:create_report_zip(self.store.root,game,replay),self.report_saved,key='diagnostics-zip')

    def report_saved(self, path):
        self.status.set(f'에러리포트 ZIP 생성 완료: {path}')
        os.startfile(path.parent)
        messagebox.showinfo('에러리포트 ZIP 생성 완료',f'{path.name}\n\n열린 폴더의 이 ZIP 파일을 제보해 주세요.')

    def import_replay(self):
        path = filedialog.askopenfilename(filetypes=[('KUF 리플레이', '*.kufreplay')])
        if path:
            def run():
                self.store.import_file(path)
                return self.store.listing()
            self.work(run, self.render)

    def migrate(self):
        path = filedialog.askdirectory(title='이전 리플레이 폴더 선택 (원본 유지, 복사만 수행)')
        if path:
            def run():
                self.store.migrate(path)
                return self.store.listing()
            self.work(run, self.render)

    def save_settings(self):
        keep = self.keep.get()
        def done(_):
            messagebox.showinfo('저장 완료', '보관 개수를 저장했습니다. 정리는 다음 기록/가져오기 때 적용됩니다.')
        self.work(lambda:self.store.set_keep(keep), done, key='settings')

    def pick_game(self):
        path = filedialog.askopenfilename(filetypes=[('게임 실행 파일', '*.exe')])
        if path:
            self.game_path.set(path)
            def save():
                self.store.config['game_path'] = path
                self.store.save()
            self.work(save, lambda _:None, key='game-path')

    def start_game(self):
        path=Path(self.game_path.get())
        self.work(lambda:launch_engine(path,self.store,mode='steam-record'), lambda pid:self.status.set(f'Steam 기록 엔진 연결 완료 · PID {pid} · 싱글·멀티 경기 종료 시 자동 저장'), key='launch')

    def update(self):
        def run():
            try:
                return download_latest(self.store.root)
            except HTTPError as e:
                if e.code == 404:
                    raise ValueError('공개된 정식 릴리스가 아직 없습니다. 릴리스 게시 후 이 버튼으로 새 런처를 받을 수 있습니다.') from e
                raise
        def done(path):
            if path is None:
                messagebox.showinfo('업데이트', '현재 런처가 최신 버전입니다.')
            else:
                messagebox.showinfo('다운로드 완료', f'SHA256 검사 완료. 새 런처 위치:\n{path}\n\n현재 런처를 닫고 새 파일을 실행하세요. 저장 폴더는 유지됩니다.')
                os.startfile(path.parent)
        self.work(run, done)

if __name__ == '__main__':
    root = tk.Tk()
    Launcher(root)
    root.mainloop()
