import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from main import _ensure_model_weights, app, lifespan
from spleeter.model.provider import ModelProvider


class CountingModelProvider(ModelProvider):
    def __init__(self) -> None:
        self.download_count = 0

    def download(self, name: str, path: str) -> None:
        self.download_count += 1
        Path(path, "weights.bin").write_bytes(b"model weights")


class ModelCacheTests(unittest.TestCase):
    def _ensure_with_provider(
        self,
        root: str,
        provider: CountingModelProvider,
    ) -> Path:
        with (
            patch.object(ModelProvider, "DEFAULT_MODEL_PATH", root),
            patch("main.load_configuration", return_value={"model_dir": "4stems"}),
            patch("main.ModelProvider.default", return_value=provider),
        ):
            return _ensure_model_weights()

    def test_application_startup_ensures_weights(self) -> None:
        with patch("main._ensure_model_weights") as ensure_weights:
            async def run_lifespan() -> None:
                async with lifespan(app):
                    pass

            asyncio.run(run_lifespan())

        ensure_weights.assert_called_once()

    def test_downloads_once_and_reuses_cached_weights(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            provider = CountingModelProvider()

            first_path = self._ensure_with_provider(root, provider)
            second_path = self._ensure_with_provider(root, provider)

            self.assertEqual(first_path, second_path)
            self.assertEqual(provider.download_count, 1)
            self.assertTrue((first_path / ModelProvider.MODEL_PROBE_PATH).is_file())

    def test_removes_incomplete_cache_before_retrying_download(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            model_directory = Path(root, "4stems")
            model_directory.mkdir()
            partial_file = model_directory / "partial.bin"
            partial_file.write_bytes(b"incomplete")
            provider = CountingModelProvider()

            model_path = self._ensure_with_provider(root, provider)

            self.assertFalse(partial_file.exists())
            self.assertTrue((model_path / "weights.bin").is_file())
            self.assertTrue((model_path / ModelProvider.MODEL_PROBE_PATH).is_file())
            self.assertEqual(provider.download_count, 1)


if __name__ == "__main__":
    unittest.main()
