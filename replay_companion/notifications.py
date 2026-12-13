"""Optional Windows toast delivery with a pollable web-UI fallback queue."""
import base64
import json
import os
import subprocess
import sys
import threading
import time
from collections import deque


# Never put course names or messages in a command string. Use text nodes,
# with UTF-8 JSON passed over stdin, and check the Windows notification setting.
_TOAST = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime]
$manager = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Lecture Desk')
$setting = $manager.Setting
if ($null -ne $setting -and $setting.ToString() -ne 'Enabled') { exit 1 }
$inputBytes = [Convert]::FromBase64String([Console]::ReadLine())
$fields = [Text.Encoding]::UTF8.GetString($inputBytes) | ConvertFrom-Json
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text/><text/></binding></visual></toast>')
$nodes = $xml.GetElementsByTagName('text')
$nodes.Item(0).InnerText = $fields.title
$nodes.Item(1).InnerText = $fields.message
$manager.Show([Windows.UI.Notifications.ToastNotification]::new($xml))
# Unregistered desktop apps may have no readable Setting. Also notify on the web.
if ($null -eq $setting) { exit 2 }
"""


class NotificationManager:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.lock = threading.Lock()
        self.events = deque(maxlen=40)
        self.next_id = 1
        self.native_available = sys.platform == "win32"

    @staticmethod
    def _toast(title, message):
        if sys.platform != "win32":
            return False
        try:
            exe = os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell",
                               "v1.0", "powershell.exe")
            payload = json.dumps(dict(title=title, message=message), ensure_ascii=False).encode()
            result = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive", "-Command", _TOAST],
                input=base64.b64encode(payload) + b"\n", stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, timeout=4)
            return result.returncode == 0
        except (OSError, KeyError, subprocess.TimeoutExpired):
            return False

    def emit(self, title, message, kind="info"):
        if not self.enabled:
            return None
        native = self._toast(title, message)
        self.native_available = native
        with self.lock:
            event = dict(id=self.next_id, title=str(title)[:100], message=str(message)[:300],
                         kind=kind, native=native, createdAt=time.time())
            self.next_id += 1
            self.events.append(event)
            return event

    def since(self, cursor=0):
        with self.lock:
            return [dict(event) for event in self.events if event["id"] > int(cursor or 0)]
