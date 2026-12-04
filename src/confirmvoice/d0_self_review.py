"""D0 self-review UI: the person compares text; no LLM or grading is called."""
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from tkinter import messagebox

from .d0_gui import ASSETS, DATA
from .d0_live import EXPECTED_REGION, _env_value, _latest_success
from .d0_speech import MockSpeechAdapter
from .d0_sr_store import SelfReviewStore
from .d0_usage import (PolicyWavAdapter, PolicyMicAdapter, MAX_SINGLE_SECONDS,
                       REFERENCE_RATE_YEN_PER_HOUR)
from .d1_mic import D1MicrophoneRouter
from .d12_audio import SegmentPlayback


class SelfReviewApp:
    def __init__(self, root, *, data_dir=DATA, azure_adapter=None, saved_result=None,
                 mic_adapter=None, playback=None):
        self.root = root
        self.root.title("ConfirmVoice D1.2 本人確認")
        self.store = SelfReviewStore(Path(data_dir) / "confirmvoice-d0.sqlite3")
        self.playback = playback or SegmentPlayback()
        self._audio_review_id = None
        self._audio_path = None
        self._moving_slider = False
        self.mock = MockSpeechAdapter(ASSETS / "d0_correction.json")
        self.azure_adapter = azure_adapter
        self.mic_adapter = mic_adapter
        self.mic_state = "idle"
        self.mic_timer = None
        self.closing = False
        self.saved_result = saved_result
        self.review_id = None
        self.busy = False
        self.messages = queue.Queue()
        self.history_ids = []
        self._build()
        self._refresh_history()
        if saved_result is not None:
            self.load_saved()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.poll_timer = self.root.after(100, self._poll)
        self.root.bind("<Destroy>", self._on_destroy, add="+")

    def _on_destroy(self, event):
        if event.widget is self.root and self.poll_timer is not None:
            try:
                self.root.after_cancel(self.poll_timer)
            except tk.TclError:
                pass
            self.poll_timer = None

    @staticmethod
    def _put(widget, value):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value)
        widget.configure(state="disabled")

    def _build(self):
        main = ttk.Frame(self.root, padding=14)
        main.pack(fill="both", expand=True)
        ttk.Label(main, text="ConfirmVoice D1.2 本人確認", font=("Yu Gothic UI", 19, "bold")).pack(anchor="w")
        ttk.Label(main, text="AIは理解の正誤を判定しません。本人が自分の理解と音声認識結果を見比べます。",
                  wraplength=780).pack(anchor="w", pady=4)
        top = ttk.Frame(main)
        top.pack(fill="x", pady=5)
        ttk.Button(top, text="保存済みAzure結果を利用", command=self.load_saved).pack(side="left")
        ttk.Button(top, text="付属WAVを模擬認識", command=self.run_mock).pack(side="left", padx=4)
        self.azure_button = ttk.Button(top, text="付属WAVをAzureで認識（実通信）", command=self.run_azure)
        self.azure_button.pack(side="left")
        mic_row = ttk.Frame(main)
        mic_row.pack(anchor="w", pady=3)
        self.consent = tk.BooleanVar(value=False)
        ttk.Checkbutton(mic_row, text="録音対象者にAzure送信を通知し、同意を得た", variable=self.consent).pack(side="left")
        ttk.Label(mic_row, text="上限秒数（最大300）：").pack(side="left", padx=(8, 2))
        self.mic_seconds = tk.IntVar(value=15)
        ttk.Spinbox(mic_row, from_=1, to=MAX_SINGLE_SECONDS, width=5,
                    textvariable=self.mic_seconds).pack(side="left")
        self.mic_start = ttk.Button(mic_row, text="マイク認識開始", command=self.start_mic)
        self.mic_start.pack(side="left", padx=(8, 3))
        self.mic_stop = ttk.Button(mic_row, text="認識停止", command=self.stop_mic)
        self.mic_stop.pack(side="left")
        self.mic_state_text = tk.StringVar(value="マイク待機中。開始するとAzureへ音声を送信します。")
        ttk.Label(main, textvariable=self.mic_state_text, foreground="#8a3333").pack(anchor="w")
        self.save_audio = tk.BooleanVar(value=False)
        ttk.Checkbutton(main, text="元音声を保存する（初期設定は保存しない。個人情報に注意）",
                        variable=self.save_audio).pack(anchor="w", pady=(3, 0))
        ttk.Label(main, text=f"保存先：{self.store.audio.root}", wraplength=850).pack(anchor="w")
        audio_row = ttk.Frame(main)
        audio_row.pack(anchor="w", pady=3)
        self.play_button = ttk.Button(audio_row, text="保存した元音声を再生", command=self.play_audio)
        self.play_button.pack(side="left")
        self.pause_button = ttk.Button(audio_row, text="一時停止", command=self.pause_audio)
        self.pause_button.pack(side="left", padx=4)
        self.resume_button = ttk.Button(audio_row, text="再開", command=self.resume_audio)
        self.resume_button.pack(side="left", padx=4)
        ttk.Button(audio_row, text="再生停止", command=self.stop_audio).pack(side="left", padx=4)
        self.delete_button = ttk.Button(audio_row, text="選択中のセッションを削除", command=self.delete_current)
        self.delete_button.pack(side="left", padx=4)
        playback_row = ttk.Frame(main)
        playback_row.pack(fill="x", pady=3)
        ttk.Label(playback_row, text="再生位置").pack(side="left")
        self.audio_position = tk.DoubleVar(value=0)
        self.audio_slider = ttk.Scale(playback_row, from_=0, to=1, variable=self.audio_position,
                                      command=self._seek_audio)
        self.audio_slider.pack(side="left", fill="x", expand=True, padx=5)
        self.audio_time = tk.StringVar(value="00:00 / 00:00")
        ttk.Label(playback_row, textvariable=self.audio_time, width=16).pack(side="left")
        selection_row = ttk.Frame(main)
        selection_row.pack(anchor="w", pady=3)
        self.start_button = ttk.Button(selection_row, text="ここを開始位置に設定", command=self.set_audio_start)
        self.start_button.pack(side="left")
        self.end_button = ttk.Button(selection_row, text="ここを終了位置に設定", command=self.set_audio_end)
        self.end_button.pack(side="left", padx=4)
        self.section_button = ttk.Button(selection_row, text="区間を再生", command=self.play_section)
        self.section_button.pack(side="left", padx=4)
        self.audio_loop = tk.BooleanVar(value=False)
        self.loop_button = ttk.Checkbutton(selection_row, text="区間を繰り返す", variable=self.audio_loop,
                                           command=self._change_audio_loop)
        self.loop_button.pack(side="left", padx=4)
        self.audio_speed = tk.StringVar(value="1.00")
        ttk.Label(selection_row, text="速度").pack(side="left", padx=(8, 2))
        self.speed_box = ttk.Combobox(selection_row, state="readonly", width=5,
                                      values=("0.75", "1.00", "1.25"), textvariable=self.audio_speed)
        self.speed_box.pack(side="left")
        self.speed_box.bind("<<ComboboxSelected>>", self._change_audio_speed)
        self.audio_selection = tk.StringVar(value="選択区間：00:00 ～ 00:00")
        ttk.Label(main, textvariable=self.audio_selection).pack(anchor="w")
        self.audio_status = tk.StringVar(value="音声保存は任意です。")
        ttk.Label(main, textvariable=self.audio_status, wraplength=840).pack(anchor="w")
        self._refresh_mic_buttons()
        self._refresh_audio()
        self.budget = tk.StringVar()
        ttk.Label(main, textvariable=self.budget).pack(anchor="w")
        self._refresh_budget()
        history_row = ttk.Frame(main)
        history_row.pack(fill="x", pady=(4, 7))
        ttk.Label(history_row, text="保存済み履歴：").pack(side="left")
        self.history = ttk.Combobox(history_row, state="readonly", width=58)
        self.history.pack(side="left")
        ttk.Button(history_row, text="選んだ履歴を開く", command=self.open_history).pack(side="left", padx=4)
        self.status = tk.StringVar(value="音声認識または保存済み履歴を選んでください。")
        ttk.Label(main, textvariable=self.status, wraplength=780, foreground="#27516f").pack(anchor="w", pady=5)
        ttk.Label(main, text="文字起こしは音声認識による参考情報です。実際の発言と異なる場合があります。",
                  foreground="#8a3333", wraplength=780).pack(anchor="w")
        self.body = ttk.Frame(main)
        self.body.pack(fill="both", expand=True, pady=(12, 0))
        self.choose = ttk.Frame(self.body)
        ttk.Label(self.choose, text="音声の文字起こしが完了しました。次に行う操作を選んでください。",
                  font=("Yu Gothic UI", 12, "bold"), wraplength=760).pack(anchor="w", pady=10)
        ttk.Button(self.choose, text="自分が理解した内容を入力する", command=self.open_input).pack(anchor="w", pady=5)
        ttk.Button(self.choose, text="文字起こしを直接確認する", command=self.open_direct).pack(anchor="w", pady=5)

        self.input_view = ttk.Frame(self.body)
        ttk.Label(self.input_view, text="自分が理解した内容（自由記述）",
                  font=("Yu Gothic UI", 12, "bold")).pack(anchor="w")
        self.answer = tk.Text(self.input_view, height=5, wrap="word", font=("Yu Gothic UI", 12))
        self.answer.pack(fill="both", expand=True, pady=5)
        input_buttons = ttk.Frame(self.input_view)
        input_buttons.pack(anchor="w")
        ttk.Button(input_buttons, text="入力内容を保存する", command=self.save_input).pack(side="left")
        ttk.Button(input_buttons, text="文字起こしと見比べる", command=self.open_compare).pack(side="left", padx=4)
        ttk.Button(input_buttons, text="文字起こしを直接確認する", command=self.open_direct).pack(side="left")
        ttk.Button(input_buttons, text="戻る", command=lambda: self._show(self.choose)).pack(side="left", padx=4)
        self.note_history = tk.Text(self.input_view, height=3, wrap="word")
        self.note_history.pack(fill="x", pady=(10, 0))
        self.note_history.configure(state="disabled")

        self.compare_view = ttk.Frame(self.body)
        ttk.Label(self.compare_view, text="文字起こしと自分の理解を見比べましょう",
                  font=("Yu Gothic UI", 12, "bold")).pack(anchor="w")
        pair = ttk.Frame(self.compare_view)
        pair.pack(fill="both", expand=True, pady=7)
        pair.columnconfigure(0, weight=1, uniform="comparison")
        pair.columnconfigure(1, weight=1, uniform="comparison")
        pair.rowconfigure(0, weight=1)
        left = ttk.Frame(pair)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        right = ttk.Frame(pair)
        right.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
        ttk.Label(left, text="自分が理解した内容").pack(anchor="w")
        self.compare_answer = tk.Text(left, wrap="word", font=("Yu Gothic UI", 12), width=38, height=9)
        self.compare_answer.pack(fill="both", expand=True)
        self.compare_answer.configure(state="disabled")
        self.compare_source = tk.StringVar()
        ttk.Label(right, textvariable=self.compare_source, wraplength=370).pack(anchor="w")
        self.compare_transcript = tk.Text(right, wrap="word", font=("Yu Gothic UI", 12), width=38, height=9)
        self.compare_transcript.pack(fill="both", expand=True)
        self.compare_transcript.configure(state="disabled")
        compare_buttons = ttk.Frame(self.compare_view)
        compare_buttons.pack(anchor="w")
        ttk.Button(compare_buttons, text="確認した", command=self.confirm).pack(side="left")
        ttk.Button(compare_buttons, text="理解内容を修正する", command=self.open_input).pack(side="left", padx=4)
        ttk.Button(compare_buttons, text="元の文字起こしに戻る", command=self.open_direct).pack(side="left")

        self.direct_view = ttk.Frame(self.body)
        self.direct_source = tk.StringVar()
        ttk.Label(self.direct_view, textvariable=self.direct_source,
                  font=("Yu Gothic UI", 12, "bold"), wraplength=760).pack(anchor="w")
        self.direct_transcript = tk.Text(self.direct_view, wrap="word", font=("Yu Gothic UI", 12), height=9)
        self.direct_transcript.pack(fill="both", expand=True, pady=7)
        self.direct_transcript.configure(state="disabled")
        direct_buttons = ttk.Frame(self.direct_view)
        direct_buttons.pack(anchor="w")
        ttk.Button(direct_buttons, text="理解した内容を入力する", command=self.open_input).pack(side="left")
        ttk.Button(direct_buttons, text="戻る", command=lambda: self._show(self.choose)).pack(side="left", padx=4)

    def _show(self, view):
        for frame in (self.choose, self.input_view, self.compare_view, self.direct_view):
            frame.pack_forget()
        view.pack(fill="both", expand=True)

    def _refresh_budget(self):
        adapter = self.azure_adapter
        if adapter is None:
            self.azure_button.state(["disabled"])
            self.budget.set("Azure WAV実通信：認証設定なし。模擬・保存済み結果は利用できます。")
        else:
            if hasattr(adapter, "summary"):
                s = adapter.summary
                self.azure_button.state(["disabled"] if self.busy or self.mic_state != "idle" or
                                        s["allowed_remaining_seconds"] < 6.24 else ["!disabled"])
                detail = (f"Portal確認額{s['cost']['current_month_yen']:.2f}円、契約単価"
                          f"{s['cost']['rate_yen_per_hour']:.2f}円/時、予算通知{s['cost']['budget_alert']}。"
                          if s["cost_verified"] else
                          f"参考単価{REFERENCE_RATE_YEN_PER_HOUR:.3f}円/時で見積り。契約単価・請求額は未確認。")
                self.budget.set(f"Azure音声利用：{s['total_seconds']:.2f}秒 / {s['monthly_cap_seconds']}秒・"
                                f"今月新規{s['monthly_new_calls']}件。2倍見積り{s['estimated_yen']:.2f}円"
                                f"（目標2,400円）。{detail}")
            else:
                self.azure_button.state(["disabled"] if self.busy or adapter.remaining <= 0 else ["!disabled"])
                self.budget.set(f"Azure WAV実通信：累計 {adapter.used}/{adapter.limit} 回（付属WAV専用）")

    def _refresh_history(self):
        rows = self.store.reviews()
        self.history_ids = [x["review_id"] for x in rows]
        self.history["values"] = [f"{x['created_at'][:19]}  {x['source_label']}" for x in rows]

    def load_recognition(self, recognition, source_label, *, audio_source_path=None):
        self.playback.stop()
        facts = (self.mock.manifest["facts"] if recognition.text == self.mock.manifest["text"] else ())
        self.review_id = self.store.new_review(recognition, source_label, facts=facts)
        audio_error = None
        if audio_source_path is not None:
            try:
                self.store.attach_wav_audio(self.review_id, audio_source_path)
            except Exception as exc:
                audio_error = type(exc).__name__
        self.answer.delete("1.0", "end")
        self._refresh_history()
        self._refresh_notes()
        self.status.set("音声の文字起こしが完了しました。次に行う操作を選んでください。"
                        + (f" 元音声の保存は失敗しました（{audio_error}）。" if audio_error else ""))
        self._show(self.choose)
        self._refresh_audio()
        if audio_error:
            self.audio_status.set(f"元音声の保存に失敗しました（{audio_error}）。文字起こしは保存済みです。")

    def load_saved(self):
        if self.saved_result is not None and not self.busy and self.mic_state == "idle":
            existing = self.store.find_saved_azure_review(self.saved_result)
            if existing is not None:
                self._open_review(existing)
            else:
                self.load_recognition(self.saved_result, "保存済みAzure実認識（予備）")

    def run_mock(self):
        if not self.busy and self.mic_state == "idle":
            result = self.mock.recognize_wav(ASSETS / "d0_correction.wav")
            self.load_recognition(result, "模擬認識（固定テキスト・Azure送信なし）",
                                  audio_source_path=ASSETS / "d0_correction.wav" if self.save_audio.get() else None)

    def run_azure(self):
        if self.busy or self.mic_state != "idle" or self.azure_adapter is None:
            return
        if not hasattr(self.azure_adapter, "summary") and self.azure_adapter.remaining <= 0:
            return
        self.busy = True
        self.review_id = None
        self._show(self.choose)
        self.status.set("Azure WAV実通信中です。新しい認識結果を待っています。")
        self._refresh_budget()
        save_audio = self.save_audio.get()

        def worker():
            try:
                result = self.azure_adapter.recognize_wav(ASSETS / "d0_correction.wav", approved=True)
                self.messages.put(("azure_done", (result, save_audio)))
            except Exception as exc:
                self.messages.put(("azure_error", getattr(exc, "code", type(exc).__name__)))
        threading.Thread(target=worker, daemon=True).start()

    def _refresh_mic_buttons(self):
        allowed = (self.mic_state == "idle" and not self.busy and self.mic_adapter is not None
                   and (not hasattr(self.azure_adapter, "summary") or
                        self.azure_adapter.summary["allowed_remaining_seconds"] >= 1))
        self.mic_start.state(["!disabled"] if allowed else ["disabled"])
        self.mic_stop.state(["!disabled"] if self.mic_state == "recording" else ["disabled"])

    def start_mic(self):
        if self.mic_state != "idle" or self.busy:
            return
        if not self.consent.get():
            self.mic_state_text.set("録音対象者への通知・同意が必要です。送信していません。")
            return
        if self.mic_adapter is None:
            self.mic_state_text.set("マイクまたはAzure認証設定を利用できません。")
            return
        try:
            seconds = self.mic_seconds.get()
        except tk.TclError:
            self.mic_state_text.set("1～300秒の上限を指定してください。")
            return
        if not 1 <= seconds <= MAX_SINGLE_SECONDS:
            self.mic_state_text.set("1回の上限は5分です。")
            return
        self.mic_state = "starting"
        self.review_id = None
        self._show(self.choose)
        self.mic_state_text.set("マイク開始処理中。Azureへの送信を開始します。")
        self._refresh_mic_buttons()
        self._refresh_budget()
        save_audio = self.save_audio.get()

        def worker():
            try:
                options = {"consent": True, "approved": True, "max_seconds": seconds}
                if getattr(self.mic_adapter, "supports_audio_storage", False):
                    options["save_audio"] = save_audio
                self.mic_adapter.start(**options)
                self.messages.put(("mic_started", seconds))
            except Exception as exc:
                self.messages.put(("mic_start_error", getattr(exc, "code", type(exc).__name__)))
        threading.Thread(target=worker, daemon=True).start()

    def stop_mic(self):
        if self.mic_state != "recording":
            return
        if self.mic_timer is not None:
            self.root.after_cancel(self.mic_timer)
            self.mic_timer = None
        self.mic_state = "stopping"
        self.mic_state_text.set("停止処理中。Azure SDKの停止完了を待っています。")
        self._refresh_mic_buttons()

        def worker():
            try:
                self.messages.put(("mic_done", self.mic_adapter.stop()))
            except Exception as exc:
                self.messages.put(("mic_stop_error", getattr(exc, "code", type(exc).__name__)))
        threading.Thread(target=worker, daemon=True).start()

    def _mic_timeout(self):
        self.mic_timer = None
        if self.mic_state == "recording":
            self.stop_mic()

    def on_close(self):
        if self.mic_state == "idle":
            self.playback.stop()
            self.root.destroy()
        else:
            self.closing = True
            if self.mic_state == "recording":
                self.stop_mic()

    def _poll(self):
        self.poll_timer = None
        try:
            while True:
                kind, value = self.messages.get_nowait()
                self.busy = False
                if kind == "azure_done":
                    result, save_audio = value
                    self.saved_result = result
                    self.load_recognition(result, "今回のAzure WAV実認識",
                                          audio_source_path=ASSETS / "d0_correction.wav" if save_audio else None)
                elif kind == "azure_error":
                    self.status.set(f"Azure WAV実通信に失敗しました（{value}）。保存済み結果を予備として利用できます。")
                elif kind == "mic_started":
                    self.mic_state = "recording"
                    self.mic_state_text.set(f"マイク認識中・Azureへ送信中（上限{value}秒）。認識停止で終了します。")
                    self._refresh_mic_buttons()
                    if self.closing:
                        self.stop_mic()
                    else:
                        self.mic_timer = self.root.after(value * 1000, self._mic_timeout)
                elif kind == "mic_start_error":
                    active = bool(getattr(self.mic_adapter, "active", False))
                    self.mic_state = "recording" if active else "idle"
                    self.mic_state_text.set(f"開始失敗（{value}）。" + ("停止未確認。認識停止を押してください。" if active else "送信は停止しています。"))
                    self._refresh_mic_buttons()
                    if self.closing and not active:
                        self.root.destroy(); return
                    if active:
                        self.closing = False
                elif kind == "mic_done":
                    self.mic_state = "idle"
                    try:
                        self.review_id = self.store.new_microphone_review(value)
                    except Exception:
                        self.mic_state_text.set("Azure認識は成功しましたが、結果の保存に失敗しました。利用履歴を確認してください。")
                        self._refresh_mic_buttons()
                        if self.closing:
                            self.root.destroy(); return
                        continue
                    audio_error = None
                    if value.audio_pcm is not None:
                        try:
                            self.store.attach_microphone_audio(self.review_id, value)
                        except Exception as exc:
                            audio_error = type(exc).__name__
                    self.answer.delete("1.0", "end")
                    self._refresh_history()
                    self._refresh_notes()
                    self._show(self.choose)  # do not reveal recognized text
                    self._refresh_audio()
                    self.status.set("マイクの文字起こしが完了しました。次に行う操作を選んでください。"
                                    + (f" 元音声の保存は失敗しました（{audio_error}）。" if audio_error else ""))
                    self.mic_state_text.set(f"マイク認識成功（{value.duration_seconds:.2f}秒）。音声送信は停止しました。")
                    self._refresh_mic_buttons()
                    if self.closing:
                        self.root.destroy(); return
                elif kind == "mic_stop_error":
                    active = bool(getattr(self.mic_adapter, "active", False))
                    self.mic_state = "recording" if active else "idle"
                    self.mic_state_text.set(f"認識停止失敗（{value}）。" + ("停止未確認。再度認識停止を押してください。" if active else "送信は停止しています。"))
                    self._refresh_mic_buttons()
                    if self.closing and not active:
                        self.root.destroy(); return
                    if active:
                        self.closing = False
                self._refresh_budget()
        except queue.Empty:
            pass
        if self.root.winfo_exists():
            self._update_audio_display()
            self.poll_timer = self.root.after(100, self._poll)

    def open_history(self):
        index = self.history.current()
        if index < 0 or index >= len(self.history_ids):
            return
        self._open_review(self.history_ids[index])

    def _open_review(self, review_id):
        self.playback.stop()
        self.review_id = review_id
        notes = self.store.notes(self.review_id)
        self.answer.delete("1.0", "end")
        if notes:
            self.answer.insert("1.0", notes[-1]["content"])
        self._refresh_notes()
        self.status.set("保存済み履歴を開きました。文字起こしは表示操作をするまで非表示です。")
        self._show(self.choose)
        self._refresh_audio()

    def _refresh_audio(self):
        self.delete_button.state(["!disabled"] if self.review_id else ["disabled"])
        controls = (self.play_button, self.pause_button, self.resume_button, self.audio_slider, self.start_button,
                    self.end_button, self.section_button, self.loop_button)
        if self.review_id is None:
            if hasattr(self.playback, "clear"):
                self.playback.clear()
            self._audio_review_id = self._audio_path = None
            for control in controls:
                control.state(["disabled"])
            self.speed_box.configure(state="disabled")
            self.audio_time.set("00:00 / 00:00")
            self.audio_selection.set("選択区間：00:00 ～ 00:00")
            self.audio_status.set("音声保存は任意です。")
            return
        try:
            path = self.store.audio_path(self.review_id)
        except (FileNotFoundError, ValueError) as exc:
            if hasattr(self.playback, "clear"):
                self.playback.clear()
            else:
                self.playback.stop()
            self._audio_review_id = self._audio_path = None
            for control in controls:
                control.state(["disabled"])
            self.speed_box.configure(state="disabled")
            self.audio_time.set("00:00 / 00:00")
            self.audio_status.set(str(exc))
            return
        if path is None:
            if hasattr(self.playback, "clear"):
                self.playback.clear()
            self._audio_review_id = self._audio_path = None
            for control in controls:
                control.state(["disabled"])
            self.speed_box.configure(state="disabled")
            self.audio_time.set("00:00 / 00:00")
            self.audio_selection.set("選択区間：00:00 ～ 00:00")
            self.audio_status.set("このセッションには元音声を保存していません。")
        else:
            if hasattr(self.playback, "load") and (self._audio_review_id != self.review_id or self._audio_path != path):
                try:
                    self.playback.load(path)
                except (OSError, ValueError) as exc:
                    self.audio_status.set(f"保存音声を開けません（{exc}）。")
                    for control in controls:
                        control.state(["disabled"])
                    return
                self._audio_review_id, self._audio_path = self.review_id, path
                duration = self.playback.duration
                self.audio_slider.configure(to=duration)
                self.audio_position.set(0)
                self.audio_loop.set(False)
                self.audio_speed.set("1.00")
                self._update_audio_display()
            for control in controls:
                control.state(["!disabled"])
            self.speed_box.configure(state="readonly")
            self.audio_status.set(f"元音声：{path}")

    @staticmethod
    def _clock(seconds):
        total = max(0, int(seconds))
        return f"{total // 60:02d}:{total % 60:02d}"

    def _update_audio_display(self):
        if not hasattr(self.playback, "snapshot"):
            return
        if self._audio_path is not None and not self._audio_path.is_file():
            self.playback.stop()
            self._refresh_audio()
            return
        info = self.playback.snapshot()
        self._moving_slider = True
        self.audio_position.set(info["position"])
        self._moving_slider = False
        self.audio_time.set(f"{self._clock(info['position'])} / {self._clock(info['duration'])}")
        self.audio_selection.set(f"選択区間：{self._clock(info['start'])} ～ {self._clock(info['end'])}")
        if info["error"]:
            self.audio_status.set(f"音声デバイスを利用できません（{info['error']}）。")

    def _seek_audio(self, value):
        if self._moving_slider or self._audio_review_id is None or not hasattr(self.playback, "seek"):
            return
        try:
            self.playback.seek(float(value))
            self._update_audio_display()
        except ValueError as exc:
            self.audio_status.set(str(exc))

    def set_audio_start(self):
        self._set_audio_boundary(start=True)

    def set_audio_end(self):
        self._set_audio_boundary(start=False)

    def _set_audio_boundary(self, *, start):
        if self._audio_review_id is None:
            return
        info = self.playback.snapshot()
        point = float(self.audio_position.get())
        try:
            self.playback.set_range(point if start else info["start"], info["end"] if start else point)
            self._update_audio_display()
        except ValueError as exc:
            self.audio_status.set(str(exc))

    def _change_audio_loop(self):
        if hasattr(self.playback, "set_loop"):
            self.playback.set_loop(self.audio_loop.get())

    def _change_audio_speed(self, _event=None):
        if hasattr(self.playback, "set_speed"):
            self.playback.set_speed(float(self.audio_speed.get()))

    def play_section(self):
        if self._audio_review_id is None:
            return
        try:
            self.store.audio_path(self.review_id)
            info = self.playback.snapshot()
            self.playback.seek(info["start"])
            self.playback.play(info["start"], info["end"], loop=self.audio_loop.get(),
                               speed=float(self.audio_speed.get()))
            self.audio_status.set("選択区間を再生中です。")
        except (FileNotFoundError, OSError, ValueError) as exc:
            self.audio_status.set(f"区間を再生できません（{exc}）。")
            self._refresh_audio()

    def pause_audio(self):
        if hasattr(self.playback, "pause"):
            self.playback.pause()
            self.audio_status.set("一時停止中です。")

    def resume_audio(self):
        if hasattr(self.playback, "resume"):
            self.playback.resume()
            self.audio_status.set("再生を再開しました。")

    def play_audio(self):
        if self.review_id is None:
            return
        try:
            path = self.store.audio_path(self.review_id)
            if path is None:
                self.audio_status.set("保存済み音声はありません。")
                return
            if hasattr(self.playback, "snapshot"):
                self.playback.set_range(0, self.playback.duration)
                self.playback.play(0, self.playback.duration, loop=False,
                                   speed=float(self.audio_speed.get()))
            else:
                self.playback.play(path)
            self.audio_status.set(f"再生中：{path}")
        except (FileNotFoundError, ValueError, OSError, RuntimeError) as exc:
            self.audio_status.set(f"元音声を再生できません（{exc}）。")
            self._refresh_audio()

    def stop_audio(self):
        self.playback.stop()
        self._update_audio_display()
        self.audio_status.set("元音声の再生を停止しました。")

    def delete_current(self):
        if self.review_id is None or self.mic_state != "idle" or self.busy:
            return
        if not messagebox.askyesno("セッション削除", "選択中の理解履歴と保存音声を削除しますか？", parent=self.root):
            return
        try:
            self.playback.stop()
            self.store.delete_review(self.review_id)
        except Exception as exc:
            self.status.set(f"削除に失敗しました（{type(exc).__name__}）。")
            return
        self.review_id = None
        self.answer.delete("1.0", "end")
        self._refresh_history()
        self.history.set("")
        self._refresh_audio()
        self._show(self.choose)
        self.status.set("セッションと保存音声を削除しました。")

    def _refresh_notes(self):
        if self.review_id is None:
            return
        notes = self.store.notes(self.review_id)
        lines = [f"{x['created_at'][:19]}  {'閲覧前' if x['phase']=='before_view' else '閲覧後'}：{x['content']}" for x in notes]
        self._put(self.note_history, "\n".join(lines))

    def open_input(self):
        if self.review_id is not None:
            self._refresh_notes()
            self._show(self.input_view)
            self.answer.focus_set()

    def _save_if_changed(self):
        text = self.answer.get("1.0", "end").strip()
        if not text:
            return False
        notes = self.store.notes(self.review_id)
        review = self.store.review(self.review_id)
        phase = "after_view" if review["first_viewed_at"] else "before_view"
        if not notes or notes[-1]["content"] != text or notes[-1]["phase"] != phase:
            self.store.add_note(self.review_id, text)
            self._refresh_notes()
        return True

    def save_input(self):
        if self.review_id is None:
            return
        if self._save_if_changed():
            self.status.set("入力内容を保存しました。正誤判定は行いません。")
        else:
            self.status.set("保存する理解内容を入力してください。直接閲覧は入力なしで利用できます。")

    def open_direct(self):
        if self.review_id is None:
            return
        self._save_if_changed()
        self.store.mark_viewed(self.review_id)
        review = self.store.review(self.review_id)
        self.direct_source.set(f"文字起こしを直接確認する — {review['source_label']}（版{review['transcript_version']}）")
        self._put(self.direct_transcript, self.store.transcript(self.review_id))
        self.status.set("文字起こしを表示しました。必要に応じて理解内容を入力・修正できます。")
        self._show(self.direct_view)

    def open_compare(self):
        if self.review_id is None:
            return
        if not self._save_if_changed():
            self.status.set("見比べる前に理解内容を入力してください。直接閲覧は入力なしで利用できます。")
            return
        self.store.mark_viewed(self.review_id)
        review = self.store.review(self.review_id)
        self.compare_source.set(f"音声認識による文字起こし — {review['source_label']}（版{review['transcript_version']}）")
        self._put(self.compare_answer, self.answer.get("1.0", "end").strip())
        self._put(self.compare_transcript, self.store.transcript(self.review_id))
        self.status.set("文字起こしと自分の理解を見比べましょう。必要に応じて内容を修正できます。")
        self._show(self.compare_view)

    def confirm(self):
        if self.review_id is not None:
            self.store.confirm(self.review_id)
            self.status.set("確認した操作を保存しました。内容の正誤や完全一致を意味しません。")


def main():
    key, region = _env_value("AZURE_SPEECH_KEY"), _env_value("AZURE_SPEECH_REGION")
    adapter = PolicyWavAdapter(key, region) if key and region == EXPECTED_REGION else None
    mic_adapter = (PolicyMicAdapter(key, region, inner=D1MicrophoneRouter(key, region))
                   if adapter is not None else None)
    root = tk.Tk()
    root.geometry("900x780")
    SelfReviewApp(root, azure_adapter=adapter, saved_result=_latest_success(),
                  mic_adapter=mic_adapter)
    root.mainloop()


if __name__ == "__main__":
    main()
