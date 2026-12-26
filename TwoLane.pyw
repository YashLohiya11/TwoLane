"""Opens TwoLane."""
import ctypes

try:
    from twolane.app import main

    main()
except Exception as error:          # there is no console to show it in
    ctypes.windll.user32.MessageBoxW(None, f"TwoLane couldn't start ({type(error).__name__}: {error}).", "TwoLane", 0x10)
