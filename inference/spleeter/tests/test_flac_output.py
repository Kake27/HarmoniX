from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import numpy as np
import soundfile
from spleeter.audio.ffmpeg import FFMPEGProcessAudioAdapter

from main import _run_separation


class FlacOutputTests(unittest.TestCase):
    def test_separation_zip_contains_decodable_24_bit_flac(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            work_dir = Path(temporary_directory)
            input_path = work_dir / "input_audio"
            input_path.write_bytes(b"test audio")
            output_dir = work_dir / "stems"
            output_dir.mkdir()
            zip_path = work_dir / "stems.zip"
            waveform = np.zeros((4096, 2), dtype=np.float32)

            class FakeSeparator:
                def separate_to_file(self, **kwargs) -> None:
                    kwargs["audio_adapter"].save(
                        output_dir / "vocals.flac",
                        waveform,
                        44100,
                        codec="flac",
                    )

            with (
                patch("main._get_separator", return_value=FakeSeparator()),
                patch.object(FFMPEGProcessAudioAdapter, "__init__", return_value=None),
            ):
                _run_separation(input_path, output_dir, zip_path)

            with zipfile.ZipFile(zip_path) as archive:
                flac_bytes = archive.read("vocals.flac")

            info = soundfile.info(BytesIO(flac_bytes))
            self.assertEqual(info.format, "FLAC")
            self.assertEqual(info.subtype, "PCM_24")
            self.assertEqual(info.samplerate, 44100)
            self.assertEqual(info.channels, 2)


if __name__ == "__main__":
    unittest.main()
