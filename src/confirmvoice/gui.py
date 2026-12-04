"""Windows Tkinter UI for the offline fixed-transcript prototype."""
import json
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from .semantic_comparator import evaluate
from .store import SessionStore
from .structured_engine import evaluate_structured
from .understanding_parser import ask_local_model


NOTICE = (
    "ConfirmVoice は、利用者の理解を採点せず、聞いた内容を確かめるための試作品です。\n\n"
    "このR0-B版は架空の固定文字起こしだけを使います。録音とAzureへの送信は行いません。"
    "将来のR0-C版では音声がAzureへ送信されるため、送信内容・目的を説明し、録音対象者への告知と同意を確認してから開始します。\n\n"
    "音声認識とAIの意味判定は誤る可能性があります。保存したセッションは履歴画面から削除できます。"
)

STATUS_LABEL = {
    "MATCH": "一致する可能性",
    "CONTRADICTION": "食い違いの可能性",
    "UNCONFIRMED": "回答から確認できない点",
    "SOURCE_UNCERTAIN": "文字起こしを確認してください",
    "INDETERMINATE": "判定できません",
}


class App:
    def __init__(self, root, data_dir=None, model_call=None, structured=None):
        self.root = root
        self.root.title("ConfirmVoice R0-B（オフライン）")
        self.data_dir = Path(data_dir or Path(__file__).resolve().parents[2] / "local-data")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.store = SessionStore(self.data_dir / "confirmvoice.sqlite3")
        self.preference_path = self.data_dir / "preferences.json"
        self.model_call = model_call
        self.structured = model_call is None if structured is None else structured
        self.selected_id = None
        self.messages = queue.Queue()
        self.busy = False
        self.generation = 0
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self.poll)
        if not self._welcome_acknowledged():
            self.show_notice(first=True)
        else:
            self.ensure_default_demo()
            self.show_home()

    def _welcome_acknowledged(self):
        try:
            return json.loads(self.preference_path.read_text(encoding="utf-8")).get("notice_acknowledged") is True
        except (OSError, ValueError):
            return False

    def ensure_default_demo(self):
        if not self.store.sessions():
            self.selected_id = self.store.ensure_demo("boxes")
        elif not self.selected_id:
            self.selected_id = self.store.sessions()[0]["session_id"]

    def clear(self, title):
        self.generation += 1
        for child in self.root.winfo_children():
            child.destroy()
        self.frame = ttk.Frame(self.root, padding=14)
        self.frame.pack(fill="both", expand=True)
        ttk.Label(self.frame, text=title, font=("Yu Gothic UI", 16, "bold")).pack(anchor="w", pady=(0, 10))
        ttk.Label(self.frame, text="R0-B オフライン・架空データ｜Azure通信・録音なし", foreground="#735000").pack(anchor="w", pady=(0, 8))

    def button(self, label, command, disabled=False):
        button = ttk.Button(self.frame, text=label, command=command)
        button.pack(fill="x", pady=3)
        if disabled:
            button.state(["disabled"])
        return button

    def show_notice(self, first=False):
        self.clear("利用前の説明")
        ttk.Label(self.frame, text=NOTICE, wraplength=640, justify="left").pack(anchor="w", pady=8)
        if first:
            self.button("説明を確認して始める", self.acknowledge_notice)
        else:
            self.button("ホームへ戻る", self.show_home)

    def acknowledge_notice(self):
        tmp = self.preference_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"notice_acknowledged": True}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.preference_path)
        self.ensure_default_demo()
        self.show_home()

    def selected(self):
        return self.store.session(self.selected_id) if self.selected_id else None

    def show_home(self):
        self.clear("ホーム")
        sessions = self.store.sessions()
        if not self.selected() and sessions:
            self.selected_id = sessions[0]["session_id"]
        current = self.selected()
        ttk.Label(self.frame, text=f"選択中: {current['title'] if current else '記録なし'}").pack(anchor="w")
        ttk.Label(self.frame, text="録音状態: 利用不可（R0-Cで実装）").pack(anchor="w")
        self.button("自分の理解を確認する", self.show_understanding, disabled=not current)
        self.button("文字起こしを見る", self.show_transcript)
        self.button("録音画面を見る（録音開始は無効）", self.show_recording)
        self.button("履歴・設定", self.show_history)

    def show_recording(self):
        self.clear("録音・文字起こし")
        ttk.Label(self.frame, text="マイク・WAV・Azure認識はR0-Cで実装します。現在、録音も送信も開始できません。",
                  wraplength=640).pack(anchor="w")
        self.button("録音開始（利用不可）", lambda: None, disabled=True)
        self.button("録音停止（利用不可）", lambda: None, disabled=True)
        self.button("固定文字起こしを見る", self.show_transcript)
        self.button("ホームへ戻る", self.show_home)

    def show_understanding(self, prior_text=""):
        current = self.selected()
        if not current:
            self.show_home()
            return
        self.clear("自分の理解を確認する")
        ttk.Label(self.frame, text=f"選択セッション: {current['title']}").pack(anchor="w")
        ttk.Label(self.frame, text="聞いた内容をどう理解しましたか？ 短い要約や箇条書きでも構いません。",
                  wraplength=640).pack(anchor="w", pady=8)
        self.answer = tk.Text(self.frame, height=8, width=80)
        self.answer.pack(fill="both", expand=True)
        if prior_text:
            self.answer.insert("1.0", prior_text)
        self.run_button = self.button("照合する", self.start_evaluation)
        self.button("入力せず文字起こしを見る", self.show_transcript)
        self.button("ホームへ戻る", self.show_home)
        self.status = ttk.Label(self.frame, text="文字起こし全文は初期表示しません。必要なら上のボタンから確認できます。")
        self.status.pack(anchor="w", pady=6)

    def start_evaluation(self):
        if self.busy:
            return
        text = self.answer.get("1.0", "end").strip()
        try:
            aid = self.store.create_attempt(self.selected_id, text)
        except (ValueError, KeyError) as exc:
            messagebox.showerror("入力", str(exc))
            return
        self.busy = True
        self.run_button.state(["disabled"])
        self.status.config(text="ローカルAIの提案を確認中です。画面は操作できます。")
        generation = self.generation

        def worker():
            try:
                if self.structured:
                    evaluate_structured(self.store, aid, model_call=self.model_call or ask_local_model)
                elif self.model_call is None:
                    evaluate(self.store, aid)
                else:
                    evaluate(self.store, aid, model_call=self.model_call)
                self.messages.put((generation, "done", aid))
            except Exception as exc:
                self.messages.put((generation, "error", "照合を保存できませんでした。文字起こしを確認し、再試行してください。"))

        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        try:
            while True:
                generation, kind, data = self.messages.get_nowait()
                self.busy = False
                if generation != self.generation:
                    continue
                if kind == "done":
                    self.show_results(data)
                else:
                    messagebox.showerror("照合エラー", data)
                    if hasattr(self, "run_button") and self.run_button.winfo_exists():
                        self.run_button.state(["!disabled"])
                        self.status.config(text="処理に失敗しました。文字起こしは閲覧できます。")
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def show_results(self, aid):
        attempt = self.store.attempt(aid)
        if not attempt:
            self.show_home()
            return
        self.selected_id = attempt["session_id"]
        current = self.selected()
        stale = current["active_transcript_version"] != attempt["selected_transcript_version"]
        self.clear("理解の確認結果")
        ttk.Label(self.frame, text="これはAIによる参考情報です。本人の理解や元発言の正確性を保証しません。",
                  wraplength=650).pack(anchor="w")
        if stale:
            ttk.Label(self.frame, text="この結果は古い文字起こし版に基づきます。最新版の結論ではありません。",
                      foreground="red").pack(anchor="w")
        view = tk.Text(self.frame, height=18, width=90, wrap="word")
        view.pack(fill="both", expand=True, pady=8)
        view.insert("end", f"本人の入力: {attempt['user_text']}\n\n")
        element_results = self.store.element_results(aid)
        for result in self.store.results(aid):
            view.insert("end", f"{result['fact_id'] or '根拠未確定'}: {STATUS_LABEL[result['status']]}\n")
            view.insert("end", f"認識文の根拠（{result['source_segment_id'] or '箇所不明'}）: {result['source_quote'] or '未確定'}\n")
            if result["answer_quote"]:
                view.insert("end", f"回答の根拠: {result['answer_quote']}\n")
            view.insert("end", f"説明: {result['explanation']}\n\n")
        if element_results:
            view.insert("end", "条件別の照合（元発言の抽出要素）:\n")
            for item in element_results:
                view.insert("end", f"{item['source_element_id']} [{item['element_type']}]: {STATUS_LABEL[item['status']]}\n")
                view.insert("end", f"  認識文: {item['original_text']}（{item['source_segment_id']}）\n")
                view.insert("end", f"  説明: {item['explanation']}\n")
            view.insert("end", "\n記載のない条件は未確認、曖昧な条件は判定不能として表示します。\n")
        view.config(state="disabled")
        if element_results:
            choices = [f"{item['source_element_id']} {item['element_type']}: {item['original_text']}" for item in element_results]
            selection = ttk.Combobox(self.frame, values=choices, state="readonly")
            selection.pack(fill="x", pady=3)
            selection.current(0)

            def show_selected_evidence():
                item = element_results[selection.current()]
                self.show_transcript(item["original_text"], version=attempt["selected_transcript_version"],
                                     segment_id=item["source_segment_id"], start_char=item["start_char"],
                                     end_char=item["end_char"])

            self.button("選択した条件の根拠を見る", show_selected_evidence)
        else:
            for result in self.store.results(aid):
                if result["source_quote"]:
                    self.button(f"{result['fact_id']} の根拠を見る",
                                lambda quote=result["source_quote"], version=attempt["selected_transcript_version"]:
                                self.show_transcript(quote, version=version))
        self.button("文字起こしを確認する", self.show_transcript)
        self.button("元音声を確認する（音声なし）", lambda: None, disabled=True)
        self.button("理解を修正して再照合", lambda: self.show_understanding(attempt["user_text"]))
        self.button("確認を終了する", self.show_home)

    def show_transcript(self, highlight_quote=None, version=None, segment_id=None, start_char=None, end_char=None):
        current = self.selected()
        self.clear("文字起こし・元音声の確認")
        if not current:
            ttk.Label(self.frame, text="記録がありません。ホームから架空デモを開けます。").pack(anchor="w")
            self.button("ホームへ戻る", self.show_home)
            return
        shown_version = version or current["active_transcript_version"]
        ttk.Label(self.frame, text=f"{current['title']}｜版 {shown_version}｜固定の架空データ",
                  wraplength=650).pack(anchor="w")
        if shown_version != current["active_transcript_version"]:
            ttk.Label(self.frame, text="これは過去の文字起こし版です。最新版とは異なる可能性があります。",
                      foreground="red").pack(anchor="w")
        ttk.Label(self.frame, text="音声認識による記録は人間が確認した正確な発話とは限りません。",
                  wraplength=650).pack(anchor="w")
        view = tk.Text(self.frame, height=12, width=90, wrap="word")
        view.pack(fill="both", expand=True, pady=8)
        exact_range = None
        for segment in self.store.transcript(current["session_id"], shown_version):
            view.insert("end", f"{segment['segment_id']}（{segment['source_kind']}）: ")
            base = view.index("end-1c")
            view.insert("end", segment["recognized_text"] + "\n")
            if segment_id == segment["segment_id"] and isinstance(start_char, int) and isinstance(end_char, int):
                if 0 <= start_char < end_char <= len(segment["recognized_text"]):
                    exact_range = (f"{base}+{start_char}c", f"{base}+{end_char}c")
        if exact_range or highlight_quote:
            if exact_range:
                start, end = exact_range
            else:
                start = view.search(highlight_quote, "1.0", stopindex="end")
                end = f"{start}+{len(highlight_quote)}c" if start else None
            if start and end:
                view.tag_add("evidence", start, end)
                view.tag_config("evidence", background="#fff09d")
                view.see(start)
        view.config(state="disabled")
        ttk.Label(self.frame, text="元音声: この固定デモにはありません。時刻参照も未取得です。").pack(anchor="w")
        self.button("元音声を再生（音声なし）", lambda: None, disabled=True)
        self.button("理解を入力する", self.show_understanding)
        self.button("文字起こしの版を修正する", self.edit_transcript)
        attempts = self.store.attempts(current["session_id"])
        if attempts:
            ttk.Label(self.frame, text="過去の理解照合（新しい順）").pack(anchor="w", pady=(8, 2))
            for attempt in attempts[:5]:
                label = f"{attempt['created_at']} | 版 {attempt['selected_transcript_version']} | {attempt['analysis_status']}"
                self.button(label, lambda aid=attempt["attempt_id"]: self.show_results(aid),
                            disabled=attempt["analysis_status"] != "evaluated")
        self.button("ホームへ戻る", self.show_home)

    def edit_transcript(self):
        current = self.selected()
        old = "\n".join(s["recognized_text"] for s in self.store.transcript(current["session_id"]))
        new = simpledialog.askstring("文字起こしの修正", "修正後の文字起こし（修正後は根拠を再抽出するまで照合不能）", initialvalue=old)
        if new is None:
            return
        try:
            self.store.revise_transcript(current["session_id"], new)
        except (ValueError, KeyError) as exc:
            messagebox.showerror("版の修正", str(exc))
        self.show_transcript()

    def show_history(self):
        self.clear("履歴・設定")
        sessions = self.store.sessions()
        listing = tk.Listbox(self.frame, height=8, width=90)
        listing.pack(fill="both", expand=True)
        for item in sessions:
            listing.insert("end", f"{item['title']} | {item['created_at']} | 版 {item['active_transcript_version']}")
        if self.selected_id:
            index = next((i for i, x in enumerate(sessions) if x["session_id"] == self.selected_id), None)
            if index is not None:
                listing.selection_set(index)

        def chosen():
            selected = listing.curselection()
            return sessions[selected[0]] if selected else None

        def open_session():
            item = chosen()
            if item:
                self.selected_id = item["session_id"]
                self.show_transcript()

        def delete():
            item = chosen()
            if not item:
                return
            if not messagebox.askyesno("セッション削除", "このセッションの文字起こし全版・本人の回答・比較結果を削除しますか？"):
                return
            try:
                self.store.delete_session(item["session_id"])
                if self.selected_id == item["session_id"]:
                    self.selected_id = None
                self.show_history()
            except Exception as exc:
                messagebox.showerror("削除失敗", str(exc))

        self.button("選択した文字起こしを見る", open_session)
        self.button("選択セッションを削除", delete)
        self.button("箱と集合時刻のデモを追加", lambda: (self.store.ensure_demo("boxes"), self.show_history()))
        self.button("提出物と場所のデモを追加", lambda: (self.store.ensure_demo("materials"), self.show_history()))
        self.button("録音・プライバシーの説明", lambda: self.show_notice(first=False))
        self.button("ホームへ戻る", self.show_home)
        ttk.Label(self.frame, text="Azure接続: 無効｜保存先: " + str(self.data_dir), wraplength=650).pack(anchor="w")

    def close(self):
        if self.busy and not messagebox.askyesno("処理中", "照合処理中です。閉じると未完了の記録が残る場合があります。閉じますか？"):
            return
        self.root.destroy()


def main():
    root = tk.Tk()
    root.geometry("760x700")
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
