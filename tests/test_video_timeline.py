import asyncio
import os
import sys
import types
import unittest
from unittest.mock import patch

import numpy as np

_dotenv_stub = types.ModuleType("dotenv")
_dotenv_stub.load_dotenv = lambda **_kwargs: False
with patch.dict(sys.modules, {"dotenv": _dotenv_stub}):
    import config
    import core
    import main


class _EncodedFrame:
    def tobytes(self):
        return b"jpeg-frame"


class _FakeCapture:
    def __init__(self, path):
        self.path = path
        self.frame_index = 0

    def isOpened(self):
        return True

    def get(self, prop):
        if prop == 1:
            return 1000
        if prop == 2:
            return 25.0
        return 0

    def set(self, _prop, value):
        self.frame_index = int(value)
        return True

    def read(self):
        return True, np.zeros((4, 4, 3), dtype=np.uint8)

    def release(self):
        pass


class _FakeCompletions:
    async def create(self, **_kwargs):
        message = types.SimpleNamespace(content=(
            '{"decision":"allow","is_checkable":true,"agent_query":"",'
            '"atomic_claims":[],"is_time_sensitive":false}'
        ))
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=message)]
        )


class VideoTimelineTests(unittest.TestCase):
    def test_video_sampling_ignores_three_frame_override_and_cleans_temp_file(self):
        captures = []

        def make_capture(path):
            capture = _FakeCapture(path)
            captures.append(capture)
            return capture

        fake_cv2 = types.SimpleNamespace(
            CAP_PROP_FRAME_COUNT=1,
            CAP_PROP_FPS=2,
            CAP_PROP_POS_FRAMES=3,
            IMWRITE_JPEG_QUALITY=4,
            VideoCapture=make_capture,
            imencode=lambda *_args: (True, _EncodedFrame()),
        )

        with patch.dict(sys.modules, {"cv2": fake_cv2}):
            frames = main.extract_video_keyframes_with_timestamps(
                b"video", num_frames=3
            )

        self.assertEqual(len(frames), 16)
        self.assertEqual(frames[0]["frame_index"], 0)
        self.assertEqual(frames[-1]["frame_index"], 999)
        self.assertLessEqual(
            max(
                frames[index + 1]["frame_index"] - frames[index]["frame_index"]
                for index in range(len(frames) - 1)
            ),
            67,
        )
        self.assertFalse(os.path.exists(captures[0].path))

    def test_video_upload_includes_every_sampled_keyframe_and_local_transcript(self):
        keyframes = [
            {
                "bytes": b"jpeg-frame",
                "timestamp_sec": float(index * 2),
                "timestamp_str": f"00:{index * 2:02d}",
                "frame_index": index,
            }
            for index in range(16)
        ]
        with (
            patch.object(main, "extract_video_keyframes_with_timestamps", return_value=keyframes),
            patch.object(main.audio_transcriber, "extract_audio_from_video_ffmpeg", return_value=b"wav"),
            patch.object(
                main.audio_transcriber,
                "process_audio_input_with_timestamps",
                return_value=("recognized speech", [{"start": 0, "end": 1, "text": "spoken words"}], "acoustic profile", {}),
            ),
            patch.object(
                main.audio_transcriber,
                "generate_timestamped_transcript_text",
                return_value="[00:00 -> 00:01] spoken words",
            ),
        ):
            content, transcript = main.process_uploaded_file(
                "clip.mp4", b"video", "video/mp4"
            )

        images = [item for item in content if item.get("type") == "image_url"]
        labels = [
            item["text"] for item in content
            if item.get("type") == "text" and "ẢNH KEYFRAME #" in item["text"]
        ]
        self.assertEqual(len(images), 16)
        self.assertEqual(len(labels), 16)
        self.assertIn("Số keyframe trích xuất: 16", content[0]["text"])
        self.assertIn("[00:00 -> 00:01] spoken words", content[-3]["text"])
        self.assertEqual(transcript, "recognized speech")

    def test_gatekeeper_gets_four_spread_out_frames_not_the_full_video_set(self):
        content = [{"type": "text", "text": "video header"}]
        for frame_number in range(1, 17):
            content.extend([
                {"type": "text", "text": f"[ẢNH KEYFRAME #{frame_number}]"},
                {"type": "image_url", "image_url": {"url": str(frame_number)}},
            ])
        content.append({"type": "text", "text": "transcript"})

        gatekeeper_content = core._gatekeeper_media_content(content, max_frames=4)
        selected_images = [
            item["image_url"]["url"]
            for item in gatekeeper_content
            if item.get("type") == "image_url"
        ]
        selected_labels = [
            item["text"]
            for item in gatekeeper_content
            if item.get("type") == "text" and "KEYFRAME" in item["text"]
        ]

        self.assertEqual(selected_images, ["1", "6", "11", "16"])
        self.assertEqual(len(selected_labels), 4)
        self.assertEqual(gatekeeper_content[-1]["text"], "transcript")

    def test_context_budget_accepts_eight_and_sixteen_video_frames(self):
        for frame_count in (8, 16):
            content = []
            for frame_number in range(frame_count):
                content.extend([
                    {"type": "text", "text": f"[ẢNH KEYFRAME #{frame_number + 1}]"},
                    {"type": "image_url", "image_url": {"url": str(frame_number)}},
                ])

            fitted_content, _ = core._fit_context_to_token_budget(
                "system prompt", content, "", max_tokens=14000
            )

            fitted_images = [
                item for item in fitted_content
                if item.get("type") == "image_url"
            ]
            self.assertEqual(len(fitted_images), frame_count)

    def test_old_nemotron_default_migrates_to_gemma(self):
        for model_id in (
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:paid",
        ):
            with self.subTest(model_id=model_id):
                self.assertEqual(
                    config.resolve_model_id(model_id),
                    "google/gemma-4-26b-a4b-it",
                )

    def test_uploaded_audio_and_video_metadata_is_recognized(self):
        self.assertEqual(
            core._media_context_types([], [{"type": "audio"}]),
            (True, False),
        )
        self.assertEqual(
            core._media_context_types([], [{"type": "video"}]),
            (False, True),
        )

    def test_gatekeeper_accepts_local_audio_metadata(self):
        client = types.SimpleNamespace(
            chat=types.SimpleNamespace(completions=_FakeCompletions())
        )
        plan = asyncio.run(core.gatekeeper_and_planning(
            client=client,
            model_name="google/gemma-4-26b-a4b-it",
            user_content=[{"type": "text", "text": "Bản gỡ băng lời thoại"}],
            request_text="Giọng nói thật hay AI?",
            media_meta=[{"type": "audio"}],
        ))
        self.assertTrue(plan["is_checkable"])
        self.assertEqual(plan["agent_query"], "")


if __name__ == "__main__":
    unittest.main()
