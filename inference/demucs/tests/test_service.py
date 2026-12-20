from io import BytesIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import soundfile
import torch

import main


class SeparatorTests(unittest.TestCase):
    def test_default_uses_sequential_segments(self):
        with (
            patch.object(main, "_separator", None),
            patch.object(main, "DEVICE", "cpu"),
            patch.dict(os.environ, {"DEMUCS_SEGMENT_SECONDS": "", "DEMUCS_JOBS": "0"}),
            patch.object(main, "Separator") as factory,
        ):
            main._get_separator()
            main._get_separator()
            factory.assert_called_once_with(
                model="htdemucs", device="cpu", shifts=1, overlap=0.25,
                split=True, segment=None, jobs=0,
            )

    def test_custom_segment_length(self):
        with (
            patch.object(main, "_separator", None),
            patch.object(main, "DEVICE", "cpu"),
            patch.dict(os.environ, {"DEMUCS_SEGMENT_SECONDS": "4", "DEMUCS_JOBS": "0"}),
            patch.object(main, "Separator") as factory,
        ):
            main._get_separator()
            self.assertEqual(factory.call_args.kwargs["segment"], 4)

    def test_rejects_segment_over_model_limit(self):
        with (
            patch.object(main, "_separator", None),
            patch.dict(os.environ, {"DEMUCS_SEGMENT_SECONDS": "10"}),
            self.assertRaises(ValueError),
        ):
            main._get_separator()

    def test_cuda_requested_but_unavailable_fails_startup(self):
        with (
            patch.object(main, "_separator", None),
            patch.object(main, "DEVICE", "cuda"),
            patch.dict(os.environ, {"DEMUCS_SEGMENT_SECONDS": "", "DEMUCS_JOBS": "0"}),
            patch.object(torch.cuda, "is_available", return_value=False),
            self.assertRaisesRegex(RuntimeError, "CUDA requested"),
        ):
            main._get_separator()

    def test_zip_contains_four_aligned_pcm24_flacs_with_shared_gain(self):
        class FakeSeparator:
            audio_channels = 2
            samplerate = 44100

            def separate_audio_file(self, _path):
                return None, {
                    stem: torch.full((2, 4096), 2.0 if stem == "vocals" else 0.5)
                    for stem in main.STEM_NAMES
                }

        with tempfile.TemporaryDirectory() as directory:
            work_dir = Path(directory)
            output_dir = work_dir / "stems"
            output_dir.mkdir()
            zip_path = work_dir / "stems.zip"

            with (
                patch.object(main, "_get_separator", return_value=FakeSeparator()),
                patch.object(main.subprocess, "run"),
            ):
                main._run_separation(work_dir / "input_audio", output_dir, zip_path)

            with zipfile.ZipFile(zip_path) as archive:
                self.assertEqual(set(archive.namelist()), {f"{name}.flac" for name in main.STEM_NAMES})
                for stem in main.STEM_NAMES:
                    info = soundfile.info(BytesIO(archive.read(f"{stem}.flac")))
                    self.assertEqual(info.format, "FLAC")
                    self.assertEqual(info.subtype, "PCM_24")
                    self.assertEqual((info.frames, info.channels, info.samplerate), (4096, 2, 44100))
                drums, _ = soundfile.read(BytesIO(archive.read("drums.flac")))
                self.assertAlmostEqual(float(drums[0, 0]), 0.25, places=6)


if __name__ == "__main__":
    unittest.main()
