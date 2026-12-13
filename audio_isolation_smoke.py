"""Verify experimental player audio isolation with local synthetic media only."""
import base64
import json
import math
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

import numpy as np

from replay_companion.browser import CDPClient, find_browser

ROOT = Path(__file__).resolve().parent
PLAYER_AUDIO = (ROOT / "replay_companion" / "player_audio.js").read_text(encoding="utf-8")
PAGE = r"""<!doctype html>
<meta charset="utf-8">
<title>Local player audio isolation test</title>
<video id="target" width="320" height="180" controls></video>
<script>
window.testReady = false;
window.testError = null;
window.testStage = "initializing";
window.startDistractor = async () => {
  const context = new AudioContext();
  const oscillator = context.createOscillator();
  oscillator.frequency.value = 1337;
  oscillator.connect(context.destination);
  await context.resume();
  oscillator.start();
  window.distractor = {context, oscillator};
  return {state: context.state};
};
(async () => {
  try {
    const frequency = Number("__FREQUENCY__");
    const canvas = document.createElement('canvas');
    canvas.width = 320;
    canvas.height = 180;
    const paint = canvas.getContext('2d');
    let frame = 0;
    const draw = () => {
      paint.fillStyle = `hsl(${frame++ % 360} 60% 40%)`;
      paint.fillRect(0, 0, canvas.width, canvas.height);
    };
    draw();
    const drawTimer = setInterval(draw, 100);
    const context = new AudioContext();
    const oscillator = context.createOscillator();
    const gain = context.createGain();
    const destination = context.createMediaStreamDestination();
    oscillator.frequency.value = frequency;
    gain.gain.value = 0.3;
    oscillator.connect(gain).connect(destination);
    const stream = new MediaStream([
      ...canvas.captureStream(12).getVideoTracks(),
      ...destination.stream.getAudioTracks()
    ]);
    const video = document.getElementById('target');
    video.loop = true;
    video.srcObject = stream;
    await context.resume();
    oscillator.start();
    await video.play();
    window.testSource = {context, oscillator, drawTimer, stream};
    window.testStage = "ready";
    window.testReady = true;
  } catch (error) {
    window.testStage = "failed";
    window.testError = String(error);
  }
})();
</script>"""


def json_url(url):
    with urlopen(url, timeout=1) as response:
        return json.load(response)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def page_url(base, frequency):
    return f"{base}/test?frequency={frequency}"


def loopback_websocket(url):
    parts = urlsplit(url)
    return parts._replace(netloc=f"127.0.0.1:{parts.port}").geturl()


def target_for(port, expected_url, deadline):
    while time.monotonic() < deadline:
        try:
            for target in json_url(f"http://127.0.0.1:{port}/json/list"):
                if target.get("type") == "page" and target.get("url") == expected_url:
                    return target
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    raise TimeoutError(f"Chrome page did not appear: {expected_url}")


def evaluate(client, expression):
    response = client.call("Runtime.evaluate", {
        "expression": expression,
        "awaitPromise": True,
        "returnByValue": True,
    })
    if "exceptionDetails" in response:
        detail = response["exceptionDetails"].get("text", "JavaScript evaluation failed")
        raise RuntimeError(detail)
    return response.get("result", {}).get("value")


def player_audio(client, arguments):
    expression = PLAYER_AUDIO.replace("__ARGS__", json.dumps(arguments, separators=(",", ":")), 1)
    response = evaluate(client, expression)
    if not isinstance(response, dict):
        raise RuntimeError("player audio script returned an invalid response")
    if response.get("error"):
        raise RuntimeError(response["error"])
    return response


def decoded_samples(chunks):
    if not chunks:
        return np.empty(0, dtype=np.int16)
    return np.concatenate([
        np.frombuffer(base64.b64decode(chunk, validate=True), dtype="<i2")
        for chunk in chunks
    ])


def analyze(samples, sample_rate, expected_frequency):
    if len(samples) < sample_rate:
        raise RuntimeError(f"only captured {len(samples)} samples at {sample_rate} Hz")
    values = samples.astype(np.float64)
    spectrum = np.abs(np.fft.rfft(values * np.hanning(len(values))))
    frequencies = np.fft.rfftfreq(len(values), 1 / sample_rate)

    def band_power(center):
        band = np.abs(frequencies - center) <= 35
        return float(np.sum(spectrum[band] ** 2))

    target_power = band_power(expected_frequency)
    other_powers = {
        frequency: band_power(frequency)
        for frequency in (440, 880, 1337) if frequency != expected_frequency
    }
    strongest_other = max(other_powers.values(), default=1e-12)
    isolation_db = 10 * math.log10(max(target_power, 1e-12) / max(strongest_other, 1e-12))
    peak = float(frequencies[np.argmax(spectrum)])
    rms = float(np.sqrt(np.mean(values ** 2)))
    if rms < 100 or isolation_db < 15 or abs(peak - expected_frequency) > 35:
        raise RuntimeError(
            f"{expected_frequency} Hz source failed: peak={peak:.1f} Hz, "
            f"RMS={rms:.1f}, isolation={isolation_db:.1f} dB"
        )
    return peak, rms, isolation_db


def serve_page(handler):
    frequency = parse_qs(urlsplit(handler.path).query).get("frequency", [""])[0]
    if frequency not in ("440", "880") or urlsplit(handler.path).path != "/test":
        handler.send_error(404)
        return
    content = PAGE.replace("__FREQUENCY__", frequency).encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(content)))
    handler.end_headers()
    handler.wfile.write(content)


def terminate(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def run():
    browser = find_browser()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            serve_page(self)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    clients = []
    browser_client = process = profile = None
    try:
        base = f"http://127.0.0.1:{server_port}"
        urls = {frequency: page_url(base, frequency) for frequency in (440, 880)}
        debug_port = free_port()
        profile = tempfile.TemporaryDirectory(prefix="lecture-desk-audio-")
        process = subprocess.Popen([
            browser,
            "--headless=new",
            "--no-first-run",
            "--no-default-browser-check",
            "--autoplay-policy=no-user-gesture-required",
            "--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={debug_port}",
            f"--user-data-dir={profile.name}",
            "--window-size=1280,800",
            urls[440],
        ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        first = target_for(debug_port, urls[440], time.monotonic() + 20)
        browser_client = CDPClient(loopback_websocket(json_url(
            f"http://127.0.0.1:{debug_port}/json/version"
        )["webSocketDebuggerUrl"]), timeout=5)
        browser_client.call("Target.createTarget", {"url": urls[880]})
        second = target_for(debug_port, urls[880], time.monotonic() + 10)
        for target in (first, second):
            client = CDPClient(loopback_websocket(target["webSocketDebuggerUrl"]), timeout=5)
            client.call("Runtime.enable")
            clients.append(client)

        for frequency, client in zip((440, 880), clients):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                status = evaluate(client, "({ready:window.testReady,error:window.testError,stage:window.testStage})")
                if status and status.get("ready"):
                    break
                if status and status.get("error"):
                    raise RuntimeError(status["error"])
                time.sleep(0.2)
            else:
                diagnostic = evaluate(client, "({href:location.href,title:document.title,readyState:document.readyState,body:document.body?.innerText,testReady:window.testReady,testError:window.testError,testStage:window.testStage,video:document.querySelector('video') && {error:document.querySelector('video').error && document.querySelector('video').error.code,readyState:document.querySelector('video').readyState,networkState:document.querySelector('video').networkState,duration:document.querySelector('video').duration}})")
                raise TimeoutError(f"synthetic {frequency} Hz media was not prepared; last state={status!r}; page={diagnostic!r}")

        distractor = evaluate(clients[0], "window.startDistractor()")
        if not distractor or distractor.get("state") != "running":
            raise RuntimeError("simulated unrelated application audio did not start")

        ids = {440: "local-test-440", 880: "local-test-880"}
        captured = {440: [], 880: []}
        sample_rates = {}
        for frequency, client in zip((440, 880), clients):
            response = player_audio(client, {
                "op": "reserve", "id": ids[frequency], "index": 0, "speed": 1,
            })
            if not response.get("ok"):
                raise RuntimeError(f"could not reserve {frequency} Hz player")
            queued = player_audio(client, {"op": "pull", "id": ids[frequency]})
            if queued.get("sampleRate") != 0 or queued.get("chunks"):
                raise RuntimeError(f"reserved {frequency} Hz player returned unexpected audio")
        for frequency, client in zip((440, 880), clients):
            response = player_audio(client, {
                "op": "start", "id": ids[frequency], "index": 0, "speed": 1,
            })
            captured[frequency].extend(response.get("chunks", []))
            if response.get("sampleRate"):
                sample_rates[frequency] = response["sampleRate"]

        for _ in range(20):
            for frequency, client in zip((440, 880), clients):
                response = player_audio(client, {"op": "pull", "id": ids[frequency]})
                captured[frequency].extend(response.get("chunks", []))
                if response.get("sampleRate"):
                    sample_rates[frequency] = response["sampleRate"]
            time.sleep(0.25)

        for frequency, client in zip((440, 880), clients):
            player_audio(client, {"op": "close", "id": ids[frequency]})
            if sample_rates.get(frequency) != 16000:
                raise RuntimeError(
                    f"{frequency} Hz capture used {sample_rates.get(frequency)} Hz, expected 16000 Hz"
                )
            samples = decoded_samples(captured[frequency])
            peak, rms, isolation = analyze(samples, 16000, frequency)
            print(
                f"{frequency} Hz player: {len(samples)} samples, peak {peak:.1f} Hz, "
                f"RMS {rms:.1f}, isolation {isolation:.1f} dB"
            )
        print("PASS: player audio streams remained distinct from each other and the 1337 Hz distractor.")
    finally:
        for client in clients:
            client.close()
        if browser_client:
            browser_client.close()
        terminate(process)
        if profile:
            profile.cleanup()
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
