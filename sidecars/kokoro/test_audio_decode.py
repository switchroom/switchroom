"""faster-whisper must be able to open an audio file with the pinned `av`.

av 19 dropped an option that faster-whisper 1.2.1 passes to av.open. Every transcription then failed,
while the rest of the unit tests passed. Runs in the built image; needs no model and no network.
"""
import io
import unittest
import wave


class AudioDecodeTests(unittest.TestCase):
    def test_faster_whisper_decodes_a_wav_file(self):
        from faster_whisper.audio import decode_audio

        clip = io.BytesIO()
        with wave.open(clip, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(b"\x00\x10" * 8000)
        clip.seek(0)
        self.assertEqual(len(decode_audio(clip)), 8000)


if __name__ == "__main__":
    unittest.main()
