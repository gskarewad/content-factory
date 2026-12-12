import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from local_image import LocalImageGenerator


class LocalImageTest(unittest.TestCase):
    def test_existing_defaults_do_not_enable_quantization(self):
        torch = types.ModuleType("torch")
        torch.cuda = types.SimpleNamespace(is_available=lambda: True)
        torch.bfloat16 = "bf16"
        pipeline = MagicMock()
        diffusers = types.ModuleType("diffusers")
        diffusers.FluxPipeline = MagicMock()
        diffusers.FluxPipeline.from_pretrained.return_value = pipeline
        with patch.dict(sys.modules, {"torch": torch, "diffusers": diffusers}), \
             patch.dict("os.environ", {}, clear=True):
            generator = LocalImageGenerator({"cpu_offload": True})
        kwargs = diffusers.FluxPipeline.from_pretrained.call_args.kwargs
        self.assertNotIn("transformer", kwargs)
        self.assertNotIn("local_files_only", kwargs)
        pipeline.enable_model_cpu_offload.assert_called_once()
        self.assertEqual(generator.sizes["landscape"], (1344, 768))

    def test_nf4_loads_quantized_transformer_and_text_encoder_offline(self):
        torch = types.ModuleType("torch")
        torch.cuda = types.SimpleNamespace(is_available=lambda: True)
        torch.bfloat16 = "bf16"
        diffusers = types.ModuleType("diffusers")
        diffusers.FluxPipeline = MagicMock()
        diffusers.FluxTransformer2DModel = MagicMock()
        diffusers.BitsAndBytesConfig = MagicMock()
        transformers = types.ModuleType("transformers")
        transformers.T5EncoderModel = MagicMock()
        transformers.BitsAndBytesConfig = MagicMock()
        with patch.dict(sys.modules, {"torch": torch, "diffusers": diffusers, "transformers": transformers}), \
             patch.dict("os.environ", {"HF_HUB_OFFLINE": "1"}):
            LocalImageGenerator({"quantization": "nf4", "cpu_offload": False, "revision": "abc"})
        for model in (diffusers.FluxTransformer2DModel, transformers.T5EncoderModel):
            self.assertTrue(model.from_pretrained.call_args.kwargs["local_files_only"])
            self.assertEqual(model.from_pretrained.call_args.kwargs["revision"], "abc")
        self.assertIn("transformer", diffusers.FluxPipeline.from_pretrained.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()
