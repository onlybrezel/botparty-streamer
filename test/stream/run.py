#!/usr/bin/env python3
"""Publish a synthetic camera through a local LiveKit server and decode it as a viewer.

usage: run.py STREAMER VIEWER static|http

static  the streamer gets a fixed token
http    the streamer fetches its token from examples/token-backend-node
"""
import json
import os
import secrets
import subprocess as sp
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

FRAMES = 35
ROOM = "robot-review"
IDENTITY = "robot-media:review:rear"
TRACK = "camera.rear"
NODE_IP = "192.0.2.10"
LIVEKIT = "127.0.0.1:17880"
ISSUER = "http://127.0.0.1:18088"
HEALTH = "http://127.0.0.1:19090"
NETWORK = (
    "ip link set lo up && ip link add test0 type dummy && "
    f"ip addr add {NODE_IP}/24 dev test0 && ip link set test0 up && exec \"$@\""
)
TOKENS = """
import {AccessToken} from 'livekit-server-sdk';
const {LIVEKIT_API_KEY: key, LIVEKIT_API_SECRET: secret, ROOM: room, IDENTITY: publisher} = process.env;
const token = (identity, canPublish) => {
  const t = new AccessToken(key, secret, {identity, ttl: '2m'});
  t.addGrant({room, roomJoin: true, canPublish, canSubscribe: !canPublish, canPublishData: false});
  return t.toJwt();
};
console.log(JSON.stringify({publisher: await token(publisher, true), viewer: await token('user-review', false)}));
"""

procs = {}


def start(work, name, cmd, env=None, cwd=None):
    with open(work / f"{name}.log", "w") as log:
        procs[name] = sp.Popen(cmd, cwd=cwd or work, stdout=log, stderr=sp.STDOUT,
                               env={"PATH": os.environ["PATH"], **(env or {})})
    return procs[name]


def wait_for(what, check, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for name, proc in procs.items():
            if proc.poll() not in (None, 0):
                raise RuntimeError(f"{name} exited with {proc.returncode}")
        try:
            if check():
                return
        except OSError:
            pass
        time.sleep(0.05)
    raise RuntimeError(f"timeout waiting for {what}")


def get(url):
    return urllib.request.urlopen(url, timeout=2).read()


def expect(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(work, streamer, viewer, mode):
    backend = Path(__file__).resolve().parents[2] / "examples/token-backend-node"
    key, secret, bearer = "local", secrets.token_hex(24), secrets.token_hex(24)
    auth = {"LIVEKIT_API_KEY": key, "LIVEKIT_API_SECRET": secret}

    config = {"port": 17880, "bind_addresses": ["127.0.0.1"], "keys": {key: secret},
              "rtc": {"node_ip": NODE_IP, "use_external_ip": False, "udp_port": 17882, "tcp_port": 17881}}
    start(work, "livekit", [os.environ.get("LIVEKIT_SERVER", "livekit-server")], {"LIVEKIT_CONFIG": json.dumps(config)})
    tokens = json.loads(sp.check_output(
        ["node", "--input-type=module", "-e", TOKENS], cwd=backend,
        env={"PATH": os.environ["PATH"], "ROOM": ROOM, "IDENTITY": IDENTITY, **auth}))

    if mode == "http":
        start(work, "issuer", ["node", "server.js"], {**auth, "PORT": "18088", "TOKEN_ISSUER_BEARER": bearer}, backend)
        wait_for("token issuer", lambda: get(f"{ISSUER}/healthz"))
        try:
            urllib.request.urlopen(urllib.request.Request(f"{ISSUER}/token", data=b"{}"))
            raise RuntimeError("token issued without authorization")
        except urllib.error.HTTPError as err:
            expect(err.code == 401, f"token issuer answered {err.code} instead of 401")
        token_env = {"TOKEN_ENDPOINT": f"{ISSUER}/token", "TOKEN_AUTH_BEARER": bearer}
    else:
        token_env = {"LK_TOKEN": tokens["publisher"]}

    wait_for("livekit", lambda: get(f"http://{LIVEKIT}/"))
    common = {"LK_URL": f"ws://{LIVEKIT}", "LK_IDENTITY": IDENTITY, "LK_TRACK_NAME": TRACK}
    publisher = start(work, "streamer", [streamer], {
        **common, **token_env, "LK_ROOM": ROOM, "VIDEO_FPS": "15",
        "INPUT_LISTEN_ADDR": "127.0.0.1:15004", "HEALTH_ADDR": "127.0.0.1:19090"})
    wait_for("streamer", lambda: "livekit connected:" in (work / "streamer.log").read_text())
    expect(json.loads(get(f"{HEALTH}/health"))["status"] == "ok", "streamer is not healthy")

    received = work / "received.h264"
    watcher = start(work, "viewer", [viewer], {**common, "LK_TOKEN": tokens["viewer"], "OUTPUT": str(received)})
    wait_for("viewer", lambda: "viewer connected" in (work / "viewer.log").read_text())
    source = start(work, "ffmpeg", [
        "ffmpeg", "-nostdin", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15",
        "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-tune", "zerolatency",
        "-frames:v", "75", "-g", "15", "-bf", "0", "-f", "h264", "tcp://127.0.0.1:15004?tcp_nodelay=1"])
    expect(watcher.wait(timeout=30) == 0, "viewer failed")
    expect(source.wait(timeout=15) == 0, "ffmpeg failed")

    hashes = sp.check_output(["ffmpeg", "-nostdin", "-loglevel", "error", "-xerror", "-i", str(received),
                              "-f", "framemd5", "-"], text=True)
    decoded = sum(line.startswith("0,") for line in hashes.splitlines())
    metrics = dict(line.split(" ", 1) for line in get(f"{HEALTH}/metrics").decode().splitlines()
                   if line and not line.startswith("#"))
    published = int(metrics["botparty_frames_published_total"])
    print(f"{mode}: {published} published, {FRAMES} received, {decoded} decoded")
    expect(decoded == FRAMES and published >= FRAMES, "frames missing")

    publisher.terminate()
    expect(publisher.wait(timeout=10) == 0, "streamer did not stop cleanly")


def main():
    if len(sys.argv) != 4 or sys.argv[3] not in ("static", "http"):
        sys.exit(__doc__)
    if os.environ.get("STREAM_TEST_NETNS") != "1":
        # A private network namespace keeps the fixed ports free and allows parallel runs.
        os.environ["STREAM_TEST_NETNS"] = "1"
        os.execvp("unshare", ["unshare", "-Urn", "sh", "-c", NETWORK, "sh", sys.executable, __file__, *sys.argv[1:]])

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        try:
            run(work, os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2]), sys.argv[3])
        except Exception:
            for log in sorted(work.glob("*.log")):
                print(f"--- {log.name}\n{log.read_text()[-3000:]}", file=sys.stderr)
            raise
        finally:
            for proc in reversed(procs.values()):
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=4)
                    except sp.TimeoutExpired:
                        proc.kill()
                        proc.wait()


if __name__ == "__main__":
    main()
