"""ConfirmVoice D0 Windows exhibition UI."""
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .d0_speech import MockSpeechAdapter
from .d0_mic import MAX_MIC_SECONDS
from .semantic_comparator import evaluate
from .store import SessionStore
from .understanding_parser import ask_local_model

ASSETS = Path(__file__).resolve().parents[2] / "demo-assets"
DATA = Path(__file__).resolve().parents[2] / "d1-local-data"


class D0App:
    def __init__(self, root, *, data_dir=DATA, model_call=ask_local_model,
                 adapter=None, azure_adapter=None, azure_approved=False,
                 saved_recognition=None,
                 mic_adapter=None, mic_approved=False,
                 fixture=ASSETS / "d0_correction.wav"):
        self.root = root
        self.root.title("ConfirmVoice 展示用 D0-MIC" if mic_adapter is not None else "ConfirmVoice 展示用 D0")
        self.store = SessionStore(Path(data_dir) / "confirmvoice-d0.sqlite3")
        self.adapter = adapter or MockSpeechAdapter(ASSETS / "d0_correction.json")
        self.azure_adapter = azure_adapter
        self.azure_approved = azure_approved
        self.saved_recognition = saved_recognition
        self.mic_adapter = mic_adapter
        self.mic_approved = mic_approved
        self.mic_state = "idle"
        self.mic_timer_id = None
        self.closing = False
        self.model_call = model_call
        self.wav_path = Path(fixture)
        self.session_id = None
        self.busy = False
        self.messages = queue.Queue()
        self.build()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(100, self.poll)

    def build(self):
        main = ttk.Frame(self.root, padding=16)
        main.pack(fill="both", expand=True)
        ttk.Label(main, text="ConfirmVoice 展示用 D0", font=("Yu Gothic UI", 19, "bold")).pack(anchor="w")
        intro = ("Azure Speech実接続モード。Azureボタンは付属WAVを実APIへ1回送信します。累計上限6回です。"
                 if self.azure_approved else
                 "模擬音声認識モード。付属WAVから固定の架空文字起こしを表示します。Azure通信は行いません。")
        ttk.Label(main, text=intro, foreground="#805000", wraplength=760).pack(anchor="w", pady=(5, 12))
        wav_row = ttk.Frame(main)
        wav_row.pack(fill="x")
        ttk.Button(wav_row, text="WAVを選ぶ", command=self.choose_wav).pack(side="left")
        ttk.Button(wav_row, text="付属WAVに戻す", command=self.reset_wav).pack(side="left", padx=5)
        self.wav_label = ttk.Label(main, text=str(self.wav_path), wraplength=760)
        self.wav_label.pack(anchor="w", pady=4)
        ttk.Button(main, text="模擬音声認識を実行", command=self.run_mock).pack(anchor="w", pady=5)
        self.azure_button = ttk.Button(main, text="Azure Speechで認識（実通信）", command=self.run_azure)
        self.azure_button.pack(anchor="w", pady=3)
        self.budget_text = tk.StringVar(value="")
        ttk.Label(main, textvariable=self.budget_text, foreground="#33506b").pack(anchor="w")
        self.saved_button = ttk.Button(main, text="保存済みのAzure成功結果を表示（予備）", command=self.show_saved_result)
        self.saved_button.pack(anchor="w", pady=3)
        if self.saved_recognition is None:
            self.saved_button.state(["disabled"])
        self.refresh_azure_button()
        mic_notice = ("マイク開始時は音声がAzureへ送信されます。15秒以内に停止してください。" if self.mic_approved else
                      "マイク開始時は音声がAzureへ送信されます。現在、マイク実通信は未承認です（WAV枠は転用しません）。")
        ttk.Label(main, text=mic_notice,
                  foreground="#9b2727", wraplength=760).pack(anchor="w", pady=(7, 2))
        mic_row = ttk.Frame(main)
        mic_row.pack(anchor="w")
        self.mic_start_button = ttk.Button(mic_row, text="マイク認識開始", command=self.run_mic_start)
        self.mic_start_button.pack(side="left")
        self.mic_stop_button = ttk.Button(mic_row, text="認識停止", command=self.run_mic_stop)
        self.mic_stop_button.pack(side="left", padx=5)
        self.mic_status = tk.StringVar(value="待機中" if self.mic_approved else "Azureマイク通信未承認・待機中")
        ttk.Label(main, textvariable=self.mic_status, foreground="#805000").pack(anchor="w")
        self.refresh_mic_buttons()
        ttk.Label(main, text="模擬認識は付属WAVのハッシュ照合による固定文です。Azure認識結果とは区別して表示します。",
                  wraplength=760, foreground="#805000").pack(anchor="w")
        ttk.Label(main, text="認識された文字起こし", font=("Yu Gothic UI", 12, "bold")).pack(anchor="w", pady=(13, 2))
        self.transcript = tk.Text(main, height=4, width=90, wrap="word")
        self.transcript.pack(fill="x")
        self.transcript.configure(state="disabled")
        self.source_text = tk.StringVar(value="文字起こし未表示")
        ttk.Label(main, textvariable=self.source_text, foreground="#33506b").pack(anchor="w")
        self.transcript_button = ttk.Button(main, text="元の文字起こしを直接確認", command=self.show_transcript)
        self.transcript_button.pack(anchor="w", pady=5)
        self.transcript_button.state(["disabled"])
        ttk.Label(main, text="本人の理解（自由記述）", font=("Yu Gothic UI", 12, "bold")).pack(anchor="w", pady=(12, 2))
        self.answer = tk.Text(main, height=3, width=90, wrap="word")
        self.answer.pack(fill="x")
        self.answer.insert("1.0", "9時に集合します。")
        self.compare_button = ttk.Button(main, text="意味照合する（ローカルAI・研究中）", command=self.start_evaluation)
        self.compare_button.pack(anchor="w", pady=8)
        self.compare_button.state(["disabled"])
        self.state_text = tk.StringVar(value="付属WAVを認識してください。")
        self.status_label = ttk.Label(main, textvariable=self.state_text, wraplength=760)
        self.status_label.pack(anchor="w")
        ttk.Label(main, text="参考判定：音声認識と意味照合は誤る可能性があります。回答の正誤を確定しません。",
                  foreground="#9b2727", wraplength=760).pack(anchor="w", pady=(12, 3))
        self.result = tk.Text(main, height=8, width=90, wrap="word")
        self.result.pack(fill="both", expand=True)
        self.result.configure(state="disabled")

    def choose_wav(self):
        filename = filedialog.askopenfilename(title="日本語WAVを選択", filetypes=[("WAV", "*.wav")])
        if filename:
            self.wav_path = Path(filename)
            self.wav_label.configure(text=str(self.wav_path))

    def reset_wav(self):
        self.wav_path = ASSETS / "d0_correction.wav"
        self.wav_label.configure(text=str(self.wav_path))

    @staticmethod
    def set_text(widget, value):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value)
        widget.configure(state="disabled")

    def set_status(self, message, kind="idle"):
        colors = {"idle": "#333333", "running": "#075c9a", "success": "#176b35",
                  "failure": "#a32020", "saved": "#805000", "mock": "#805000"}
        self.state_text.set(message)
        self.status_label.configure(foreground=colors[kind])

    def refresh_azure_button(self):
        adapter = self.azure_adapter
        enabled = (self.azure_approved and adapter is not None and not self.busy and
                   self.mic_state == "idle" and getattr(adapter, "remaining", 1) > 0)
        self.azure_button.state(["!disabled"] if enabled else ["disabled"])
        if adapter is not None and hasattr(adapter, "used") and hasattr(adapter, "limit"):
            self.budget_text.set(
                f"Azure実通信: 累計 {adapter.used}/{adapter.limit} 回 ・ 今回の追加枠 {max(0, adapter.used - 3)}/3 回")
        elif self.azure_approved:
            self.budget_text.set("Azure実通信は付属WAVのみ。ボタン1回につき送信1回。")
        else:
            self.budget_text.set("Azure実通信はこの起動モードでは無効です。")

    def show_saved_result(self):
        if self.busy or self.mic_state != "idle" or self.saved_recognition is None:
            return
        recognition = self.saved_recognition
        facts = (self.adapter.manifest["facts"] if recognition.text == self.adapter.manifest["text"] else ())
        self.accept_recognition(recognition, title="Azure実認識結果（保存済み・予備）",
                                facts=facts, origin="saved")

    def refresh_mic_buttons(self):
        self.mic_start_button.state(["!disabled"] if self.mic_state == "idle" and not self.busy else ["disabled"])
        self.mic_stop_button.state(["!disabled"] if self.mic_state == "recording" else ["disabled"])

    def run_mic_start(self):
        if not self.mic_approved:
            self.mic_status.set("Azureマイク通信未承認：開始前に拒否しました。音声は送信していません。")
            self.set_status("Azureマイク通信未承認です。既存のWAV実演は利用できます。", "failure")
            return
        if self.mic_adapter is None:
            self.mic_status.set("マイク利用不可：Azure設定がありません。")
            self.set_status("マイク利用不可です。", "failure")
            return
        if self.mic_state != "idle" or self.busy:
            return
        self.mic_state = "starting"
        self.session_id = None
        self.set_text(self.transcript, "")
        self.set_text(self.result, "")
        self.source_text.set("マイク認識の確定結果を待っています")
        self.transcript_button.state(["disabled"])
        self.compare_button.state(["disabled"])
        self.mic_status.set("マイク認識を開始しています。音声をAzureへ送信します。")
        self.set_status("マイク認識開始中", "running")
        self.refresh_mic_buttons()
        self.refresh_azure_button()

        def worker():
            try:
                self.mic_adapter.start(approved=True)
                self.messages.put(("mic_started", None))
            except Exception as exc:
                self.messages.put(("mic_start_error", getattr(exc, "code", type(exc).__name__)))

        threading.Thread(target=worker, daemon=True).start()

    def run_mic_stop(self):
        if self.mic_state != "recording":
            return
        if self.mic_timer_id is not None:
            self.root.after_cancel(self.mic_timer_id)
            self.mic_timer_id = None
        self.mic_state = "stopping"
        self.mic_status.set("停止処理中：Azure SDKの停止完了を待っています。")
        self.set_status("マイク認識を停止処理中", "running")
        self.refresh_mic_buttons()

        def worker():
            try:
                self.messages.put(("mic_done", self.mic_adapter.stop()))
            except Exception as exc:
                self.messages.put(("mic_stop_error", getattr(exc, "code", type(exc).__name__)))

        threading.Thread(target=worker, daemon=True).start()

    def _mic_timeout(self):
        self.mic_timer_id = None
        if self.mic_state == "recording":
            self.run_mic_stop()

    def on_close(self):
        if self.mic_state == "idle":
            self.root.destroy()
            return
        self.closing = True
        self.mic_status.set("終了前にマイク認識を停止しています。")
        if self.mic_state == "recording":
            self.run_mic_stop()

    def run_mock(self):
        if self.busy or self.mic_state != "idle":
            return
        try:
            recognition = self.adapter.recognize_wav(self.wav_path)
            self.accept_recognition(recognition, title=self.adapter.manifest["title"],
                                    facts=self.adapter.manifest["facts"])
        except (OSError, ValueError, PermissionError) as exc:
            messagebox.showerror("模擬音声認識", str(exc))

    def run_azure(self):
        if not self.azure_approved or self.azure_adapter is None:
            raise PermissionError("Azure実通信はこの起動モードで無効です。")
        if self.busy or self.mic_state != "idle" or getattr(self.azure_adapter, "remaining", 1) <= 0:
            self.refresh_azure_button()
            return
        self.busy = True
        self.session_id = None
        self.set_text(self.transcript, "")
        self.set_text(self.result, "")
        self.source_text.set("今回のAzure実認識を待っています（結果未取得）")
        self.transcript_button.state(["disabled"])
        self.compare_button.state(["disabled"])
        self.set_status("Azureと通信中です。今回の実認識結果を待っています。自動再試行はしません。", "running")
        self.refresh_azure_button()
        self.refresh_mic_buttons()
        wav_path = self.wav_path

        def worker():
            try:
                recognition = self.azure_adapter.recognize_wav(wav_path, approved=True)
                self.messages.put(("azure_done", recognition))
            except Exception as exc:
                # Never pass raw SDK error details or credentials into the UI queue.
                self.messages.put(("azure_error", getattr(exc, "code", type(exc).__name__)))

        threading.Thread(target=worker, daemon=True).start()

    def accept_recognition(self, recognition, *, title, facts, origin="current"):
        self.session_id = self.store.create_speech_session(
            title, recognition.text, recognition.wav_sha256,
            source_kind=recognition.source_kind, facts=facts)
        self.set_text(self.transcript, recognition.text)
        self.set_text(self.result, "")
        self.transcript_button.state(["!disabled"])
        self.compare_button.state(["!disabled"])
        if recognition.source_kind == "fixed":
            mode, kind = "模擬認識（固定テキスト・Azure送信なし）", "mock"
        elif origin == "saved":
            mode, kind = "保存済みのAzure実認識（予備表示・今回の通信なし）", "saved"
        else:
            mode, kind = "今回のAzure実通信に成功", "success"
        self.source_text.set(mode)
        self.set_status(f"{mode}（{recognition.duration_seconds:.2f}秒）。回答なしで元の文字起こしを確認できます。", kind)

    def accept_microphone_recognition(self, transcript):
        self.session_id = self.store.create_microphone_session(
            transcript.utterances, transcript.result_ids)
        self.set_text(self.transcript, transcript.text)
        self.set_text(self.result, "")
        self.source_text.set("今回のAzureマイク実認識（確定済みの発話）")
        self.transcript_button.state(["!disabled"])
        self.compare_button.state(["!disabled"])
        self.mic_status.set(f"認識成功：{transcript.duration_seconds:.2f}秒・確定発話{len(transcript.utterances)}件")
        self.set_status("Azureマイク認識に成功しました。回答なしで元の文字起こしを確認できます。", "success")

    def show_transcript(self):
        if not self.session_id:
            return
        session = self.store.session(self.session_id)
        segments = self.store.transcript(self.session_id)
        window = tk.Toplevel(self.root)
        window.title("元の文字起こしを確認")
        window.geometry("670x290")
        frame = ttk.Frame(window, padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=f"{session['title']}・版 {session['active_transcript_version']}",
                  wraplength=630).pack(anchor="w")
        text = tk.Text(frame, wrap="word")
        text.pack(fill="both", expand=True, pady=7)
        for segment in segments:
            text.insert("end", f"{segment['segment_id']}: {segment['recognized_text']}\n")
        text.configure(state="disabled")
        ttk.Label(frame, text="音声認識結果も誤ることがあります。AIの意味照合前に原文を直接確認できます。",
                  wraplength=630).pack(anchor="w")

    def start_evaluation(self):
        if self.busy or self.mic_state != "idle" or not self.session_id:
            return
        answer = self.answer.get("1.0", "end").strip()
        try:
            attempt_id = self.store.create_attempt(self.session_id, answer)
        except (ValueError, KeyError) as exc:
            messagebox.showerror("理解入力", str(exc))
            return
        self.busy = True
        self.compare_button.state(["disabled"])
        self.set_status("ローカルAIで参考判定を作成しています。", "running")
        self.refresh_mic_buttons()

        def worker():
            try:
                evaluate(self.store, attempt_id, model_call=self.model_call)
                self.messages.put(("done", attempt_id))
            except Exception:
                self.messages.put(("error", None))

        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        try:
            while True:
                kind, value = self.messages.get_nowait()
                self.busy = False
                if kind == "azure_done":
                    try:
                        facts = (self.adapter.manifest["facts"] if value.text == self.adapter.manifest["text"] else ())
                        self.accept_recognition(value, title="Azure実認識結果（今回のライブ通信）",
                                                facts=facts, origin="live")
                        self.saved_recognition = value
                        self.saved_button.state(["!disabled"])
                    except Exception:
                        self.source_text.set("今回のAzure認識結果は画面へ保存できませんでした")
                        self.set_status("Azureの認識結果を画面へ保存できませんでした。保存済みの予備結果を表示できます。", "failure")
                    self.refresh_azure_button()
                    self.refresh_mic_buttons()
                elif kind == "azure_error":
                    self.source_text.set("今回のAzure実通信は失敗（文字起こし未取得）")
                    self.set_status(f"今回のAzure実通信は失敗しました（{value}）。自動再試行はしません。保存済みの予備結果を表示できます。", "failure")
                    self.refresh_azure_button()
                    self.refresh_mic_buttons()
                elif kind == "mic_started":
                    self.mic_state = "recording"
                    self.mic_status.set("マイク認識中：Azureへ音声を送信しています。15秒で自動停止します。")
                    self.set_status("マイク認識中", "running")
                    self.refresh_mic_buttons()
                    if self.closing:
                        self.run_mic_stop()
                    else:
                        self.mic_timer_id = self.root.after(MAX_MIC_SECONDS * 1000, self._mic_timeout)
                elif kind == "mic_start_error":
                    unresolved = bool(getattr(self.mic_adapter, "active", False))
                    self.mic_state = "recording" if unresolved else "idle"
                    self.mic_status.set(f"開始失敗（{value}）。停止未確認です。認識停止を押してください。" if unresolved else
                                        f"マイク利用不可または開始失敗（{value}）。音声認識は開始していません。")
                    self.set_status("マイク認識の開始に失敗しました。", "failure")
                    self.refresh_mic_buttons()
                    self.refresh_azure_button()
                    if self.closing and not unresolved:
                        self.root.destroy()
                        return
                    if unresolved:
                        self.closing = False
                elif kind == "mic_done":
                    self.mic_state = "idle"
                    if not self.closing:
                        try:
                            self.accept_microphone_recognition(value)
                        except Exception:
                            self.mic_status.set("マイク文字起こしを保存できませんでした。")
                            self.set_status("マイク認識結果の保存に失敗しました。", "failure")
                    self.refresh_mic_buttons()
                    self.refresh_azure_button()
                    if self.closing:
                        self.root.destroy()
                        return
                elif kind == "mic_stop_error":
                    unresolved = bool(getattr(self.mic_adapter, "active", False))
                    self.mic_state = "recording" if unresolved else "idle"
                    self.mic_status.set(f"認識失敗：停止未確認（{value}）。認識停止を再度押してください。" if unresolved else
                                        f"認識失敗：停止処理を完了できませんでした（{value}）。")
                    self.set_status("マイク認識の停止に失敗しました。", "failure")
                    self.refresh_mic_buttons()
                    self.refresh_azure_button()
                    if self.closing and not unresolved:
                        self.root.destroy()
                        return
                    if unresolved:
                        self.closing = False
                elif kind == "done":
                    self.compare_button.state(["!disabled"])
                    self.show_results(value)
                    self.refresh_mic_buttons()
                else:
                    self.compare_button.state(["!disabled"] if self.session_id else ["disabled"])
                    self.set_status("照合結果を保存できませんでした。元の文字起こしを確認してください。", "failure")
                    self.refresh_mic_buttons()
        except queue.Empty:
            pass
        if self.root.winfo_exists():
            self.root.after(100, self.poll)

    def show_results(self, attempt_id):
        rows = self.store.results(attempt_id)
        if any(r["status"] == "CONTRADICTION" and r["validation_status"] == "validated" for r in rows):
            summary = "集合時間に食い違いがある可能性があります。元の発言を確認してください。"
        elif any(r["status"] == "INDETERMINATE" for r in rows):
            summary = "意味照合を確定できませんでした。元の文字起こしを確認してください。"
        elif any(r["status"] == "UNCONFIRMED" for r in rows):
            summary = "回答から確認できない点があります。元の文字起こしを確認してください。"
        else:
            summary = "一致する可能性があります。元の文字起こしを確認してください。"
        details = [summary, "", "研究中のローカルAIによる参考判定です。誤判定の可能性があります。", ""]
        for row in rows:
            details.extend([f"{row['fact_id'] or '根拠未確定'}: {row['status']} / {row['validation_status']}",
                            f"元発言: {row['source_quote'] or '未確定'}",
                            f"本人回答: {row['answer_quote'] or '未確定'}",
                            f"説明: {row['explanation']}", ""])
        self.set_text(self.result, "\n".join(details))
        self.set_status("照合完了。結果の根拠は元の文字起こしを直接確認してください。")


def main():
    root = tk.Tk()
    root.geometry("820x800")
    D0App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
