import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.telegram_voice import LocalVoiceTranscriber, download

try:
    import av
    import faster_whisper
    import numpy as np
except ImportError:
    av = None


def opus(seconds):
    output = io.BytesIO()
    with av.open(output, mode="w", format="ogg") as container:
        stream = container.add_stream("libopus", rate=16000)
        stream.codec_context.layout = "mono"
        for _ in range(seconds * 50):
            frame = av.AudioFrame.from_ndarray(
                np.zeros((1, 320), dtype=np.int16), format="s16", layout="mono")
            frame.sample_rate = 16000
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return output.getvalue()


class TelegramVoiceTests(unittest.TestCase):
    def test_file_download_rejects_unsafe_paths(self):
        for path in ("../secrets.txt", "//example.com/file.oga", "voice/a.oga?key=x",
                     "https://example.com/a.oga", None):
            with self.subTest(path=path), self.assertRaises(ValueError):
                download("token", path)

    @unittest.skipIf(av is None, "optional audio dependencies not installed")
    def test_opus_is_decoded_and_transcribed_without_model_download(self):
        with patch.object(faster_whisper, "WhisperModel") as model:
            model.return_value.transcribe.return_value = ([SimpleNamespace(text=" hello ")], None)
            text = LocalVoiceTranscriber().transcribe(opus(1))
        self.assertEqual(text, "hello")
        self.assertTrue(model.call_args.kwargs["local_files_only"])
        self.assertEqual(len(model.return_value.transcribe.call_args.args[0]), 16000)

    @unittest.skipIf(av is None, "optional audio dependencies not installed")
    def test_decoded_audio_limit_is_enforced_even_if_metadata_is_wrong(self):
        with patch.object(faster_whisper, "WhisperModel") as model:
            with self.assertRaisesRegex(ValueError, "longer than 60 seconds"):
                LocalVoiceTranscriber().transcribe(opus(61))
            model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
