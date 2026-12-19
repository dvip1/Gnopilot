"""Capture the first illustration in a trusted trial transcript through WebKitGTK.

Usage: python3 trials/preview.py reply.txt preview.png [--width 660] [--light]
This explicitly executes the input in the same sandbox as Run. No API calls.
"""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gnopilot.launcher import Adw, Gtk, GLib
from gnopilot.answers import blocks
from gnopilot.card_web import WebKit, load, make_view, theme


def capture(document, output, width, dark):
    Adw.init()
    loop = GLib.MainLoop()
    window = Gtk.Window(default_width=width, decorated=False)
    view = make_view()
    window.set_child(view)

    def resize(height):
        view.set_size_request(-1, height)
        window.set_default_size(width, height)

    resize(400)
    window.present()
    theme(view, dark)
    errors = []

    def failed(reason):
        errors.append(reason)
        loop.quit()

    def save(widget, result):
        try:
            texture = widget.get_snapshot_finish(result)
            if not texture.save_to_png(str(output)):
                failed('Cannot save screenshot')
        except GLib.Error as exc:
            failed(str(exc))
        loop.quit()

    def snapshot():
        view.get_snapshot(WebKit.SnapshotRegion.VISIBLE, WebKit.SnapshotOptions.NONE, None, save)

    load(view, document, failed, resize=resize)
    GLib.timeout_add(1300, snapshot)
    GLib.timeout_add_seconds(8, failed, 'Screenshot timed out')
    loop.run()
    view.terminate_web_process()
    window.destroy()
    if errors:
        raise SystemExit(errors[0])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reply', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--width', type=int, default=660)
    parser.add_argument('--light', action='store_true')
    args = parser.parse_args()
    documents = [doc for name, doc in blocks(args.reply.read_text()) if name == 'hermes-ui']
    if len(documents) != 1:
        parser.error('Expected one closed hermes-ui block')
    capture(documents[0], args.output, args.width, not args.light)
