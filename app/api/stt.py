import os
import json
import time
import logging
import asyncio
import tempfile
from typing import Literal, Optional

import numpy as np
import webrtcvad
from fastapi import APIRouter, UploadFile, File, HTTPException, Query, WebSocket, WebSocketDisconnect, status, Depends
# pyrefly: ignore [missing-import]
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.configs.database import SessionLocal, get_db
from app.configs.jwt import get_current_user_id, require_permission

from app.services.audio import (
    AudioPipeline,
    AudioInvalidError,
    AudioTooShortError,
    NoSpeechError,
    SpeakerNotVerifiedError,
    ALLOWED_EXTENSIONS
)
from app.services.ai_feature_service import get_user_ai_config
from app.services.ai_usage_service import check_blocked
from app.services.gemini_service import gemini_service
from app.services.legal_service import VOICE_CONSENT_REQUIRED, has_voice_consent, require_voice_consent, require_voice_consent_cached
from app.services.local_whisper_service import local_whisper_service
from app.services import voice_upload_queue
from app.services.system_log_service import log_event
from app.services.websocket_manager import authenticate_websocket_user

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Speech to Text"])

MAX_FILE_SIZE_BYTES = 25 * 1024 * 1024  # 25 MB
pipeline = AudioPipeline()


async def _run_stt_pipeline(
    file: UploadFile,
    transcribe_func,
    service_name: str,
    user_id: Optional[int] = None,
    db: Optional[Session] = None,
):
    """
    Quy trình tiền xử lý và chuyển giọng nói thành văn bản dùng chung:
    UploadFile -> Temp File -> Audio Preprocessing Pipeline (FFmpeg Decode -> Denoise -> VAD -> Speaker Verification) -> Transcribe -> Cleanup
    """
    start_time = time.time()
    filename = file.filename or "audio.m4a"
    ext = os.path.splitext(filename)[1].lower()

    if not ext:
        ext = ".m4a"

    if ext not in ALLOWED_EXTENSIONS:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "success": False,
                "code": "AUDIO_INVALID",
                "message": f"Định dạng file {ext} không được hỗ trợ. Cho phép: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            }
        )

    # 1. Đọc nội dung file và kiểm tra kích thước
    content = await file.read()
    file_size = len(content)

    if file_size == 0:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "success": False,
                "code": "AUDIO_INVALID",
                "message": "File âm thanh tải lên rỗng."
            }
        )

    if file_size > MAX_FILE_SIZE_BYTES:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "success": False,
                "code": "AUDIO_INVALID",
                "message": f"Dung lượng file vượt quá giới hạn tối đa ({MAX_FILE_SIZE_BYTES // (1024*1024)}MB)."
            }
        )

    logger.info(f"{service_name} STT audio received: filename='{filename}', size={file_size} bytes")

    # 2. Lưu file gốc tạm thời
    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as temp_file:
        temp_file.write(content)
        original_temp_path = temp_file.name

    processed_wav_path: Optional[str] = None

    try:
        # 3. Chạy qua Audio Preprocessing Pipeline (Adaptive: Fast Path / Recovery Path + Optional SV)
        preprocess_start = time.time()
        processed_wav_path = await asyncio.to_thread(
            pipeline.process,
            original_temp_path,
            user_id,
        )
        preprocess_time = time.time() - preprocess_start
        logger.info(f"Audio preprocessing completed in {preprocess_time:.3f}s")

        # 4. Gửi file WAV đã lọc sạch tới Transcription Service
        stt_start = time.time()
        transcribed_text = await asyncio.to_thread(
            transcribe_func,
            processed_wav_path
        )
        stt_latency = time.time() - stt_start
        total_time = time.time() - start_time
        logger.info(f"{service_name} transcription completed in {stt_latency:.3f}s. Total pipeline time: {total_time:.3f}s")

        # Nếu STT trả về rỗng (do hallucination filter hoặc không nhận dạng được giọng nói) -> báo NO_SPEECH nhất quán
        if not transcribed_text or not transcribed_text.strip():
            logger.info(f"{service_name}: Transcript rỗng sau khi lọc hallucination.")
            log_event(
                level="WARNING",
                step="STT",
                message=f"{service_name}: Không nhận dạng được giọng nói (transcript rỗng)",
                detail={"service": service_name, "code": "NO_SPEECH"},
                user_id=user_id,
                status_code=200,
                api_path="/api/v1.2/speech/transcriptions"
            )
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={
                    "success": False,
                    "code": "NO_SPEECH",
                    "message": "Không phát hiện giọng nói."
                }
            )

        # Không gọi LLM phân tích ở bước STT để tránh Double LLM Call
        # (việc phân tích Intent/Entity được thực hiện 1 lần duy nhất tại /api/v1.2/agent/messages).
        llm_output: Optional[dict] = None
        extracted_intent: Optional[str] = None
        audio_url: Optional[str] = None
        voice_id: Optional[int] = None

        if db is not None:
            try:
                from app.services.voice_record_service import create_voice_record
                total_time = time.time() - start_time
                record = await asyncio.to_thread(
                    create_voice_record,
                    db=db,
                    user_id=user_id,
                    audio_url=None,
                    transcript=transcribed_text,
                    intent=extracted_intent,
                    llm_output=llm_output,
                    confidence=None,
                    processing_time=round(total_time, 3),
                    status="PROCESSING"
                )
                voice_id = record.voice_id
            except Exception as dbe:
                logger.warning(f"Lỗi khi lưu Voice_Record: {dbe}")

        # 5. Xếp ghi âm vào hàng đợi trên ổ đĩa; tải lên Cloudinary chạy nền, lỗi thì tự thử lại
        await asyncio.to_thread(voice_upload_queue.enqueue, content, filename, voice_id)

        return {
            "success": True,
            "code": "STT_SUCCESS",
            "text": transcribed_text,
            "voice_id": voice_id,
            "audio_url": audio_url,
            "intent": extracted_intent,
            "llm_output": llm_output
        }

    except NoSpeechError:
        logger.info("VAD detected NO speech in audio.")
        log_event(
            level="WARNING",
            step="STT",
            message=f"{service_name}: Không phát hiện giọng nói (VAD NoSpeech)",
            detail={"service": service_name, "code": "NO_SPEECH"},
            user_id=user_id,
            status_code=200,
            api_path="/api/v1.2/speech/transcriptions"
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "success": False,
                "code": "NO_SPEECH",
                "message": "Không phát hiện giọng nói."
            }
        )

    except AudioTooShortError:
        logger.warning("Audio duration too short.")
        log_event(
            level="WARNING",
            step="STT",
            message=f"{service_name}: Đoạn ghi âm quá ngắn",
            detail={"service": service_name, "code": "AUDIO_TOO_SHORT"},
            user_id=user_id,
            status_code=400,
            api_path="/api/v1.2/speech/transcriptions"
        )
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "success": False,
                "code": "AUDIO_TOO_SHORT",
                "message": "Đoạn ghi âm quá ngắn."
            }
        )

    except AudioInvalidError as e:
        logger.warning(f"Audio invalid: {e.message}")
        log_event(
            level="WARNING",
            step="STT",
            message=f"{service_name}: Audio invalid: {e.message}",
            detail={"service": service_name, "code": "AUDIO_INVALID", "error": e.message},
            user_id=user_id,
            status_code=400,
            api_path="/api/v1.2/speech/transcriptions"
        )
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "success": False,
                "code": "AUDIO_INVALID",
                "message": e.message
            }
        )

    except SpeakerNotVerifiedError:
        logger.warning("Speaker verification failed.")
        log_event(
            level="WARNING",
            step="STT",
            message=f"{service_name}: Không xác định được giọng nói người dùng",
            detail={"service": service_name, "code": "SPEAKER_NOT_VERIFIED"},
            user_id=user_id,
            status_code=403,
            api_path="/api/v1.2/speech/transcriptions"
        )
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "success": False,
                "code": "SPEAKER_NOT_VERIFIED",
                "message": "Không xác định được giọng nói người dùng."
            }
        )

    except Exception as e:
        logger.error(f"Lỗi không xác định khi xử lý {service_name} STT: {e}", exc_info=True)
        log_event(
            level="ERROR",
            step="STT",
            message=f"{service_name}: Lỗi không xác định khi xử lý STT: {str(e)}",
            detail={"service": service_name, "error": str(e)},
            user_id=user_id,
            status_code=500,
            api_path="/api/v1.2/speech/transcriptions"
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "success": False,
                "code": "STT_FAILED",
                "message": f"Lỗi xử lý âm thanh: {str(e)}"
            }
        )

    finally:
        # Bắt buộc dọn dẹp sạch sẽ toàn bộ file tạm: original temp file và processed WAV file
        if os.path.exists(original_temp_path):
            try:
                os.remove(original_temp_path)
            except Exception as e:
                logger.warning(f"Lỗi khi xóa file tạm gốc {original_temp_path}: {e}")

        if processed_wav_path and os.path.exists(processed_wav_path):
            try:
                os.remove(processed_wav_path)
            except Exception as e:
                logger.warning(f"Lỗi khi xóa file tạm WAV sau xử lý {processed_wav_path}: {e}")


STT_PROVIDERS = {
    "groq": (local_whisper_service, "Local Zipformer STT"),  # Alias giữ tương thích cho FE
    "local_whisper": (local_whisper_service, "Local Zipformer STT"),
    "zipformer": (local_whisper_service, "Local Zipformer STT"),
    "gemini": (gemini_service, "Gemini"),
}


def require_active_plan(user_id: int = Depends(get_current_user_id)) -> None:
    """Gói AI hết hạn hoặc hết lượt hôm nay → 402, không chạy nhận diện giọng nói."""
    blocked = check_blocked(get_user_ai_config(user_id))
    if blocked:
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, blocked[1])


@router.post(
    "/speech/transcriptions",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("voice:use")), Depends(require_voice_consent), Depends(require_active_plan)],
)
async def create_transcription(
    file: UploadFile = File(...),
    provider: Literal["groq", "local_whisper", "zipformer", "gemini"] = Query(
        "local_whisper",
        description="Dịch vụ STT: local_whisper / zipformer (mặc định, alias 'groq' cũng trỏ về Local Zipformer), hoặc gemini",
    ),
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    """
    Tạo bản chép lời (transcription) từ file âm thanh (.m4a, .wav, .mp3, .webm, .aac, .ogg).
    Chạy qua Audio Preprocessing Pipeline (Adaptive Decode -> Quality Check -> Denoise/VAD -> Optional SV)
    trước khi gửi sang dịch vụ STT, lưu Voice_Record và xếp file vào hàng đợi tải lên Cloudinary.
    Bắt buộc đăng nhập.
    """
    service, label = STT_PROVIDERS[provider]
    return await _run_stt_pipeline(
        file,
        service.transcribe,
        label,
        user_id=user_id,
        db=db,
    )


@router.post(
    "/speech/transcriptions/partial",
    dependencies=[Depends(require_permission("voice:use")), Depends(require_voice_consent_cached), Depends(require_active_plan)],
)
async def create_partial_transcription(file: UploadFile = File(...)):
    """
    Nhận diện tạm thời (real-time preview) khi người dùng đang nói trên Mobile (iOS/Android).
    Giải mã trực tiếp trong RAM qua FFmpeg -> Zipformer, không lưu DB hay Cloudinary.
    """
    content = await file.read()
    if not content or len(content) > 10 * 1024 * 1024:
        return {"success": False, "text": ""}
    # Zipformer đang bận (chốt câu / chữ tạm khác) → bỏ lần này, khỏi tốn ffmpeg; app giữ chữ tạm cũ
    if local_whisper_service.is_busy():
        return {"success": True, "text": "", "skipped": True}

    ffmpeg_cmd = getattr(getattr(pipeline, "decoder", None), "ffmpeg_cmd", None) or "ffmpeg"

    def _decode_and_transcribe() -> str:
        import subprocess
        proc = subprocess.run(
            [ffmpeg_cmd, "-loglevel", "error", "-i", "pipe:0", "-ar", "16000", "-ac", "1", "-f", "s16le", "pipe:1"],
            input=content,
            capture_output=True,
            timeout=5,
        )
        if not proc.stdout or len(proc.stdout) < 3200:
            return ""
        audio_np = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
        return local_whisper_service.transcribe_pcm_16k(audio_np, allow_when_disabled=True, skip_if_busy=True)

    try:
        text = await asyncio.to_thread(_decode_and_transcribe)
        return {"success": True, "text": (text or "").strip()}
    except Exception as e:
        logger.debug(f"Partial STT skipped: {e}")
        return {"success": False, "text": ""}


def _voice_consented(user_id: int) -> bool:
    with SessionLocal() as db:
        return has_voice_consent(db, user_id)


@router.websocket("/speech/ws/transcriptions")
async def live_transcription_ws(
    websocket: WebSocket,
    token: Optional[str] = Query(None),
    access_token: Optional[str] = Query(None),
    vad_silence_ms: int = Query(800, ge=300, le=3000, description="Khoảng lặng (ms) để tự chốt câu"),
    partial_interval_ms: int = Query(500, ge=250, le=2000, description="Chu kỳ cập nhật chữ tạm (ms)"),
):
    """
    Kênh WebSocket Live STT (Pseudo-Streaming bằng Zipformer-Vi INT8 CPU ~70-150ms/lần):
    - Client gửi binary frame PCM 16-bit mono 16kHz liên tục từ micro.
    - Server tự chạy WebRTC VAD + decode định kỳ mỗi `partial_interval_ms` để trả `PARTIAL`.
    - Khi im lặng quá `vad_silence_ms` (hoặc nhận `{"action": "stop"}`), server chốt `FINAL` và reset buffer.
    """
    try:
        user_id = authenticate_websocket_user(websocket, token or access_token)
    except Exception as exc:
        await websocket.accept()
        await websocket.send_text(json.dumps({"event": "ERROR", "code": "AUTH", "message": f"Xác thực thất bại: {exc}"}, ensure_ascii=False))
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await websocket.accept()
    blocked = await asyncio.to_thread(lambda: check_blocked(get_user_ai_config(user_id)))
    if blocked:
        await websocket.send_text(json.dumps({"event": "ERROR", "message": blocked[1]}, ensure_ascii=False))
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    if not await asyncio.to_thread(_voice_consented, user_id):
        await websocket.send_text(json.dumps({
            "event": "ERROR", "code": VOICE_CONSENT_REQUIRED,
            "message": "Bạn chưa đồng ý điều khoản dữ liệu giọng nói. Mở Cài đặt, Quyền riêng tư để xem và chọn.",
        }, ensure_ascii=False))
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    info = local_whisper_service.get_active_info()
    await websocket.send_text(
        json.dumps(
            {
                "event": "CONNECTED",
                "data": {
                    "user_id": user_id,
                    "sample_rate": 16000,
                    "format": "pcm_s16le_mono",
                    "engine": info["mode"],
                },
            },
            ensure_ascii=False,
        )
    )

    SAMPLE_RATE = 16000
    BYTES_PER_SAMPLE = 2
    FRAME_MS = 20
    FRAME_BYTES = int(SAMPLE_RATE * FRAME_MS / 1000) * BYTES_PER_SAMPLE  # 640 bytes / 20ms
    MAX_UTTERANCE_BYTES = SAMPLE_RATE * BYTES_PER_SAMPLE * 30  # tối đa 30s/câu

    vad = webrtcvad.Vad(2)
    pcm_buffer = bytearray()
    vad_tail = bytearray()
    speech_started = False
    silence_ms = 0
    last_partial_text = ""
    last_decode_ts = time.perf_counter()
    # Chữ tạm chạy riêng để vòng nhận âm thanh không phải chờ: máy chủ nhận diện chậm hơn chu kỳ chữ tạm
    # thì âm thanh từng dồn lại, bấm dừng phải chờ 15-35 giây.
    partial_task: Optional[asyncio.Task] = None
    utterance_no = 0  # tăng khi chốt câu, để chữ tạm của câu cũ không gửi muộn

    async def _run_partial() -> None:
        nonlocal last_decode_ts
        try:
            await _decode_and_send("PARTIAL")
        except Exception as exc:
            logger.debug(f"Bỏ qua chữ tạm: {exc}")
        finally:
            last_decode_ts = time.perf_counter()  # nghỉ đủ chu kỳ tính từ lúc xong, chừa CPU cho người khác

    async def _decode_and_send(event_name: str, reason: Optional[str] = None) -> None:
        nonlocal last_partial_text, utterance_no
        if event_name == "FINAL":
            utterance_no += 1
        current_utterance = utterance_no
        if len(pcm_buffer) < SAMPLE_RATE * BYTES_PER_SAMPLE * 0.25:
            if event_name == "FINAL":
                await websocket.send_text(
                    json.dumps({"event": "FINAL", "text": "", "duration_sec": 0.0, "reason": reason or "too_short"}, ensure_ascii=False)
                )
            return

        audio_np = np.frombuffer(bytes(pcm_buffer), dtype=np.int16).astype(np.float32) / 32768.0
        dur_sec = round(len(audio_np) / SAMPLE_RATE, 2)
        t0 = time.perf_counter()
        # Chữ tạm: bận thì bỏ qua (trả ""); chốt câu: xếp hàng chờ
        text = await asyncio.to_thread(
            local_whisper_service.transcribe_pcm_16k, audio_np, True, event_name == "PARTIAL"
        )
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        if event_name == "PARTIAL":
            if text and text != last_partial_text and current_utterance == utterance_no:
                last_partial_text = text
                await websocket.send_text(
                    json.dumps(
                        {"event": "PARTIAL", "text": text, "latency_ms": lat_ms, "duration_sec": dur_sec},
                        ensure_ascii=False,
                    )
                )
        else:
            # Giữ tạm âm thanh của câu; app gửi lại audio_id khi phân tích thì mới gắn vào bản ghi
            audio_id = None
            if text and text.strip():
                audio_id = await asyncio.to_thread(voice_upload_queue.save_live_clip, user_id, bytes(pcm_buffer))
            await websocket.send_text(
                json.dumps(
                    {
                        "event": "FINAL",
                        "audio_id": audio_id,
                        "text": text,
                        "latency_ms": lat_ms,
                        "duration_sec": dur_sec,
                        "reason": reason or "manual_stop",
                    },
                    ensure_ascii=False,
                )
            )

    def _reset_utterance() -> None:
        nonlocal speech_started, silence_ms, last_partial_text, last_decode_ts, utterance_no
        utterance_no += 1
        pcm_buffer.clear()
        vad_tail.clear()
        speech_started = False
        silence_ms = 0
        last_partial_text = ""
        last_decode_ts = time.perf_counter()

    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break

            if msg.get("bytes") is not None:
                chunk = msg["bytes"]
                if not chunk:
                    continue

                pcm_buffer.extend(chunk)
                vad_tail.extend(chunk)

                # Quét VAD theo từng frame 20ms
                while len(vad_tail) >= FRAME_BYTES:
                    frame = bytes(vad_tail[:FRAME_BYTES])
                    del vad_tail[:FRAME_BYTES]
                    is_speech = vad.is_speech(frame, SAMPLE_RATE)
                    if is_speech:
                        speech_started = True
                        silence_ms = 0
                    elif speech_started:
                        silence_ms += FRAME_MS

                # Tự chốt câu nếu quá 30s hoặc đã im lặng đủ vad_silence_ms sau khi nói
                if len(pcm_buffer) >= MAX_UTTERANCE_BYTES:
                    await _decode_and_send("FINAL", reason="max_duration")
                    _reset_utterance()
                    continue

                if speech_started and silence_ms >= vad_silence_ms:
                    await _decode_and_send("FINAL", reason="vad_silence")
                    _reset_utterance()
                    continue

                if (
                    speech_started
                    and (partial_task is None or partial_task.done())
                    and (time.perf_counter() - last_decode_ts) * 1000.0 >= partial_interval_ms
                ):
                    partial_task = asyncio.create_task(_run_partial())

            elif msg.get("text") is not None:
                raw = msg["text"].strip()
                if not raw:
                    continue
                try:
                    payload = json.loads(raw)
                    action = str(payload.get("action", "")).lower()
                except Exception:
                    action = raw.lower()

                if action in ("ping", "heartbeat"):
                    await websocket.send_text(json.dumps({"event": "pong"}))
                elif action == "reset":
                    _reset_utterance()
                    await websocket.send_text(json.dumps({"event": "RESET"}))
                elif action in ("stop", "end", "finalize"):
                    await _decode_and_send("FINAL", reason="client_stop")
                    _reset_utterance()

    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.error(f"Lỗi WebSocket Live STT: {exc}", exc_info=True)
        try:
            await websocket.send_text(json.dumps({"event": "ERROR", "message": str(exc)}, ensure_ascii=False))
        except Exception:
            pass
