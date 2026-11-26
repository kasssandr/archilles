from src.archilles.console_title import choose_title


def test_interpreter_path_title_is_replaced():
    current = r"C:\Users\x\AppData\Local\Programs\Python\Python312\python.exe"
    assert choose_title(current, "Archilles - Lab") == "Archilles - Lab"


def test_wrapper_title_is_kept():
    current = "Archilles - Calibre Phase B - python.exe scripts\\run_routine.py"
    assert choose_title(current, "Archilles - Routine archilles Phase B") is None


def test_empty_title_is_replaced():
    assert choose_title("", "Archilles - Status-Mail") == "Archilles - Status-Mail"
