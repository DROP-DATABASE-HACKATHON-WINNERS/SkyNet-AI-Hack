from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
from pathlib import Path

import httpx

from core.transcript import parse_transcript

MAX_API_AUDIO_BYTES = 100 * 1024 * 1024


def transcribe_with_routerai(audio_bytes: bytes, filename: str) -> tuple[list[dict[str, object]], float]:
    """Transcribe a recording with RouterAI and return parsed turns plus duration.

    GPT Audio Mini returns generated timestamps rather than forced alignment, so
    these timestamps are approximate and the supervisor should check them.
    """
    api_key = os.getenv("ROUTERAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("ROUTERAI_API_KEY не задан.")
    if not audio_bytes:
        raise RuntimeError("Аудиофайл пуст.")
    if len(audio_bytes) > MAX_API_AUDIO_BYTES:
        raise RuntimeError("Аудиофайл превышает лимит 100 МБ.")

    base_url = os.getenv("ROUTERAI_BASE_URL", "https://routerai.ru/api/v1").rstrip("/")
    model = os.getenv("ROUTERAI_ASR_MODEL", "openai/gpt-audio-mini").strip()

    with tempfile.TemporaryDirectory(prefix="skynet-routerai-") as directory:
        source = Path(directory) / (Path(filename).name or "recording")
        normalized = Path(directory) / "recording.wav"
        source.write_bytes(audio_bytes)
        try:
            subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(normalized)],
                check=True, timeout=300, capture_output=True,
            )
            duration_result = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(normalized)],
                check=True, timeout=30, capture_output=True, text=True,
            )
        except FileNotFoundError as error:
            raise RuntimeError("Для подготовки аудио установите FFmpeg и ffprobe.") from error
        except subprocess.CalledProcessError as error:
            details = error.stderr.decode("utf-8", errors="replace") if isinstance(error.stderr, bytes) else error.stderr
            raise RuntimeError(f"Не удалось подготовить аудио: {details[-500:]}") from error

        duration_seconds = float(duration_result.stdout.strip())
        encoded_audio = base64.b64encode(normalized.read_bytes()).decode("ascii")

    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": 12000,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Ты выполняешь дословную расшифровку русскоязычного телефонного разговора. "
                    "Ничего не пересказывай, не исправляй и не дополняй. Разбей результат на реплики "
                    "при смене говорящего. Перед каждой репликой укажи ориентировочный момент её начала "
                    "от начала аудио в формате ММ:СС. Используй метки 'Оператор' и 'Клиент' только когда "
                    "роль понятна из разговора; иначе укажи 'Спикер 1' или 'Спикер 2'. Не угадывай слова: "
                    "неразборчивое обозначай как [неразборчиво]. Верни только строки вида "
                    "'00:12 Оператор: текст реплики', без заголовка, выводов, эмоций и Markdown."
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Расшифруй всё аудио от начала до конца. Сохрани порядок и границы реплик."},
                    {"type": "input_audio", "input_audio": {"data": encoded_audio, "format": "wav"}},
                ],
            },
        ],
    }

    try:
        response = httpx.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json=payload,
            timeout=httpx.Timeout(600, connect=20),
        )
        response.raise_for_status()
        body = response.json()
        content = body["choices"][0]["message"]["content"]
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        try:
            detail = error.response.json().get("error", {}).get("message", "")
        except (ValueError, AttributeError):
            detail = ""
        raise RuntimeError(f"RouterAI вернул HTTP {status}: {str(detail)[:400] or 'ошибка запроса'}") from error
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as error:
        raise RuntimeError(f"Не удалось получить расшифровку от RouterAI: {error}") from error

    if isinstance(content, list):
        content = "\n".join(str(item.get("text", "")) for item in content if isinstance(item, dict))
    transcript = str(content or "").strip()
    if not transcript:
        raise RuntimeError("RouterAI вернул пустую расшифровку.")

    # Tolerate a provider wrapping its transcript in a JSON object despite the prompt.
    if transcript.startswith("{"):
        try:
            decoded = json.loads(transcript)
            transcript = str(decoded.get("transcript", decoded.get("text", "")))
        except (ValueError, AttributeError):
            pass
    rows = parse_transcript(transcript)
    if not rows or not any(str(row["text"]).strip() for row in rows):
        raise RuntimeError("RouterAI не вернул распознаваемые реплики.")
    return rows, duration_seconds
