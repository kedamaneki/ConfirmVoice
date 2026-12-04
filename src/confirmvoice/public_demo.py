"""Offline public preview. Azure calls and saved private histories are not loaded."""
from pathlib import Path
import tkinter as tk

from .d0_self_review import SelfReviewApp


def main():
    root = tk.Tk()
    root.geometry("900x780")
    data_dir = Path(__file__).resolve().parents[2] / "local-data"
    SelfReviewApp(root, data_dir=data_dir, azure_adapter=None,
                  saved_result=None, mic_adapter=None)
    root.mainloop()


if __name__ == "__main__":
    main()
