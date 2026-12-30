"""Check that a transient Chrome switch fails the background activity test."""
import argparse
import socket
import time

from account_pages import foreground_activity, uninterrupted
from visible_profiles import prepare_note, profile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("chrome", help="Path to the Chrome executable")
    args = parser.parse_args()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with profile(args.chrome, port, headless=True) as browser:
        parent = browser.tabs()[0]["id"]
        editor = browser.call("Target.createTarget", target=parent, url="about:blank")["targetId"]
        time.sleep(.5)

        def switch_and_return():
            browser.call("Page.bringToFront", target=editor)
            time.sleep(.08)
            browser.call("Page.bringToFront", target=parent)
            time.sleep(1.2)

        result = foreground_activity(browser, parent, editor, switch_and_return)
        print(result)
        assert result["hidden"] and result["focused"] and result["preserved"] and result["typed"] >= 2
        assert result["losses"] and result["gains"] and not uninterrupted(result)

        check = prepare_note(browser, parent, editor)
        assert all(check().values())
        switch_and_return()
        state = check()
        assert state["draft_intact"] and not state["note_selected"] and not state["work_hidden"]
        with browser.watch_pages() as changes:
            other = browser.call("Target.createTarget", target=parent, url="about:blank", background=True)["targetId"]
            browser.call("Target.closeTarget", target=parent, targetId=other)
            for _ in range(40):
                if len(browser.tabs()) == 2:
                    break
                time.sleep(.05)
        assert changes == {"opened": 1, "closed": 1}, changes
        print("PASS temporary tab switch, open and close detected")


if __name__ == "__main__":
    main()
