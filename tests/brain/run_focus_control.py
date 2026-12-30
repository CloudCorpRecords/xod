"""Check that a transient Chrome switch fails the background activity test."""
import argparse
import socket
import time

from account_pages import foreground_activity, uninterrupted
from visible_profiles import profile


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


if __name__ == "__main__":
    main()
