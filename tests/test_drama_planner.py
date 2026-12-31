import json
import sys
import tempfile
import unittest
import yaml
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline.planner import GeminiPlanner
from pipeline.schemas import DramaPlan, PlannerRequest


class DramaPlannerTest(unittest.TestCase):
    @staticmethod
    def mock_planner():
        config = yaml.safe_load((ROOT / "configs" / "config.yaml").read_text())
        config["mode"] = "mock"
        return GeminiPlanner(config)

    def test_mock_plan_validates_and_checkpoints(self):
        planner = self.mock_planner()
        request = PlannerRequest(
            premise="A contract marriage exposes a billionaire family's secret",
            target_minutes=30,
        )
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "script.json"
            first = planner.plan(request, output)
            second = planner.plan(request, output)
            self.assertEqual(first, second)
            self.assertEqual(json.loads(output.read_text())["schema_version"], "1.0")

    def test_structured_production_response_is_parsed(self):
        expected = GeminiPlanner._mock_plan(
            PlannerRequest(
                premise="A secret heir returns during an arranged marriage",
                target_minutes=30,
            )
        )

        class Models:
            def generate_content(self, **_kwargs):
                return type("Response", (), {"parsed": expected.model_dump(), "text": None})()

        planner = GeminiPlanner({"mode": "production", "gemini": {"retry_attempts": 1}},
                                models=Models())
        actual = planner.plan(PlannerRequest(
            premise="A secret heir returns during an arranged marriage",
            target_minutes=30,
        ))
        self.assertEqual(actual, expected)

    def test_unknown_dialogue_character_is_rejected(self):
        plan = GeminiPlanner._mock_plan(
            PlannerRequest(
                premise="A secret heir returns during an arranged marriage",
                target_minutes=30,
            )
        ).model_dump()
        plan["scenes"][0]["dialogue"][0]["character_id"] = "missing"
        with self.assertRaises(ValueError):
            DramaPlan.model_validate(plan)

    def test_short_plan_requires_enough_dialogue_words(self):
        class Models:
            calls = 0

            def generate_content(self, **_kwargs):
                self.calls += 1
                plan = GeminiPlanner._mock_plan(PlannerRequest(
                    premise="A secret heir returns during an arranged marriage",
                    target_minutes=0.5,
                )).model_dump()
                if self.calls == 1:
                    for scene in plan["scenes"]:
                        for line in scene["dialogue"]:
                            line["text"] = "Wait."
                else:
                    for scene in plan["scenes"]:
                        for line in scene["dialogue"]:
                            line["text"] = "Yes."
                    words = ["reveal"] * 70
                    plan["scenes"][0]["dialogue"][0]["text"] = " ".join(words)
                return type("Response", (), {"parsed": plan, "text": None})()

        models = Models()
        planner = GeminiPlanner({"mode": "production", "gemini": {"retry_attempts": 2}},
                                models=models)
        plan = planner.plan(PlannerRequest(
            premise="A secret heir returns during an arranged marriage",
            target_minutes=0.5,
        ))
        self.assertEqual(models.calls, 2)
        self.assertGreater(sum(
            len(line.text.split()) for scene in plan.scenes for line in scene.dialogue
        ), 60)
        self.assertLessEqual(sum(
            len(line.text.split()) for scene in plan.scenes for line in scene.dialogue
        ), 75)

    def test_checkpoint_is_invalidated_for_changed_target_duration(self):
        planner = self.mock_planner()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "script.json"
            planner.plan(PlannerRequest(
                premise="A secret heir returns during an arranged marriage",
                target_minutes=30,
            ), output)
            with self.assertRaisesRegex(RuntimeError, "different planning request"):
                planner.plan(PlannerRequest(
                    premise="A secret heir returns during an arranged marriage",
                    target_minutes=45,
                ), output)


if __name__ == "__main__":
    unittest.main()
