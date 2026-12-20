# -*- coding: utf-8 -*-
"""语音转文字（本地 Windows SAPI 兜底，实验性）。

微信 4.2.1.11 的本地库没有保存“语音转文字”的结果，因此这里做**新增**识别：
用 Windows 自带中文听写引擎（System.Speech, zh-CN）对快照 WAV 逐条识别，结果
写成派生侧车 `voice_transcripts.json`，不修改原始音频/证据。

注意：SAPI 是轻量本地兜底，准确率有限、无标点；结果明确标“系统识别（实验）”。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path


def _one_ps1(wav_path: Path, key: str) -> str:
    s = str(wav_path).replace("'", "''")
    k = key.replace("'", "''")
    return "\n".join([
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)",
        "$ErrorActionPreference='Continue'",
        "Add-Type -AssemblyName System.Speech",
        "try {",
        "  $r=New-Object System.Speech.Recognition.SpeechRecognitionEngine([System.Globalization.CultureInfo]::GetCultureInfo('zh-CN'))",
        "  $r.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))",
        f"  $r.SetInputToWaveFile('{s}')",
        "  $res=$r.Recognize()",
        "  if($res){ Write-Output ('RESULT|||' + '" + k + "' + '|||' + $res.Confidence + '|||' + ($res.Text -replace '[\\r\\n]+',' ')) } else { Write-Output ('EMPTY|||' + '" + k + "') }",
        "  $r.Dispose()",
        "} catch { Write-Output ('ERR|||' + '" + k + "' + '|||' + $_.Exception.Message) }",
        "",
    ])


def _ffmpeg_path() -> str | None:
    p = shutil.which("ffmpeg")
    if p:
        return p
    for cand in (
        r"C:\ffmpeg\bin\ffmpeg.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe"),
    ):
        if Path(cand).is_file():
            return cand
    return None


def transcribe_voices(out_dir, *, log=None, max_files: int | None = None,
                      retry_missing: bool = False) -> dict:
    log = log or (lambda *a: print(*a, flush=True))
    root = Path(out_dir)
    media = root / "media"
    idx_path = media / "index.json"
    out_path = root / "voice_transcripts.json"
    if not idx_path.is_file():
        return {"ok": False, "error": "media/index.json missing", "counts": {}}
    try:
        idx = json.loads(idx_path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"index: {e}", "counts": {}}
    todo = []
    for key, ent in (idx.get("by_message") or {}).items():
        if (ent or {}).get("kind") != "voice":
            continue
        rel = (ent or {}).get("primary")
        if not rel:
            continue
        p = root / rel
        if p.is_file():
            todo.append((key, p, ent.get("duration_ms") or 0))
    all_todo = list(todo)
    if max_files:
        todo = todo[:max_files]
    if not todo:
        return {"ok": True, "counts": {"total": 0, "done": 0, "failed": 0}, "items": {}}
    out_path = root / "voice_transcripts.json"
    items: dict[str, dict] = {}
    if retry_missing and out_path.is_file():
        try:
            prev = json.loads(out_path.read_text(encoding="utf-8"))
            items = prev.get("items") or {}
            todo = [(k, p, d) for k, p, d in todo if k not in items]
        except Exception:  # noqa: BLE001
            items = {}
    if not todo:
        return {"ok": True, "counts": {"total": len(all_todo), "done": len(items),
                                       "failed": len(all_todo) - len(items)}, "items": items}
    total = len(all_todo)
    ffmpeg = _ffmpeg_path()
    log(f"[voice-text] SAPI 本地识别 {len(todo)} 条 WAV（16k重采样={'有' if ffmpeg else '无'}；逐条超时保护）…")
    failed = 0
    t0 = time.time()
    for i, (key, wav, dur) in enumerate(todo, 1):
        pf = None
        tmpwav = None
        try:
            run_wav = wav
            if ffmpeg:
                fdw, wname = tempfile.mkstemp(prefix="wxasr16_", suffix=".wav")
                os.close(fdw)
                tmpwav = Path(wname)
                cp16 = subprocess.run(
                    [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                     "-i", str(wav), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(tmpwav)],
                    capture_output=True, timeout=45,
                )
                if cp16.returncode == 0 and tmpwav.is_file() and tmpwav.stat().st_size > 44:
                    run_wav = tmpwav
                else:
                    tmpwav = None
            fd, pname = tempfile.mkstemp(prefix="wxasr_", suffix=".ps1")
            os.close(fd)
            pf = Path(pname)
            pf.write_text(_one_ps1(run_wav, key), encoding="utf-8-sig")
            timeout = max(25, min(120, int(dur) / 1000.0 * 3 + 15)) if dur else 30
            cp = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(pf)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout,
            )
            raw = (cp.stdout or "") + "\n" + (cp.stderr or "")
            got = False
            for ln in raw.splitlines():
                if ln.startswith("RESULT|||"):
                    parts = ln.split("|||", 3)
                    if len(parts) >= 4 and parts[3].strip():
                        try:
                            conf = float(parts[2])
                        except ValueError:
                            conf = None
                        items[key] = {
                            "text": parts[3].strip(),
                            "engine": "Windows SAPI zh-CN（系统识别，实验）",
                            "confidence": conf, "source": "local_asr", "status": "done",
                            "note": "系统听写结果，无标点/可能误识，仅供检索参考；不是微信原文",
                        }
                        got = True
            if not got:
                failed += 1
        except subprocess.TimeoutExpired:
            failed += 1
        except Exception:
            failed += 1
        finally:
            if pf is not None:
                try:
                    pf.unlink()
                except OSError:
                    pass
            if tmpwav is not None:
                try:
                    tmpwav.unlink()
                except OSError:
                    pass
        if i % 10 == 0 or i == len(todo):
            log(f"[voice-text] {i}/{len(todo)} 完成={len(items)} 失败={failed} ({round(time.time()-t0,1)}s)")
            partial = {
                "schema": "wechat-voice-transcripts/1",
                "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "ok": True,
                "engine": "Windows SAPI System.Speech zh-CN（实验性本地听写）",
                "disclaimer": "派生识别文本，不是原始证据；可能有误，仅供检索参考。",
                "counts": {"total": total, "done": len(items), "failed": max(0, total - len(items))},
                "items": items,
            }
            try:
                out_path.write_text(json.dumps(partial, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError:
                pass
    manifest = {
        "schema": "wechat-voice-transcripts/1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ok": True,
        "engine": "Windows SAPI System.Speech zh-CN（实验性本地听写）",
        "disclaimer": "派生识别文本，不是原始证据；可能有误，仅供检索参考。",
        "counts": {"total": total, "done": len(items), "failed": max(0, total - len(items))},
        "items": items,
    }
    out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"[voice-text] 完成 {len(items)}/{len(todo)}；{out_path}")
    return manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--max-files", type=int, default=None)
    ap.add_argument("--retry-missing", action="store_true",
                    help="只重试之前未成功的语音（保留已有文本）")
    a = ap.parse_args(argv)
    r = transcribe_voices(a.out_dir, max_files=a.max_files, retry_missing=a.retry_missing)
    print(json.dumps(r.get("counts"), ensure_ascii=False))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
