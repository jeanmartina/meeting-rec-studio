#!/usr/bin/env python3
"""Background multilingual transcription worker for MeetingRec.

Runs inside ~/.local/share/meeting-rec/venv using faster-whisper (CTranslate2 INT8 + Silero VAD).
Automatically detects spoken languages (including PT, EN, ES, IT and mixed-language meetings)
and separates channels (Left = Você, Right = Participantes) for discrete-stereo recordings.
"""

from __future__ import annotations

import argparse
import array
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config_utils as cu  # noqa: E402

LANGUAGE_LABELS: dict[str, str] = {
    "pt": "Português",
    "en": "English",
    "es": "Español",
    "it": "Italiano",
    "fr": "Français",
    "de": "Deutsch",
}


@dataclass
class Segment:
    start: float
    end: float
    speaker: str | None
    text: str


def _log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        cu.STATE_DIR.mkdir(parents=True, exist_ok=True)
        with cu.LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] [transcribe] {msg}\n")
    except Exception:
        pass


def _probe_audio(audio_path: Path) -> tuple[int, float]:
    """Return (channels, duration_seconds) via ffprobe."""
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=channels:format=duration",
                "-of",
                "json",
                str(audio_path),
            ],
            text=True,
            timeout=15,
        )
        data = json.loads(out)
        streams = data.get("streams") or []
        channels = int(streams[0].get("channels", 1)) if streams else 1
        duration = float((data.get("format") or {}).get("duration", 0.0) or 0.0)
        return channels, duration
    except Exception as exc:
        _log(f"ffprobe fallback for {audio_path}: {exc}")
        return 1, 0.0


def _extract_mono_wav(audio_path: Path, dst_wav: Path, channel: str | None = None) -> None:
    """Extract a 16 kHz mono s16le WAV from either full audio or FL/FR channel."""
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(audio_path)]
    if channel in ("FL", "FR"):
        cmd += ["-af", f"pan=mono|c0={channel}"]
    cmd += ["-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(dst_wav)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def _wav_has_signal(wav_path: Path) -> tuple[bool, float, int]:
    """Quick energy check on 16kHz s16le mono WAV to skip pure-silence channels."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            n_frames = wf.getnframes()
            if n_frames == 0:
                return False, 0.0, 0
            sum_sq = 0.0
            peak = 0
            total = 0
            chunk_frames = 16000 * 10
            while True:
                raw = wf.readframes(chunk_frames)
                if not raw:
                    break
                samples = array.array("h")
                samples.frombytes(raw)
                total += len(samples)
                for s in samples:
                    a = abs(s)
                    if a > peak:
                        peak = a
                    sum_sq += s * s
            if total == 0:
                return False, 0.0, 0
            rms = math.sqrt(sum_sq / total)
            # Treat near-digital-zero noise floor as silence
            has_signal = peak >= 180 and rms >= 25.0
            return has_signal, rms, peak
    except Exception as exc:
        _log(f"Signal check error on {wav_path}: {exc}")
        return True, 0.0, 0


def _format_ts(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _merge_segments(segments: list[Segment]) -> list[Segment]:
    if not segments:
        return []
    ordered = sorted(segments, key=lambda s: (s.start, s.end))
    merged: list[Segment] = []
    for seg in ordered:
        text = " ".join(seg.text.strip().split())
        if not text:
            continue
        if (
            merged
            and merged[-1].speaker == seg.speaker
            and (seg.start - merged[-1].end) <= 1.5
            and (seg.end - merged[-1].start) <= 45.0
        ):
            merged[-1] = Segment(
                start=merged[-1].start,
                end=max(merged[-1].end, seg.end),
                speaker=merged[-1].speaker,
                text=f"{merged[-1].text} {text}",
            )
        else:
            merged.append(Segment(start=seg.start, end=seg.end, speaker=seg.speaker, text=text))
    return merged


def _load_wav_float32(wav_path: Path) -> Any:
    """Load a 16 kHz mono s16le WAV directly as float32 numpy array (bypasses PyAV)."""
    import numpy as np

    with wave.open(str(wav_path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    if not raw:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _transcribe_channel(
    model: Any,
    wav_path: Path,
    speaker: str | None,
    *,
    multilingual: bool,
) -> tuple[list[Segment], str | None, float]:
    has_sig, rms, peak = _wav_has_signal(wav_path)
    if not has_sig:
        _log(f"Skipping silent channel ({speaker or 'mono'}): rms={rms:.1f} peak={peak}")
        return [], None, 0.0

    audio_f32 = _load_wav_float32(wav_path)
    if len(audio_f32) == 0:
        return [], None, 0.0

    t0 = time.monotonic()
    seg_iter, info = model.transcribe(
        audio_f32,
        language=None,
        multilingual=multilingual,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 250},
        beam_size=2,
        condition_on_previous_text=True,
    )
    segs: list[Segment] = []
    for s in seg_iter:
        txt = (s.text or "").strip()
        if txt:
            segs.append(Segment(start=float(s.start), end=float(s.end), speaker=speaker, text=txt))
    elapsed = time.monotonic() - t0
    lang = getattr(info, "language", None)
    prob = float(getattr(info, "language_probability", 0.0) or 0.0)
    _log(
        f"Transcribed channel ({speaker or 'mono'}): {len(segs)} segs, "
        f"lang={lang} ({prob:.0%}), elapsed={elapsed:.1f}s"
    )
    return segs, lang, prob


def transcribe_file(
    audio_path: Path,
    *,
    output_dir: Path | None = None,
    dual_channel: bool | None = None,
    model_name: str | None = None,
    metadata: dict[str, Any] | None = None,
    keep_audio_override: bool | None = None,
    summarize_override: bool | None = None,
    send_notification: bool = True,
) -> dict[str, Any]:
    from gdrive_sync import visible_folder

    cfg = cu.load_config()
    root = Path(cfg["output_dir"]).expanduser().resolve()
    audio_path = audio_path.expanduser().resolve()
    parent = audio_path.parent
    default = parent if parent.parent == root and visible_folder(parent) else root
    out_dir = (output_dir or default).expanduser().resolve()
    chosen_model = model_name or str(cfg.get("whisper_model") or "turbo")
    multilingual = bool(cfg.get("multilingual", True))
    keep_audio = bool(cfg.get("keep_audio", True)) if keep_audio_override is None else keep_audio_override

    meta = metadata or {}
    mode = "note" if meta.get("mode") == "note" else "meeting"
    with cu.state_lock("transcription"):
        if not audio_path.is_file():
            raise FileNotFoundError(f"Audio file not found: {audio_path}")
        out_dir.mkdir(parents=True, exist_ok=True)
        result = _transcribe(
            audio_path, out_dir, chosen_model, multilingual, keep_audio, dual_channel,
            meta, mode, bool(cfg["copy_note_to_clipboard"]), send_notification,
        )
        from ai_summarizer import summarize
        from gdrive_sync import sync_if_enabled

        markdown = Path(result["markdown_path"])
        auto_summarize = cfg["auto_summarize"] if summarize_override is None else summarize_override
        if auto_summarize and result["segment_count"]:
            try:
                result["summary_path"] = str(summarize(markdown))
            except (OSError, ValueError, RuntimeError) as exc:
                _log(f"Summary failed for {markdown.name}: {exc}")
                if send_notification:
                    cu.notify("Não foi possível gerar o resumo", str(exc), "dialog-warning")
        sync_if_enabled(markdown.parent, markdown.stem)
        return result


def recording_date(audio_path: Path, meta: dict) -> datetime:
    from studio_library import parse_date, stem_date

    started = parse_date(meta.get("started_at")) or stem_date(audio_path.stem)
    if started is not None:
        return started
    try:
        return datetime.fromtimestamp(audio_path.stat().st_mtime)
    except (OSError, OverflowError, ValueError):
        return datetime.now()


def _transcribe(
    audio_path: Path, out_dir: Path, chosen_model: str, multilingual: bool,
    keep_audio: bool, dual_channel: bool | None, meta: dict[str, Any],
    mode: str, copy_note: bool, send_notification: bool,
) -> dict[str, Any]:
    from studio_library import read_text, speech_title, stem_title, summary_title, title_metadata, with_title

    started_at = recording_date(audio_path, meta)
    transcribed_at = datetime.now()
    t_start = time.monotonic()
    cu.write_json_atomic(
        cu.TRANSCRIBING_PATH,
        {
            "pid": os.getpid(),
            "audio_path": str(audio_path),
            "mode": mode,
            "model": chosen_model,
            "started_at": transcribed_at.isoformat(timespec="seconds"),
        },
    )

    try:
        from faster_whisper import WhisperModel

        channels, duration = _probe_audio(audio_path)
        use_dual = mode == "meeting" and (
            channels == 2 if dual_channel is None else dual_channel and channels >= 2
        )
        cpu_threads = min(8, os.cpu_count() or 4)

        _log(
            f"Starting transcription: file={audio_path.name} channels={channels} "
            f"dual={use_dual} duration={duration:.1f}s model={chosen_model} threads={cpu_threads}"
        )

        model = WhisperModel(
            chosen_model,
            device="cpu",
            compute_type="int8",
            cpu_threads=cpu_threads,
        )

        all_segments: list[Segment] = []
        detected_langs: dict[str, float] = {}

        with tempfile.TemporaryDirectory(prefix="meeting-rec-") as tmpdir:
            tmp = Path(tmpdir)
            if use_dual:
                left_wav = tmp / "left_mic.wav"
                right_wav = tmp / "right_sys.wav"
                _extract_mono_wav(audio_path, left_wav, channel="FL")
                _extract_mono_wav(audio_path, right_wav, channel="FR")

                for wav_f, spk in ((left_wav, "Você"), (right_wav, "Participantes")):
                    segs, lang, prob = _transcribe_channel(
                        model, wav_f, spk, multilingual=multilingual
                    )
                    all_segments.extend(segs)
                    if lang and segs:
                        detected_langs[lang] = max(detected_langs.get(lang, 0.0), prob)
            else:
                mono_wav = tmp / "mono.wav"
                channel = "FL" if mode == "note" and channels == 2 else None
                _extract_mono_wav(audio_path, mono_wav, channel=channel)
                segs, lang, prob = _transcribe_channel(
                    model, mono_wav, None, multilingual=multilingual
                )
                all_segments.extend(segs)
                if lang and segs:
                    detected_langs[lang] = prob

        merged = _merge_segments(all_segments)
        elapsed_total = time.monotonic() - t_start

        stem = audio_path.stem
        md_path = out_dir / f"{stem}.md"
        txt_path = out_dir / f"{stem}.txt"

        lang_summary = (
            ", ".join(
                f"{LANGUAGE_LABELS.get(code, code)} ({code}, {prob:.0%})"
                for code, prob in sorted(detected_langs.items(), key=lambda x: -x[1])
            )
            if detected_langs
            else "nenhuma fala detectada"
        )

        devices = meta.get("devices") or {}
        speakers = {seg.speaker for seg in merged}
        prose = mode == "note" or (use_dual and speakers == {"Você"})
        remove_audio = not keep_audio and audio_path.parent == out_dir

        md_lines = [
            f"# Transcrição — {stem}",
            "",
            f"- **Data:** {started_at:%Y-%m-%d %H:%M:%S}",
            f"- **Data da gravação:** {started_at:%Y-%m-%d %H:%M:%S}",
            f"- **Duração:** {_format_ts(duration)}",
            f"- **Idioma(s) detectado(s):** {lang_summary}",
            f"- **Modelo STT:** `faster-whisper/{chosen_model}` (`int8`, multilingual={multilingual})",
            f"- **Modo:** {'Nota Rápida' if mode == 'note' else 'Reunião'}",
        ]
        if transcribed_at.replace(microsecond=0) > started_at.replace(microsecond=0):
            md_lines.append(f"- **Transcrito em:** {transcribed_at:%Y-%m-%d %H:%M:%S}")
        if mode == "meeting":
            md_lines.append(f"- **Separação de canais:** {'Sim (L=Você / R=Participantes)' if use_dual else 'Não (transcrição mono)'}")
        if devices.get("source_label") or devices.get("sink_label"):
            summary = f"Mic `{devices.get('source_label', '?')}`"
            if mode == "meeting":
                summary += f" | Saída `{devices.get('sink_label', '?')}`"
            md_lines.append(f"- **Dispositivos:** {summary}")
        audio_line = len(md_lines)
        md_lines.append(f"- **Áudio:** `{audio_path.name}`")
        md_lines.extend(["", "---", ""])

        txt_lines: list[str] = []
        if not merged:
            md_lines.append("*(Nenhuma fala detectada na gravação.)*")
            txt_lines.append("(Nenhuma fala detectada na gravação.)")
        elif prose:
            txt_lines = [seg.text for seg in merged]
            md_lines.append("\n\n".join(txt_lines))
        else:
            for seg in merged:
                ts_str = _format_ts(seg.start)
                if seg.speaker:
                    md_lines.append(f"[{ts_str}] **{seg.speaker}:** {seg.text}")
                    txt_lines.append(f"[{ts_str}] {seg.speaker}: {seg.text}")
                else:
                    md_lines.append(f"**[{ts_str}]** {seg.text}")
                    txt_lines.append(f"[{ts_str}] {seg.text}")

        text = ("\n\n" if prose else "\n").join(txt_lines)
        title, manual, origin = title_metadata(out_dir, stem, read_text(md_path))
        if manual:
            title = title or stem_title(stem)
        elif origin != "resumo":
            descriptive = summary_title(read_text(out_dir / (stem + ".summary.md")))
            title = descriptive or speech_title("\n".join(seg.text for seg in merged))
            origin = "resumo" if descriptive else "transcrição"

        def markdown_text():
            body = "\n".join(md_lines) + "\n"
            return with_title(body, title, manual=manual, origin=origin) if title else body

        cu.write_text_atomic(md_path, markdown_text())
        cu.write_text_atomic(txt_path, text + "\n")

        audio_removed = False
        if remove_audio:
            try:
                audio_path.unlink()
                audio_removed = True
            except OSError as exc:
                _log(f"Could not delete audio {audio_path}: {exc}")
            if audio_removed:
                md_lines[audio_line] = "- **Áudio:** descartado automaticamente após transcrição"
                cu.write_text_atomic(md_path, markdown_text())

        if prose and merged and copy_note and not cu.copy_text_to_clipboard(text):
            _log("Não foi possível copiar a nota para o clipboard.")

        result = {
            "success": True,
            "audio_path": None if audio_removed else str(audio_path),
            "audio_removed": audio_removed,
            "markdown_path": str(md_path),
            "text_path": str(txt_path),
            "duration_seconds": round(duration, 2),
            "elapsed_seconds": round(elapsed_total, 2),
            "model": chosen_model,
            "mode": mode,
            "dual_channel": use_dual,
            "languages": {k: round(v, 3) for k, v in detected_langs.items()},
            "segment_count": len(merged),
            "completed_at": datetime.now().isoformat(timespec="seconds"),
        }
        cu.append_history({"event": "transcribed", **result})

        if send_notification:
            short_langs = "/".join(detected_langs.keys()) if detected_langs else "sem fala"
            cu.notify(
                "Transcrição concluída",
                f"{md_path.name}\nIdioma: {short_langs} · {len(merged)} trechos ({elapsed_total:.0f}s)",
                icon="accessories-text-editor",
            )
        return result
    except Exception as exc:
        _log(f"Transcription FAILED for {audio_path}: {exc}")
        if send_notification:
            cu.notify(
                "Erro na transcrição",
                f"{audio_path.name}: {exc}",
                icon="dialog-error",
                urgency="critical",
            )
        raise
    finally:
        try:
            cu.TRANSCRIBING_PATH.unlink(missing_ok=True)
        except OSError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="MeetingRec local transcription worker")
    parser.add_argument("audio_path", type=Path, help="Path to recorded audio file")
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--mono", action="store_true", help="Disable L/R speaker separation")
    parser.add_argument("--dual-channel", action="store_true", help="Force L/R speaker separation")
    parser.add_argument("--meta-json", type=str, default=None, help="JSON metadata from recorder")
    parser.add_argument("--no-notify", action="store_true")
    parser.add_argument("--keep-audio", action="store_true", default=None)
    parser.add_argument("--summarize", action=argparse.BooleanOptionalAction, default=None)
    args = parser.parse_args()

    dual: bool | None = None
    if args.mono:
        dual = False
    elif args.dual_channel:
        dual = True

    meta = json.loads(args.meta_json) if args.meta_json else None
    res = transcribe_file(
        args.audio_path,
        output_dir=args.output_dir,
        dual_channel=dual,
        model_name=args.model,
        metadata=meta,
        keep_audio_override=args.keep_audio,
        summarize_override=args.summarize,
        send_notification=not args.no_notify,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
