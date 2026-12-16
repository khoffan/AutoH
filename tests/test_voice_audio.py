import os
import sys
import tempfile
import unittest
import wave

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "app"))

from voice.recorder import PushToTalkRecorder, RecorderError  # noqa: E402
from voice.transcriber import Transcriber, TranscriberUnavailable, asr_threads, find_model_files  # noqa: E402

BENCH_WAV = os.path.join(ROOT, "bench", "audio", "14.wav")   # "ค้นหาราคาทอง"


class FakeStream:
    def __init__(self, callback, chunks):
        self.callback, self.chunks, self.closed = callback, chunks, False

    def start(self):
        for chunk in self.chunks:
            self.callback(chunk.reshape(-1, 1), len(chunk), None, None)

    def stop(self):
        pass

    def close(self):
        self.closed = True


class RecorderTest(unittest.TestCase):
    def test_collects_audio_in_memory(self):
        chunks = [np.full(1600, 0.1, dtype=np.float32), np.full(1600, 0.2, dtype=np.float32)]
        streams = []
        rec = PushToTalkRecorder(lambda cb: streams.append(FakeStream(cb, chunks)) or streams[-1])
        rec.start()
        self.assertTrue(rec.is_recording)
        audio = rec.stop()
        self.assertFalse(rec.is_recording)
        self.assertEqual(audio.shape, (3200,))
        self.assertEqual(audio.dtype, np.float32)
        self.assertTrue(streams[0].closed)

    def test_stop_without_start_is_empty(self):
        self.assertEqual(len(PushToTalkRecorder(lambda cb: None).stop()), 0)

    def test_max_seconds_drops_late_audio(self):
        rec = PushToTalkRecorder(lambda cb: FakeStream(cb, [np.ones(10, np.float32)]), max_seconds=-1)
        rec.start()
        self.assertEqual(len(rec.stop()), 0)

    def test_no_microphone(self):
        def broken(cb):
            raise OSError("Error querying device -1")
        with self.assertRaises(RecorderError):
            PushToTalkRecorder(broken).start()


class TranscriberTest(unittest.TestCase):
    def test_missing_model_is_reported_not_crashing(self):
        empty = tempfile.mkdtemp()
        self.assertIsNone(find_model_files([empty]))
        t = Transcriber(files=None)
        t._files = None
        import voice.transcriber as mod
        original = mod.find_model_files
        mod.find_model_files = lambda dirs=None: None
        try:
            with self.assertRaises(TranscriberUnavailable):
                t.transcribe(np.zeros(16000, np.float32))
            self.assertIn("model", t.error)
            t.warm_up().join()   # must not raise either
        finally:
            mod.find_model_files = original

    def test_prefers_int8(self):
        folder = tempfile.mkdtemp()
        for name in ("vocab.json", "encoder-fastconformer-quran-ar.onnx",
                     "decoder_joint-fastconformer-quran-ar.onnx",
                     "encoder-fastconformer-quran-ar-int8.onnx",
                     "decoder_joint-fastconformer-quran-ar-int8.onnx"):
            open(os.path.join(folder, name), "w").close()
        encoder, decoder, _ = find_model_files([folder])
        self.assertTrue(encoder.endswith("-int8.onnx") and decoder.endswith("-int8.onnx"))

    def test_silence_is_empty_text(self):
        self.assertEqual(Transcriber(files=("x", "y", "z")).transcribe(np.zeros(100, np.float32)), "")

    @unittest.skipUnless(find_model_files() and os.path.isfile(BENCH_WAV),
                         "needs models/typhoon-asr-realtime and bench/audio recordings")
    def test_real_model_on_recording(self):
        with wave.open(BENCH_WAV, "rb") as f:
            audio = np.frombuffer(f.readframes(f.getnframes()), np.int16).astype(np.float32) / 32768
        import onnxruntime as ort
        before = ort.SessionOptions
        t = Transcriber()
        t.warm_up().join()
        self.assertIsNone(t.error)
        self.assertIn("ราคา", t.transcribe(audio))
        self.assertIs(ort.SessionOptions, before)   # class put back after loading
        for session in (t._model.encoder_session, t._model.decoder_session):
            options = session.get_session_options()
            self.assertEqual(options.intra_op_num_threads, asr_threads())
            self.assertEqual(options.get_session_config_entry("session.intra_op.allow_spinning"), "0")


class AsrThreadsTest(unittest.TestCase):
    def test_four_threads_at_most_half_the_cores(self):
        self.assertEqual(asr_threads(20), 4)
        self.assertEqual(asr_threads(8), 4)
        self.assertEqual(asr_threads(4), 2)
        self.assertEqual(asr_threads(2), 1)
        self.assertEqual(asr_threads(1), 1)

    def test_options_class_restored_when_loading_fails(self):
        import onnxruntime as ort
        from unittest import mock
        original = ort.SessionOptions
        seen = []

        def broken(**kwargs):
            seen.append(ort.SessionOptions().intra_op_num_threads)
            raise RuntimeError("corrupt model")
        with mock.patch("pythaiasr.typhoon.FastConformerRNNT", side_effect=broken):
            t = Transcriber(files=("enc", "dec", "vocab"))
            with self.assertRaises(TranscriberUnavailable):
                t.transcribe(np.zeros(16000, np.float32))
        self.assertEqual(seen, [asr_threads()])   # pythaiasr saw the tuned options
        self.assertIs(ort.SessionOptions, original)


if __name__ == "__main__":
    unittest.main()
