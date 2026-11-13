"""Voice regression set: record your own voice once, re-check it after every matching change.

    venv\\Scripts\\python.exe scripts\\voice_regression.py --record          # record the default phrases
    venv\\Scripts\\python.exe scripts\\voice_regression.py --record "เปิดโน้ตแพด" "เปิด edge"
    venv\\Scripts\\python.exe scripts\\voice_regression.py                   # transcribe + check all samples
    venv\\Scripts\\python.exe scripts\\voice_regression.py --db              # check with your aliases / apps

Samples live in tests/voice_samples/ (git-ignored: it is your voice). Each sample stores
what you meant to say; the expected command is what AutoH does with that typed text.
A sample passes when the recording leads to the same command (action + target).
"""
import argparse
import json
import os
import sys
import time
import wave

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "app"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

from voice.pipeline import interpret_detail  # noqa: E402

SAMPLES = os.path.join(ROOT, "tests", "voice_samples")
MANIFEST = os.path.join(SAMPLES, "manifest.json")
RATE = 16000

# Words that went wrong in manual tests, plus one of each command kind.
DEFAULT_PHRASES = [
    "เปิดโน้ตแพด", "เปิด edge", "เปิดเครื่องคิดเลข", "เปิดไลน์", "เปิด chrome", "เปิด vs code",
    "เปิดยูทูบ", "เปิดเพลง ขี้หึง", "ค้นหาราคาทอง", "เปิดโฟลเดอร์ดาวน์โหลด", "ตั้งค่าไวไฟ",
    "เสียงสามสิบ", "เพิ่มเสียง", "ปิดเสียง", "เพลงถัดไป", "หยุดเพลง", "ความสว่างห้าสิบ",
    "ล็อกเครื่อง", "ปิด notepad", "เปิดไลน์กับ chrome",
]


def signature(text: str, ctx) -> list[str]:
    """Comparable result of a command: ["open_app:Notepad", ...] or ["?:<reason>"]."""
    resolved, rejected = interpret_detail(text, ctx)
    out = []
    for item in resolved:
        args = item.action.args
        target = args.get("name") or args.get("site") or args.get("query") or args.get("page") \
            or args.get("key") or args.get("level") or args.get("delta") or args.get("on")
        out.append(f"{item.action.name}:{target}")
    return out or [f"?:{rejected[0]}" if rejected else "?"]


def load_manifest() -> list[dict]:
    if not os.path.isfile(MANIFEST):
        return []
    with open(MANIFEST, encoding="utf-8") as f:
        return json.load(f)


def save_manifest(items: list[dict]) -> None:
    os.makedirs(SAMPLES, exist_ok=True)
    with open(MANIFEST, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def write_wav(path: str, audio: np.ndarray) -> None:
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


def read_wav(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32767


def record(phrases: list[str]) -> None:
    from voice.recorder import PushToTalkRecorder

    items = load_manifest()
    recorder = PushToTalkRecorder()
    print("Enter = start, Enter = stop. 's' + Enter skips a phrase, 'q' + Enter quits.\n")
    for phrase in phrases:
        if input(f'พูด: "{phrase}"  [Enter เริ่ม] ').strip().lower() in ("s", "q"):
            continue
        recorder.start()
        input("   ● กำลังอัด... (Enter = หยุด) ")
        audio = recorder.stop()
        if len(audio) < 0.3 * RATE:
            print("   สั้นเกินไป ข้าม")
            continue
        name = f"{int(time.time() * 1000)}.wav"
        os.makedirs(SAMPLES, exist_ok=True)
        write_wav(os.path.join(SAMPLES, name), audio)
        items.append({"file": name, "say": phrase})
        save_manifest(items)
        print(f"   saved {name} ({len(audio) / RATE:.1f}s)")
    print(f"\n{len(items)} samples in {SAMPLES}")


def check(use_db: bool) -> int:
    from voice.transcriber import Transcriber
    from voice_repl import build_context

    items = load_manifest()
    if not items:
        print(f"No samples. Record some first: --record  ({SAMPLES})")
        return 1
    print("Scanning apps / loading model...")
    ctx = build_context(use_db, dry_run=True)
    transcriber = Transcriber()
    transcriber.warm_up().join()
    if transcriber.error:
        sys.exit(transcriber.error)

    passed = 0
    for item in items:
        path = os.path.join(SAMPLES, item["file"])
        if not os.path.isfile(path):
            print(f"  missing {item['file']}")
            continue
        heard = transcriber.transcribe(read_wav(path))
        expected, got = signature(item["say"], ctx), signature(heard, ctx)
        ok = expected == got
        passed += ok
        mark = "✓" if ok else "✗"
        print(f"  {mark} \"{item['say']}\" -> ได้ยิน \"{heard}\"" + ("" if ok else f"\n      expected {expected}\n      got      {got}"))
    total = len(items)
    print(f"\n{passed}/{total} passed ({100 * passed / total:.0f}%)")
    return 0 if passed == total else 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", nargs="*", metavar="PHRASE",
                        help="record phrases (none given: the default list)")
    parser.add_argument("--db", action="store_true", help="use your autoh.db (aliases, apps, modes)")
    opts = parser.parse_args()
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8")
    if opts.record is not None:
        record(opts.record or DEFAULT_PHRASES)
        return 0
    return check(opts.db)


if __name__ == "__main__":
    sys.exit(main())
