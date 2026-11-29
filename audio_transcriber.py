# ==============================================================================
# FILE: audio_transcriber.py - MODULE ACOUSTIC FORENSICS + LOCAL STT
# PHIÊN BẢN: 4.0 - STRICT GUARD + ACOUSTIC & NON-VERBAL FORENSICS UPGRADE
# MỤC ĐÍCH: CHUYỂN ÂM THANH/VIDEO THÀNH TEXT + GIÁM ĐỊNH ÂM HỌC CHUYÊN SÂU
# ==============================================================================

import os
import io
import re
import math
import wave
import time
import tempfile
import subprocess
import shutil
import datetime
from typing import Tuple, Optional, Dict, Any, List

import numpy as np

# ------------------------------------------------------------------------------
# SOFT DEPENDENCY IMPORTS
# ------------------------------------------------------------------------------
try:
    from pydub import AudioSegment
    PYDUB_AVAILABLE = True
except ImportError:
    PYDUB_AVAILABLE = False
    print("[AUDIO TRANSCRIBER] Cảnh báo: 'pydub' chưa cài đặt.")

try:
    import speech_recognition as sr
    SR_AVAILABLE = True
except ImportError:
    SR_AVAILABLE = False
    print("[AUDIO TRANSCRIBER] Cảnh báo: 'SpeechRecognition' chưa cài đặt.")

try:
    from faster_whisper import WhisperModel
    WHISPER_AVAILABLE = True
    print("[AUDIO TRANSCRIBER] Faster-Whisper sẵn sàng (STT cục bộ miễn phí).")
except ImportError:
    WHISPER_AVAILABLE = False
    print("[AUDIO TRANSCRIBER] Cảnh báo: 'faster-whisper' chưa cài. Sẽ fallback sang Google Speech Recognition.")

# ------------------------------------------------------------------------------
# CONFIG IMPORT
# ------------------------------------------------------------------------------
try:
    import config as _cfg
    STANDARD_SAMPLE_RATE = getattr(_cfg, "AUDIO_STANDARD_SAMPLE_RATE", 16000)
    STANDARD_CHANNELS = getattr(_cfg, "AUDIO_STANDARD_CHANNELS", 1)
    STANDARD_SAMPLE_WIDTH = getattr(_cfg, "AUDIO_STANDARD_SAMPLE_WIDTH", 2)
    MAX_DURATION_SECONDS = getattr(_cfg, "AUDIO_MAX_DURATION_SECONDS", 600)
    TRANSCRIPTION_LANGUAGE = getattr(_cfg, "AUDIO_TRANSCRIPTION_LANGUAGE", "vi-VN")
    FALLBACK_LANGUAGE = getattr(_cfg, "AUDIO_TRANSCRIPTION_FALLBACK_LANG", "en-US")
    RISK_THRESHOLD_HIGH = getattr(_cfg, "AUDIO_RISK_THRESHOLD_HIGH", 60)
    RISK_THRESHOLD_MEDIUM = getattr(_cfg, "AUDIO_RISK_THRESHOLD_MEDIUM", 35)
    RISK_THRESHOLD_LOW = getattr(_cfg, "AUDIO_RISK_THRESHOLD_LOW", 15)
    DYNAMIC_RANGE_LOW_DB = getattr(_cfg, "AUDIO_DYNAMIC_RANGE_LOW_DB", 12.0)
    DYNAMIC_RANGE_SUSPECT_DB = getattr(_cfg, "AUDIO_DYNAMIC_RANGE_SUSPECT_DB", 18.0)
    SILENCE_RATIO_HIGH = getattr(_cfg, "AUDIO_SILENCE_RATIO_HIGH", 0.45)
    SILENCE_RATIO_LOW = getattr(_cfg, "AUDIO_SILENCE_RATIO_LOW", 0.05)
    CADENCE_COEFF_LOW = getattr(_cfg, "AUDIO_CADENCE_COEFF_LOW", 0.35)
    CLIPPING_RATIO_WARN = getattr(_cfg, "AUDIO_CLIPPING_RATIO_WARN", 0.005)
    SILENCE_THRESHOLD = getattr(_cfg, "AUDIO_SILENCE_THRESHOLD", 0.01)
    CLIP_THRESHOLD = getattr(_cfg, "AUDIO_CLIP_THRESHOLD", 0.99)
    CHUNK_ANALYSIS_MS = getattr(_cfg, "AUDIO_CHUNK_ANALYSIS_MS", 100)
    WHISPER_MODEL_NAME = getattr(_cfg, "WHISPER_MODEL_NAME", "base")
    WHISPER_DEVICE = getattr(_cfg, "WHISPER_DEVICE", "cpu")
    WHISPER_COMPUTE_TYPE = getattr(_cfg, "WHISPER_COMPUTE_TYPE", "int8")
    WHISPER_BEAM_SIZE = getattr(_cfg, "WHISPER_BEAM_SIZE", 5)
    WHISPER_ENABLE = getattr(_cfg, "WHISPER_ENABLE", True)

    # Ngưỡng nâng cấp v4.0
    JITTER_TTS_THRESHOLD = getattr(_cfg, "AUDIO_JITTER_TTS_THRESHOLD", 0.8)
    JITTER_NATURAL_THRESHOLD = getattr(_cfg, "AUDIO_JITTER_NATURAL_THRESHOLD", 1.0)
    SHIMMER_TTS_THRESHOLD = getattr(_cfg, "AUDIO_SHIMMER_TTS_THRESHOLD", 2.0)
    SHIMMER_NATURAL_THRESHOLD = getattr(_cfg, "AUDIO_SHIMMER_NATURAL_THRESHOLD", 3.0)
    PITCH_STD_TTS_THRESHOLD = getattr(_cfg, "AUDIO_PITCH_STD_TTS_THRESHOLD", 8.0)
    PITCH_STD_NATURAL_THRESHOLD = getattr(_cfg, "AUDIO_PITCH_STD_NATURAL_THRESHOLD", 15.0)
    NOISE_FLOOR_LOW_DB = getattr(_cfg, "AUDIO_NOISE_FLOOR_LOW_DB", -60.0)
    NOISE_FLOOR_HIGH_DB = getattr(_cfg, "AUDIO_NOISE_FLOOR_HIGH_DB", -30.0)
    BREATH_RATIO_MIN = getattr(_cfg, "AUDIO_BREATH_RATIO_MIN", 0.02)
    SPECTRAL_ROLLOFF_WARN = getattr(_cfg, "AUDIO_SPECTRAL_ROLLOFF_WARN", 0.85)
    ZCR_LOW_THRESHOLD = getattr(_cfg, "AUDIO_ZCR_LOW_THRESHOLD", 0.005)
    ZCR_HIGH_THRESHOLD = getattr(_cfg, "AUDIO_ZCR_HIGH_THRESHOLD", 0.28)
except Exception:
    STANDARD_SAMPLE_RATE = 16000
    STANDARD_CHANNELS = 1
    STANDARD_SAMPLE_WIDTH = 2
    MAX_DURATION_SECONDS = 600
    TRANSCRIPTION_LANGUAGE = "vi-VN"
    FALLBACK_LANGUAGE = "en-US"
    RISK_THRESHOLD_HIGH = 60
    RISK_THRESHOLD_MEDIUM = 35
    RISK_THRESHOLD_LOW = 15
    DYNAMIC_RANGE_LOW_DB = 12.0
    DYNAMIC_RANGE_SUSPECT_DB = 18.0
    SILENCE_RATIO_HIGH = 0.45
    SILENCE_RATIO_LOW = 0.05
    CADENCE_COEFF_LOW = 0.35
    CLIPPING_RATIO_WARN = 0.005
    SILENCE_THRESHOLD = 0.01
    CLIP_THRESHOLD = 0.99
    CHUNK_ANALYSIS_MS = 100
    WHISPER_MODEL_NAME = "base"
    WHISPER_DEVICE = "cpu"
    WHISPER_COMPUTE_TYPE = "int8"
    WHISPER_BEAM_SIZE = 5
    WHISPER_ENABLE = True
    JITTER_TTS_THRESHOLD = 0.8
    JITTER_NATURAL_THRESHOLD = 1.0
    SHIMMER_TTS_THRESHOLD = 2.0
    SHIMMER_NATURAL_THRESHOLD = 3.0
    PITCH_STD_TTS_THRESHOLD = 8.0
    PITCH_STD_NATURAL_THRESHOLD = 15.0
    NOISE_FLOOR_LOW_DB = -60.0
    NOISE_FLOOR_HIGH_DB = -30.0
    BREATH_RATIO_MIN = 0.02
    SPECTRAL_ROLLOFF_WARN = 0.85
    ZCR_LOW_THRESHOLD = 0.005
    ZCR_HIGH_THRESHOLD = 0.28

# ------------------------------------------------------------------------------
# WHISPER MODEL CACHE (LAZY LOAD)
# ------------------------------------------------------------------------------
_whisper_model_cache: Dict[str, Any] = {}
_whisper_load_lock = False


def _get_whisper_model(model_name: Optional[str] = None):
    global _whisper_load_lock, _whisper_model_cache
    if not WHISPER_AVAILABLE:
        return None

    target_name = (model_name or WHISPER_MODEL_NAME or "base").strip()

    if target_name in _whisper_model_cache:
        return _whisper_model_cache[target_name]

    try:
        print(f"[WHISPER] Đang tải model '{target_name}' lần đầu (sẽ cache lại)...")
        start_t = time.time()
        model = WhisperModel(
            target_name,
            device=WHISPER_DEVICE,
            compute_type=WHISPER_COMPUTE_TYPE
        )
        _whisper_model_cache[target_name] = model
        print(f"[WHISPER] Đã tải model '{target_name}' trong {time.time() - start_t:.1f}s.")
        return model
    except Exception as e:
        print(f"[WHISPER LOAD ERROR]: {e}")
        return None


# ==============================================================================
# 1. CHUYỂN ĐỔI ĐỊNH DẠNG ÂM THANH
# ==============================================================================

def convert_to_wav_16khz_mono(input_bytes: bytes, input_ext: str = "mp3") -> bytes:
    if not input_bytes or len(input_bytes) < 44:
        return input_bytes

    clean_ext = (input_ext or "mp3").lower().lstrip(".").strip()
    if clean_ext in ("m4a", "mp4"):
        clean_ext = "mp4"
    elif clean_ext == "opus":
        clean_ext = "ogg"

    pydub_converter = getattr(AudioSegment, "converter", "") if PYDUB_AVAILABLE else ""
    if PYDUB_AVAILABLE and (os.path.isfile(pydub_converter) or shutil.which(pydub_converter)):
        try:
            seg = AudioSegment.from_file(io.BytesIO(input_bytes), format=clean_ext)
            seg = (
                seg.set_frame_rate(STANDARD_SAMPLE_RATE)
                   .set_channels(STANDARD_CHANNELS)
                   .set_sample_width(STANDARD_SAMPLE_WIDTH)
            )

            duration_sec = len(seg) / 1000.0
            if duration_sec > MAX_DURATION_SECONDS:
                seg = seg[:MAX_DURATION_SECONDS * 1000]

            out_buf = io.BytesIO()
            seg.export(out_buf, format="wav")
            return out_buf.getvalue()
        except Exception as e:
            print(f"[AUDIO PYDUB CONVERT WARN]: {e}")

    try:
        import av

        output = io.BytesIO()
        sample_format = {1: "u8", 2: "s16", 4: "s32"}.get(STANDARD_SAMPLE_WIDTH)
        channel_layout = {1: "mono", 2: "stereo"}.get(STANDARD_CHANNELS)
        if not sample_format or not channel_layout:
            raise ValueError("Cấu hình sample width hoặc số kênh âm thanh không được hỗ trợ.")

        with av.open(io.BytesIO(input_bytes), mode="r") as container:
            audio_stream = next((stream for stream in container.streams if stream.type == "audio"), None)
            if audio_stream is None:
                raise ValueError("Tệp không chứa luồng âm thanh.")

            resampler = av.AudioResampler(
                format=sample_format,
                layout=channel_layout,
                rate=STANDARD_SAMPLE_RATE
            )
            max_output_frames = int(STANDARD_SAMPLE_RATE * MAX_DURATION_SECONDS)
            frames_written = 0
            bytes_per_frame = STANDARD_CHANNELS * STANDARD_SAMPLE_WIDTH

            def write_resampled_frames(frames):
                nonlocal frames_written
                for converted_frame in frames:
                    remaining_frames = max_output_frames - frames_written
                    if remaining_frames <= 0:
                        return
                    frame_bytes = converted_frame.to_ndarray().tobytes()
                    frame_count = len(frame_bytes) // bytes_per_frame
                    frame_bytes = frame_bytes[:remaining_frames * bytes_per_frame]
                    wav_file.writeframes(frame_bytes)
                    frames_written += min(frame_count, remaining_frames)

            with wave.open(output, "wb") as wav_file:
                wav_file.setnchannels(STANDARD_CHANNELS)
                wav_file.setsampwidth(STANDARD_SAMPLE_WIDTH)
                wav_file.setframerate(STANDARD_SAMPLE_RATE)

                for frame in container.decode(audio_stream):
                    write_resampled_frames(resampler.resample(frame))
                    if frames_written >= max_output_frames:
                        break
                if frames_written < max_output_frames:
                    write_resampled_frames(resampler.resample(None))

        converted_bytes = output.getvalue()
        if len(converted_bytes) < 44:
            raise ValueError("Luồng âm thanh sau khi chuyển đổi không có dữ liệu hợp lệ.")
        return converted_bytes
    except Exception as e:
        try:
            with wave.open(io.BytesIO(input_bytes), "rb") as wav_file:
                if wav_file.getnframes() > 0:
                    print("[AUDIO CONVERT] Giữ nguyên WAV hợp lệ do không cần chuyển đổi thêm.")
                    return input_bytes
        except Exception:
            pass
        raise ValueError(f"Không thể giải mã luồng âm thanh '{clean_ext}': {e}") from e


# ==============================================================================
# 2. TRÍCH XUẤT ÂM THANH TỪ VIDEO QUA FFMPEG SUBPROCESS
# ==============================================================================

def extract_audio_from_video_ffmpeg(video_bytes: bytes, video_ext: str = "mp4") -> Optional[bytes]:
    if not video_bytes or len(video_bytes) < 128:
        raise ValueError("Dữ liệu video rỗng hoặc quá ngắn để giải mã.")

    clean_ext = (video_ext or "mp4").lower().lstrip(".").strip()
    if clean_ext not in ("mp4", "mov", "avi", "webm", "mkv", "flv", "wmv"):
        clean_ext = "mp4"

    tmp_in_path = None
    tmp_out_path = None
    ffmpeg_error = "ffmpeg không khả dụng."
    pyav_error = ""

    def cleanup_temp_files():
        for path in (tmp_in_path, tmp_out_path):
            if path and os.path.exists(path):
                try:
                    os.unlink(path)
                except OSError as cleanup_error:
                    print(
                        f"[VIDEO AUDIO WARN]: Không xóa được tệp tạm "
                        f"{path}: {cleanup_error}"
                    )

    try:
        with tempfile.NamedTemporaryFile(suffix=f".{clean_ext}", delete=False) as tmp_in:
            tmp_in.write(video_bytes)
            tmp_in_path = tmp_in.name

        tmp_out_path = tmp_in_path + "_extracted.wav"

        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", tmp_in_path,
            "-vn",
            "-acodec", "pcm_s16le",
            "-ar", str(STANDARD_SAMPLE_RATE),
            "-ac", str(STANDARD_CHANNELS),
            tmp_out_path
        ]

        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)

        if result.returncode != 0:
            ffmpeg_error = result.stderr.decode("utf-8", errors="ignore")[:300]
            print(f"[FFMPEG DEMUX WARN]: {ffmpeg_error or 'Không bóc được audio.'}")
        elif os.path.exists(tmp_out_path) and os.path.getsize(tmp_out_path) >= 44:
            with open(tmp_out_path, "rb") as f_in:
                wav_bytes = f_in.read()
            print(f"[FFMPEG DEMUX] Đã bóc tách audio từ video ({len(wav_bytes)} bytes WAV).")
            cleanup_temp_files()
            return wav_bytes
        else:
            ffmpeg_error = "ffmpeg không tạo được WAV hợp lệ."
            print(f"[FFMPEG DEMUX WARN]: {ffmpeg_error}")
    except FileNotFoundError:
        ffmpeg_error = "Không tìm thấy ffmpeg trên hệ thống."
        print(f"[FFMPEG DEMUX WARN]: {ffmpeg_error}")
    except subprocess.TimeoutExpired:
        ffmpeg_error = "ffmpeg xử lý quá 180 giây."
        print(f"[FFMPEG DEMUX WARN]: {ffmpeg_error}")
    except Exception as e:
        ffmpeg_error = str(e)
        print(f"[FFMPEG DEMUX WARN]: {e}")

    try:
        import av
        sources = [io.BytesIO(video_bytes)]
        if tmp_in_path and clean_ext in {"mp4", "mov"}:
            sources.append(tmp_in_path)

        for source in sources:
            try:
                with av.open(source, mode="r") as container:
                    audio_stream = next(
                        (stream for stream in container.streams if stream.type == "audio"),
                        None,
                    )
                    if audio_stream is None:
                        print("[VIDEO AUDIO] Video không có track audio.")
                        cleanup_temp_files()
                        return None

                    sample_width = STANDARD_SAMPLE_WIDTH
                    channels = STANDARD_CHANNELS
                    sample_format = {1: "u8", 2: "s16", 4: "s32"}.get(sample_width)
                    channel_layout = {1: "mono", 2: "stereo"}.get(channels)
                    if not sample_format or not channel_layout:
                        raise ValueError("Cấu hình sample width hoặc số kênh không được hỗ trợ.")

                    resampler = av.AudioResampler(
                        format=sample_format,
                        layout=channel_layout,
                        rate=STANDARD_SAMPLE_RATE,
                    )
                    output = io.BytesIO()
                    max_frames = int(STANDARD_SAMPLE_RATE * MAX_DURATION_SECONDS)
                    frames_written = 0
                    bytes_per_frame = channels * sample_width

                    with wave.open(output, "wb") as wav_file:
                        wav_file.setnchannels(channels)
                        wav_file.setsampwidth(sample_width)
                        wav_file.setframerate(STANDARD_SAMPLE_RATE)

                        def write_frames(frames):
                            nonlocal frames_written
                            for frame in frames:
                                remaining = max_frames - frames_written
                                if remaining <= 0:
                                    return
                                pcm = np.asarray(frame.to_ndarray()).astype(
                                    "<i2", copy=False
                                )
                                frame_bytes = pcm.tobytes()
                                frame_count = len(frame_bytes) // bytes_per_frame
                                frame_bytes = frame_bytes[:remaining * bytes_per_frame]
                                wav_file.writeframes(frame_bytes)
                                frames_written += min(frame_count, remaining)

                        for decoded_frame in container.decode(audio_stream):
                            write_frames(resampler.resample(decoded_frame))
                            if frames_written >= max_frames:
                                break
                        if frames_written < max_frames:
                            write_frames(resampler.resample(None))

                    wav_bytes = output.getvalue()
                    if len(wav_bytes) >= 44:
                        print(
                            f"[PYAV DEMUX] Đã bóc tách audio từ video "
                            f"({len(wav_bytes)} bytes WAV)."
                        )
                        cleanup_temp_files()
                        return wav_bytes
                    raise ValueError("PyAV không tạo được dữ liệu âm thanh.")
            except Exception as e:
                pyav_error = str(e)
                print(f"[PYAV DEMUX WARN]: Lỗi giải mã video/audio: {e}")
    except ImportError:
        print("[PYAV DEMUX WARN]: PyAV chưa được cài đặt.")

    if PYDUB_AVAILABLE:
        try:
            source = tmp_in_path or io.BytesIO(video_bytes)
            segment = AudioSegment.from_file(source, format=clean_ext)
            segment = (
                segment.set_frame_rate(STANDARD_SAMPLE_RATE)
                .set_channels(STANDARD_CHANNELS)
                .set_sample_width(STANDARD_SAMPLE_WIDTH)
            )
            if len(segment) > MAX_DURATION_SECONDS * 1000:
                segment = segment[:MAX_DURATION_SECONDS * 1000]
            output = io.BytesIO()
            segment.export(output, format="wav")
            wav_bytes = output.getvalue()
            if len(wav_bytes) >= 44:
                print(f"[PYDUB DEMUX] Đã bóc tách audio từ video ({len(wav_bytes)} bytes WAV).")
                cleanup_temp_files()
                return wav_bytes
            raise ValueError("pydub không tạo được dữ liệu âm thanh.")
        except Exception as e:
            print(f"[PYDUB DEMUX WARN]: Lỗi giải mã video/audio: {e}")
    else:
        print("[PYDUB DEMUX WARN]: pydub chưa được cài đặt.")

    cleanup_temp_files()

    if pyav_error:
        ffmpeg_error = f"{ffmpeg_error}; PyAV: {pyav_error}"
    error_message = f"Không thể giải mã track audio ({ffmpeg_error})."
    print(f"[VIDEO AUDIO ERROR]: {error_message}")
    raise RuntimeError(error_message)

# ==============================================================================
# 3. GIẢI MÃ WAV SANG NUMPY
# ==============================================================================

def _decode_wav_to_numpy(wav_bytes: bytes) -> Tuple[Optional[np.ndarray], int, int, int]:
    try:
        with wave.open(io.BytesIO(wav_bytes), 'rb') as wf:
            n_frames = wf.getnframes()
            framerate = wf.getframerate()
            n_channels = wf.getnchannels()
            sample_width = wf.getsampwidth()
            raw = wf.readframes(n_frames)
    except Exception as e:
        print(f"[AUDIO WAV DECODE ERROR]: {e}")
        return None, STANDARD_SAMPLE_RATE, STANDARD_CHANNELS, STANDARD_SAMPLE_WIDTH

    if not raw:
        return None, framerate, n_channels, sample_width

    try:
        if sample_width == 1:
            samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        elif sample_width == 2:
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        elif sample_width == 3:
            raw_bytes = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
            int24 = (
                raw_bytes[:, 0].astype(np.int32)
                | (raw_bytes[:, 1].astype(np.int32) << 8)
                | (raw_bytes[:, 2].astype(np.int32) << 16)
            )
            int24 = np.where(int24 >= 0x800000, int24 - 0x1000000, int24)
            samples = int24.astype(np.float32) / 8388608.0
        elif sample_width == 4:
            samples = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
        else:
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

        if n_channels > 1:
            samples = samples.reshape(-1, n_channels).mean(axis=1)

        return samples, framerate, n_channels, sample_width
    except Exception as e:
        print(f"[AUDIO NUMPY CONVERT ERROR]: {e}")
        return None, framerate, n_channels, sample_width


# ==============================================================================
# 4. GỠ BĂNG LỜI THOẠI VỚI FASTER-WHISPER (TIMESTAMPED)
# ==============================================================================

def transcribe_audio_with_whisper(
    audio_bytes: bytes,
    filename: str = "audio.mp3",
    language: str = "vi"
) -> Tuple[str, List[Dict[str, Any]]]:
    if not WHISPER_AVAILABLE or not WHISPER_ENABLE:
        return "", []

    if not audio_bytes or len(audio_bytes) < 44:
        return "", []

    ext = "mp3"
    if filename and "." in filename:
        ext = filename.rsplit(".", 1)[-1].lower()
    wav_bytes = convert_to_wav_16khz_mono(audio_bytes, input_ext=ext)

    if not wav_bytes or len(wav_bytes) < 44:
        return "", []

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp.write(wav_bytes)
            tmp_path = tmp.name

        model = _get_whisper_model()
        if model is None:
            return "", []

        lang_code = (language or "vi").lower().split("-")[0].strip()
        if lang_code not in ("vi", "en"):
            lang_code = "vi"

        attempts = [(lang_code, True)]
        if _audio_has_voice_signal(wav_bytes):
            attempts.extend([(None, True), (None, False)])

        start_t = time.time()
        for attempt_language, vad_filter in attempts:
            print(
                f"[WHISPER] Bắt đầu transcribe (lang={attempt_language or 'auto'}, "
                f"vad={vad_filter})..."
            )
            try:
                segments, _info = model.transcribe(
                    tmp_path,
                    language=attempt_language,
                    beam_size=WHISPER_BEAM_SIZE,
                    vad_filter=vad_filter,
                    vad_parameters=dict(min_silence_duration_ms=500) if vad_filter else None,
                )
                full_text_parts: List[str] = []
                timestamped: List[Dict[str, Any]] = []
                for seg in segments:
                    text = (seg.text or "").strip()
                    if not text:
                        continue
                    full_text_parts.append(text)
                    timestamped.append({
                        "start": round(float(seg.start), 2),
                        "end": round(float(seg.end), 2),
                        "start_str": _format_timestamp(float(seg.start)),
                        "end_str": _format_timestamp(float(seg.end)),
                        "text": text
                    })
            except Exception as e:
                print(f"[WHISPER TRANSCRIBE WARN]: {e}")
                continue

            full_text = " ".join(full_text_parts).strip()
            if full_text:
                print(f"[WHISPER] Hoàn tất trong {time.time() - start_t:.1f}s. "
                      f"Độ dài: {len(full_text)} ký tự, {len(timestamped)} segments.")
                return full_text, timestamped
        return "", []

    except Exception as e:
        print(f"[WHISPER TRANSCRIBE ERROR]: {e}")
        return "", []
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def _audio_has_voice_signal(wav_bytes: bytes) -> bool:
    samples, sample_rate, _channels, _sample_width = _decode_wav_to_numpy(wav_bytes)
    if samples is None or not len(samples) or sample_rate <= 0:
        return False
    rms = float(np.sqrt(np.mean(np.square(samples))))
    frame_size = max(1, int(sample_rate * 0.02))
    frames = [
        samples[index:index + frame_size]
        for index in range(0, len(samples), frame_size)
    ]
    voiced_ratio = sum(
        float(np.sqrt(np.mean(np.square(frame)))) >= 0.008
        for frame in frames if len(frame)
    ) / max(1, len(frames))
    return rms >= 0.003 and (voiced_ratio >= 0.02 or rms >= 0.01)


def _format_timestamp(sec: float) -> str:
    try:
        s = max(0.0, float(sec))
        m = int(s // 60)
        r = int(s % 60)
        return f"{m:02d}:{r:02d}"
    except Exception:
        return "00:00"


# ==============================================================================
# 5. GỠ BĂNG LỜI THOẠI (FALLBACK - GOOGLE WEB SPEECH)
# ==============================================================================

def transcribe_audio(
    audio_bytes: bytes,
    filename: str = "audio.mp3",
    language: str = TRANSCRIPTION_LANGUAGE,
    fallback_language: str = FALLBACK_LANGUAGE
) -> str:
    if not SR_AVAILABLE:
        return ""

    if not audio_bytes or len(audio_bytes) < 44:
        return ""

    ext = "mp3"
    if filename and "." in filename:
        ext = filename.rsplit(".", 1)[-1].lower()
    wav_bytes = convert_to_wav_16khz_mono(audio_bytes, input_ext=ext)

    if not wav_bytes or len(wav_bytes) < 44:
        return ""

    recognizer = sr.Recognizer()
    recognizer.energy_threshold = 300
    recognizer.dynamic_energy_threshold = True
    recognizer.pause_threshold = 0.8

    try:
        with sr.AudioFile(io.BytesIO(wav_bytes)) as source:
            audio_data = recognizer.record(source)
    except Exception as e:
        print(f"[AUDIO TRANSCRIBER] Lỗi đọc AudioFile: {e}")
        return ""

    for lang_try in [language, fallback_language]:
        if not lang_try:
            continue
        try:
            text = recognizer.recognize_google(audio_data, language=lang_try)
            if text and text.strip():
                clean_text = re.sub(r'\s+', ' ', text).strip()
                return clean_text
        except sr.UnknownValueError:
            continue
        except sr.RequestError as req_err:
            print(f"[AUDIO TRANSCRIBER] Lỗi kết nối Web Speech ({lang_try}): {req_err}")
            continue
        except Exception as ex:
            print(f"[AUDIO TRANSCRIBER] Lỗi không xác định ({lang_try}): {ex}")
            continue

    return ""


def transcribe_audio_smart(
    audio_bytes: bytes,
    filename: str = "audio.mp3",
    language: str = TRANSCRIPTION_LANGUAGE
) -> Tuple[str, List[Dict[str, Any]]]:
    if WHISPER_AVAILABLE and WHISPER_ENABLE:
        full_text, segments = transcribe_audio_with_whisper(
            audio_bytes, filename=filename, language=language
        )
        if full_text:
            return full_text, segments

    fallback_text = transcribe_audio(audio_bytes, filename=filename, language=language)
    return fallback_text, []


# ==============================================================================
# 6. TRÍCH XUẤT ĐẶC TRƯNG ÂM HỌC CƠ BẢN
# ==============================================================================

def _compute_zero_crossing_rate(samples: np.ndarray) -> float:
    if samples is None or len(samples) < 2:
        return 0.0
    try:
        sign_changes = np.diff(np.sign(samples))
        zcr = float(np.count_nonzero(sign_changes)) / float(len(samples))
        return round(zcr, 6)
    except Exception:
        return 0.0


def _compute_spectral_centroid(samples: np.ndarray, sample_rate: int) -> float:
    if samples is None or len(samples) < 512 or sample_rate <= 0:
        return 0.0
    try:
        max_samples = min(len(samples), sample_rate * 30)
        window = samples[:max_samples]
        windowed = window * np.hanning(len(window))
        fft_mag = np.abs(np.fft.rfft(windowed))
        freqs = np.fft.rfftfreq(len(window), d=1.0 / sample_rate)
        total_mag = float(np.sum(fft_mag))
        if total_mag <= 1e-12:
            return 0.0
        centroid = float(np.sum(freqs * fft_mag)) / total_mag
        return round(centroid, 2)
    except Exception:
        return 0.0


# ==============================================================================
# 6.1. [VẤN ĐỀ 1] NÂNG CẤP: SPECTRAL ROLLOFF, NOISE FLOOR, BREATH DETECTION
# ==============================================================================

def _compute_spectral_rolloff(samples: np.ndarray, sample_rate: int, rolloff_percent: float = 0.85) -> float:
    """
    Tính Spectral Rolloff - tần số mà dưới đó chứa 85% tổng năng lượng phổ.
    Giọng người tự nhiên có rolloff đa dạng, giọng TTS thường nén về 1 dải hẹp.
    """
    if samples is None or len(samples) < 512 or sample_rate <= 0:
        return 0.0
    try:
        max_samples = min(len(samples), sample_rate * 30)
        window = samples[:max_samples]
        windowed = window * np.hanning(len(window))
        fft_mag = np.abs(np.fft.rfft(windowed))
        freqs = np.fft.rfftfreq(len(window), d=1.0 / sample_rate)

        cumulative_energy = np.cumsum(fft_mag ** 2)
        total_energy = cumulative_energy[-1] if len(cumulative_energy) > 0 else 0.0
        if total_energy <= 1e-12:
            return 0.0

        threshold = rolloff_percent * total_energy
        rolloff_idx = int(np.searchsorted(cumulative_energy, threshold))
        rolloff_idx = min(rolloff_idx, len(freqs) - 1)
        return round(float(freqs[rolloff_idx]), 2)
    except Exception:
        return 0.0


def _estimate_noise_floor_db(samples: np.ndarray, sample_rate: int, frame_ms: int = 50) -> float:
    """
    Ước lượng mức nhiễu nền (Noise Floor) tính theo dB.
    Sử dụng phương pháp: chia thành các frame nhỏ, lấy percentile thấp (10%) của năng lượng.
    - Nhiễu nền rất thấp (< -60dB): phòng thu cách âm / TTS tổng hợp
    - Nhiễu nền tự nhiên (-60 đến -30dB): môi trường thực tế
    - Nhiễu nền quá cao (> -30dB): ghi âm chất lượng kém hoặc bối cảnh ồn
    """
    if samples is None or len(samples) < sample_rate * 0.5 or sample_rate <= 0:
        return 0.0
    try:
        frame_len = max(int(sample_rate * (frame_ms / 1000.0)), 1)
        n_frames = len(samples) // frame_len
        if n_frames < 3:
            return 0.0

        frame_rms = np.empty(n_frames, dtype=np.float32)
        for i in range(n_frames):
            frame = samples[i * frame_len:(i + 1) * frame_len]
            frame_rms[i] = float(np.sqrt(np.mean(frame ** 2)))

        # Lấy percentile 10% làm ước lượng nhiễu nền
        noise_level = float(np.percentile(frame_rms, 10))
        if noise_level <= 1e-9:
            return -90.0  # Rất im lặng
        noise_db = 20.0 * math.log10(max(noise_level, 1e-9))
        return round(noise_db, 2)
    except Exception:
        return 0.0


def _estimate_breath_ratio(samples: np.ndarray, sample_rate: int) -> float:
    """
    Ước lượng tỷ lệ "tiếng thở" (Breath) - dấu hiệu sinh học tự nhiên.
    Phương pháp: Phát hiện các đoạn có năng lượng thấp vừa phải, tần số cao (fricative),
    nằm giữa các đoạn im lặng và các đoạn có giọng nói (voiced).
    Giọng người tự nhiên có breath ratio >= 2%, giọng TTS thường gần 0%.
    """
    if samples is None or len(samples) < sample_rate * 1.0 or sample_rate <= 0:
        return 0.0
    try:
        frame_len = int(sample_rate * 0.02)  # 20ms
        hop = int(sample_rate * 0.01)        # 10ms
        n_frames = max(1, (len(samples) - frame_len) // hop)
        max_check = min(n_frames, 2000)

        breath_frames = 0
        voiced_frames = 0
        silence_frames = 0

        for i in range(max_check):
            start = i * hop
            end = start + frame_len
            if end > len(samples):
                break
            frame = samples[start:end]
            rms = float(np.sqrt(np.mean(frame ** 2)))

            # ZCR cao + năng lượng trung bình => đặc trưng fricative (thở)
            zc = np.where(np.diff(np.sign(frame)))[0]
            zcr_local = len(zc) / float(len(frame)) if len(frame) > 0 else 0.0

            if rms < 0.005:
                silence_frames += 1
            elif rms > 0.03 and zcr_local < 0.15:
                voiced_frames += 1
            elif 0.008 < rms < 0.05 and zcr_local > 0.25:
                breath_frames += 1

        total_speechish = breath_frames + voiced_frames
        if total_speechish < 10:
            return 0.0

        breath_ratio = float(breath_frames) / float(total_speechish)
        return round(breath_ratio, 4)
    except Exception:
        return 0.0


def _estimate_pitch_autocorrelation(samples: np.ndarray, sample_rate: int,
                                     fmin: float = 60.0, fmax: float = 500.0) -> Dict[str, float]:
    result = {"mean_hz": 0.0, "std_hz": 0.0, "min_hz": 0.0, "max_hz": 0.0, "voiced_ratio": 0.0}

    if samples is None or len(samples) < sample_rate * 0.5 or sample_rate <= 0:
        return result

    try:
        frame_length = int(sample_rate * 0.04)
        hop_length = int(sample_rate * 0.02)
        min_lag = int(sample_rate / fmax)
        max_lag = int(sample_rate / fmin)

        if min_lag < 1 or max_lag <= min_lag:
            return result

        num_frames = max(1, (len(samples) - frame_length) // hop_length)
        max_analysis_frames = min(num_frames, 300)
        pitches = []

        for i in range(max_analysis_frames):
            start = i * hop_length
            end = start + frame_length
            if end > len(samples):
                break
            frame = samples[start:end]

            rms = float(np.sqrt(np.mean(frame ** 2)))
            if rms < 0.01:
                continue

            frame = frame - np.mean(frame)
            autocorr = np.correlate(frame, frame, mode='full')
            autocorr = autocorr[len(autocorr) // 2:]

            if max_lag >= len(autocorr):
                continue

            search = autocorr[min_lag:max_lag]
            if len(search) == 0:
                continue
            peak_idx = int(np.argmax(search)) + min_lag

            if autocorr[peak_idx] > 0.3 * autocorr[0]:
                f0 = sample_rate / peak_idx
                if fmin <= f0 <= fmax:
                    pitches.append(f0)

        if pitches:
            arr = np.array(pitches)
            result["mean_hz"] = round(float(np.mean(arr)), 1)
            result["std_hz"] = round(float(np.std(arr)), 1)
            result["min_hz"] = round(float(np.min(arr)), 1)
            result["max_hz"] = round(float(np.max(arr)), 1)
            result["voiced_ratio"] = round(len(pitches) / max(num_frames, 1), 3)

        return result
    except Exception as e:
        print(f"[PITCH ESTIMATION ERROR]: {e}")
        return result


def _estimate_jitter_shimmer(samples: np.ndarray, sample_rate: int) -> Dict[str, float]:
    result = {"jitter_percent": 0.0, "shimmer_percent": 0.0}

    if samples is None or len(samples) < sample_rate * 0.5 or sample_rate <= 0:
        return result

    try:
        frame_length = int(sample_rate * 0.03)
        hop_length = int(sample_rate * 0.015)
        num_frames = max(1, (len(samples) - frame_length) // hop_length)
        max_analysis_frames = min(num_frames, 200)

        peak_amplitudes = []
        peak_periods = []

        for i in range(max_analysis_frames):
            start = i * hop_length
            end = start + frame_length
            if end > len(samples):
                break
            frame = samples[start:end]
            rms = float(np.sqrt(np.mean(frame ** 2)))
            if rms < 0.02:
                continue

            peak_amp = float(np.max(np.abs(frame)))
            peak_amplitudes.append(peak_amp)

            zero_crossings = np.where(np.diff(np.sign(frame)))[0]
            if len(zero_crossings) >= 2:
                intervals = np.diff(zero_crossings)
                valid = intervals[(intervals > 30) & (intervals < 500)]
                if len(valid) > 0:
                    peak_periods.append(float(np.mean(valid)))

        if len(peak_periods) >= 3:
            arr_p = np.array(peak_periods)
            mean_p = float(np.mean(arr_p))
            if mean_p > 0:
                jitter = float(np.mean(np.abs(np.diff(arr_p))) / mean_p) * 100.0
                result["jitter_percent"] = round(jitter, 3)

        if len(peak_amplitudes) >= 3:
            arr_a = np.array(peak_amplitudes)
            mean_a = float(np.mean(arr_a))
            if mean_a > 0:
                shimmer = float(np.mean(np.abs(np.diff(arr_a))) / mean_a) * 100.0
                result["shimmer_percent"] = round(shimmer, 3)

        return result
    except Exception as e:
        print(f"[JITTER SHIMMER ERROR]: {e}")
        return result


# ==============================================================================
# 7. PHÂN TÍCH ÂM HỌC CHUYÊN SÂU (ACOUSTIC FORENSIC v4.0)
# ==============================================================================

def analyze_audio_forensics(audio_bytes: bytes, filename: str = "audio.mp3") -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "duration_seconds": 0.0,
        "sample_rate": STANDARD_SAMPLE_RATE,
        "channels": STANDARD_CHANNELS,
        "sample_width": STANDARD_SAMPLE_WIDTH,
        "rms_energy": 0.0,
        "peak_amplitude": 0.0,
        "dynamic_range_db": 0.0,
        "silence_ratio": 0.0,
        "cadence_coefficient": 0.0,
        "clipping_ratio": 0.0,
        "zero_crossing_rate": 0.0,
        "spectral_centroid_hz": 0.0,
        "spectral_rolloff_hz": 0.0,
        "noise_floor_db": 0.0,
        "breath_ratio": 0.0,
        "pitch_mean_hz": 0.0,
        "pitch_std_hz": 0.0,
        "pitch_min_hz": 0.0,
        "pitch_max_hz": 0.0,
        "voiced_ratio": 0.0,
        "jitter_percent": 0.0,
        "shimmer_percent": 0.0,
        "risk_score": 0.0,
        "risk_level": "UNKNOWN",
        "anomaly_details": []
    }

    if not audio_bytes or len(audio_bytes) < 44:
        result["anomaly_details"].append("Không có dữ liệu âm thanh để phân tích.")
        return result

    ext = "mp3"
    if filename and "." in filename:
        ext = filename.rsplit(".", 1)[-1].lower()

    wav_bytes = convert_to_wav_16khz_mono(audio_bytes, input_ext=ext)
    samples, sample_rate, n_channels, sample_width = _decode_wav_to_numpy(wav_bytes)

    if samples is None or len(samples) == 0:
        result["anomaly_details"].append("Không thể giải mã mẫu tín hiệu âm thanh.")
        return result

    try:
        duration = len(samples) / float(sample_rate) if sample_rate > 0 else 0.0
        result["duration_seconds"] = round(duration, 2)
        result["sample_rate"] = sample_rate
        result["channels"] = n_channels
        result["sample_width"] = sample_width

        rms = float(np.sqrt(np.mean(samples ** 2)))
        result["rms_energy"] = round(rms, 6)

        abs_samples = np.abs(samples)
        peak = float(np.max(abs_samples)) if len(abs_samples) > 0 else 0.0
        result["peak_amplitude"] = round(peak, 6)

        if rms > 1e-9 and peak > 1e-9:
            dynamic_range = 20.0 * math.log10(max(peak, 1e-9) / max(rms, 1e-9))
            result["dynamic_range_db"] = round(dynamic_range, 2)

        silence_count = int(np.sum(abs_samples < SILENCE_THRESHOLD))
        result["silence_ratio"] = round(silence_count / float(len(samples)), 4)

        clip_count = int(np.sum(abs_samples >= CLIP_THRESHOLD))
        result["clipping_ratio"] = round(clip_count / float(len(samples)), 6)

        chunk_size = max(int(sample_rate * (CHUNK_ANALYSIS_MS / 1000.0)), 1)
        n_chunks = len(samples) // chunk_size
        if n_chunks > 1:
            chunk_energies = np.empty(n_chunks, dtype=np.float32)
            for i in range(n_chunks):
                chunk = samples[i * chunk_size:(i + 1) * chunk_size]
                chunk_energies[i] = float(np.sqrt(np.mean(chunk ** 2)))
            mean_e = float(np.mean(chunk_energies))
            std_e = float(np.std(chunk_energies))
            if mean_e > 1e-9:
                cadence = std_e / mean_e
                result["cadence_coefficient"] = round(cadence, 4)

        result["zero_crossing_rate"] = _compute_zero_crossing_rate(samples)
        result["spectral_centroid_hz"] = _compute_spectral_centroid(samples, sample_rate)
        result["spectral_rolloff_hz"] = _compute_spectral_rolloff(samples, sample_rate)
        result["noise_floor_db"] = _estimate_noise_floor_db(samples, sample_rate)
        result["breath_ratio"] = _estimate_breath_ratio(samples, sample_rate)

        pitch_info = _estimate_pitch_autocorrelation(samples, sample_rate)
        result["pitch_mean_hz"] = pitch_info.get("mean_hz", 0.0)
        result["pitch_std_hz"] = pitch_info.get("std_hz", 0.0)
        result["pitch_min_hz"] = pitch_info.get("min_hz", 0.0)
        result["pitch_max_hz"] = pitch_info.get("max_hz", 0.0)
        result["voiced_ratio"] = pitch_info.get("voiced_ratio", 0.0)

        js_info = _estimate_jitter_shimmer(samples, sample_rate)
        result["jitter_percent"] = js_info.get("jitter_percent", 0.0)
        result["shimmer_percent"] = js_info.get("shimmer_percent", 0.0)

        # ----------------------------------------------------------------------
        # ĐÁNH GIÁ RỦI RO (RISK SCORING)
        # ----------------------------------------------------------------------
        risk = 0.0
        details: List[str] = []

        dr = result["dynamic_range_db"]
        sr_ratio = result["silence_ratio"]
        cadence = result["cadence_coefficient"]
        clipping = result["clipping_ratio"]
        zcr = result["zero_crossing_rate"]
        centroid = result["spectral_centroid_hz"]
        rolloff = result["spectral_rolloff_hz"]
        noise_floor = result["noise_floor_db"]
        breath_ratio = result["breath_ratio"]
        pitch_std = result["pitch_std_hz"]
        jitter = result["jitter_percent"]
        shimmer = result["shimmer_percent"]

        if dr < DYNAMIC_RANGE_LOW_DB:
            risk += 22.0
            details.append(f"⚠️ Dải động rất thấp ({dr:.1f}dB < {DYNAMIC_RANGE_LOW_DB}dB) — dấu hiệu TTS nén đồng nhất.")
        elif dr < DYNAMIC_RANGE_SUSPECT_DB:
            risk += 10.0
            details.append(f"Dải động thấp ({dr:.1f}dB < {DYNAMIC_RANGE_SUSPECT_DB}dB) — nghi vấn xử lý hậu kỳ.")

        if sr_ratio > SILENCE_RATIO_HIGH:
            risk += 16.0
            details.append(f"Tỷ lệ khoảng lặng cao ({sr_ratio*100:.1f}%) — dấu hiệu ngắt ghép TTS.")
        if sr_ratio < SILENCE_RATIO_LOW and duration > 3.0:
            risk += 8.0
            details.append(f"Tỷ lệ khoảng lặng thấp bất thường ({sr_ratio*100:.1f}%) — thiếu khoảng thở tự nhiên.")

        if cadence > 0 and cadence < CADENCE_COEFF_LOW:
            risk += 14.0
            details.append(f"Hệ số nhịp điệu thấp ({cadence:.3f}) — năng lượng quá đều đặn, nghi giọng AI.")

        if clipping > CLIPPING_RATIO_WARN:
            risk += 10.0
            details.append(f"Phát hiện clipping ({clipping*100:.2f}%) — dấu hiệu tái mã hóa/chỉnh sửa.")

        if zcr > ZCR_HIGH_THRESHOLD:
            risk += 5.0
            details.append(f"ZCR cao ({zcr:.3f}) — nghi vấn nhiễu nhân tạo.")
        elif zcr < ZCR_LOW_THRESHOLD and duration > 2.0:
            risk += 5.0
            details.append(f"ZCR thấp bất thường ({zcr:.4f}) — thiếu vi biến thiên tự nhiên.")

        if centroid > 0 and centroid < 60:
            risk += 5.0
            details.append(f"Spectral centroid rất thấp ({centroid:.1f}Hz).")
        elif centroid > 4500:
            risk += 4.0
            details.append(f"Spectral centroid rất cao ({centroid:.1f}Hz).")

        if rolloff > 0 and rolloff < 2000:
            risk += 6.0
            details.append(f"Spectral rolloff rất thấp ({rolloff:.1f}Hz) — băng tần hẹp, nghi nén mạnh/TTS.")

        if noise_floor < NOISE_FLOOR_LOW_DB:
            risk += 12.0
            details.append(f"❌ Nhiễu nền cực thấp ({noise_floor:.1f}dB < {NOISE_FLOOR_LOW_DB}dB) — môi trường phòng thu nhân tạo hoặc TTS tổng hợp, thiếu không khí môi trường tự nhiên.")
        elif noise_floor > NOISE_FLOOR_HIGH_DB:
            risk += 5.0
            details.append(f"Nhiễu nền cao bất thường ({noise_floor:.1f}dB > {NOISE_FLOOR_HIGH_DB}dB) — chất lượng ghi âm kém.")

        if breath_ratio < BREATH_RATIO_MIN and duration > 3.0:
            risk += 15.0
            details.append(f"❌ Tỷ lệ tiếng thở cực thấp ({breath_ratio*100:.2f}% < {BREATH_RATIO_MIN*100:.1f}%) — dấu hiệu giọng TTS/Voice Clone không có dấu vết sinh học.")

        if pitch_std > 0 and pitch_std < PITCH_STD_TTS_THRESHOLD and result["voiced_ratio"] > 0.3:
            risk += 18.0
            details.append(f"❌ Độ biến thiên cao độ cực thấp (std={pitch_std:.1f}Hz < {PITCH_STD_TTS_THRESHOLD}Hz) — dấu hiệu điển hình của giọng TTS.")
        elif pitch_std > 0 and pitch_std < PITCH_STD_NATURAL_THRESHOLD and result["voiced_ratio"] > 0.3:
            risk += 8.0
            details.append(f"Độ biến thiên cao độ thấp (std={pitch_std:.1f}Hz) — cần kiểm tra giọng AI.")

        if jitter > 0 and jitter < JITTER_TTS_THRESHOLD:
            risk += 13.0
            details.append(f"❌ Jitter rất thấp ({jitter:.2f}% < {JITTER_TTS_THRESHOLD}%) — giọng quá ổn định, khả năng cao là TTS/Voice Clone.")
        if shimmer > 0 and shimmer < SHIMMER_TTS_THRESHOLD:
            risk += 10.0
            details.append(f"❌ Shimmer rất thấp ({shimmer:.2f}% < {SHIMMER_TTS_THRESHOLD}%) — biên độ quá đều, dấu hiệu TTS.")

        result["risk_score"] = round(min(risk, 100.0), 1)
        result["anomaly_details"] = details

        if risk >= RISK_THRESHOLD_HIGH:
            result["risk_level"] = "HIGH_RISK_DEEPFAKE"
        elif risk >= RISK_THRESHOLD_MEDIUM:
            result["risk_level"] = "MEDIUM_RISK_SUSPICIOUS"
        elif risk >= RISK_THRESHOLD_LOW:
            result["risk_level"] = "LOW_RISK_MILD_ANOMALY"
        else:
            result["risk_level"] = "NATURAL_LIKELY"

        return result

    except Exception as e:
        print(f"[AUDIO FORENSICS ERROR]: {e}")
        result["anomaly_details"].append(f"Lỗi phân tích âm học: {str(e)}")
        result["risk_level"] = "UNKNOWN"
        return result


# ==============================================================================
# 8. SINH ACOUSTIC PROFILE TEXT CHO GEMMA (NÂNG CẤP v4.0)
# ==============================================================================

def _infer_gender_from_pitch(pitch_mean: float) -> str:
    if pitch_mean <= 0:
        return "Không xác định (không đủ dữ liệu pitch)"
    if pitch_mean < 100:
        return "Nam trưởng thành (giọng rất trầm)"
    elif pitch_mean < 140:
        return "Nam trưởng thành (giọng trầm)"
    elif pitch_mean < 175:
        return "Nam trưởng thành (giọng trung) hoặc Nữ trưởng thành (giọng trầm)"
    elif pitch_mean < 220:
        return "Nữ trưởng thành (giọng trung)"
    elif pitch_mean < 260:
        return "Nữ trưởng thành (giọng cao)"
    else:
        return "Nữ trưởng thành hoặc trẻ em (giọng rất cao)"


def _infer_age_from_pitch(pitch_mean: float, pitch_std: float) -> str:
    if pitch_mean <= 0:
        return "Không xác định"
    if pitch_mean > 240 and pitch_std > 25:
        return "Trẻ em hoặc thanh thiếu niên"
    elif pitch_mean > 200 and pitch_std > 15:
        return "Thanh niên hoặc người trưởng thành trẻ"
    elif pitch_mean < 100 and pitch_std < 10:
        return "Người lớn tuổi hoặc giọng rất trầm"
    else:
        return "Người trưởng thành (không rõ độ tuổi cụ thể)"


def _infer_emotion(pitch_std: float, dynamic_range: float, cadence: float) -> str:
    if pitch_std <= 0:
        return "Không xác định"
    emotional_score = 0
    if pitch_std > 25:
        emotional_score += 2
    elif pitch_std > 15:
        emotional_score += 1
    if dynamic_range > 20:
        emotional_score += 2
    elif dynamic_range > 14:
        emotional_score += 1
    if cadence > 0.5:
        emotional_score += 1

    if emotional_score >= 4:
        return "Biểu cảm rõ rệt (vui vẻ, hào hứng hoặc tức giận — cần ngữ cảnh để xác định chính xác)"
    elif emotional_score >= 2:
        return "Có cảm xúc tự nhiên (có thể là trò chuyện thông thường hoặc tường thuật)"
    else:
        return "Trung tính, ít biểu cảm — có thể là đọc tin tức, thuyết minh, hoặc giọng AI"


def _infer_speech_rate(duration: float, transcript: str) -> float:
    if duration <= 0 or not transcript:
        return 0.0
    word_count = len(transcript.split())
    return round(word_count / duration, 2)


def _describe_speech_rate(rate: float) -> str:
    if rate <= 0:
        return "Không xác định"
    if rate < 1.8:
        return f"Rất chậm (~{rate} từ/giây) — có thể là thuyết minh chậm rãi"
    elif rate < 2.5:
        return f"Chậm (~{rate} từ/giây)"
    elif rate < 3.5:
        return f"Bình thường (~{rate} từ/giây)"
    elif rate < 4.5:
        return f"Nhanh (~{rate} từ/giây)"
    else:
        return f"Rất nhanh (~{rate} từ/giây)"


def _describe_soundscape(noise_floor_db: float, breath_ratio: float, duration: float) -> str:
    """Mô tả bối cảnh môi trường âm thanh (Soundscape)."""
    lines = []

    if noise_floor_db <= -80:
        lines.append("🔇 Nhiễu nền gần như bằng 0 — môi trường siêu tĩnh, nghi vấn phòng thu cách âm hoặc TTS tổng hợp.")
    elif noise_floor_db <= -60:
        lines.append("🔇 Nhiễu nền rất thấp — môi trường phòng thu / không gian cách âm tốt.")
    elif noise_floor_db <= -40:
        lines.append("🔈 Nhiễu nền tự nhiên — môi trường sinh hoạt / văn phòng yên tĩnh.")
    elif noise_floor_db <= -30:
        lines.append("🔉 Nhiễu nền vừa — môi trường sinh hoạt bình thường (ngoài trời, quán cà phê,...).")
    else:
        lines.append("🔊 Nhiễu nền cao — môi trường ồn ào hoặc chất lượng ghi âm kém.")

    if duration > 3.0:
        if breath_ratio < 0.01:
            lines.append("⚠️ Gần như KHÔNG có dấu hiệu tiếng thở sinh học — dấu hiệu điển hình của TTS/Voice Clone.")
        elif breath_ratio < 0.02:
            lines.append("Tiếng thở rất ít — cần kiểm tra dấu hiệu sinh học tự nhiên.")
        elif breath_ratio < 0.06:
            lines.append("Có dấu vết tiếng thở tự nhiên với tần suất bình thường.")
        else:
            lines.append("Tiếng thở xuất hiện nhiều — dấu hiệu sinh học tự nhiên rõ rệt.")

    return "\n".join(lines) if lines else "Không đủ dữ liệu để đánh giá soundscape."


def generate_acoustic_profile_text(metrics: Dict[str, Any], transcript: str = "",
                                    filename: str = "audio") -> str:
    if not metrics:
        return "*Không có dữ liệu âm học để tạo hồ sơ mô tả.*"

    duration = metrics.get("duration_seconds", 0.0)
    rms = metrics.get("rms_energy", 0.0)
    peak = metrics.get("peak_amplitude", 0.0)
    dr = metrics.get("dynamic_range_db", 0.0)
    sr_ratio = metrics.get("silence_ratio", 0.0)
    cadence = metrics.get("cadence_coefficient", 0.0)
    clipping = metrics.get("clipping_ratio", 0.0)
    zcr = metrics.get("zero_crossing_rate", 0.0)
    centroid = metrics.get("spectral_centroid_hz", 0.0)
    rolloff = metrics.get("spectral_rolloff_hz", 0.0)
    noise_floor = metrics.get("noise_floor_db", 0.0)
    breath_ratio = metrics.get("breath_ratio", 0.0)
    pitch_mean = metrics.get("pitch_mean_hz", 0.0)
    pitch_std = metrics.get("pitch_std_hz", 0.0)
    pitch_min = metrics.get("pitch_min_hz", 0.0)
    pitch_max = metrics.get("pitch_max_hz", 0.0)
    voiced_ratio = metrics.get("voiced_ratio", 0.0)
    jitter = metrics.get("jitter_percent", 0.0)
    shimmer = metrics.get("shimmer_percent", 0.0)
    risk_score = metrics.get("risk_score", 0.0)
    risk_level = metrics.get("risk_level", "UNKNOWN")
    anomaly_details = metrics.get("anomaly_details", [])

    gender_guess = _infer_gender_from_pitch(pitch_mean)
    age_guess = _infer_age_from_pitch(pitch_mean, pitch_std)
    emotion_guess = _infer_emotion(pitch_std, dr, cadence)
    speech_rate = _infer_speech_rate(duration, transcript)
    speech_rate_desc = _describe_speech_rate(speech_rate)
    soundscape_text = _describe_soundscape(noise_floor, breath_ratio, duration)

    risk_label_map = {
        "NATURAL_LIKELY": "🟢 TỰ NHIÊN (khả năng cao) — Ít dấu hiệu can thiệp AI",
        "LOW_RISK_MILD_ANOMALY": "🔵 BẤT THƯỜNG NHẸ — Có vài chỉ số chưa khớp giọng người",
        "MEDIUM_RISK_SUSPICIOUS": "🟡 ĐÁNG NGỜ — Có dấu hiệu giọng đọc AI hoặc chỉnh sửa hậu kỳ",
        "HIGH_RISK_DEEPFAKE": "🔴 NGHI VẤN CAO — Có khả năng là Deepfake hoặc Voice Clone TTS",
        "UNKNOWN": "⚪ KHÔNG XÁC ĐỊNH — Không đủ dữ liệu để đánh giá"
    }
    risk_label = risk_label_map.get(risk_level, risk_label_map["UNKNOWN"])

    lines = []
    lines.append(f"=== 🎙️ HỒ SƠ GIÁM ĐỊNH TÍN HIỆU ÂM THANH & ÂM HỌC ĐỊNH LƯỢNG — {filename} ===")
    lines.append("")
    lines.append("📌 **THÔNG TIN CƠ BẢN:**")
    lines.append(f"- Thời lượng: {duration:.2f} giây")
    lines.append(f"- Mẫu: {metrics.get('sample_rate', 16000)}Hz, {metrics.get('channels', 1)} kênh")
    lines.append(f"- Biên độ đỉnh: {peak:.4f} | RMS: {rms:.6f}")
    lines.append(f"- Dải động: {dr:.2f} dB")
    lines.append("")
    lines.append("🗣️ **SUY LUẬN VỀ GIỌNG NÓI:**")
    lines.append(f"- Giới tính ước lượng: **{gender_guess}**")
    lines.append(f"- Độ tuổi ước lượng: **{age_guess}**")
    lines.append(f"- Cao độ (F0) trung bình: **{pitch_mean:.1f} Hz** (dao động {pitch_min:.0f}–{pitch_max:.0f} Hz)")
    lines.append(f"- Độ biến thiên cao độ (std): **{pitch_std:.1f} Hz** (giọng người tự nhiên >15Hz, giọng AI thường <8Hz)")
    lines.append(f"- Tỷ lệ khung có tiếng nói (voiced): {voiced_ratio*100:.1f}%")
    lines.append(f"- Cảm xúc suy đoán: **{emotion_guess}**")
    lines.append(f"- Tốc độ nói: {speech_rate_desc}")
    lines.append("")
    lines.append("🔬 **CHỈ SỐ CHẤT LƯỢNG GIỌNG NÓI (VOICE QUALITY FORENSICS):**")
    lines.append(f"- Jitter: **{jitter:.3f}%** (người tự nhiên >1.0%, AI thường <0.8%)")
    lines.append(f"- Shimmer: **{shimmer:.3f}%** (người tự nhiên >3.0%, AI thường <2.0%)")
    lines.append(f"- Zero-Crossing Rate: {zcr:.5f}")
    lines.append(f"- Spectral Centroid: {centroid:.1f} Hz")
    lines.append(f"- Spectral Rolloff (85%): {rolloff:.1f} Hz")
    lines.append("")
    lines.append("🎛️ **ĐẶC TRƯNG NHỊP ĐIỆU & KHOẢNG LẶNG:**")
    lines.append(f"- Tỷ lệ khoảng lặng: {sr_ratio*100:.2f}% (bình thường 5–45%; >45% nghi ghép TTS)")
    lines.append(f"- Hệ số nhịp điệu (cadence): {cadence:.4f} (bình thường >0.35; giọng AI thường <0.35)")
    lines.append(f"- Tỷ lệ clipping: {clipping*100:.4f}%")
    lines.append("")
    lines.append("🌍 **PHÂN TÍCH MÔI TRƯỜNG ÂM THANH (SOUNDSCAPE FORENSICS):**")
    lines.append(f"- Nhiễu nền (Noise Floor): **{noise_floor:.1f} dB**")
    lines.append(f"- Tỷ lệ tiếng thở sinh học (Breath Ratio): **{breath_ratio*100:.2f}%**")
    lines.append(soundscape_text)
    lines.append("")
    lines.append(f"⚖️ **KẾT LUẬN GIÁM ĐỊNH ÂM HỌC:** {risk_label}")
    lines.append(f"- Điểm rủi ro Deepfake tổng hợp: **{risk_score}/100**")
    if anomaly_details:
        lines.append("- Chi tiết dấu hiệu bất thường:")
        for idx, detail in enumerate(anomaly_details, start=1):
            lines.append(f"  {idx}. {detail}")
    else:
        lines.append("- ✅ Không phát hiện dấu hiệu bất thường rõ rệt.")
    lines.append("")
    lines.append("=== KẾT THÚC HỒ SƠ GIÁM ĐỊNH ÂM HỌC ===")

    return "\n".join(lines)


# ==============================================================================
# 9. SINH TIMESTAMPED TRANSCRIPT TEXT CHO VIDEO CROSS-MODAL
# ==============================================================================

def generate_timestamped_transcript_text(
    segments: List[Dict[str, Any]],
    fallback_text: str = ""
) -> str:
    if not segments:
        return fallback_text or "(Không nhận diện được lời thoại có mốc thời gian.)"

    lines = ["=== 📝 BẢN GỠ BĂNG LỜI THOẠI CÓ MỐC THỜI GIAN (TIMESTAMPED TRANSCRIPT) ==="]
    for seg in segments:
        start_str = seg.get("start_str") or _format_timestamp(seg.get("start", 0))
        end_str = seg.get("end_str") or _format_timestamp(seg.get("end", 0))
        text = (seg.get("text") or "").strip()
        if text:
            lines.append(f"[{start_str} - {end_str}] {text}")
    lines.append("=== KẾT THÚC BẢN GỠ BĂNG ===")
    return "\n".join(lines)


# ==============================================================================
# 10. HÀM XỬ LÝ TÍCH HỢP CHÍNH (MAIN ENTRY POINT)
# ==============================================================================

def process_audio_input(
    audio_bytes: bytes,
    filename: str = "audio.mp3",
    language: str = TRANSCRIPTION_LANGUAGE
) -> Tuple[str, str, Dict[str, Any]]:
    transcript = ""
    metrics: Dict[str, Any] = {}
    profile_text = ""

    try:
        transcript, _segments = transcribe_audio_smart(audio_bytes, filename=filename, language=language)
    except Exception as e:
        print(f"[AUDIO PROCESS] Lỗi gỡ băng: {e}")
        transcript = ""

    try:
        metrics = analyze_audio_forensics(audio_bytes, filename=filename)
        profile_text = generate_acoustic_profile_text(metrics, transcript=transcript, filename=filename)
    except Exception as e:
        print(f"[AUDIO PROCESS] Lỗi phân tích âm học: {e}")
        metrics = {"risk_level": "UNKNOWN", "risk_score": 0.0, "anomaly_details": [str(e)]}
        profile_text = generate_acoustic_profile_text(metrics, transcript=transcript, filename=filename)

    return transcript, profile_text, metrics


def process_audio_input_with_timestamps(
    audio_bytes: bytes,
    filename: str = "audio.mp3",
    language: str = TRANSCRIPTION_LANGUAGE
) -> Tuple[str, List[Dict[str, Any]], str, Dict[str, Any]]:
    transcript = ""
    segments: List[Dict[str, Any]] = []
    metrics: Dict[str, Any] = {}
    profile_text = ""

    try:
        transcript, segments = transcribe_audio_smart(audio_bytes, filename=filename, language=language)
    except Exception as e:
        print(f"[AUDIO PROCESS] Lỗi gỡ băng: {e}")
        transcript = ""

    try:
        metrics = analyze_audio_forensics(audio_bytes, filename=filename)
        profile_text = generate_acoustic_profile_text(metrics, transcript=transcript, filename=filename)
    except Exception as e:
        print(f"[AUDIO PROCESS] Lỗi phân tích âm học: {e}")
        metrics = {"risk_level": "UNKNOWN", "risk_score": 0.0, "anomaly_details": [str(e)]}
        profile_text = generate_acoustic_profile_text(metrics, transcript=transcript, filename=filename)

    return transcript, segments, profile_text, metrics


def get_audio_mime_from_ext(ext: str) -> str:
    e = (ext or "").lower().lstrip(".")
    mime_map = {
        "mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg",
        "m4a": "audio/mp4", "aac": "audio/aac", "flac": "audio/flac",
        "opus": "audio/opus", "wma": "audio/x-ms-wma", "webm": "audio/webm"
    }
    return mime_map.get(e, "audio/mpeg")


def is_audio_extension(ext: str) -> bool:
    e = (ext or "").lower().lstrip(".")
    return e in {"mp3", "wav", "ogg", "m4a", "aac", "flac", "opus", "wma", "webm"}


def is_video_extension(ext: str) -> bool:
    e = (ext or "").lower().lstrip(".")
    return e in {"mp4", "webm", "mov", "avi", "mkv", "flv", "wmv"}


def get_module_status() -> Dict[str, Any]:
    return {
        "pydub_available": PYDUB_AVAILABLE,
        "speech_recognition_available": SR_AVAILABLE,
        "whisper_available": WHISPER_AVAILABLE,
        "whisper_model_name": WHISPER_MODEL_NAME,
        "whisper_device": WHISPER_DEVICE,
        "whisper_compute_type": WHISPER_COMPUTE_TYPE,
        "whisper_enabled": WHISPER_ENABLE,
        "numpy_available": True,
        "standard_sample_rate": STANDARD_SAMPLE_RATE,
        "standard_channels": STANDARD_CHANNELS,
        "standard_sample_width": STANDARD_SAMPLE_WIDTH,
        "max_duration_seconds": MAX_DURATION_SECONDS,
        "transcription_language": TRANSCRIPTION_LANGUAGE,
        "risk_threshold_high": RISK_THRESHOLD_HIGH,
        "risk_threshold_medium": RISK_THRESHOLD_MEDIUM,
        "risk_threshold_low": RISK_THRESHOLD_LOW,
        "acoustic_forensics_version": "4.0",
        "checked_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }


def truncate_transcript(transcript: str, max_words: int = 3500) -> str:
    if not transcript:
        return ""
    words = transcript.split()
    if len(words) <= max_words:
        return transcript
    return " ".join(words[:max_words]) + f"\n\n[HỆ THỐNG]: Bản gỡ băng đã được cắt bớt do vượt quá {max_words} từ."