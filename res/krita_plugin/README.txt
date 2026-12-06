cat << 'EOF' > ~/.local/share/krita/pykrita/tablet_pipe.desktop
[Desktop Entry]
Type=Service
ServiceTypes=Krita/PythonPlugin
X-KDE-Library=tablet_pipe
X-Python-2-Compatible=false
Name=Tablet Pipe Controller
Comment=Listen to a named pipe (/tmp/krita_pipe) to trigger actions and brushes from shell scripts
EOF





cat << 'EOF' > ~/.local/share/krita/pykrita/tablet_pipe/__init__.py
import os
import stat
from krita import Krita, Extension
from PyQt5.QtCore import QTimer

PIPE_PATH = "/tmp/krita_pipe"

class TabletPipeExtension(Extension):
    def __init__(self, parent):
        super().__init__(parent)
        self.pipe_fd = None
        self.buffer = ""

        # Create FIFO pipe if it doesn't exist
        if os.path.exists(PIPE_PATH):
            if not stat.S_ISFIFO(os.stat(PIPE_PATH).st_mode):
                os.remove(PIPE_PATH)
        if not os.path.exists(PIPE_PATH):
            os.mkfifo(PIPE_PATH)

        # Open non-blocking read/write so Krita never freezes and EOF never closes the pipe
        self.pipe_fd = os.open(PIPE_PATH, os.O_RDWR | os.O_NONBLOCK)

        # Poll the pipe every 30ms on Qt's main GUI thread (safe for all Krita API calls)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.read_pipe)
        self.timer.start(30)

    def setup(self):
        pass

    def createActions(self, window):
        pass

    def read_pipe(self):
        try:
            data = os.read(self.pipe_fd, 4096).decode("utf-8", errors="ignore")
            if not data:
                return
            self.buffer += data
            while "\n" in self.buffer:
                line, self.buffer = self.buffer.split("\n", 1)
                cmd = line.strip()
                if cmd:
                    self.handle_command(cmd)
        except BlockingIOError:
            pass

    def handle_command(self, cmd):
        app = Krita.instance()
        win = app.activeWindow()
        view = win.activeView() if win else None

        # 1. Switch brush preset by name: "brush:b) Basic-5 Size"
        if cmd.startswith("brush:"):
            preset_name = cmd.split(":", 1)[1].strip()
            presets = app.resources("preset")
            if view and preset_name in presets:
                view.setCurrentBrushPreset(presets[preset_name])

        # 2. Toggle eraser mode explicitly: "eraser:toggle" / "eraser:on" / "eraser:off"
        elif cmd.startswith("eraser:"):
            mode = cmd.split(":", 1)[1].strip()
            if view:
                if mode == "toggle":
                    view.setEraserMode(not view.eraserMode())
                elif mode == "on":
                    view.setEraserMode(True)
                elif mode == "off":
                    view.setEraserMode(False)

        # 3. Dump all valid action names to /tmp/krita_actions.txt: "dump_actions"
        elif cmd == "dump_actions":
            with open("/tmp/krita_actions.txt", "w") as f:
                for act in sorted(app.actions(), key=lambda a: a.objectName()):
                    f.write(f"{act.objectName()}\n")

        # 4. Dump all brush preset names to /tmp/krita_brushes.txt: "dump_brushes"
        elif cmd == "dump_brushes":
            with open("/tmp/krita_brushes.txt", "w") as f:
                for name in sorted(app.resources("preset").keys()):
                    f.write(f"{name}\n")

        # 5. Default: trigger any Krita action by objectName (e.g. "mirror_canvas")
        else:
            action = app.action(cmd)
            if action:
                action.trigger()

Krita.instance().addExtension(TabletPipeExtension(Krita.instance()))
EOF
