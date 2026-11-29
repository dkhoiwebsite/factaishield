import asyncio
import io
import os
import sys
import types
import unittest
import wave
from unittest.mock import patch

import numpy as np

_dotenv_stub = types.ModuleType("dotenv")
_dotenv_stub.load_dotenv = lambda **_kwargs: False
with patch.dict(sys.modules, {"dotenv": _dotenv_stub}):
    import config
    import core
    import main
    import audio_transcriber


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
    def test_video_audio_text_is_prioritized_over_keyframe_labels(self):
        async def normalize():
            return await core.normalize_input_data(
                "",
                [
                    {"type": "text", "text": "keyframe-label " * 2200},
                    {
                        "type": "text",
                        "text": "=== BẢN GỠ BĂNG LỜI THOẠI ===\n"
                        + "spoken words " * 900,
                    },
                    {
                        "type": "text",
                        "text": "=== HỒ SƠ GIÁM ĐỊNH TÍN HIỆU ÂM THANH ===\n"
                        + "acoustic details " * 500,
                    },
                ],
                [],
                max_chars=40000,
            )

        normalized = asyncio.run(normalize())
        normalized_text = "\n".join(
            item["text"] for item in normalized["contents"]
            if item.get("type") == "text"
        )
        self.assertEqual(normalized_text.count("spoken words"), 900)
        self.assertEqual(normalized_text.count("acoustic details"), 500)
        self.assertLess(len(normalized_text), 40000)

    def test_context_budget_preserves_video_transcript_and_profile_over_frames(self):
        transcript = "=== BẢN GỠ BĂNG LỜI THOẠI ===\n" + "spoken words " * 900
        profile = (
            "=== HỒ SƠ GIÁM ĐỊNH TÍN HIỆU ÂM THANH ===\n"
            + "acoustic details " * 500
        )
        content = []
        for frame_number in range(16):
            content.extend([
                {"type": "text", "text": f"[ẢNH KEYFRAME #{frame_number + 1}]"},
                {"type": "image_url", "image_url": {"url": str(frame_number)}},
            ])
        content.extend([
            {"type": "text", "text": transcript},
            {"type": "text", "text": profile},
        ])

        fitted_content, _ = core._fit_context_to_token_budget(
            "system prompt", content, "", max_tokens=14000
        )

        fitted_text = "\n".join(
            item["text"] for item in fitted_content if item.get("type") == "text"
        )
        fitted_frames = [
            item for item in fitted_content if item.get("type") == "image_url"
        ]
        self.assertIn(transcript, fitted_text)
        self.assertIn(profile, fitted_text)
        self.assertLess(len(fitted_frames), 16)

    def test_video_audio_uses_pyav_when_ffmpeg_cli_is_missing(self):
        class FakeFrame:
            def to_ndarray(self):
                return np.array([[1000, -1000, 2000, -2000]], dtype=np.int16)

        class FakeStream:
            def __init__(self, stream_type, index):
                self.type = stream_type
                self.index = index

        video_stream = FakeStream("video", 0)
        audio_stream = FakeStream("audio", 1)
        decoded_streams = []

        class FakeContainer:
            streams = [video_stream, audio_stream]

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def decode(self, audio):
                decoded_streams.append(audio)
                return [FakeFrame()]

        opened_paths = []

        def fake_open(source, **_kwargs):
            if isinstance(source, io.BytesIO):
                raise OSError("MP4 demux requires a file seek")
            opened_paths.append(source)
            self.assertTrue(os.path.isfile(source))
            return FakeContainer()

        class FakeResampler:
            def __init__(self, **_kwargs):
                pass

            def resample(self, frame):
                return [frame] if frame is not None else []

        fake_av = types.SimpleNamespace(
            open=fake_open,
            AudioResampler=FakeResampler,
        )
        with (
            patch.object(audio_transcriber.subprocess, "run", side_effect=FileNotFoundError),
            patch.dict(sys.modules, {"av": fake_av}),
        ):
            wav_bytes = audio_transcriber.extract_audio_from_video_ffmpeg(
                b"container bytes " * 12, "mp4"
            )

        self.assertIsNotNone(wav_bytes)
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav_file:
            self.assertEqual(wav_file.getnchannels(), 1)
            self.assertEqual(wav_file.getframerate(), 16000)
            self.assertEqual(wav_file.getnframes(), 4)
        self.assertEqual(len(opened_paths), 1)
        self.assertEqual(len(decoded_streams), 1)
        self.assertIs(decoded_streams[0], audio_stream)

    def test_video_keyframe_configuration_matches_documented_budget(self):
        self.assertEqual(config.VIDEO_KEYFRAME_MIN_COUNT, 16)
        self.assertEqual(config.VIDEO_KEYFRAME_MAX_COUNT, 32)
        self.assertGreaterEqual(config.VIDEO_KEYFRAME_COUNT, 16)
        self.assertLessEqual(config.VIDEO_KEYFRAME_COUNT, 32)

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

    def test_video_audio_track_status_and_acoustic_profile_are_retained_without_speech(self):
        with (
            patch.object(main, "extract_video_keyframes_with_timestamps", return_value=[]),
            patch.object(main.audio_transcriber, "extract_audio_from_video_ffmpeg", return_value=b"wav"),
            patch.object(
                main.audio_transcriber,
                "process_audio_input_with_timestamps",
                return_value=("", [], "Hồ sơ âm học đầy đủ", {}),
            ),
        ):
            content, transcript = main.process_uploaded_file(
                "quiet.mp4", b"video", "video/mp4"
            )

        text_content = "\n".join(
            item["text"] for item in content if item.get("type") == "text"
        )
        self.assertEqual(transcript, "")
        self.assertIn("đã giải mã được track audio", text_content.lower())
        self.assertIn("không nhận diện được lời thoại rõ ràng", text_content.lower())
        self.assertIn("Hồ sơ âm học đầy đủ", text_content)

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
