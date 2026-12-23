"""Build small PDF fixtures with the configured PDF interpreter.

The scanned pages are rasterised from text written by this script, so the
fixtures contain no third-party or private material. They are generated into a
temporary directory at test time because the project venv has no PDF library;
the knowledge plugin already requires a configured PDF interpreter.
"""

from __future__ import annotations

import os
import subprocess
from functools import lru_cache
from pathlib import Path

SCRIPT = r'''
import sys
from pathlib import Path
import pymupdf

target = Path(sys.argv[1])
target.mkdir(parents=True, exist_ok=True)
work = target / "_work"
work.mkdir(exist_ok=True)

ENGLISH = ("Draft note: ENCUT sets the plane-wave cutoff and must be converged. "
           "KPOINTS controls the Brillouin-zone sampling. The static SCF step writes CHGCAR.")
CHINESE = ("结构优化完成后进行静态自洽计算。截断能收敛测试需要逐步增加 ENCUT，"
           "并记录总能与带隙的变化。")

def text_pdf(path, text, font="helv", fontfile=None):
    document = pymupdf.open()
    page = document.new_page()
    if fontfile:
        page.insert_font(fontname=font, fontfile=fontfile)
    page.insert_textbox(pymupdf.Rect(60, 80, 520, 300), text, fontsize=14, fontname=font)
    document.save(path)
    document.close()

def render(pdf, png):
    document = pymupdf.open(pdf)
    document[0].get_pixmap(dpi=200).save(png)
    document.close()

def image_pdf(path, png):
    document = pymupdf.open()
    page = document.new_page(width=595, height=842)
    page.insert_image(page.rect, filename=str(png))
    document.save(path)
    document.close()

def combine(path, parts):
    document = pymupdf.open()
    for part in parts:
        source = pymupdf.open(part)
        document.insert_pdf(source)
        source.close()
    document.save(path)
    document.close()

text_pdf(work / "native_en.pdf", ENGLISH)
render(work / "native_en.pdf", work / "native_en.png")
image_pdf(work / "scan_en.pdf", work / "native_en.png")
combine(target / "text_only.pdf", [work / "native_en.pdf"])
combine(target / "mixed_native_scan.pdf", [work / "native_en.pdf", work / "scan_en.pdf"])
combine(target / "scan_only_en.pdf", [work / "scan_en.pdf"])
blank = pymupdf.open()
blank.new_page()
blank.save(work / "blank.pdf")
blank.close()
combine(target / "blank.pdf", [work / "blank.pdf"])

font = Path(r"C:\Windows\Fonts\simsun.ttc")
if font.is_file():
    text_pdf(work / "zh_source.pdf", CHINESE, font="china", fontfile=str(font))
    render(work / "zh_source.pdf", work / "zh_scan.png")
    image_pdf(work / "scan_zh.pdf", work / "zh_scan.png")
    combine(target / "scan_only_zh.pdf", [work / "scan_zh.pdf"])
print("FIXTURES_OK")
'''


def build(python_executable: str, target: Path, timeout: int = 120) -> bool:
    """Return True when the fixtures were generated."""
    interpreter = Path(python_executable)
    if not interpreter.is_absolute() or not interpreter.is_file():
        return False
    target.mkdir(parents=True, exist_ok=True)
    try:
        completed = subprocess.run(
            [str(interpreter), "-s", "-c", SCRIPT, str(target)],
            capture_output=True,
            timeout=timeout,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0 and "FIXTURES_OK" in completed.stdout


@lru_cache(maxsize=8)
def has_pymupdf(python_executable: str, timeout: int = 20) -> bool:
    """Return True when the interpreter can import ``pymupdf`` in isolated mode."""
    interpreter = Path(python_executable)
    if not interpreter.is_absolute() or not interpreter.is_file():
        return False
    try:
        completed = subprocess.run(
            [str(interpreter), "-s", "-c", "import pymupdf"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def default_pdf_python() -> str:
    """Repository-local fallback used by the local test suite."""
    venv = Path(__file__).resolve().parent.parent / ".venv-sumo"
    candidates = [venv / "Scripts" / "python.exe", venv / "bin" / "python"]
    if os.name != "nt":
        candidates.reverse()
    for candidate in candidates:
        if candidate.is_file() and has_pymupdf(str(candidate)):
            return str(candidate)
    return ""
